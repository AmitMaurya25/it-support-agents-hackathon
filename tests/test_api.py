"""API tests (FastAPI TestClient). Every call is authenticated with a real token from /auth/login."""

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

import api.main as m
from app import auth, db
from app.agents.agent1_crag import build_graph, SECRET_TEXT
from app.agents.common import set_llm_override
from app.schemas import DocGrade, Rewrite, Strip, Refined, Answer, Citation, GeneralAnswer, RouteDecision
from tests.test_part2 import make_llm


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(m, "_graph", build_graph(MemorySaver()))
    yield TestClient(m.app)
    set_llm_override(None)


def login(client, email="asha@corp.example", pw="demo-pass-123"):
    r = client.post("/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture
def H(client):
    return login(client)                 # u123, role user


@pytest.fixture
def H2(client):
    return login(client, "dev@corp.example")  # dev1, a different user


def chat(client, H, tid, msg):
    r = client.post("/chat", json={"thread_id": tid, "message": msg}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def weak_llm():
    return make_llm(DocGrade=DocGrade(chunk_id="x", score=0.1, relevant=False, reason="no"),
                    Rewrite=Rewrite(rewritten_query="nothing"))


def test_health(client):
    assert client.get("/health").json() == {"ok": True}


# ---------- auth ----------
def test_every_protected_route_rejects_missing_token(client):
    assert client.post("/chat", json={"thread_id": "x", "message": "hi"}).status_code == 401
    assert client.get("/threads").status_code == 401
    assert client.get("/me/facts").status_code == 401


def test_wrong_password_is_rejected(client):
    assert client.post("/auth/login", json={"email": "asha@corp.example", "password": "nope"}).status_code == 401


def test_forged_and_expired_tokens_are_rejected(client):
    good = auth.make_token("u123", "user")
    forged = good[:-2] + ("AA" if good[-2:] != "AA" else "BB")
    expired = auth.make_token("u123", "user", ttl=-10)
    for tok in (forged, expired, "garbage"):
        assert client.get("/threads", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


def test_me_returns_the_signed_in_user(client, H):
    me = client.get("/auth/me", headers=H).json()
    assert me["user_id"] == "u123" and me["role"] == "user" and "password" not in str(me).lower()


def test_user_id_in_body_is_ignored(client, H):
    # a client cannot impersonate another user by sending user_id
    r = client.post("/chat", json={"thread_id": "api-imp", "message": "hi", "user_id": "dev1"}, headers=H)
    assert r.status_code == 200
    assert client.get("/threads", headers=H).json()[0]["thread_id"] == "api-imp"


# ---------- profile facts ----------
def test_facts_round_trip_and_clear(client, H):
    client.put("/me/facts", json={"os": "Windows 11", "device": "Dell Latitude"}, headers=H)
    assert client.get("/me/facts", headers=H).json() == {"os": "Windows 11", "device": "Dell Latitude"}
    client.put("/me/facts", json={"device": ""}, headers=H)
    assert "device" not in client.get("/me/facts", headers=H).json()


def test_facts_reach_the_graph_profile(client, H, monkeypatch):
    client.put("/me/facts", json={"os": "macOS 15"}, headers=H)
    seen = {}
    g = build_graph(MemorySaver())
    orig = g.invoke

    def spy(inp, config=None, **kw):
        seen.update(inp)
        return orig(inp, config, **kw)
    g.invoke = spy
    monkeypatch.setattr(m, "_graph", g)
    make_llm(RouteDecision=RouteDecision(route="general", confidence=0.95),
             GeneralAnswer=GeneralAnswer(answer="ok", suggest_it_help=False))
    chat(client, H, "api-prof", "hello")
    assert seen["user_profile"] == {"os": "macOS 15"}


# ---------- chat ----------
def test_general_chat_persists_messages_and_title(client, H):
    make_llm(RouteDecision=RouteDecision(route="general", confidence=0.95),
             GeneralAnswer=GeneralAnswer(answer="Paris.", suggest_it_help=False))
    out = chat(client, H, "api-gen", "capital of France?")
    assert out["answer"] == "Paris." and out["route"] == "general" and out["action"] is None
    threads = client.get("/threads", headers=H).json()
    assert any(t["thread_id"] == "api-gen" and t["title"] == "capital of France?" for t in threads)
    msgs = client.get("/threads/api-gen/messages", headers=H).json()
    assert [x["role"] for x in msgs] == ["user", "assistant"]


def test_other_users_cannot_read_or_delete_a_thread(client, H, H2):
    make_llm(RouteDecision=RouteDecision(route="general", confidence=0.95),
             GeneralAnswer=GeneralAnswer(answer="Hi.", suggest_it_help=False))
    chat(client, H, "api-private", "hello there")
    assert client.get("/threads/api-private/messages", headers=H2).status_code == 403
    assert client.delete("/threads/api-private", headers=H2).status_code == 403
    assert client.get("/threads/api-private/messages", headers=H).status_code == 200
    assert all(t["thread_id"] != "api-private" for t in client.get("/threads", headers=H2).json())


def test_typed_password_is_scrubbed_before_it_is_stored(client, H):
    make_llm()
    out = chat(client, H, "api-secret", "my password is Summer2025, the VPN also fails")
    assert out["route"] == "guard" and out["answer"] == SECRET_TEXT
    stored = db.fetch("messages", "thread_id=?", ("api-secret",))
    assert stored and all("Summer2025" not in r["content"] for r in stored)


def test_full_ticket_flow_over_http(client, H):
    weak_llm()
    out = chat(client, H, "api-flow", "a strange docker licence error")
    assert out["action"] == "offer_ticket"

    r = client.post("/ticket/email", json={"thread_id": "api-flow", "user_email": "a@b.co"}, headers=H)
    assert r.status_code == 409  # cannot send an email before consent

    out = client.post("/ticket/consent", json={"thread_id": "api-flow", "yes": True}, headers=H).json()
    assert out["action"] == "ask_email"
    out = client.post("/ticket/email", json={"thread_id": "api-flow", "user_email": "not-valid"}, headers=H).json()
    assert out["action"] == "ask_email" and "valid email" in out["answer"]
    out = client.post("/ticket/email", json={"thread_id": "api-flow", "user_email": "asha@corp.example"},
                      headers=H).json()
    assert out["action"] == "confirm_ticket" and out["draft"]["user_email"] == "asha@corp.example"

    before = len(db.fetch("tickets", limit=100000))
    out = client.post("/ticket/confirm", json={"thread_id": "api-flow", "confirm": True}, headers=H).json()
    assert out["ticket_id"].startswith("INC") and out["action"] is None
    assert len(db.fetch("tickets", limit=100000)) == before + 1


def test_other_user_cannot_answer_someone_elses_ticket_step(client, H, H2):
    weak_llm()
    chat(client, H, "api-steal", "a strange docker licence error")
    r = client.post("/ticket/consent", json={"thread_id": "api-steal", "yes": True}, headers=H2)
    assert r.status_code == 403


def test_typing_a_new_message_cancels_the_pending_offer(client, H):
    weak_llm()
    chat(client, H, "api-cancel", "a strange docker licence error")
    before = len(db.fetch("tickets", limit=100000))
    out = chat(client, H, "api-cancel", "forget it, thanks")
    assert len(db.fetch("tickets", limit=100000)) == before
    assert out["action"] == "offer_ticket"  # this stub treats the new message as weak too
    r = client.post("/ticket/consent", json={"thread_id": "api-cancel", "yes": False}, headers=H)
    assert r.status_code == 200


def test_upload_is_used_only_in_its_own_thread_and_cited(client, H):
    text = b"zebra-quartz gateway error 809. Reset the zebra adapter by holding the blue button for 10 seconds."
    r = client.post("/upload", data={"thread_id": "api-up"}, headers=H,
                    files={"file": ("zebra_notes.txt", text, "text/plain")})
    assert r.status_code == 200 and r.json()["chunks"] >= 1

    def refine(p):
        src = next((x["source_id"] for x in p["passages"] if x["source_id"].startswith("UPLOAD:")), None)
        if src is None:
            return Refined(strips=[])
        return Refined(strips=[Strip(source_id=src, section="§1",
                                     text="Reset the zebra adapter by holding the blue button for 10 seconds")])

    def answer(p):
        src = next((x["source_id"] for x in p["context"] if x["source_id"].startswith("UPLOAD:")), None)
        if src is None:
            return Answer(answer_steps=[], citations=[], confidence=0.0)
        return Answer(answer_steps=["1. Reset the zebra adapter by holding the blue button for 10 seconds."],
                      citations=[Citation(source_id=src, section="§1")], confidence=0.9)

    make_llm(DocGrade=lambda p: DocGrade(chunk_id=p["chunk_id"], score=0.9, relevant=True, reason="x"),
             Refined=refine, Answer=answer)
    out = chat(client, H, "api-up", "zebra-quartz gateway error 809 what now")
    assert out["citations"] == ["Upload: zebra_notes.txt §1"]
    other = chat(client, H, "api-other", "zebra-quartz gateway error 809 what now")
    assert not any("Upload:" in c for c in other["citations"])


def test_deleting_a_thread_removes_its_messages_and_uploads(client, H):
    client.post("/upload", data={"thread_id": "api-del"}, headers=H,
                files={"file": ("n.txt", b"some text about printers", "text/plain")})
    make_llm(RouteDecision=RouteDecision(route="general", confidence=0.95),
             GeneralAnswer=GeneralAnswer(answer="ok", suggest_it_help=False))
    chat(client, H, "api-del", "hello")
    assert db.fetch("thread_docs", "thread_id=?", ("api-del",))
    assert client.delete("/threads/api-del", headers=H).status_code == 200
    assert db.fetch("thread_docs", "thread_id=?", ("api-del",)) == []
    assert db.fetch("messages", "thread_id=?", ("api-del",)) == []
    assert all(t["thread_id"] != "api-del" for t in client.get("/threads", headers=H).json())


def test_model_outage_returns_a_calm_message_not_a_crash(client, H):
    make_llm(RouteDecision=RouteDecision(route="general", confidence=0.95),
             GeneralAnswer=lambda p: (_ for _ in ()).throw(ConnectionError("provider down")))
    out = chat(client, H, "api-outage", "hello")
    assert out["route"] == "error" and "trouble" in out["answer"]


def test_unsupported_upload_is_rejected(client, H):
    r = client.post("/upload", data={"thread_id": "api-bad"}, headers=H,
                    files={"file": ("evil.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 400
