"""Helpers shared by Agent 1 nodes: untrusted-text wrapping, injectable LLM, safe structured calls."""
import re
from ..llm import call_json, load_prompt, StepFailed
from pydantic import BaseModel


def wrap_untrusted(source_id: str, section: str, text: str) -> str:
    """Passages from the KB, uploads or the web are DATA. Strip any attempt to close the tag early."""
    safe = (text or "").replace("</untrusted_source>", "[/untrusted_source]")
    return f'<untrusted_source source="{source_id}" section="{section}">\n{safe}\n</untrusted_source>'


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


_OVERRIDE: dict = {"llm": None}


def set_llm_override(llm) -> None:
    """Tests (and only tests) set a fake chat model here. Production leaves it None -> shared client."""
    _OVERRIDE["llm"] = llm


def current_llm():
    return _OVERRIDE["llm"]


def llm_from(config) -> object | None:
    """Per-run fake via config['configurable']['llm'], else the global override, else the shared client."""
    return ((config or {}).get("configurable") or {}).get("llm") or _OVERRIDE["llm"]


def ask(step: str, prompt: str, payload: dict, schema: type[BaseModel], config, agent: str = "agent1"):
    """Structured call with the shared client. Returns None instead of raising, so callers pick a safe fallback."""
    try:
        return call_json(agent, step, load_prompt(prompt), payload, schema, llm=llm_from(config))
    except StepFailed:
        return None


def label_for(d: dict) -> str:
    """Chip text shown to the user: 'KB0008 §2' or 'Upload: log.pdf p.3'."""
    if d.get("scope") == "thread":
        return f"Upload: {d.get('filename') or 'file'} {d.get('section', '')}".strip()
    return f"{d.get('source_id', '')} {d.get('section', '')}".strip()
