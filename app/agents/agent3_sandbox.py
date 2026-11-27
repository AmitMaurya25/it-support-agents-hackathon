"""Agent 3: sandbox validation of research findings (design section 8, Self-RAG without fine-tuning).
DB-2 finding (status new) -> per solution: IsREL relevance -> plan -> policy check -> IsSUP support -> IsUSE usefulness
  -> sandbox run -> sandbox_outcome verifier -> DB-3 verified_fixes (only if resolved).
Limits: at most 2 revisions and 3 sandbox runs per solution (design section 8.5). Solutions with risk=high are never run.
A fix is only recorded as validated when the sandbox output proves it; every other result is needs_manual_work."""
import json

from .. import db
from ..schemas import Relevance, Plan, Support, Useful, Outcome
from ..sandbox.runner import policy_problems
from functools import partial

from .common import ask as _ask

ask = partial(_ask, agent="agent3")

MAX_REVISIONS = 2
MAX_SANDBOX_ATTEMPTS = 3
MIN_USEFUL = 4
ORDER = {"low": 0, "medium": 1, "high": 2}


def validate_finding(row: dict, runner, config, notify=None) -> str:
    """Returns the new finding status: validated | needs_manual_work."""
    payload = json.loads(row["payload_json"]) if isinstance(row["payload_json"], str) else row["payload_json"]
    gap = db.fetch("knowledge_gaps", "gap_id=?", (row["gap_id"],))[0]
    q = gap["query"]
    not_run = False
    for sol in sorted(payload["solutions"], key=lambda s: ORDER.get(s["risk"], 2)):
        if sol["risk"] == "high":
            continue  # never executed; a human decides
        rel = ask("plan_relevance", "graders/plan_relevance",
                  {"query": q, "finding_index": 0, "finding": _summary(sol)}, Relevance, config)
        if rel is None or rel.relevant != "relevant":
            continue
        result = _try_solution(sol, q, runner, config)
        if result == "not_run":
            not_run = True
            continue
        if result:
            _record_fix(gap, row, sol, result, runner)
            return "validated"
    _finish_gap(gap, "needs_manual_work",
                "sandbox not available: validation not run" if not_run else "no solution passed validation")
    db.set_status("research_findings", row["finding_id"], "needs_manual_work")
    return "needs_manual_work"


def _summary(sol: dict) -> dict:
    return {"summary": sol["summary"], "steps": sol["steps"], "commands": sol["commands"],
            "source_urls": sol["source_urls"], "risk": sol["risk"]}


def _try_solution(sol: dict, q: str, runner, config):
    """Returns a dict with the proof on success, 'not_run' if the sandbox did nothing, or None."""
    revisions, runs, feedback = 0, 0, []
    while revisions <= MAX_REVISIONS and runs < MAX_SANDBOX_ATTEMPTS:
        plan = ask("plan", "agent3", {"question": q, "solution": _summary(sol), "feedback": feedback}, Plan, config)
        if plan is None:
            return None
        commands = [s.command for s in plan.steps if s.command]
        if not commands:
            return None  # nothing executable, nothing to validate
        problems = [p for c in commands for p in policy_problems(c, sol["risk"])]
        if problems:
            feedback, revisions = problems, revisions + 1
            continue
        support = ask("plan_support", "graders/plan_support",
                      {"question": q, "plan": plan.model_dump(), "findings": _summary(sol)}, Support, config)
        useful = ask("plan_useful", "graders/plan_useful", {"question": q, "plan": plan.model_dump()}, Useful, config)
        if support is None or support.support != "fully" or useful is None or useful.score < MIN_USEFUL:
            feedback = (support.gaps if support else ["support check failed"]) + \
                       ([] if (useful and useful.score >= MIN_USEFUL) else ["plan is not useful enough"])
            revisions += 1
            continue
        results = runner.run(commands, timeout=20)
        runs += 1
        if results and all(r.get("skipped") for r in results):
            return "not_run"
        outcome = ask("sandbox_outcome", "graders/sandbox_outcome", {
            "expected": plan.expected_result,
            "steps": [{"id": s.id, "description": s.description, "command": s.command, "expected": s.expected}
                      for s in plan.steps],
            "results": [{k: r.get(k) for k in ("command", "exit_code", "stdout", "stderr", "timed_out")}
                        for r in results]}, Outcome, config)
        if outcome and outcome.resolved:
            return {"plan": plan.model_dump(), "outcome": outcome.model_dump(), "results": results}
        feedback = [outcome.evidence] if outcome else ["sandbox outcome unclear"]
        revisions += 1
    return None


def _record_fix(gap: dict, row: dict, sol: dict, proof: dict, runner) -> None:
    label = runner.label
    fix_id = db.new_id("fix")
    db.insert("verified_fixes", {
        "fix_id": fix_id, "gap_id": gap["gap_id"], "ticket_id": gap.get("ticket_id"), "result": "resolved",
        "payload_json": {"summary": sol["summary"], "steps": sol["steps"], "commands": proof["plan"]["steps"],
                         "source_urls": sol["source_urls"], "evidence": proof["outcome"]["evidence"],
                         "expected": proof["plan"]["expected_result"], "runner": runner.kind, "label": label,
                         "results": proof["results"]},
        "status": "new", "created_at": db.now(), "updated_at": db.now()})
    db.set_status("research_findings", row["finding_id"], "validated")
    _finish_gap(gap, "fixed", f"{label}; fix {fix_id}")
    db.insert("notifications", {"kind": "fix_found", "recipient": gap.get("user_email") or "it-team",
                                "ticket_id": gap.get("ticket_id"),
                                "body": f"Fix found for {gap.get('ticket_id')}: {sol['summary']} ({label})",
                                "sent_at": db.now()})


def _finish_gap(gap: dict, status: str, note: str) -> None:
    db.set_gap(gap["gap_id"], status, note)
