"""Admin routes (developer role only). The user portal never calls these.
Part 4 scope: KB drafts (list, read, edit, approve = publish, reject). Part 5 adds monitoring routes here."""
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.deps import require_dev
from app.db import fetch
from app.tools import kb as kbtool

router = APIRouter()


class EditIn(BaseModel):
    title: Optional[str] = Field(default=None, max_length=120)
    cause: Optional[str] = Field(default=None, max_length=400)
    symptoms: Optional[list[str]] = None
    resolution_steps: Optional[list[str]] = None
    verification: Optional[str] = Field(default=None, max_length=400)
    escalate_if: Optional[list[str]] = None
    applies_to: Optional[list[str]] = None
    references: Optional[list[str]] = None


class RejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


def _err(e: Exception):
    if isinstance(e, kbtool.DraftError):
        raise HTTPException(409, str(e))
    raise e


@router.get("/drafts")
def list_drafts(status: str | None = None, user: dict = Depends(require_dev)):
    rows = fetch("kb_drafts", "status=?" if status else "", (status,) if status else (), limit=200)
    out = []
    for r in rows:
        p = r["payload_json"] if isinstance(r["payload_json"], dict) else json.loads(r["payload_json"])
        out.append({"article_id": r["article_id"], "status": r["status"], "title": p["article"]["title"],
                    "category": p["article"]["category"], "lint_issues": p.get("lint_issues", []),
                    "duplicate_of": p.get("duplicate_of"), "ticket_id": p.get("ticket_id"),
                    "reviewer": r.get("reviewer"), "created_at": r["created_at"]})
    return out


@router.get("/drafts/{article_id}")
def get_draft(article_id: str, user: dict = Depends(require_dev)):
    d = kbtool.get_draft(article_id)
    if d is None:
        raise HTTPException(404, "Draft not found.")
    p = d["payload"]
    return {"article_id": article_id, "status": d["status"], "article": p["article"], "markdown": p["markdown"],
            "lint_issues": p.get("lint_issues", []), "duplicate_of": p.get("duplicate_of"),
            "ticket_id": p.get("ticket_id"), "validation_label": p.get("validation_label"),
            "verified_commands": p.get("verified_commands", []), "source_urls": p.get("source_urls", []),
            "reviewer": d.get("reviewer")}


@router.post("/drafts/{article_id}/edit")
def edit_draft(article_id: str, body: EditIn, user: dict = Depends(require_dev)):
    try:
        return kbtool.edit_draft(article_id, body.model_dump(exclude_none=True), editor=user["user_id"])
    except kbtool.DraftError as e:
        _err(e)


@router.post("/drafts/{article_id}/approve")
def approve_draft(article_id: str, user: dict = Depends(require_dev)):
    try:
        return {"kb_id": kbtool.publish_draft(article_id, reviewer=user["user_id"])}
    except kbtool.DraftError as e:
        _err(e)


@router.post("/drafts/{article_id}/reject")
def reject_draft(article_id: str, body: RejectIn, user: dict = Depends(require_dev)):
    try:
        kbtool.reject_draft(article_id, body.reason, reviewer=user["user_id"])
        return {"status": "rejected"}
    except kbtool.DraftError as e:
        _err(e)


# ---------- Part 5: monitoring (developer role only) ----------
import csv as _csv
import io as _io
import statistics as _stats

from fastapi.responses import PlainTextResponse

from app import db as _db
from app.config import settings as _settings
from app.recovery import recover_stuck
from app.workers import documentation_once, research_once, validation_once

DATA_TABLES = {"knowledge_gaps", "research_findings", "verified_fixes", "kb_drafts", "tickets", "notifications"}
STAGES = {"research", "validation", "documentation", "all"}


def _count(sql: str, args: tuple = ()) -> int:
    with _db.conn() as c:
        return c.execute(sql, args).fetchone()[0]


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 1)
    cuts = _stats.quantiles(sorted(values), n=100, method="inclusive")
    return round(cuts[int(q) - 1], 1)


@router.get("/overview")
def overview(user: dict = Depends(require_dev)):
    today = _db.now()[:10]
    return {
        "queues": _db.queue_depths(),
        "gaps_by_status": _group("knowledge_gaps", "status"),
        "today": {"tickets": _count("SELECT COUNT(*) FROM tickets WHERE created_at LIKE ?", (today + "%",)),
                  "fixes": _count("SELECT COUNT(*) FROM verified_fixes WHERE created_at LIKE ?", (today + "%",)),
                  "drafts": _count("SELECT COUNT(*) FROM kb_drafts WHERE created_at LIKE ?", (today + "%",))},
        "published_articles": len(list(_settings.published_dir.glob("KB*.json"))) if _settings.published_dir.exists() else 0,
    }


def _group(table: str, col: str) -> dict:
    with _db.conn() as c:
        return {r[0]: r[1] for r in c.execute(f"SELECT {col}, COUNT(*) FROM {table} GROUP BY {col}").fetchall()}


@router.get("/agents")
def agents(user: dict = Depends(require_dev)):
    with _db.conn() as c:
        rows = c.execute("SELECT agent, latency_ms, ok, ts FROM llm_audit").fetchall()
    by = {}
    for r in rows:
        by.setdefault(r["agent"], []).append(r)
    out = []
    for name in ["agent1", "agent2", "agent3", "agent4", "memory"]:
        rs = by.get(name, [])
        ok_lat = [r["latency_ms"] for r in rs if r["ok"]]
        failures = sum(1 for r in rs if not r["ok"])
        out.append({"agent": name, "calls": len(rs), "failures": failures,
                    "p95_ms": _pct(ok_lat, 95), "last_call": max((r["ts"] for r in rs), default=None),
                    "status": "red" if failures and failures >= max(1, len(rs) // 5)
                    else ("amber" if not rs else "green")})
    return out


@router.get("/queues")
def queues(user: dict = Depends(require_dev)):
    return {"depths": _db.queue_depths(), "gaps": _group("knowledge_gaps", "status"),
            "findings": _group("research_findings", "status"), "fixes": _group("verified_fixes", "status"),
            "drafts": _group("kb_drafts", "status")}


@router.get("/data/{table}")
def data(table: str, limit: int = 200, format: str = "json", user: dict = Depends(require_dev)):
    if table not in DATA_TABLES:
        raise HTTPException(404, "Unknown table.")
    rows = _db.fetch(table, limit=min(max(limit, 1), 5000))
    if format == "csv":
        buf = _io.StringIO()
        if rows:
            w = _csv.DictWriter(buf, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": f"attachment; filename={table}.csv"})
    return rows


@router.get("/metrics")
def metrics(user: dict = Depends(require_dev)):
    with _db.conn() as c:
        audit = c.execute("SELECT agent, latency_ms, ok FROM llm_audit").fetchall()
        verdicts = c.execute("SELECT crag_verdict, COUNT(*) n FROM knowledge_gaps GROUP BY crag_verdict").fetchall()
        e2e = c.execute("SELECT created_at, updated_at FROM knowledge_gaps WHERE status='published'").fetchall()
    total_calls = len(audit)
    lat = [r["latency_ms"] for r in audit if r["ok"]]
    verified = _count("SELECT COUNT(*) FROM verified_fixes")
    manual = _count("SELECT COUNT(*) FROM research_findings WHERE status='needs_manual_work'")
    drafts = _count("SELECT COUNT(*) FROM kb_drafts")
    lint_ok = _count("SELECT COUNT(*) FROM kb_drafts WHERE status IN ('pending_review','published')")
    published = _count("SELECT COUNT(*) FROM kb_drafts WHERE status='published'")
    rejected = _count("SELECT COUNT(*) FROM kb_drafts WHERE status='rejected'")
    from datetime import datetime as _dt
    e2e_min = [(_dt.fromisoformat(u) - _dt.fromisoformat(c_)).total_seconds() / 60 for c_, u in e2e]
    return {
        "llm": {"calls": total_calls, "error_rate": round(sum(1 for r in audit if not r["ok"]) / total_calls, 3)
                if total_calls else None, "p50_ms": _pct(lat, 50), "p95_ms": _pct(lat, 95)},
        "crag_verdicts": {r["crag_verdict"]: r["n"] for r in verdicts},
        "validation_pass_rate": round(verified / (verified + manual), 3) if (verified + manual) else None,
        "draft_lint_pass_rate": round(lint_ok / drafts, 3) if drafts else None,
        "approval_rate": round(published / (published + rejected), 3) if (published + rejected) else None,
        "median_gap_to_published_min": round(_stats.median(e2e_min), 1) if e2e_min else None,
        "note": "Token counts and cost are not recorded yet (see HANDOFF, section 6).",
    }


@router.get("/traces/{ticket_id}")
def trace(ticket_id: str, user: dict = Depends(require_dev)):
    tickets = _db.fetch("tickets", "ticket_id=?", (ticket_id,))
    gaps = _db.fetch("knowledge_gaps", "ticket_id=?", (ticket_id,))
    if not tickets and not gaps:
        raise HTTPException(404, "No records for that ticket.")
    gap_ids = [g["gap_id"] for g in gaps]
    findings = [f for g in gap_ids for f in _db.fetch("research_findings", "gap_id=?", (g,))]
    fixes = [f for g in gap_ids for f in _db.fetch("verified_fixes", "gap_id=?", (g,))]
    drafts = [d for f in fixes for d in _db.fetch("kb_drafts", "fix_id=?", (f["fix_id"],))]
    notes = _db.fetch("notifications", "ticket_id=?", (ticket_id,))
    stages = [("ticket", t["created_at"]) for t in tickets] + [("gap", g["created_at"]) for g in gaps] \
        + [("finding", f["created_at"]) for f in findings] + [("fix", f["created_at"]) for f in fixes] \
        + [("draft", d["created_at"]) for d in drafts]
    return {"ticket_id": ticket_id, "timeline": [{"stage": s, "at": t} for s, t in sorted(stages, key=lambda x: x[1] or "")],
            "tickets": tickets, "gaps": gaps, "findings": findings, "fixes": fixes, "drafts": drafts,
            "notifications": notes,
            "langsmith": {"project": _settings_project(), "filter": 'tags:"agent1" metadata.user_portal = true',
                          "note": "Search LangSmith for this project; trace metadata carries thread_id, not ticket_id."}}


def _settings_project() -> str:
    import os
    return os.getenv("LANGSMITH_PROJECT", "it-support-agents")


@router.post("/run/{stage}")
def run_stage(stage: str, user: dict = Depends(require_dev)):
    """Demo control: run one worker pass for a stage (or all). Uses the same code as the worker CLI."""
    if stage not in STAGES:
        raise HTTPException(404, "Unknown stage.")
    recovered = recover_stuck()
    result = {"recovered": recovered}
    if stage in ("research", "all"):
        result["research"] = research_once()
    if stage in ("validation", "all"):
        result["validation"] = validation_once()
    if stage in ("documentation", "all"):
        result["documentation"] = documentation_once()
    return result


@router.get("/knowledge")
def knowledge(user: dict = Depends(require_dev)):
    import json as _json
    seeded = len(list((_settings.kb_dir / "articles").glob("KB*.md")))
    published = []
    if _settings.published_dir.exists():
        for p in sorted(_settings.published_dir.glob("KB*.json")):
            m = _json.loads(p.read_text(encoding="utf-8"))
            published.append({"kb_id": m["kb_id"], "title": m["title"], "published_by": m.get("published_by"),
                              "published_at": m.get("published_at")})
    return {"seeded_articles": seeded, "published": published}


@router.post("/reindex")
def reindex(user: dict = Depends(require_dev)):
    """Rebuild the search index from the seeded Q&A plus approved articles. Same as `python -m kb.seed --reset`."""
    from kb import seed
    return {"seeded_rows": seed.main(reset=True)}
