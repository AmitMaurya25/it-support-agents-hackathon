"""Part 2 leftovers: SMTP send path (mocked server), email failure handling."""
import smtplib

import pytest

from app import db
from app.tools import email as email_tool
from app.tools.email import EmailFailed, send_email


class FakeSMTP:
    instances = []
    fail = False

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port
        self.started_tls = False
        self.logged_in = None
        self.sent = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        self.started_tls = True

    def login(self, user, pw):
        self.logged_in = user

    def send_message(self, msg):
        if FakeSMTP.fail:
            raise smtplib.SMTPServerDisconnected("boom")
        self.sent.append(msg)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances, FakeSMTP.fail = [], False
    monkeypatch.setattr(email_tool.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.corp.example")
    monkeypatch.setenv("SMTP_USER", "itbot")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    yield FakeSMTP


def test_smtp_mode_starttls_login_and_send(smtp):
    out = send_email("asha@corp.example", "Your IT ticket INC1", "Hi Asha")
    s = smtp.instances[0]
    assert out == {"sent": True, "mode": "smtp"}
    assert s.host == "smtp.corp.example" and s.port == 587 and s.started_tls and s.logged_in == "itbot"
    assert s.sent[0]["To"] == "asha@corp.example" and s.sent[0]["Subject"] == "Your IT ticket INC1"


def test_smtp_failure_raises_email_failed(smtp):
    smtp.fail = True
    with pytest.raises(EmailFailed):
        send_email("asha@corp.example", "s", "b")


def test_invalid_address_is_never_sent(smtp):
    with pytest.raises(email_tool.InvalidEmail):
        send_email("not an address", "s", "b")
    assert smtp.instances == []


def test_demo_mode_writes_only_to_notifications(monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    assert send_email("asha@corp.example", "s", "b")["mode"] == "demo"
    assert any(n["kind"] == "email" and n["recipient"] == "asha@corp.example"
               for n in db.fetch("notifications"))


def test_ticket_is_still_created_when_the_confirmation_email_fails(monkeypatch):
    """Graph-level check of the EmailFailed branch in create_ticket_step."""
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command
    from app.agents import agent1_crag
    from app.agents.agent1_crag import build_graph
    from app.agents.common import set_llm_override
    from app.schemas import DocGrade, Rewrite
    from tests.test_part2 import make_llm

    def boom(*a, **k):
        raise EmailFailed("smtp down")
    monkeypatch.setattr(agent1_crag, "send_email", boom)
    make_llm(DocGrade=DocGrade(chunk_id="x", score=0.1, relevant=False, reason="no"),
             Rewrite=Rewrite(rewritten_query="nothing"))
    try:
        g = build_graph(MemorySaver())
        cfg = {"configurable": {"thread_id": "t-mailfail"}}
        g.invoke({"message": "weird thing", "secret": False, "user_id": "u123", "thread_id": "t-mailfail",
                  "prior_user_messages": []}, cfg)
        g.invoke(Command(resume={"yes": True}), cfg)
        g.invoke(Command(resume={"email": "asha@corp.example"}), cfg)
        g.invoke(Command(resume={"confirm": True}), cfg)
        v = g.get_state(cfg).values
        assert v["ticket_id"].startswith("INC") and "couldn't send the confirmation email" in v["answer"]
    finally:
        set_llm_override(None)
