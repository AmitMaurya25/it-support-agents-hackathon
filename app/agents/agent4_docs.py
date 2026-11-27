"""Agent 4: turns a verified fix (DB-3, status new) into a KB draft for manager approval (design section 9).
verified fix -> summary -> article (template) -> deterministic lint + LLM lint -> one revision if needed
             -> duplicate check -> kb_drafts (pending_review, or needs_review if lint still fails) -> IT alert.
Rules: the article is written ONLY from the verified record; every backticked command must be one that ran in
the sandbox; ticket IDs stay out of the body; validation is always stated; nothing is published here."""
import json

from .. import db
from ..config import settings
from ..schemas import Summary, Article, Lint
from ..tools import kb as kbtool
from functools import partial

from .common import ask as _ask

ask = partial(_ask, agent="agent4")

MAX_WRITE_ATTEMPTS = 2


def _read(name: str) -> str:
    p = settings.kb_dir / name
    return p.read_text(encoding="utf-8") if p.exists() else ""


def build_record(fix: dict, gap: dict) -> dict:
    payload = json.loads(fix["payload_json"]) if isinstance(fix["payload_json"], str) else fix["payload_json"]
    steps = [{"description": s.get("description", ""), "command": s.get("command"), "expected": s.get("expected", "")}
             for s in payload.get("commands", [])]
    return {"ticket_id": fix.get("ticket_id"), "question": gap["query"], "category": gap.get("category") or "other",
            "validation_label": payload.get("label", ""), "summary": payload.get("summary", ""),
            "verified_steps": steps, "verified_commands": [s["command"] for s in steps if s["command"]],
            "expected_result": payload.get("expected", ""), "evidence": payload.get("evidence", ""),
            "source_urls": payload.get("source_urls", []), "fix_payload": payload}


def write_draft(fix: dict, config=None) -> str:
    """Returns the draft status created: pending_review | needs_review, or 'failed'."""
    gap = db.fetch("knowledge_gaps", "gap_id=?", (fix["gap_id"],))[0]
    record = build_record(fix, gap)
    retired = kbtool.load_retired()
    template, style = _read("template.md"), _read("style_guide.md")
    summary = ask("summarise", "graders/summarise", {"fix_record": {k: v for k, v in record.items() if k != "fix_payload"}},
                  Summary, config)
    if summary is None:
        return _fail(fix, gap, "summary step failed")

    feedback, issues, article = [], [], None
    for _ in range(MAX_WRITE_ATTEMPTS):
        a = ask("article", "agent4", {"fix_record": {k: v for k, v in record.items() if k != "fix_payload"},
                                      "summary": summary.model_dump(), "template": template,
                                      "retired_products": retired, "revision_feedback": feedback}, Article, config)
        if a is None:
            return _fail(fix, gap, "article step failed")
        article = a.model_dump()
        if "simulated" in record["validation_label"] and "simulated sandbox" not in article["verification"]:
            article["verification"] += " This fix was validated in a simulated sandbox only; confirm on a real device."
        issues = kbtool.lint_article(article, record["verified_commands"], retired)
        grade = ask("lint", "graders/lint", {"article": article, "style_guide": style,
                                             "retired_products": retired}, Lint, config)
        if grade and not grade.passed:
            issues += grade.issues
        issues = list(dict.fromkeys(issues))
        if not issues:
            break
        feedback = issues

    dup = kbtool.find_duplicate(article)
    status = "pending_review" if not issues else "needs_review"
    article_id = db.new_id("kbd")
    payload = {"article": article, "markdown": kbtool.render_markdown("KB-DRAFT", article), "lint_issues": issues,
               "duplicate_of": dup, "verified_commands": record["verified_commands"], "fix_id": fix["fix_id"],
               "gap_id": gap["gap_id"], "ticket_id": fix.get("ticket_id"), "user_email": gap.get("user_email"),
               "validation_label": record["validation_label"], "source_urls": record["source_urls"]}
    db.insert("kb_drafts", {"article_id": article_id, "fix_id": fix["fix_id"], "payload_json": payload,
                            "status": status, "created_at": db.now(), "updated_at": db.now()})
    db.set_status("verified_fixes", fix["fix_id"], "drafted")
    note = f"draft {article_id} {status}" + (f"; possible duplicate of {dup['kb_id']}" if dup else "")
    db.set_gap(gap["gap_id"], "drafted", note)
    db.insert("notifications", {"kind": "draft_ready", "recipient": "it-team", "ticket_id": fix.get("ticket_id"),
                                "body": f"KB draft {article_id} for {fix.get('ticket_id')} is {status}. "
                                        f"{'Lint issues: ' + '; '.join(issues) if issues else 'Lint passed.'}",
                                "sent_at": db.now()})
    return status


def _fail(fix: dict, gap: dict, reason: str) -> str:
    db.set_status("verified_fixes", fix["fix_id"], "writing_failed")
    db.set_gap(gap["gap_id"], "drafting_failed", reason)
    return "failed"
