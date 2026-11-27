"""FastAPI backend (port 8000). Serves the user portal today; /admin/* arrives in Part 5.

Identity: every request except /health and /auth/login must carry `Authorization: Bearer <token>`.
The user is taken from the token, never from the request body.

Ticket flow (one endpoint per LangGraph interrupt):
  POST /chat            -> may return action=offer_ticket
  POST /ticket/consent  {yes}        -> action=ask_email on yes
  POST /ticket/email    {user_email} -> action=confirm_ticket with a draft
  POST /ticket/confirm  {confirm}    -> ticket_id on create
A new /chat message while a step is waiting cancels that step first (no ticket is created).
Run: uvicorn api.main:app --port 8000
"""
import logging
import sqlite3
import time

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from pydantic import BaseModel, Field

from app import auth
from api.deps import current_user
from api.routes_admin import router as admin_router
from app.agents.agent1_crag import build_graph
from app.agents.common import current_llm
from app.config import settings
from app.db import init_db
from app.ingest.uploads import UploadRejected, delete_thread_docs, ingest_upload
from app.memory import facts as user_facts
from app.memory import threads as mem
from app.observability import setup_langsmith, trace_config
from app.redact import scrub_user_input
from app.schemas import ChatResponse

from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(_app):
    """Create tables and demo users before the first request (login must work before any chat)."""
    init_db()
    auth.ensure_demo_users()
    yield


app = FastAPI(title="IT Support API", version="0.4.0", lifespan=lifespan)
app.include_router(admin_router, prefix="/admin", tags=["admin"])
log = logging.getLogger("api")
FAILED_TEXT = "I'm having trouble answering right now. Please try again in a moment."

_graph = None
_ckpt_conn: sqlite3.Connection | None = None
INTERRUPT_ACTION = {"consent": "offer_ticket", "email": "ask_email", "confirm": "confirm_ticket"}
CANCEL_VALUE = {"offer_ticket": {"yes": False}, "ask_email": {"cancel": True}, "confirm_ticket": {"confirm": False}}


def get_graph():
    global _graph, _ckpt_conn
    if _graph is None:
        init_db()
        auth.ensure_demo_users()
        setup_langsmith()
        _ckpt_conn = sqlite3.connect(str(settings.db_path.parent / "checkpoints.db"), check_same_thread=False)
        _graph = build_graph(SqliteSaver(_ckpt_conn))
    return _graph


def _config(thread_id: str, user_id: str, step: str) -> dict:
    return {"configurable": {"thread_id": thread_id},
            **trace_config("agent1", step, thread_id=thread_id, user_id=user_id, user_portal=True)}


def _authorise(thread_id: str, user: dict) -> None:
    try:
        mem.check_owner(thread_id, user["user_id"])
    except KeyError:
        raise HTTPException(404, "Thread not found.")
    except mem.ForbiddenThread:
        raise HTTPException(403, "That thread belongs to another user.")


def _respond(graph, config) -> ChatResponse:
    """Turn the paused or finished graph state into the response the user portal renders."""
    snap = graph.get_state(config)
    v = snap.values
    citations = [c["label"] for c in v.get("citations", [])]
    pending = [i for t in snap.tasks for i in t.interrupts]
    if pending:
        payload = pending[0].value
        return ChatResponse(answer=payload.get("message", ""), citations=citations, route=v.get("route", ""),
                            action=INTERRUPT_ACTION.get(payload.get("kind")), draft=payload.get("draft"))
    return ChatResponse(answer=v.get("answer", ""), citations=citations, route=v.get("route", ""),
                        ticket_id=v.get("ticket_id"))


def _save_assistant(thread_id: str, out: ChatResponse) -> None:
    mem.save_message(thread_id, "assistant", out.answer, out.route, out.citations)


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class ChatIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)


class ConsentIn(BaseModel):
    thread_id: str
    yes: bool


class EmailIn(BaseModel):
    thread_id: str
    user_email: str = Field(max_length=254)


class ConfirmIn(BaseModel):
    thread_id: str
    confirm: bool


class FactsIn(BaseModel):
    os: str | None = Field(default=None, max_length=40)
    device: str | None = Field(default=None, max_length=80)
    department: str | None = Field(default=None, max_length=60)


@app.get("/health")
def health():
    return {"ok": True}


_LOGIN_FAILS: dict[str, list[float]] = {}
LOGIN_MAX_FAILS, LOGIN_WINDOW_S = 5, 600


@app.post("/auth/login")
def login(body: LoginIn):
    """Rate limit: after 5 failed sign-ins for one email within 10 minutes, refuse for the rest of the window."""
    key = body.email.strip().lower()
    now_t = time.time()
    fails = [t for t in _LOGIN_FAILS.get(key, []) if now_t - t < LOGIN_WINDOW_S]
    _LOGIN_FAILS[key] = fails
    if len(fails) >= LOGIN_MAX_FAILS:
        raise HTTPException(429, "Too many sign-in attempts. Please wait a few minutes and try again.")
    user = auth.authenticate(body.email, body.password)
    if user is None:
        fails.append(now_t)
        raise HTTPException(401, "That email or password isn't right.")
    _LOGIN_FAILS.pop(key, None)
    return {"token": auth.make_token(user["user_id"], user["role"]), "user": user}


@app.get("/auth/me")
def me(user: dict = Depends(current_user)):
    return {k: user[k] for k in ("user_id", "email", "name", "department", "role")}


@app.get("/me/facts")
def get_facts(user: dict = Depends(current_user)):
    return user_facts.get_facts(user["user_id"])


@app.put("/me/facts")
def put_facts(body: FactsIn, user: dict = Depends(current_user)):
    return user_facts.set_facts(user["user_id"], body.model_dump(exclude_none=True))


@app.post("/chat", response_model=ChatResponse)
def chat(body: ChatIn, user: dict = Depends(current_user)):
    uid = user["user_id"]
    try:
        mem.ensure_thread(body.thread_id, uid)
    except mem.ForbiddenThread:
        raise HTTPException(403, "That thread belongs to another user.")
    clean, secret = scrub_user_input(body.message)  # secrets never reach storage, the graph or traces
    graph = get_graph()
    config = _config(body.thread_id, uid, "chat")
    snap = graph.get_state(config)
    if snap.next:  # the user typed instead of answering a pending step: cancel it first
        graph.invoke(Command(resume=CANCEL_VALUE.get(snap.next[0], {})), config)
    mem.save_message(body.thread_id, "user", clean)
    mem.set_title_from_message(body.thread_id, clean)
    prior = mem.recent_user_messages(body.thread_id, 4)[:-1]
    try:
        graph.invoke({"message": clean, "secret": secret, "user_id": uid, "thread_id": body.thread_id,
                      "prior_user_messages": prior, "summary": mem.get_summary(body.thread_id),
                      "user_profile": user_facts.get_facts(uid)}, config)
        out = _respond(graph, config)
    except Exception:  # model or tool outage: log it, never show a stack trace to the user
        log.exception("chat turn failed (thread %s)", body.thread_id)
        out = ChatResponse(answer=FAILED_TEXT, route="error")
    _save_assistant(body.thread_id, out)
    try:
        mem.maybe_summarize(body.thread_id, llm=current_llm())
    except Exception:  # a summary failure must never break the chat
        pass
    return out


def _resume(thread_id: str, user: dict, expected: str, value: dict) -> ChatResponse:
    _authorise(thread_id, user)
    graph = get_graph()
    config = _config(thread_id, user["user_id"], expected)
    snap = graph.get_state(config)
    if not snap.next or snap.next[0] != expected:
        raise HTTPException(409, "No matching step is waiting for an answer in this chat.")
    graph.invoke(Command(resume=value), config)
    out = _respond(graph, config)
    _save_assistant(thread_id, out)
    return out


@app.post("/ticket/consent", response_model=ChatResponse)
def ticket_consent(body: ConsentIn, user: dict = Depends(current_user)):
    return _resume(body.thread_id, user, "offer_ticket", {"yes": body.yes})


@app.post("/ticket/email", response_model=ChatResponse)
def ticket_email(body: EmailIn, user: dict = Depends(current_user)):
    return _resume(body.thread_id, user, "ask_email", {"email": body.user_email})


@app.post("/ticket/confirm", response_model=ChatResponse)
def ticket_confirm(body: ConfirmIn, user: dict = Depends(current_user)):
    return _resume(body.thread_id, user, "confirm_ticket", {"confirm": body.confirm})


@app.post("/upload")
def upload(thread_id: str = Form(...), file: UploadFile = File(...), user: dict = Depends(current_user)):
    try:
        mem.ensure_thread(thread_id, user["user_id"])
    except mem.ForbiddenThread:
        raise HTTPException(403, "That thread belongs to another user.")
    try:
        return ingest_upload(thread_id, file.filename or "upload", file.file.read())
    except UploadRejected as e:
        raise HTTPException(400, str(e))


@app.get("/threads")
def threads(user: dict = Depends(current_user)):
    return mem.list_threads(user["user_id"])


@app.get("/threads/{thread_id}/messages")
def thread_messages(thread_id: str, user: dict = Depends(current_user)):
    _authorise(thread_id, user)
    return mem.list_messages(thread_id)


@app.delete("/threads/{thread_id}")
def delete_thread(thread_id: str, user: dict = Depends(current_user)):
    _authorise(thread_id, user)
    delete_thread_docs(thread_id)               # vectors, files, thread_docs rows
    mem.delete_thread_rows(thread_id)           # messages, thread row
    if _ckpt_conn is not None:                  # graph checkpoints for this thread
        for table in ("writes", "checkpoints"):
            try:
                _ckpt_conn.execute(f"DELETE FROM {table} WHERE thread_id=?", (thread_id,))
                _ckpt_conn.commit()
            except sqlite3.Error:
                pass
    return {"deleted": thread_id}
