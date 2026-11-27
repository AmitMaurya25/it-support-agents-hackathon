# IT Support Multi-Agent System

An internal IT help assistant. Employees ask questions in a chat. Answers come only from the knowledge base, with citations. When the knowledge base has no answer, the system offers a ticket (with the employee's consent). It then researches the web, tests candidate fixes in a sandbox, drafts a knowledge-base article, and waits for a developer's approval before publishing.

Full design: `docs/DESIGN_v2_full.md` (sections 18-26 override earlier sections). Handover for the current state: `HANDOFF.md`. Demo script: `docs/DEMO.md`.

## Run everything with ONE command
```
Windows (PowerShell or double-click):   .\run.bat
macOS / Linux:                          ./run.sh
Any OS:                                 python launcher.py
```
It creates the virtual environment, installs dependencies, creates `.env` (asks once for the OpenAI key, hidden input, saved only in the git-ignored `.env`), prepares the database, seeds the 40 articles, checks the model, then starts the API (8000), employee portal (8501), developer portal (8502) and the background worker for Agents 2-4. Ctrl+C stops everything.
Employee `asha@corp.example` / developer `dev@corp.example`, password `demo-pass-123` (demo accounts only).
Flags: `--check` (preflight only), `--no-browser`, `--no-worker`, `--reseed`, `--skip-llm-check`.
Live check with your key: `python scripts/validate_live.py` (the 20 queries in `docs/DEMO_QUERIES.md`), add `--kb40` for the 40 seeded questions, `--full-loop` to run the pipeline. Safety evidence: `python scripts/run_safety_tests.py` writes `docs/SAFETY_TESTS.md`.
Optional Foundry-style entry point (port 8088): `pip install -r requirements-foundry.txt` then `python main.py` or `azd ai agent run` (see `azure.yaml`). Model: `OPENAI_MODEL=gpt-4.1-mini`.

## Status
| Part | Scope | State |
|---|---|---|
| 1 | Foundation, knowledge base (40 articles), LLM client, schemas, database | Done |
| 2 | Agent 1 (router, CRAG, ticket flow), API, employee portal, sign-in, profile, email, summaries | Done |
| 3 | Agent 2 (web research), Agent 3 (sandbox validation), command policy, workers | Done in code and tests. Not validated live |
| 4 | Agent 4 (drafts, lint, duplicates), approval (publish, reject, edit), closed loop | Done (API) |
| 5 | Developer portal, monitoring, recovery, retention, rate limiting, demo | Done in code and tests. Live validation pending |

Tests: `pytest -q tests` (166 passing, isolated temporary storage).

**Not validated live:** this build had no LLM key, no web-search key and no Docker. Every model step is tested with a scripted fake, so wiring and safety rules are tested but answer quality is not. Thresholds (`CRAG_UPPER`, `CRAG_LOWER`, `DUP_THRESHOLD`) need tuning on real data. See `HANDOFF.md` section 2.

## Architecture
```
Employee portal (8501)      Developer portal (8502)
        │  bearer token             │  bearer token, role dev
        ▼                           ▼
   FastAPI (8000)  ── chat, tickets, uploads, threads, profile
        │             /admin/* (developer role only)
        ▼
 Agent 1: router → CRAG (retrieve, grade, refine, verify) → answer
        │  offer ticket → consent → email → confirm (LangGraph interrupts)
        ▼
 tickets + knowledge_gaps (queue)
        ▼  workers (python -m app.workers --loop 15)
 Agent 2 web research → research_findings (queue)
        ▼
 Agent 3 sandbox validation → verified_fixes (queue)
        ▼
 Agent 4 draft + lint + duplicates → kb_drafts (pending_review)
        ▼  developer approves
 kb/published + search index (closes the loop)
```
Storage: SQLite (`data/app.db`), Chroma vector index (`data/chroma`), LangGraph checkpoints (`data/checkpoints.db`), uploads (`data/uploads`), approved articles (`kb/published`).

## Layout
```
api/            main.py (user routes), routes_admin.py (developer routes), deps.py (identity, roles)
app/agents/     agent1_crag, agent2_research, agent3_sandbox, agent4_docs, router, general, common
app/tools/      directory, tickets, email (demo or SMTP), notify, web (Tavily), kb (publishing)
app/sandbox/    runner.py (command policy, Docker runner, simulated runner)
app/memory/     threads (messages, summaries), facts (profile)
app/auth.py     password hashing, signed tokens, demo users
app/recovery.py stuck-work recovery     app/retention.py upload retention
app/workers.py  stage workers           app/prompts/  every agent and grader prompt
kb/             seed_qa.csv, articles, template, style guide, retired products, seed.py, published/
ui/             user_app.py (8501), dev_app.py (8502)
tests/          conftest, fakes, one module per part
docs/           DESIGN_v1_base.md, DESIGN_v2_full.md, DEMO.md
```

## Run
```bash
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                 # set AUTH_SECRET, LLM key, TAVILY_API_KEY, SMTP_* as needed
python -m scripts.init_db && python -m kb.seed --reset
uvicorn api.main:app --port 8000
streamlit run ui/user_app.py --server.port 8501
streamlit run ui/dev_app.py --server.port 8502
python -m app.workers --loop 15      # stages 2, 3 and 4 (needs keys and Docker for real results)
python -m app.retention --days 30    # remove uploads older than 30 days (schedule it daily)
pytest -q tests
```
Demo accounts (development only): `asha@corp.example` (employee) and `dev@corp.example` (developer), password `DEMO_PASSWORD`.

## Security
- Identity comes from a signed token. Every route except health and sign-in requires one. The body cannot name a user.
- Developer routes need the developer role. The data endpoint allows only six operational tables, so credentials are never exposed.
- Sign-in is rate limited (5 failed attempts per email per 10 minutes).
- Secrets typed into chat are scrubbed before storage, before the model sees them, and before tracing.
- Web and upload text is untrusted data, wrapped before any prompt.
- Tickets need consent and confirmation. Nothing is published without developer approval.
- The command policy blocks destructive, credential and redirection commands. Only read-only tools run in the sandbox, which has no network.

## Limitations
See `HANDOFF.md` section 6 for the full list. The main ones: no live validation yet; demo accounts must be disabled before any shared use; no token revocation; no token or cost tracking; hover menus are a horizontal menu; the approval screen shows the edited article but not a diff.
