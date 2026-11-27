"""Part 4: Agent 4 drafting, lint, duplicates, approval (publish), reject, edit, admin routes, and the closed loop:
a published article answers the original question. Real retrieval and database; scripted model."""
import json

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

import api.main as m
from app import db
from app.agents import agent4_docs
from app.agents.agent1_crag import build_graph
from app.agents.common import set_llm_override
from app.config import settings
from app.retriever import KBIndex
from app.schemas import (Summary, Article, Lint, Answer, Citation, DocGrade, Refined, Strip, RouteDecision, Triage)
from app.tools import kb as kbtool
from app.workers import documentation_once
from kb import seed
from tests.test_part2 import make_llm

GOOD_STEPS = ["Open Command Prompt as a normal user.", "Run `ipconfig /flushdns`.", "Reconnect the VPN."]
SYMPTOM = "VPN shows connected but internal websites do not load"


def good_article(**kw):
    base = dict(title="VPN connects but internal websites do not load", category="network", applies_to=["Windows"],
                symptoms=[SYMPTOM], cause="The DNS cache holds old addresses.", resolution_steps=GOOD_STEPS,
                verification="Open the internal site by its full name and it loads.",
                escalate_if=["The site still fails after reconnecting."], references=["https://vendor.example/kb/dns-flush"])
    base.update(kw)
    return Article(**base)


PASS = Lint(passed=True, issues=[])


def make_fix(query=SYMPTOM, label="validated in sandbox (test)", commands=("ipconfig /flushdns",)):
    gid, fid = db.new_id("gap"), db.new_id("fix")
    db.insert("knowledge_gaps", {"gap_id": gid, "ticket_id": "INC7654321", "query": query, "category": "network",
                                 "crag_verdict": "incorrect", "best_score": 0.1, "kb_hits_json": [],
                                 "user_email": "asha@corp.example", "status": "fixed", "attempts": 0,
                                 "created_at": db.now(), "updated_at": db.now()})
    payload = {"summary": "Flush the DNS cache and reconnect the VPN", "steps": ["Flush DNS"],
               "commands": [{"id": i + 1, "description": f"step {i + 1}", "command": c, "expected": "ok"}
                            for i, c in enumerate(commands)],
               "source_urls": ["https://vendor.example/kb/dns-flush"], "evidence": "exit 0, cache cleared",
               "expected": "DNS cache cleared", "runner": "test", "label": label, "results": []}
    db.insert("verified_fixes", {"fix_id": fid, "gap_id": gid, "ticket_id": "INC7654321", "result": "resolved",
                                 "payload_json": payload, "status": "new", "created_at": db.now(), "updated_at": db.now()})
    return db.fetch("verified_fixes", "fix_id=?", (fid,))[0], gid


def draft_for(article_id):
    return kbtool.get_draft(article_id)


@pytest.fixture(autouse=True)
def _clean():
    with db.conn() as c:
        for t in ["kb_drafts", "verified_fixes", "knowledge_gaps", "research_findings", "notifications", "tickets"]:
            c.execute(f"DELETE FROM {t}")
    yield
    set_llm_override(None)
    # restore the global index to the seeded state and remove test-published files
    for f in list(settings.published_dir.glob("KB*")) if settings.published_dir.exists() else []:
        f.unlink()
    seed.main(reset=True)


# ---------- deterministic lint ----------
def test_lint_catches_every_rule_it_is_meant_to():
    bad = good_article(title="Maybe fix Skype for Business", resolution_steps=[
        "Try to open the app, maybe.", "Run `ipconfig /flushdns` and then reconnect; then reboot.",
        "Run `netsh winsock reset`.", "Ticket INC1234567 is related."], escalate_if=["x"]).model_dump()
    issues = " | ".join(kbtool.lint_article(bad, ["ipconfig /flushdns", "sfc /scannow"], ["Skype for Business"]))
    for needle in ["ambiguous word", "retired product", "more than one action", "ticket ID",
                   "not in the verified record: netsh", "verified command not documented: sfc"]:
        assert needle in issues, needle


def test_clean_article_passes_lint():
    assert kbtool.lint_article(good_article().model_dump(), ["ipconfig /flushdns"], ["Skype for Business"]) == []


def test_numbering_continues_after_the_seeded_forty():
    assert kbtool.next_kb_id() == "KB0041"


# ---------- Agent 4 drafting ----------
def test_verified_fix_becomes_a_pending_review_draft():
    fix, gid = make_fix()
    llm = make_llm(Summary=Summary(problem="p", resolution="r", steps=["s"]), Article=good_article(),
                   Lint=PASS)
    assert agent4_docs.write_draft(fix, None) == "pending_review"
    d = db.fetch("kb_drafts", "fix_id=?", (fix["fix_id"],))[0]
    assert d["status"] == "pending_review"
    assert db.fetch("verified_fixes", "fix_id=?", (fix["fix_id"],))[0]["status"] == "drafted"
    assert db.fetch("knowledge_gaps", "gap_id=?", (gid,))[0]["status"] == "drafted"
    assert db.fetch("notifications", "kind='draft_ready' AND ticket_id=?", ("INC7654321",))
    assert "INC7654321" not in json.loads(d["payload_json"])["markdown"]
    assert llm.count("Article") == 1 and llm.count("Summary") == 1


def test_one_revision_fixes_a_lint_failure():
    fix, _ = make_fix()
    bad = good_article(verification="Maybe it works.")
    llm = make_llm(Summary=Summary(problem="p", resolution="r", steps=["s"]), Article=[bad, good_article()],
                   Lint=PASS)
    assert agent4_docs.write_draft(fix, None) == "pending_review"
    assert llm.count("Article") == 2


def test_lint_still_failing_after_revision_goes_to_needs_review():
    fix, _ = make_fix()
    make_llm(Summary=Summary(problem="p", resolution="r", steps=["s"]),
             Article=good_article(verification="Maybe it works."), Lint=PASS)
    assert agent4_docs.write_draft(fix, None) == "needs_review"
    d = db.fetch("kb_drafts", "fix_id=?", (fix["fix_id"],))[0]
    assert d["status"] == "needs_review" and json.loads(d["payload_json"])["lint_issues"]


def test_simulated_validation_is_always_stated():
    fix, _ = make_fix(label="validated in simulated sandbox")
    make_llm(Summary=Summary(problem="p", resolution="r", steps=["s"]), Article=good_article(), Lint=PASS)
    agent4_docs.write_draft(fix, None)
    art = json.loads(db.fetch("kb_drafts", "fix_id=?", (fix["fix_id"],))[0]["payload_json"])["article"]
    assert "simulated sandbox only" in art["verification"]


def test_possible_duplicate_is_recorded_on_the_draft(monkeypatch):
    fix, _ = make_fix()
    monkeypatch.setattr(kbtool, "find_duplicate", lambda art, threshold=None: {"kb_id": "KB0008", "score": 0.91})
    make_llm(Summary=Summary(problem="p", resolution="r", steps=["s"]), Article=good_article(), Lint=PASS)
    agent4_docs.write_draft(fix, None)
    p = json.loads(db.fetch("kb_drafts", "fix_id=?", (fix["fix_id"],))[0]["payload_json"])
    assert p["duplicate_of"]["kb_id"] == "KB0008"


def test_duplicate_finder_sees_the_existing_vpn_article():
    assert kbtool.find_duplicate(good_article().model_dump(), threshold=0.0) is not None


def test_worker_drafts_the_next_new_fix():
    make_fix()
    make_llm(Summary=Summary(problem="p", resolution="r", steps=["s"]), Article=good_article(), Lint=PASS)
    assert documentation_once(None) == "pending_review"
    assert documentation_once(None) is None


# ---------- approval: publish, reject, edit ----------
def _draft_ready(**kw):
    fix, gid = make_fix()
    make_llm(Summary=Summary(problem="p", resolution="r", steps=["s"]), Article=good_article(**kw), Lint=PASS)
    agent4_docs.write_draft(fix, None)
    return db.fetch("kb_drafts", "fix_id=?", (fix["fix_id"],))[0]["article_id"], fix, gid


def test_approve_publishes_a_file_and_makes_it_searchable():
    aid, fix, gid = _draft_ready()
    kb_id = kbtool.publish_draft(aid, reviewer="dev1")
    assert kb_id == "KB0041"
    assert (settings.published_dir / "KB0041.md").exists() and (settings.published_dir / "KB0041.json").exists()
    hits = KBIndex().search(SYMPTOM, k=3)
    assert "KB0041" in {h.source_id for h in hits}
    assert draft_for(aid)["status"] == "published"
    assert db.fetch("knowledge_gaps", "gap_id=?", (gid,))[0]["status"] == "published"
    assert db.fetch("notifications", "kind='resolved' AND ticket_id=?", ("INC7654321",))


def test_approve_twice_is_refused():
    aid, _, _ = _draft_ready()
    kbtool.publish_draft(aid, reviewer="dev1")
    with pytest.raises(kbtool.DraftError):
        kbtool.publish_draft(aid, reviewer="dev1")


def test_rejected_draft_never_reaches_the_index():
    aid, _, gid = _draft_ready()
    kbtool.reject_draft(aid, "steps are wrong for our build", reviewer="dev1")
    assert draft_for(aid)["status"] == "rejected"
    assert not list(settings.published_dir.glob("KB*"))
    assert "KB0041" not in {h.source_id for h in KBIndex().search(SYMPTOM, k=3)}
    assert db.fetch("knowledge_gaps", "gap_id=?", (gid,))[0]["status"] == "draft_rejected"


def test_failed_indexing_leaves_no_half_published_file(monkeypatch):
    aid, _, _ = _draft_ready()

    def boom(*a, **k):
        raise RuntimeError("index down")
    monkeypatch.setattr(KBIndex, "add", boom)
    with pytest.raises(RuntimeError):
        kbtool.publish_draft(aid, reviewer="dev1")
    assert not list(settings.published_dir.glob("KB*"))
    assert draft_for(aid)["status"] == "pending_review"


def test_edit_relints_and_can_move_a_draft_to_needs_review():
    aid, _, _ = _draft_ready()
    out = kbtool.edit_draft(aid, {"verification": "Maybe it works now."}, editor="dev1")
    assert out["status"] == "needs_review" and out["lint_issues"]
    out = kbtool.edit_draft(aid, {"verification": "Open the internal site and it loads."}, editor="dev1")
    assert out["status"] == "pending_review"


def test_published_article_answers_the_original_question():
    """The closed loop: after approval the same question is answered from the new article, with its citation."""
    aid, _, _ = _draft_ready()
    kbtool.publish_draft(aid, reviewer="dev1")

    def refine(p):
        hit = next((x for x in p["passages"] if x["source_id"] == "KB0041"), None)
        if hit is None:
            return Refined(strips=[])
        return Refined(strips=[Strip(source_id="KB0041", section="§2", text="Run `ipconfig /flushdns`.")])

    make_llm(RouteDecision=RouteDecision(route="it_kb", confidence=0.9),
             Triage=Triage(category="network", urgency="low", impact="single_user", privileged_action=False),
             DocGrade=lambda p: DocGrade(chunk_id=p["chunk_id"], score=0.9, relevant=True, reason="direct"),
             Refined=refine,
             Answer=Answer(answer_steps=["1. Run `ipconfig /flushdns`."],
                           citations=[Citation(source_id="KB0041", section="§2")], confidence=0.9),
             Grounding=__import__("app.schemas", fromlist=["Grounding"]).Grounding(all_claims_supported=True))
    g = build_graph(MemorySaver())
    cfg = {"configurable": {"thread_id": "t-closed-loop"}}
    g.invoke({"message": SYMPTOM, "secret": False, "user_id": "u123", "thread_id": "t-closed-loop",
              "prior_user_messages": []}, cfg)
    v = g.get_state(cfg).values
    assert v["answer"].startswith("Here's what to try") and [c["label"] for c in v["citations"]] == ["KB0041 §2"]


def test_seed_reset_keeps_approved_articles():
    aid, _, _ = _draft_ready()
    kbtool.publish_draft(aid, reviewer="dev1")
    seed.main(reset=True)
    assert "KB0041" in {h.source_id for h in KBIndex().search(SYMPTOM, k=3)}


# ---------- admin routes: developer role only ----------
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(m, "_graph", build_graph(MemorySaver()))
    return TestClient(m.app)


def login(client, email, pw="demo-pass-123"):
    return {"Authorization": "Bearer " + client.post("/auth/login", json={"email": email, "password": pw}).json()["token"]}


def test_only_developers_can_see_drafts(client):
    _draft_ready()
    assert client.get("/admin/drafts", headers=login(client, "asha@corp.example")).status_code == 403
    assert client.get("/admin/drafts").status_code == 401
    rows = client.get("/admin/drafts", headers=login(client, "dev@corp.example")).json()
    assert len(rows) == 1 and rows[0]["status"] == "pending_review"


def test_developer_can_approve_and_reject_over_the_api(client):
    aid, _, _ = _draft_ready()
    dev = login(client, "dev@corp.example")
    r = client.post(f"/admin/drafts/{aid}/reject", json={"reason": "x"}, headers=dev)
    assert r.status_code == 422  # reason too short
    r = client.post(f"/admin/drafts/{aid}/approve", headers=dev)
    assert r.status_code == 200 and r.json() == {"kb_id": "KB0041"}
    assert client.post(f"/admin/drafts/{aid}/approve", headers=dev).status_code == 409


def test_user_cannot_approve_a_draft_even_with_the_id(client):
    aid, _, _ = _draft_ready()
    r = client.post(f"/admin/drafts/{aid}/approve", headers=login(client, "asha@corp.example"))
    assert r.status_code == 403 and draft_for(aid)["status"] == "pending_review"
