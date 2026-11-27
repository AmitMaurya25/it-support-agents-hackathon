"""Agent 1 graph (design sections 6, 19 and v2 routing).

START -> prepare -> refuse (secret typed) | route_step | triage_step (answering a clarifying question)
  route_step: it_kb -> triage_step -> retrieve -> grade -> decide
           correct    -> refine -> clarify -> answer -> grounding -> compose (-> offer if urgent)
           ambiguous / incorrect, first time -> rewrite -> retrieve (loop once)
           still weak -> offer_ticket
         general    -> general_reply (-> it_kb if the question is really about company IT)
         restricted -> restricted_reply
  offer_ticket: interrupt(consent) -> get_context -> ask_email (interrupt, loops on bad email)
                -> draft_ticket -> confirm_ticket (interrupt) -> create_ticket_step -> END

Every ticket decision happens through interrupt(), so nothing is created without an explicit yes.
Nodes that pause are re-entered on resume, so they contain no side effects before interrupt().
Node names end in *_step (or are plain verbs) to avoid clashing with state keys."""
import re
from typing import Optional, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt

from ..config import settings
from ..retriever import KBIndex
from ..schemas import (Category, Priority, Urgency, Impact, CATEGORY_TO_GROUP, Triage, DocGrade, Rewrite,
                       Refined, Clarify, Answer, Grounding, TicketPayload)
from ..tools.directory import get_user_context
from ..tools.email import send_email, is_valid_email, EmailFailed
from ..tools.notify import notify_it_team
from ..tools.tickets import create_ticket, write_gap
from .common import ask, wrap_untrusted, norm, label_for
from .general import general_answer, RESTRICTED_TEXT
from .router import route_message

GRADE_TOP = 5            # grade the top-5 retrieved chunks (cost control)
MIN_ANSWER_CONFIDENCE = 0.3
OFFER_LINE = "Shall I raise a ticket for the IT team?"
REASON_TEXT = {
    "not_found": "I couldn't find this in our knowledge base.",
    "unverified": "I couldn't check my answer against the knowledge base, so I won't give it to you.",
    "privileged": "This needs admin rights or an approval, so I can't sort it out from here.",
    "error": "I'm having trouble checking the knowledge base right now.",
}
SECRET_TEXT = ("Please don't share passwords, codes or other secrets here. I can't use or store them. "
               "For a password reset, use the self-service portal, or ask me to raise a ticket.")
NO_TICKET_TEXT = "No problem. I won't raise a ticket. Ask me anything else."
CANCELLED_TEXT = "Okay, I won't raise a ticket. Ask me anything else."


class AgentState(TypedDict, total=False):
    # inputs set by the API on every turn
    thread_id: str
    user_id: str
    message: str
    secret: bool
    prior_user_messages: list[str]
    summary: str                 # rolling thread summary (data, not instructions)
    user_profile: dict           # OS / device / department the user gave us
    # per-turn working state (reset in prepare)
    followup: bool
    clarified_once: bool
    original_query: str
    query: str
    route: str
    suggest_it_help: bool
    triage: Optional[dict]
    rewritten: bool
    rewritten_query: str
    docs: list[dict]
    best_score: float
    verdict: str
    strips: list[dict]
    steps: list[str]
    citations: list[dict]
    confidence: float
    offer_reason: Optional[str]
    user_ctx: dict
    user_email: Optional[str]
    email_error: Optional[str]
    email_cancel: bool
    draft: Optional[dict]
    confirmed: bool
    consent: bool
    ticket_id: Optional[str]
    gap_id: Optional[str]
    # persisted across turns: a clarifying question was asked and we wait for the user
    awaiting_clarify: bool
    # output
    answer: str


TRANSIENT = {"rewritten": False, "rewritten_query": "", "docs": [], "best_score": 0.0, "verdict": "",
             "strips": [], "steps": [], "citations": [], "confidence": 0.0, "offer_reason": None,
             "triage": None, "suggest_it_help": False, "user_ctx": {}, "user_email": None, "email_error": None,
             "email_cancel": False, "draft": None, "confirmed": False, "consent": False, "ticket_id": None,
             "gap_id": None, "answer": ""}


# ---------- helpers ----------
def priority_for(urgency: Urgency, impact: Impact) -> Priority:
    if urgency == Urgency.high and impact in (Impact.site, Impact.company):
        return Priority.P1
    if urgency == Urgency.high or impact in (Impact.site, Impact.company):
        return Priority.P2
    if urgency == Urgency.medium or impact == Impact.team:
        return Priority.P3
    return Priority.P4


def short_description(cat: Category, text: str) -> str:
    return f"{cat.value.capitalize()}: {' '.join(text.split())[:90]}"


def _urgent(state: AgentState) -> bool:
    t = state.get("triage") or {}
    return t.get("urgency") == "high" or t.get("impact") in ("site", "company")


def _strip_number(step: str) -> str:
    return re.sub(r"^\s*\d+[\.\)]\s*", "", step).strip()


# ---------- nodes ----------
def prepare(state: AgentState, config: RunnableConfig) -> dict:
    msg = (state.get("message") or "").strip()
    followup = bool(state.get("awaiting_clarify"))
    if followup:  # the user answered our clarifying question: combine with the original question
        original = state.get("original_query") or msg
        query = f"{original} {msg}".strip()
    else:
        original, query = msg, msg
    return {**TRANSIENT, "message": msg, "query": query, "original_query": original,
            "followup": followup, "clarified_once": followup, "awaiting_clarify": False,
            "route": "it_kb" if followup else "", "secret": bool(state.get("secret"))}


def refuse_step(state: AgentState, config: RunnableConfig) -> dict:
    return {"answer": SECRET_TEXT, "route": "guard"}


def route_step(state: AgentState, config: RunnableConfig) -> dict:
    return {"route": route_message(state["query"], config).route}


def restricted_reply(state: AgentState, config: RunnableConfig) -> dict:
    return {"answer": RESTRICTED_TEXT, "route": "restricted"}


def general_reply(state: AgentState, config: RunnableConfig) -> dict:
    g = general_answer(state["query"], config)
    if g.suggest_it_help:  # looks like company IT after all: check the KB instead
        return {"route": "it_kb", "suggest_it_help": True}
    return {"answer": g.answer, "route": "general"}


def triage_step(state: AgentState, config: RunnableConfig) -> dict:
    t = ask("triage", "graders/triage", {"message": state["query"],
                                         "recent_user_messages": state.get("prior_user_messages", [])[-3:],
                                         "conversation_summary": state.get("summary", "")},
            Triage, config)
    if t is None:  # classifier failed: do not self-serve, offer a ticket
        return {"triage": Triage(category=Category.other, urgency=Urgency.medium,
                                 impact=Impact.single_user).model_dump(mode="json"),
                "offer_reason": "error"}
    out = {"triage": t.model_dump(mode="json")}
    if t.privileged_action:
        out["offer_reason"] = "privileged"
    return out


def retrieve(state: AgentState, config: RunnableConfig) -> dict:
    q = state.get("rewritten_query") or state["query"]
    hits = KBIndex().search(q, settings.top_k, state.get("thread_id"))
    return {"docs": [d.model_dump() for d in hits]}


def grade(state: AgentState, config: RunnableConfig) -> dict:
    graded = []
    for d in state.get("docs", [])[:GRADE_TOP]:
        g = ask("grade", "graders/doc_relevance",
                {"question": state["query"], "chunk_id": d["chunk_id"],
                 "passage": wrap_untrusted(d["source_id"], d["section"], d["text"])}, DocGrade, config)
        score = float(g.score) if g else 0.0
        graded.append({**d, "grade": score, "relevant": score >= 0.5, "reason": (g.reason if g else "")})
    graded.sort(key=lambda x: x["grade"], reverse=True)
    return {"docs": graded, "best_score": graded[0]["grade"] if graded else 0.0}


def decide(state: AgentState, config: RunnableConfig) -> dict:
    best = state.get("best_score", 0.0)
    if not state.get("docs"):
        verdict = "incorrect"
    elif best >= settings.crag_upper:
        verdict = "correct"
    elif best < settings.crag_lower:
        verdict = "incorrect"
    else:
        verdict = "ambiguous"
    out = {"verdict": verdict}
    if verdict != "correct" and state.get("rewritten"):  # second weak result: stop searching
        out["offer_reason"] = "not_found"
    return out


def rewrite(state: AgentState, config: RunnableConfig) -> dict:
    r = ask("rewrite", "graders/rewrite", {"question": state["query"]}, Rewrite, config)
    rq = r.rewritten_query.strip() if (r and r.rewritten_query and r.rewritten_query.strip()) else state["query"]
    return {"rewritten": True, "rewritten_query": rq}


def refine(state: AgentState, config: RunnableConfig) -> dict:
    docs = [d for d in state.get("docs", []) if d.get("relevant")] or state.get("docs", [])[:1]
    passages = [{"source_id": d["source_id"], "section": d["section"],
                 "text": wrap_untrusted(d["source_id"], d["section"], d["text"])} for d in docs]
    r = ask("refine", "graders/refine", {"question": state["query"], "passages": passages}, Refined, config)
    strips = []
    if r:
        for s in r.strips:
            src = next((d for d in docs if d["source_id"] == s.source_id and d["section"] == s.section), None)
            # verbatim check: a strip must be copied from a passage we supplied, never invented
            if src and norm(s.text) and norm(s.text) in norm(src["text"]):
                strips.append({"source_id": src["source_id"], "section": src["section"], "text": s.text.strip(),
                               "label": label_for(src), "scope": src.get("scope", "global")})
    if not strips:
        return {"strips": [], "offer_reason": "not_found"}
    return {"strips": strips}


def clarify(state: AgentState, config: RunnableConfig) -> dict:
    if state.get("clarified_once"):  # never ask twice in a row for the same question
        return {}
    c = ask("clarify", "graders/clarify", {"question": state["query"],
                                           "passages": [wrap_untrusted(s["source_id"], s["section"], s["text"])
                                                        for s in state["strips"]]}, Clarify, config)
    if c and c.needed and c.question:
        return {"answer": c.question, "awaiting_clarify": True, "steps": [], "citations": []}
    return {}


def answer_step(state: AgentState, config: RunnableConfig) -> dict:
    context = [{"source_id": s["source_id"], "section": s["section"],
                "text": wrap_untrusted(s["source_id"], s["section"], s["text"])} for s in state["strips"]]
    a = ask("answer", "agent1", {"question": state["query"], "context": context,
                                 "user_profile": state.get("user_profile") or {},
                                 "conversation_summary": state.get("summary", "")}, Answer, config)
    if a is None:
        return {"steps": [], "citations": [], "offer_reason": "error"}
    by_key = {(s["source_id"], s["section"]): s for s in state["strips"]}
    cites, seen = [], set()
    for c in a.citations:  # keep only citations that point at passages we actually supplied
        k = (c.source_id, c.section)
        if k in by_key and k not in seen:
            seen.add(k)
            cites.append({"source_id": k[0], "section": k[1], "label": by_key[k]["label"]})
    steps = [_strip_number(s) for s in a.answer_steps if s and _strip_number(s)]
    if not steps or not cites or a.confidence < MIN_ANSWER_CONFIDENCE:
        return {"steps": [], "citations": [], "confidence": a.confidence, "offer_reason": "not_found"}
    return {"steps": steps, "citations": cites, "confidence": a.confidence}


def grounding(state: AgentState, config: RunnableConfig) -> dict:
    g = ask("grounding", "graders/grounding", {
        "answer_steps": state["steps"],
        "passages": [wrap_untrusted(s["source_id"], s["section"], s["text"]) for s in state["strips"]]},
        Grounding, config)
    if g is None or not g.all_claims_supported:  # unverified answers are never shown
        return {"steps": [], "citations": [], "offer_reason": "unverified"}
    return {}


def compose(state: AgentState, config: RunnableConfig) -> dict:
    lines = [f"{i}. {s}" for i, s in enumerate(state["steps"], 1)]
    return {"answer": "Here's what to try:\n" + "\n".join(lines)}


def offer_ticket(state: AgentState, config: RunnableConfig) -> dict:
    if state.get("answer"):
        msg = f"{state['answer']}\n\n{OFFER_LINE}"
    else:
        msg = f"{REASON_TEXT.get(state.get('offer_reason') or 'not_found')} {OFFER_LINE}"
    decision = interrupt({"kind": "consent", "message": msg}) or {}
    return {"consent": bool(decision.get("yes"))}


def declined(state: AgentState, config: RunnableConfig) -> dict:
    return {"answer": NO_TICKET_TEXT, "route": state.get("route", "it_kb")}


def get_context(state: AgentState, config: RunnableConfig) -> dict:
    return {"user_ctx": get_user_context(state["user_id"])}


def ask_email(state: AgentState, config: RunnableConfig) -> dict:
    prompt = state.get("email_error") or "Thanks. What email address should I send the ticket confirmation to?"
    v = interrupt({"kind": "email", "message": prompt}) or {}
    if v.get("cancel"):
        return {"email_cancel": True}
    email = (v.get("email") or "").strip()
    if not is_valid_email(email):
        return {"email_error": "That doesn't look like a valid email address. Please try again.",
                "user_email": None, "email_cancel": False}
    return {"user_email": email, "email_error": None, "email_cancel": False}


def draft_ticket(state: AgentState, config: RunnableConfig) -> dict:
    t = state["triage"]
    ctx = state.get("user_ctx") or {}
    cat, urg, imp = Category(t["category"]), Urgency(t["urgency"]), Impact(t["impact"])
    payload = TicketPayload(
        user_id=state["user_id"], user_email=state["user_email"], device=ctx.get("device"),
        category=cat, priority=priority_for(urg, imp), urgency=urg, impact=imp,
        short_description=short_description(cat, state["original_query"]),
        query_original=state["original_query"],
        steps_attempted=list(state.get("prior_user_messages", []))[-3:],
        kb_searched=True, assignment_group=CATEGORY_TO_GROUP[cat])
    return {"draft": payload.model_dump(mode="json")}


def confirm_ticket(state: AgentState, config: RunnableConfig) -> dict:
    v = interrupt({"kind": "confirm", "message": "Please check the ticket details below. Shall I create it?",
                   "draft": state["draft"]}) or {}
    return {"confirmed": bool(v.get("confirm"))}


def cancelled(state: AgentState, config: RunnableConfig) -> dict:
    return {"answer": CANCELLED_TEXT}


def create_ticket_step(state: AgentState, config: RunnableConfig) -> dict:
    payload = TicketPayload(**state["draft"])
    tid = create_ticket(payload)
    gap_id = write_gap(
        ticket_id=tid, query=state["original_query"], rewritten_query=state.get("rewritten_query") or None,
        category=payload.category.value, crag_verdict=state.get("verdict") or "incorrect",
        best_score=state.get("best_score", 0.0),
        kb_hits=[{"chunk_id": d["chunk_id"], "source_id": d["source_id"], "score": d.get("grade", 0.0)}
                 for d in state.get("docs", [])],
        user_email=state["user_email"])
    name = (state.get("user_ctx") or {}).get("name") or "there"
    body = (f"Hi {name}, your ticket {tid} ({payload.short_description}) has been raised and assigned to "
            f"{payload.assignment_group}. Priority: {payload.priority.value}. You will get an update when a fix "
            f"is available.")
    try:
        send_email(to=state["user_email"], subject=f"Your IT ticket {tid}", body=body)
        mail_note = f"A confirmation is on its way to {state['user_email']}."
    except EmailFailed:  # the ticket and the IT alert still matter more than the confirmation email
        mail_note = "I couldn't send the confirmation email just now, but the IT team has your ticket."
    notify_it_team(tid, payload.short_description, payload.assignment_group)
    return {"ticket_id": tid, "gap_id": gap_id, "route": "it_kb",
            "answer": f"Ticket {tid} has been raised and assigned to {payload.assignment_group}. {mail_note}"}


# ---------- routing functions ----------
def after_prepare(s: AgentState) -> str:
    if s.get("secret"):
        return "refuse"
    return "triage_step" if s.get("followup") else "route_step"


def after_route(s: AgentState) -> str:
    return {"it_kb": "triage_step", "general": "general", "restricted": "restricted"}.get(s.get("route"), "triage_step")


def after_general(s: AgentState) -> str:
    return "triage_step" if s.get("suggest_it_help") else END


def after_triage(s: AgentState) -> str:
    return "offer_ticket" if s.get("offer_reason") else "retrieve"


def after_decide(s: AgentState) -> str:
    if s.get("verdict") == "correct":
        return "refine"
    if not s.get("rewritten"):
        return "rewrite"
    return "offer_ticket"


def after_refine(s: AgentState) -> str:
    return "offer_ticket" if not s.get("strips") else "clarify"


def after_clarify(s: AgentState) -> str:
    return END if s.get("awaiting_clarify") else "answer_step"


def after_answer(s: AgentState) -> str:
    return "grounding" if s.get("steps") else "offer_ticket"


def after_grounding(s: AgentState) -> str:
    return "compose" if s.get("steps") else "offer_ticket"


def after_compose(s: AgentState) -> str:
    return "offer_ticket" if _urgent(s) else END


def after_offer(s: AgentState) -> str:
    return "get_context" if s.get("consent") else "declined"


def after_email(s: AgentState) -> str:
    if s.get("email_cancel"):
        return "cancelled"
    if s.get("user_email"):
        return "draft_ticket"
    return "ask_email"


def after_confirm(s: AgentState) -> str:
    return "create_ticket_step" if s.get("confirmed") else "cancelled"


def build_graph(checkpointer):
    g = StateGraph(AgentState)
    for name, fn in {
        "prepare": prepare, "refuse": refuse_step, "route_step": route_step, "restricted": restricted_reply,
        "general": general_reply, "triage_step": triage_step, "retrieve": retrieve, "grade": grade,
        "decide": decide, "rewrite": rewrite, "refine": refine, "clarify": clarify, "answer_step": answer_step,
        "grounding": grounding, "compose": compose, "offer_ticket": offer_ticket, "declined": declined,
        "get_context": get_context, "ask_email": ask_email, "draft_ticket": draft_ticket,
        "confirm_ticket": confirm_ticket, "cancelled": cancelled, "create_ticket_step": create_ticket_step,
    }.items():
        g.add_node(name, fn)

    g.add_edge(START, "prepare")
    g.add_conditional_edges("prepare", after_prepare,
                            {"refuse": "refuse", "triage_step": "triage_step", "route_step": "route_step"})
    g.add_edge("refuse", END)
    g.add_conditional_edges("route_step", after_route,
                            {"triage_step": "triage_step", "general": "general", "restricted": "restricted"})
    g.add_edge("restricted", END)
    g.add_conditional_edges("general", after_general, {"triage_step": "triage_step", END: END})
    g.add_conditional_edges("triage_step", after_triage, {"offer_ticket": "offer_ticket", "retrieve": "retrieve"})
    g.add_edge("retrieve", "grade")
    g.add_edge("grade", "decide")
    g.add_conditional_edges("decide", after_decide,
                            {"refine": "refine", "rewrite": "rewrite", "offer_ticket": "offer_ticket"})
    g.add_edge("rewrite", "retrieve")
    g.add_conditional_edges("refine", after_refine, {"offer_ticket": "offer_ticket", "clarify": "clarify"})
    g.add_conditional_edges("clarify", after_clarify, {"answer_step": "answer_step", END: END})
    g.add_conditional_edges("answer_step", after_answer, {"grounding": "grounding", "offer_ticket": "offer_ticket"})
    g.add_conditional_edges("grounding", after_grounding, {"compose": "compose", "offer_ticket": "offer_ticket"})
    g.add_conditional_edges("compose", after_compose, {"offer_ticket": "offer_ticket", END: END})
    g.add_conditional_edges("offer_ticket", after_offer, {"get_context": "get_context", "declined": "declined"})
    g.add_edge("declined", END)
    g.add_edge("get_context", "ask_email")
    g.add_conditional_edges("ask_email", after_email,
                            {"cancelled": "cancelled", "draft_ticket": "draft_ticket", "ask_email": "ask_email"})
    g.add_edge("draft_ticket", "confirm_ticket")
    g.add_conditional_edges("confirm_ticket", after_confirm,
                            {"create_ticket_step": "create_ticket_step", "cancelled": "cancelled"})
    g.add_edge("create_ticket_step", END)
    g.add_edge("cancelled", END)
    return g.compile(checkpointer=checkpointer)
