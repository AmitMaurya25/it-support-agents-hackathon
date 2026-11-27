import csv
import pytest
from pydantic import BaseModel
from app import db
from app.config import settings
from app.ingest.uploads import ingest_upload, UploadRejected, delete_thread_docs
from app.llm import call_json, load_prompt, StepFailed
from app.redact import redact_secrets, user_shared_secret, mask_emails
from app.retriever import KBIndex
from app.schemas import TicketPayload, Category

QA = list(csv.DictReader(open(settings.kb_dir / "seed_qa.csv", encoding="utf-8")))


def test_seed_has_40():
    assert len(QA) == 40 and len({r["kb_id"] for r in QA}) == 40


@pytest.mark.parametrize("r", QA, ids=[r["kb_id"] for r in QA])
def test_every_question_finds_its_article(r):
    top = KBIndex().search(r["question"], k=3)
    assert r["kb_id"] in {d.source_id for d in top}, f"{r['kb_id']} not in top-3: {[d.source_id for d in top]}"


def test_flow_coverage():
    assert {r["flow_tested"] for r in QA} >= {"direct", "clarify", "escalate", "urgent"}


def test_prompts_load():
    for n in ["router", "general", "agent1", "agent2", "agent3", "agent4", "graders/doc_relevance", "graders/triage",
              "graders/plan_support", "graders/sandbox_outcome", "graders/lint"]:
        assert load_prompt(n)


def test_redaction():
    t, n = redact_secrets("my password: Hunter2! and api_key=abcd1234 ; mail a.b@corp.com")
    assert "Hunter2" not in t and "abcd1234" not in t and n >= 2
    assert user_shared_secret("my password is Summer2025")
    assert not user_shared_secret("I forgot my password")
    assert mask_emails("asha@corp.com") == "a***@corp.com"


def test_upload_is_thread_scoped_and_redacted():
    idx = KBIndex()
    r = ingest_upload("tA", "vpn_log.txt", b"VPN error 809 gateway unreachable zebra-quartz. password: Secret99", idx)
    assert r["status"] == "indexed" and r["redactions"] == 1
    assert any(d.scope == "thread" for d in idx.search("zebra-quartz gateway error 809", 6, "tA"))
    assert not any(d.scope == "thread" for d in idx.search("zebra-quartz gateway error 809", 6, "tB"))
    assert not any("Secret99" in d.text for d in idx.search("password", 10, "tA"))
    delete_thread_docs("tA", idx)
    assert not any(d.scope == "thread" for d in idx.search("zebra-quartz gateway error 809", 6, "tA"))


def test_upload_rejects_bad_type():
    with pytest.raises(UploadRejected):
        ingest_upload("tX", "evil.exe", b"MZ")


def test_queue_semantics(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    db.insert("knowledge_gaps", {"gap_id": "g1", "query": "q", "status": "new", "created_at": db.now()}, p)
    assert db.queue_depths(p)["knowledge_gaps"] == 1
    row = db.claim_next("knowledge_gaps", "new", "researching", p)
    assert row["gap_id"] == "g1" and db.claim_next("knowledge_gaps", "new", "researching", p) is None
    db.set_status("knowledge_gaps", "g1", "researched", p)
    assert db.fetch("knowledge_gaps", path=p)[0]["status"] == "researched"
    assert db.export_csv("knowledge_gaps", tmp_path, p).exists()


class Out(BaseModel):
    x: int


class FakeLLM:
    def __init__(self, outputs): self.o = list(outputs)
    def with_structured_output(self, schema): return self
    def invoke(self, msgs, config=None):
        v = self.o.pop(0)
        if isinstance(v, Exception): raise v
        return v


def test_call_json_ok_and_repair_and_fail():
    assert call_json("t", "s", "sys", {"a": 1}, Out, llm=FakeLLM([Out(x=1)])).x == 1
    bad = ValueError("bad json")
    assert call_json("t", "s", "sys", "u", Out, llm=FakeLLM([bad, Out(x=2)])).x == 2
    with pytest.raises(StepFailed):
        call_json("t", "s", "sys", "u", Out, llm=FakeLLM([bad, bad]))


def test_ticket_enums():
    t = TicketPayload(user_id="u1", category="network", priority="P3", urgency="low", impact="single_user",
                      short_description="x", query_original="x", assignment_group="Network-L2")
    assert t.category == Category.network
    with pytest.raises(Exception):
        TicketPayload(user_id="u1", category="banana", priority="P3", urgency="low", impact="single_user",
                      short_description="x", query_original="x", assignment_group="g")
