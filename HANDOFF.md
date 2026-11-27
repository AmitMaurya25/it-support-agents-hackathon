# HANDOFF (latest): hackathon-ready package

Tests: `pytest -q tests` = **166 passing**. Start with `README.md` ("Run everything with ONE command").

## Added in this session
- `launcher.py`, `run.bat`, `run.sh`: one command starts API, both portals and the worker (tested: health checks pass, SIGTERM/Ctrl+C stops all children).
- Config aligned with the hackathon guide: `OPENAI_MODEL` (default `gpt-4.1-mini`), `EMBEDDINGS_PROVIDER=auto` (OpenAI embeddings when a key exists, else offline), cost controls `LLM_TIMEOUT_S`, `LLM_MAX_TOKENS`, `LLM_CALL_BUDGET` (hard cap per process).
- **Bug fixed:** python-dotenv reads `KEY=   # comment` as the comment text, so empty keys looked "set". `.env.example` now has comments on their own lines and the loader blanks `#` values. A test guards it.
- `docs/demo_queries.json` + `docs/DEMO_QUERIES.md`: 20 queries covering every flow; `docs/sample_data/vpn_error_log.txt` (contains a planted injection for Q20).
- `scripts/validate_live.py`: runs the 20 queries (and `--kb40`, `--full-loop`) against the running system with the real key; writes `docs/live_validation.md`. Smoke-tested without a key: guardrail query passes, model-dependent ones fail cleanly.
- `scripts/run_safety_tests.py` -> `docs/SAFETY_TESTS.md`: the ten safety controls mapped to real test results (all pass).
- `main.py`, `azure.yaml`, `requirements-foundry.txt`: Foundry/Agent Framework entry point on 8088 wrapping Agent 1 as a read-only tool. Verified to construct (agent + server) and refuse a password; not run against the live model.
- `.gitignore` (`.env`, `.venv`, `data/`, caches).

## Still to do by you (needs your key, Docker, Tavily)
1. `run.bat`, paste the key. Then `python scripts/validate_live.py --kb40`. Tune `CRAG_UPPER/LOWER`, `DUP_THRESHOLD`, prompts in `app/prompts/graders/` where answers miss.
2. Install Docker and set `TAVILY_API_KEY` to get real research and `validated in sandbox (docker)` results for Q12-Q14. Without them the gap ends `research_failed` or `not run` (the intended failure scenario).
3. Re-run `python scripts/run_safety_tests.py` and `validate_live.py --full-loop`, keep `docs/live_validation.md` as evidence.
4. Before submitting: no `.env` in the folder you upload, review OpenAI usage, stop background jobs, revoke the key. Write the solution document (Parts A-C) from `docs/`; add an architecture diagram (README has the flow).

## Known limits
Token/cost metrics are not recorded (call budget only). Rate limit is in memory. No provider moderation endpoint. Hover menus replaced by a horizontal menu in the developer portal. Tests use a scripted model, so answer quality is unproven until step 1.

---
# Previous handoff (still valid)

Start here, then read `README.md` (overview) and `docs/DESIGN_v2_full.md` sections 18-26 (the design, with the deviations listed below). Run `pytest -q tests`: expect **161 passing**.

## 1. Where the project stands
| Part | Scope | Built | Proven by |
|---|---|---|---|
| 1 | Foundation: schemas, database, LLM client, 40-article knowledge base, vector index | Yes | 49 tests (retrieval finds all 40 articles in top 3) |
| 2 | Agent 1 (router, CRAG, verified answers, ticket flow with consent and confirmation), API, employee portal, sign-in, profile, email, thread summaries | Yes | part2, api, extras tests; portal driven against the live API |
| 3 | Agent 2 (web research), Agent 3 (sandbox validation), command policy, workers | Yes | part3 tests (30); worker CLI run with no key (fails cleanly) |
| 4 | Agent 4 (drafts, lint, duplicates), approval (publish, reject, edit), closed loop, admin API | Yes | part4 tests (20); the closed-loop test answers the original question from the new article |
| 5 | Developer portal, monitoring routes, recovery, retention, login rate limit, demo script, final docs | Yes | part5 tests (18); developer portal driven against the live API on every page |

**Tests: 161 passing** (`tests/`: foundation 49, part2, api, extras, part3 30, part4 20, part5 18). Lint clean (`pyflakes`).

## 2. Not validated live: do this before any real use
The build sandbox had **no LLM key, no web-search key and no Docker**. So:
- **Model quality is untested.** All model steps ran against `tests/fakes.py`, a scripted stand-in. That proves wiring, routing, and the safety rules, not answer quality. Tune on real data:
  - `CRAG_UPPER=0.7`, `CRAG_LOWER=0.3` (answer and refuse thresholds)
  - grader prompts in `app/prompts/graders/`
  - `DUP_THRESHOLD=0.85` (duplicate detection; the local demo embedder scores differently)
  - `MIN_ANSWER_CONFIDENCE=0.3` and `GRADE_TOP=5` in the code
- **Web research is untested live.** `app/tools/web.py` is written against Tavily's public API but has never been called. Without a key, gaps end `research_failed` with a clear note (verified).
- **Sandbox is untested live.** `DockerRunner` (no network, read-only root, all capabilities dropped, memory, CPU and process limits) is written but never run. Without Docker, `SimulatedRunner` executes nothing and no fix can be recorded as validated (verified).
- **Email over SMTP** is tested against a mocked client only.
- **Developer portal** was driven with Streamlit's test harness against the live API, not in a browser.

Live checklist, in order:
1. `LLM_PROVIDER` + key, `EMBEDDINGS_PROVIDER=openai` (or azure), then `python -m kb.seed --reset`
2. Run the 40 seeded questions through the employee chat. Expect a cited answer for each. Tune thresholds.
3. Run 5 held-out gaps (e.g. Docker licence, BitLocker, Okta, SAP, Zoom Rooms) through consent, research, validation and drafting. Check the drafts in the developer portal.
4. Install Docker, set `TAVILY_API_KEY`, run `python -m app.workers --loop 15`, and check that a real command runs in the sandbox and the label reads `validated in sandbox (docker)`.
5. `LANGSMITH_TRACING=true` and check that traces show the agent labels (`agent1`–`agent4`) and that emails and secrets are masked.

## 3. What Part 5 added
- **Monitoring** (developer role, `api/routes_admin.py`): `/admin/overview`, `/admin/agents` (calls, failures, p95, status colour), `/admin/queues`, `/admin/data/{table}` (JSON or CSV; six operational tables only), `/admin/metrics` (model latency and errors, CRAG verdicts, validation pass rate, draft lint pass rate, approval rate, median gap-to-published time), `/admin/traces/{ticket_id}` (one ticket across every stage), `/admin/knowledge`.
- **Controls**: `POST /admin/run/{stage}` runs one worker pass (demo control); `POST /admin/reindex` rebuilds the search index.
- **Recovery** (`app/recovery.py`): work claimed but not finished for 15 minutes returns to its queue, up to 3 tries, then is marked for manual work. Runs before every worker pass. Claim attempts are now counted for verified fixes too (migration added).
- **Retention** (`app/retention.py`): `python -m app.retention --days 30` removes old uploads, their vectors, their files and their rows. Test confirms the file itself is deleted.
- **Rate limit**: 5 failed sign-ins per email per 10 minutes, then 429 (in-memory; resets on restart).
- **Developer portal** (`ui/dev_app.py`, port 8502): sign-in restricted to the developer role; pages for Overview, Agents (with stage buttons), Performance, Traces, Data (with CSV download), Knowledge (with re-index), Approvals (checks, verified commands, approve, reject, edit).
- **Honest labelling**: model calls from Agents 2, 3 and 4 were logged as `agent1` before this part. Fixed. Monitoring depends on the agent label.

## 4. Deviations from the design (the design doc is not updated; this list is authoritative)
| Design said | Built | Why |
|---|---|---|
| Single `/ticket` endpoint | `/ticket/consent`, `/ticket/email`, `/ticket/confirm` | Explicit confirmation before creating anything |
| Incorrect verdict → offer ticket immediately | One rewrite first, then offer | Design sections 6.1 and 6.5 disagree; 6.5 chosen |
| Privileged request → offer ticket even if an answer exists | No answer shown; offer only | Never self-serve admin work |
| Grade every retrieved chunk | Top 5 only | Cost |
| Verdict from the model | Deterministic from thresholds | Reliability |
| Model-written refinement | Text must appear verbatim in the supplied passage | Stops invented text |
| Citations from the model | Kept only if they match supplied passages | Stops fabricated citations |
| Long-term user store (LangGraph Store) | `user_facts` table with allow-listed keys | Enough for OS and device |
| Docker or E2B sandbox | Docker runner written, untested; simulated fallback that never validates | No Docker in build sandbox |
| Publish re-indexes | Also writes a JSON sidecar so a reset rebuilds the index | A reset would otherwise drop approvals |
| Manager approves | Any developer approves | No separate manager role yet |
| Hover dropdown navigation | Horizontal menu | Streamlit has no hover menus without a custom component |
| Diff view on approval | Edited article shown; no diff | Not built |
| Token and cost metrics | Not recorded; the metrics response says so | `llm_audit` has no token counts yet |
| Admin dev token | Developer role on the signed-in user | One mechanism instead of two |

## 5. Known gaps (ordered by risk)
1. **Demo accounts** (`DEMO_USERS=true`, password `DEMO_PASSWORD`) must be turned off before any shared deployment. Set `AUTH_SECRET` too, or tokens reset on every restart.
2. **No token revocation.** A stolen token lasts until it expires (12 hours by default). Add a shorter TTL with refresh, or a revocation list.
3. **Rate limit is per process and in memory.** It does not survive a restart and does not cover `/chat`. Move it to the database or a gateway before scaling out.
4. **No CSRF or origin checks** on the API. The portals use bearer tokens, not cookies, so the risk is low, but check this in review.
5. **Token and cost metrics** need a counter in `app/llm.py` (usage from the provider response) written to `llm_audit`.
6. **Upload retention** runs only when `app.retention` is run. Schedule it daily (cron or Task Scheduler).
7. **Recovery** uses timestamps. Make sure the worker clock and database clock agree, and check that stale-row recovery does not race a slow but healthy worker (raise `STALE_MINUTES` if the sandbox runs take longer).
8. **Thread summaries** are passed to the triage and answer steps as data but not yet tested against a real model for usefulness.
9. **Profile facts** are typed by the user. They are not verified against the directory.
10. **Demo seed data** (in `tests/` and the demo script) uses fake ticket numbers. Never load it into production.

## 6. Optional improvements (not required for the demo)
- Diff view and an edit history on drafts
- Hover navigation in the developer portal (custom component)
- Separate manager approval role, with two approvals for high-risk fixes
- LangSmith deep links on the traces page (currently a project name and filter)
- A background scheduler for the worker and retention (currently CLI or cron)
- Postgres in place of SQLite for multiple workers (the claim queries are written so this is a small change)

## 7. Gotchas
- LangGraph node names must not equal state keys (the graph fails to compile). Agent 1 nodes end in `_step` or are verbs.
- Test modules must clear their own tables (the session-level reset runs once). See `tests/test_part3.py`, `test_part4.py` and `test_part5.py`.
- `Settings` is a frozen dataclass, so tests cannot patch it. Pass thresholds as arguments.
- `run_once` runs recovery, research, validation and documentation in that order. Tests of it need a scripted response for every stage.
- `init_db` runs additive migrations (`MIGRATIONS` in `app/db.py`). Add new columns there, not only to the DDL.
- Approved articles live in `kb/published/` (set `PUBLISHED_DIR` to move them). Tests use a temporary folder. Don't commit files you publish during testing.
- Re-run `python -m kb.seed --reset` after changing `EMBEDDINGS_PROVIDER`.
- The worker processes claim rows atomically, but two worker processes on SQLite may contend on the write lock. Run one worker process until Postgres is in place.

## 8. How to run
```bash
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env               # AUTH_SECRET, LLM key, TAVILY_API_KEY, SMTP_*, DUP_THRESHOLD
python -m scripts.init_db && python -m kb.seed --reset
uvicorn api.main:app --port 8000
streamlit run ui/user_app.py --server.port 8501      # asha@corp.example / DEMO_PASSWORD
streamlit run ui/dev_app.py --server.port 8502       # dev@corp.example / DEMO_PASSWORD
python -m app.workers --loop 15                      # stages 2, 3 and 4
python -m app.retention --days 30
pytest -q tests                                      # 161 tests, temporary storage, data/ untouched
```
Demo script: `docs/DEMO.md`.
