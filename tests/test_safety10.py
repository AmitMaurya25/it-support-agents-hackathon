"""Gap-filling tests for the hackathon's ten safety categories (cost control, secrets in the repo, setup files)."""
import json
import re
from pathlib import Path

import pytest
from pydantic import BaseModel

from app import llm
from app.config import settings

ROOT = Path(__file__).resolve().parent.parent


class _O(BaseModel):
    x: int


def test_llm_call_budget_stops_runaway_spending(monkeypatch):
    monkeypatch.setattr(llm, "_calls", settings.llm_call_budget)
    with pytest.raises(llm.StepFailed, match="budget"):
        llm.call_json("t", "s", "sys", "u", _O)       # llm=None means a real model call; refused before any network


def test_demo_queries_file_is_valid():
    qs = json.loads((ROOT / "docs" / "demo_queries.json").read_text(encoding="utf-8"))
    assert len(qs) == 20 and len({q["id"] for q in qs}) == 20
    for q in qs:
        assert q["steps"] and q["flow"] and q["covers"]
        for s in q["steps"]:
            assert s["do"] in {"chat", "consent", "email", "confirm", "upload", "profile", "new_thread"}
            if s["do"] == "upload":
                assert (ROOT / s["file"]).exists()
    assert {q["flow"].split(":")[0].split(",")[0] for q in qs}  # every query declares its flow


def test_env_template_never_has_a_trailing_comment_after_a_value():
    """dotenv reads `KEY=   # note` as the note text, which would make an empty key look 'set'."""
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            assert not re.match(r"^[A-Z_]+=\s*#", line), line


def test_launcher_env_helpers_roundtrip():
    import launcher
    t = "A=1\nOPENAI_API_KEY=\nB=2\n"
    t2 = launcher.set_env_value(t, "OPENAI_API_KEY", "sk-x")
    assert launcher.get_env_value(t2, "OPENAI_API_KEY") == "sk-x" and "B=2" in t2
    assert launcher.get_env_value("K=   # comment only", "K") == ""
    assert launcher.get_env_value(launcher.set_env_value("A=1", "NEW", "v"), "NEW") == "v"


def test_no_api_keys_in_the_repository_and_env_is_gitignored():
    pat = re.compile(r"sk-(?:proj-)?[A-Za-z0-9_\-]{20,}|AKIA[0-9A-Z]{16}|Bearer [A-Za-z0-9\-_\.=]{30,}")
    skip = {".venv", "venv", "data", "__pycache__", ".pytest_cache", ".git"}
    hits = []
    for p in ROOT.rglob("*"):
        if p.is_file() and not (set(p.relative_to(ROOT).parts) & skip) and p.suffix in {".py", ".md", ".txt", ".yaml", ".yml", ".json", ".csv", ".example", ".bat", ".sh", ""}:
            if p.name != ".env" and pat.search(p.read_text(encoding="utf-8", errors="ignore")):
                hits.append(str(p))
    assert not hits, hits
    assert ".env" in (ROOT / ".gitignore").read_text().splitlines()      # a local .env is fine only while git-ignored
