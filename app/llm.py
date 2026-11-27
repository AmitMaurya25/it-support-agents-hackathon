"""One shared LLM client for ALL agents. Rules enforced here:
 - strict system prompt per agent, loaded from app/prompts/*.md (never edited at runtime)
 - user content goes ONLY in the user message
 - structured (JSON) output validated by Pydantic; one repair retry; then StepFailed
 - every call audited (llm_audit) and traceable in LangSmith
No fine-tuning: plain chat model + JSON schema."""
import hashlib
import json
import time
import uuid
from functools import lru_cache
from pydantic import BaseModel, ValidationError
from .config import settings
from .db import audit
from .redact import mask_emails


class StepFailed(RuntimeError):
    pass


_calls = 0  # real (non-injected) model calls in this process: hard cost cap


def _spend():
    global _calls
    _calls += 1
    if _calls > settings.llm_call_budget:
        raise StepFailed(f"LLM call budget of {settings.llm_call_budget} reached (raise LLM_CALL_BUDGET to continue)")


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    """name like 'agent1' or 'graders/relevance'."""
    p = settings.prompts_dir / f"{name}.md"
    if not p.exists():
        raise FileNotFoundError(f"Prompt not found: {p}")
    return p.read_text(encoding="utf-8").strip()


@lru_cache(maxsize=1)
def get_chat_model(temperature: float = 0.0):
    prov = settings.llm_provider
    if prov == "azure":
        from langchain_openai import AzureChatOpenAI
        return AzureChatOpenAI(azure_deployment=settings.llm_model, temperature=temperature,
                               timeout=settings.llm_timeout_s, max_retries=2, max_tokens=settings.llm_max_tokens)
    if prov == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=settings.llm_model, temperature=temperature,
                             timeout=settings.llm_timeout_s, max_retries=2, max_tokens=settings.llm_max_tokens)
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=settings.llm_model, temperature=temperature, timeout=settings.llm_timeout_s,
                      max_retries=2, max_tokens=settings.llm_max_tokens)


def call_json(agent: str, step: str, system_prompt: str, user_payload: dict | str, schema: type[BaseModel],
              *, run_id: str | None = None, temperature: float = 0.0, llm=None) -> BaseModel:
    """Call the LLM and return a validated `schema` instance.
    `system_prompt` = text from load_prompt(); `user_payload` = dict (JSON-dumped) or str. `llm` is injectable for tests."""
    run_id = run_id or uuid.uuid4().hex[:12]
    user_text = user_payload if isinstance(user_payload, str) else json.dumps(user_payload, ensure_ascii=False, default=str)
    if llm is None:
        _spend()
    model = llm or get_chat_model(temperature)
    structured = model.with_structured_output(schema)
    h = hashlib.sha256(user_text.encode()).hexdigest()[:16]
    last_err = None
    for attempt in range(2):  # 1 call + 1 repair retry
        t0 = time.time()
        try:
            msgs = [("system", system_prompt), ("user", user_text)]
            if attempt == 1:
                msgs.append(("user", f"Your previous output was invalid ({last_err}). Return ONLY valid JSON for the schema."))
            out = structured.invoke(msgs, config={"run_name": f"{agent}_{step}", "tags": [agent, step],
                                                  "metadata": {"run_id": run_id}})
            if isinstance(out, dict):
                out = schema.model_validate(out)
            audit(run_id, agent, step, h, mask_emails(out.model_dump_json()), int((time.time() - t0) * 1000), True)
            return out
        except (ValidationError, ValueError) as e:
            last_err = str(e)[:200]
            audit(run_id, agent, step, h, {"error": last_err}, int((time.time() - t0) * 1000), False)
    raise StepFailed(f"{agent}.{step} failed after retry: {last_err}")
