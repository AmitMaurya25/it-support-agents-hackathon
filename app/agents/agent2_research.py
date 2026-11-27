"""Agent 2: web research for one knowledge gap (design section 7).
DB-1 gap (status new) -> research_plan -> web search -> source_judge per result -> findings -> DB-2 research_findings.
Rules: only kept sources can support a solution; every solution lists the URLs it came from; credential,
crack and licence-key pages are dropped; risky topics are forced to risk=high. Web text is untrusted data."""
import re

from .. import db
from ..schemas import SearchPlan, SourceJudgement, Findings
from ..tools.web import WebSearchUnavailable
from functools import partial

from .common import ask as _ask, wrap_untrusted

ask = partial(_ask, agent="agent2")

MAX_RESULTS = 8
SNIPPET_CHARS = 3000
BLOCK_URL = re.compile(r"(?i)(crack|keygen|serial[-_ ]?key|warez|torrent|license[-_]?key|patch\.exe|nulled)")
RISKY = re.compile(r"(?i)(regedit|registry|\breg\s+|\bformat\b|diskpart|partition|credential|password|firewall|"
                   r"group policy|gpedit|reboot|restart|shutdown|bitlocker|security|bcdedit|sudo|chmod)")


def research_gap(gap: dict, web, config) -> str:
    """Runs research for one gap. Returns the new gap status: researched | no_sources | no_findings | research_failed."""
    gid, q = gap["gap_id"], gap["query"]
    plan = ask("research_plan", "graders/research_plan", {"question": q, "category": gap.get("category")},
               SearchPlan, config)
    if plan is None or not plan.queries:
        return _status(gid, "research_failed", "search planner failed")
    results, seen = [], set()
    try:
        for query in plan.queries[:3]:
            for r in web.search(query, 5):
                if r["url"] not in seen:
                    seen.add(r["url"])
                    results.append(r)
    except WebSearchUnavailable as e:
        return _status(gid, "research_failed", str(e))
    kept = []
    for r in results[:MAX_RESULTS]:
        if BLOCK_URL.search(r["url"]) or BLOCK_URL.search(r.get("title", "")):
            continue
        j = ask("source_judge", "graders/source_judge",
                {"url": r["url"], "title": r.get("title", ""),
                 "content": wrap_untrusted(r["url"], "web", r.get("content", "")[:SNIPPET_CHARS])},
                SourceJudgement, config)
        if j and j.keep:
            kept.append({"url": r["url"], "title": r.get("title", ""), "trust": j.trust,
                         "content": r.get("content", "")[:SNIPPET_CHARS]})
    if not kept:
        return _status(gid, "no_sources", "no usable web sources found")
    findings = ask("findings", "agent2", {
        "question": q,
        "sources": [{"url": k["url"], "trust": k["trust"], "text": wrap_untrusted(k["url"], "web", k["content"])}
                    for k in kept]}, Findings, config)
    if findings is None:
        return _status(gid, "research_failed", "findings step failed")
    trust = {k["url"]: k["trust"] for k in kept}
    solutions = []
    for s in findings.candidate_solutions:
        if not s.source_urls or not set(s.source_urls) <= set(trust):
            continue  # every claim must trace to a kept source
        text = " ".join(s.steps + s.commands)
        risk = "high" if (s.risk == "high" or RISKY.search(text)) else s.risk
        src_trust = {trust[u] for u in s.source_urls}
        solutions.append({**s.model_dump(), "risk": risk,
                          "trust": "vendor" if "vendor" in src_trust else "community"})
    if not solutions:
        return _status(gid, "no_findings", "sources found but no solution traced to them")
    db.insert("research_findings", {
        "finding_id": db.new_id("fnd"), "gap_id": gid,
        "payload_json": {"solutions": solutions, "confidence": findings.confidence, "sources": kept},
        "confidence": findings.confidence, "status": "new", "attempts": 0,
        "created_at": db.now(), "updated_at": db.now()})
    return _status(gid, "researched", f"{len(solutions)} candidate solution(s) from {len(kept)} source(s)")


def _status(gid: str, status: str, note: str) -> str:
    db.set_gap(gid, status, note)
    return status
