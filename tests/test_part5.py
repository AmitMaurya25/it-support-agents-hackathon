"""Part 5: recovery, retention, login rate limit, agent labels, monitoring routes and access control."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

import api.main as m
from app import db
from app.agents import agent2_research
from app.agents.agent1_crag import build_graph
from app.agents.common import set_llm_override
from app.ingest.uploads import ingest_upload
from app.recovery import recover_stuck
from app.retention import purge_old_uploads
from app.retriever import KBIndex
from app.schemas import Findings
from tests.test_part3 import FakeWeb, base_llm, new_gap
from tests.test_part4 import make_fix

OLD = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds")


@pytest.fixture(autouse=True)
def _clean():
    with db.conn() as c:
        for t in ["knowledge_gaps", "research_findings", "verified_fixes", "kb_drafts", "tickets",
                  "notifications", "llm_audit", "thread_docs"]:
            c.execute(f"DELETE FROM {t}")
    yield
    set_llm_override(None)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(m, "_graph", build_graph(MemorySaver()))
    m._LOGIN_FAILS.clear()
    return TestClient(m.app)


def login(client, email, pw="demo-pass-123"):
    r = client.post("/auth/login", json={"email": email, "password": pw})
    return {"Authorization": "Bearer " + r.json()["token"]}


def set_status(table, pk, row_id, status, updated_at, attempts=None):
    with db.conn() as c:
        if attempts is None:
            c.execute(f"UPDATE {table} SET status=?, updated_at=? WHERE {pk}=?", (status, updated_at, row_id))
        else:
            c.execute(f"UPDATE {table} SET status=?, updated_at=?, attempts=? WHERE {pk}=?",
                      (status, updated_at, attempts, row_id))


# ---------- recovery ----------
def test_stuck_research_is_retried_then_given_up():
    g1, g2, g3 = new_gap(), new_gap(), new_gap()
    set_status("knowledge_gaps", "gap_id", g1, "researching", OLD, attempts=1)
    set_status("knowledge_gaps", "gap_id", g2, "researching", OLD, attempts=3)
    set_status("knowledge_gaps", "gap_id", g3, "researching", db.now(), attempts=1)  # fresh: leave alone
    report = recover_stuck()
    assert report["knowledge_gaps"] == {"retried": 1, "gave_up": 1}
    assert db.fetch("knowledge_gaps", "gap_id=?", (g1,))[0]["status"] == "new"
    assert db.fetch("knowledge_gaps", "gap_id=?", (g2,))[0]["status"] == "needs_manual_work"
    assert db.fetch("knowledge_gaps", "gap_id=?", (g3,))[0]["status"] == "researching"


def test_a_killed_validation_returns_to_the_queue():
    gid = new_gap()
    fid = db.new_id("fnd")
    db.insert("research_findings", {"finding_id": fid, "gap_id": gid, "payload_json": {"solutions": []},
                                    "confidence": 0.5, "status": "validating", "attempts": 1,
                                    "created_at": OLD, "updated_at": OLD})
    recover_stuck()
    assert db.fetch("research_findings", "finding_id=?", (fid,))[0]["status"] == "new"


def test_claim_counts_attempts_for_verified_fixes_so_recovery_can_give_up():
    fix, _ = make_fix()
    row = db.claim_next("verified_fixes", "new", "writing")
    assert row is not None
    assert db.fetch("verified_fixes", "fix_id=?", (fix["fix_id"],))[0]["attempts"] == 1


# ---------- retention ----------
def test_old_uploads_are_removed_with_vectors_and_files_and_fresh_ones_stay():
    idx = KBIndex()
    old = ingest_upload("ret-thread", "old_notes.txt", b"retentionmarker alpha quartz printer jam", idx)
    fresh = ingest_upload("ret-thread", "new_notes.txt", b"retentionmarker beta fresh scanner", idx)
    with db.conn() as c:
        c.execute("UPDATE thread_docs SET uploaded_at=? WHERE doc_id=?", (OLD.replace("2026-11-27", "2020-01-01"),
                                                                           old["doc_id"]))
    assert purge_old_uploads(days=30, index=idx) == 1
    remaining = {d["doc_id"] for d in db.fetch("thread_docs", "thread_id=?", ("ret-thread",))}
    assert remaining == {fresh["doc_id"]}
    hits = {d.source_id for d in idx.search("retentionmarker alpha quartz", 6, "ret-thread")}
    assert f"UPLOAD:{old['doc_id']}" not in hits


def test_purge_deletes_the_stored_file():
    from app.config import settings
    idx = KBIndex()
    r = ingest_upload("ret-file", "gone.txt", b"file removal check", idx)
    d = settings.upload_dir / "ret-file"
    assert any(p.name.startswith(r["doc_id"]) for p in d.glob("*"))
    with db.conn() as c:
        c.execute("UPDATE thread_docs SET uploaded_at=? WHERE doc_id=?", ("2020-01-01T00:00:00+00:00", r["doc_id"]))
    purge_old_uploads(days=30, index=idx)
    assert not any(p.name.startswith(r["doc_id"]) for p in d.glob("*"))


# ---------- login rate limit ----------
def test_repeated_wrong_passwords_are_rate_limited_even_for_the_right_one(client):
    for _ in range(5):
        assert client.post("/auth/login", json={"email": "asha@corp.example", "password": "x"}).status_code == 401
    assert client.post("/auth/login", json={"email": "asha@corp.example", "password": "x"}).status_code == 429
    assert client.post("/auth/login", json={"email": "asha@corp.example", "password": "demo-pass-123"}).status_code == 429


def test_rate_limit_is_per_email(client):
    for _ in range(5):
        client.post("/auth/login", json={"email": "asha@corp.example", "password": "x"})
    assert client.post("/auth/login", json={"email": "dev@corp.example", "password": "demo-pass-123"}).status_code == 200


def test_a_success_clears_the_failure_count(client):
    for _ in range(4):
        client.post("/auth/login", json={"email": "dev@corp.example", "password": "x"})
    assert client.post("/auth/login", json={"email": "dev@corp.example", "password": "demo-pass-123"}).status_code == 200
    assert client.post("/auth/login", json={"email": "dev@corp.example", "password": "x"}).status_code == 401


# ---------- agent labels ----------
def test_model_calls_from_agent2_are_logged_as_agent2():
    gid = new_gap()
    base_llm(Findings=Findings(candidate_solutions=[], confidence=0.1))
    agent2_research.research_gap(db.fetch("knowledge_gaps", "gap_id=?", (gid,))[0], FakeWeb(), None)
    agents = {r["agent"] for r in db.fetch("llm_audit", limit=100)}
    assert "agent2" in agents and "agent1" not in agents


# ---------- monitoring access and content ----------
def test_monitoring_is_for_developers_only(client):
    user = login(client, "asha@corp.example")
    for path in ["/admin/overview", "/admin/agents", "/admin/queues", "/admin/metrics", "/admin/knowledge",
                 "/admin/data/tickets"]:
        assert client.get(path, headers=user).status_code == 403, path
        assert client.get(path).status_code == 401, path


def test_every_monitoring_route_answers_for_a_developer(client):
    dev = login(client, "dev@corp.example")
    for path in ["/admin/overview", "/admin/agents", "/admin/queues", "/admin/metrics", "/admin/knowledge",
                 "/admin/data/knowledge_gaps", "/admin/data/tickets"]:
        r = client.get(path, headers=dev)
        assert r.status_code == 200, (path, r.text)


def test_data_endpoint_never_exposes_user_credentials(client):
    dev = login(client, "dev@corp.example")
    assert client.get("/admin/data/users", headers=dev).status_code == 404
    assert client.get("/admin/data/user_facts", headers=dev).status_code == 404


def test_csv_export_has_a_header_row(client):
    make_fix()
    dev = login(client, "dev@corp.example")
    r = client.get("/admin/data/verified_fixes", params={"format": "csv"}, headers=dev)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.text.splitlines()[0].startswith("fix_id,")


def test_overview_and_agents_reflect_queued_work_and_failures(client):
    dev = login(client, "dev@corp.example")
    new_gap()
    with db.conn() as c:
        c.execute("INSERT INTO llm_audit (run_id, agent, step, input_hash, output_json, latency_ms, ok, ts) "
                  "VALUES ('r','agent3','plan','h','{}',900,0,?)", (db.now(),))
    ov = client.get("/admin/overview", headers=dev).json()
    assert ov["queues"]["knowledge_gaps"] == 1
    agents = {a["agent"]: a for a in client.get("/admin/agents", headers=dev).json()}
    assert agents["agent3"]["failures"] == 1 and agents["agent3"]["status"] == "red"


def test_metrics_compute_validation_rate_from_real_rows(client):
    dev = login(client, "dev@corp.example")
    make_fix()  # one verified fix
    gid = new_gap()
    db.insert("research_findings", {"finding_id": db.new_id("fnd"), "gap_id": gid, "payload_json": {"solutions": []},
                                    "confidence": 0.2, "status": "needs_manual_work", "attempts": 0,
                                    "created_at": db.now(), "updated_at": db.now()})
    met = client.get("/admin/metrics", headers=dev).json()
    assert met["validation_pass_rate"] == 0.5
    assert "note" in met  # tokens and cost are honestly reported as not recorded


def test_trace_follows_one_ticket_across_the_stages(client):
    dev = login(client, "dev@corp.example")
    make_fix()  # gap and fix share ticket INC7654321
    db.insert("tickets", {"ticket_id": "INC7654321", "payload_json": {"x": 1}, "status": "open", "created_at": db.now()})
    t = client.get("/admin/traces/INC7654321", headers=dev).json()
    assert t["gaps"] and t["fixes"] and t["tickets"]
    assert [s["stage"] for s in t["timeline"]][0] == "ticket"
    assert client.get("/admin/traces/INC0000000", headers=dev).status_code == 404


def test_run_stage_executes_the_pipeline_and_rejects_unknown_stages(client):
    dev = login(client, "dev@corp.example")
    out = client.post("/admin/run/validation", headers=dev).json()
    assert out["validation"] is None and "recovered" in out
    assert client.post("/admin/run/launch-missiles", headers=dev).status_code == 404
    assert client.post("/admin/run/research", headers=login(client, "asha@corp.example")).status_code == 403


def test_knowledge_page_counts_the_seeded_articles(client):
    dev = login(client, "dev@corp.example")
    assert client.get("/admin/knowledge", headers=dev).json()["seeded_articles"] == 40
