# 🛠️ IT Support Multi-Agent System

> **Citation-backed internal IT helpdesk powered by Corrective RAG (CRAG), Human-in-the-Loop (HITL) ticket escalation, and an autonomous self-healing Knowledge Base pipeline.**

[![Python](https://img.shields.io/badge/Python-3.11%2B-blue?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Agent_Orchestration-1C3C3C)](https://github.com/langchain-ai/langgraph)
[![Streamlit](https://img.shields.io/badge/Streamlit-FF4B4B?logo=streamlit&logoColor=white)](https://streamlit.io/)
[![Tests](https://img.shields.io/badge/Tests-166_Passing-brightgreen)](#testing--validation)

An internal AI-powered IT support assistant where employees ask troubleshooting questions in natural language. Answers are generated **strictly from a verified Knowledge Base (KB)** with inline citations. When the KB does not contain an answer, the assistant obtains explicit employee consent to open a support ticket—triggering an autonomous background pipeline that researches fixes on the web, validates candidate solutions inside an air-gapped Docker sandbox, drafts a new KB article, and queues it for developer approval to close the knowledge loop.

---

## 📑 Table of Contents

* [Key Features](#-key-features)
* [System Architecture](#-system-architecture)
* [Quick Start (One-Command Launch)](#-quick-start-one-command-launch)
* [Manual Installation & Setup](#-manual-installation--setup)
* [Multi-Agent Pipeline & Implementation Status](#-multi-agent-pipeline--implementation-status)
* [Repository Structure](#-repository-structure)
* [Testing & Validation](#-testing--validation)
* [Security & Guardrails](#-security--guardrails)
* [Azure AI Foundry Deployment](#-azure-ai-foundry-deployment)
* [Current Limitations & Roadmap](#-current-limitations--roadmap)
* [Documentation](#-documentation)

---

## ✨ Key Features

* **Grounded Corrective RAG (CRAG):** Retrieves, grades, refines, and verifies KB chunks before answering—preventing hallucinations and ensuring every response includes verifiable citations.
* **Human-in-the-Loop (HITL) Escalation:** Uses LangGraph interrupts to request explicit employee consent, verify email details, and confirm before logging a support ticket.
* **Autonomous Self-Healing KB:** Background workers automatically research unresolved tickets, test fixes in a network-isolated sandbox, lint and deduplicate generated drafts, and surface them in a developer review portal.
* **Dual Role-Based Portals:** Dedicated Streamlit interfaces for employees (`:8501`) and developers (`:8502`), backed by a FastAPI server (`:8000`) with signed bearer token authentication.
* **Zero-Config Local Launcher:** Single-command bootstrap script (`launcher.py`) that configures environments, secrets, databases, seed articles, and background workers automatically.

---

## 🏗️ System Architecture

```mermaid
flowchart TB
    subgraph Portals["Frontend Portals"]
        EP["Employee Portal (:8501)<br/>Bearer Token"]
        DP["Developer Portal (:8502)<br/>Bearer Token (Role: dev)"]
    end

    API["FastAPI Backend (:8000)<br/>Chat, Tickets, Uploads, Threads, Profile<br/>/admin/* (Developer Only)"]

    subgraph Foreground["Real-Time Agent Flow"]
        A1["Agent 1: Router & CRAG<br/>Retrieve ➔ Grade ➔ Refine ➔ Verify"]
        HITL{"KB Miss?<br/>HITL Ticket Flow"}
        ANS["Cited KB Answer"]
    end

    Q[("SQLite Queue<br/>tickets + knowledge_gaps")]

    subgraph Background["Background Workers (python -m app.workers --loop 15)"]
        A2["Agent 2: Research<br/>Tavily Web Search ➔ research_findings"]
        A3["Agent 3: Sandbox<br/>Air-Gapped Docker Test ➔ verified_fixes"]
        A4["Agent 4: Docs<br/>Draft + Lint + Dedup ➔ kb_drafts (pending_review)"]
    end

    PUB[("kb/published + Chroma Vector Index<br/>Closes Knowledge Loop")]

    EP --> API
    DP --> API
    API --> A1
    A1 -->|Found| ANS
    A1 -->|No Match| HITL
    HITL -->|Consent & Confirm| Q
    Q --> A2 --> A3 --> A4
    A4 -->|Developer Approves| PUB
    PUB -.->|Re-indexed| A1
```

### Persistence & Storage

| Store | Path | Purpose |
| :--- | :--- | :--- |
| **SQLite Database** | `data/app.db` | Users, tickets, knowledge gaps, research findings, drafts, audit logs |
| **ChromaDB** | `data/chroma` | Vector embeddings for semantic KB retrieval and duplicate detection |
| **LangGraph Checkpoints** | `data/checkpoints.db` | Persistent state for multi-turn chat and HITL ticket confirmation interrupts |
| **File Uploads** | `data/uploads` | User-uploaded diagnostic logs/screenshots (subject to retention cleanup) |
| **Published Articles** | `kb/published` | Approved Markdown articles indexed back into the live KB |

---

## ⚡ Quick Start (One-Command Launch)

Boot the entire stack with a single command. The launcher creates `.venv`, installs dependencies, prompts once for your `OPENAI_API_KEY` (stored locally in git-ignored `.env`), initializes the database, seeds 40 KB articles, verifies model connectivity, and starts all services:

```bash
# Windows (PowerShell or double-click)
.\run.bat

# macOS / Linux
./run.sh

# Any OS
python launcher.py
```

*Press `Ctrl+C` in the terminal to gracefully stop all services.*

### Default Endpoints & Demo Accounts

* **FastAPI Backend:** `http://localhost:8000` (API docs at `/docs`)
* **Employee Portal:** `http://localhost:8501`
* **Developer Portal:** `http://localhost:8502`
* **Demo Credentials** *(Development only)*:
  * **Employee:** `asha@corp.example`
  * **Developer:** `dev@corp.example`
  * **Password:** `demo-pass-123`

### Launcher CLI Flags

| Flag | Description |
| :--- | :--- |
| `--check` | Run environment and dependency preflight checks only |
| `--no-browser` | Start services without automatically opening browser tabs |
| `--no-worker` | Start API and UI portals without background queue workers (Agents 2–4) |
| `--reseed` | Reset and re-seed the 40 baseline Knowledge Base articles |
| `--skip-llm-check` | Skip the startup OpenAI model ping check |

---

## 🛠️ Manual Installation & Setup

If you prefer running each service individually or configuring custom environment variables:

```bash
# 1. Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate          # On Windows: .venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment variables
cp .env.example .env               # Edit AUTH_SECRET, OPENAI_API_KEY, TAVILY_API_KEY, SMTP_*

# 4. Initialize SQLite database and seed the 40 baseline KB articles
python -m scripts.init_db
python -m kb.seed --reset

# 5. Start individual services in separate terminals
uvicorn api.main:app --port 8000
streamlit run ui/user_app.py --server.port 8501
streamlit run ui/dev_app.py --server.port 8502
python -m app.workers --loop 15    # Background pipeline for Agents 2–4
```

### Key Environment Variables (`.env`)

* `OPENAI_API_KEY` — API key for LLM inference (`OPENAI_MODEL=gpt-4.1-mini` by default).
* `TAVILY_API_KEY` — API key for Agent 2 web search (falls back to mock/offline mode if unset).
* `AUTH_SECRET` — Cryptographic secret used to sign bearer tokens.
* `DEMO_PASSWORD` — Password for built-in demo accounts (`demo-pass-123`).
* `SMTP_*` — Optional SMTP server settings for outbound ticket email notifications.

---

## 📊 Multi-Agent Pipeline & Implementation Status

| Part | Component Scope | Status |
| :--- | :--- | :--- |
| **1. Foundation** | 40 seeded KB articles, LLM client (`gpt-4.1-mini`), schemas, SQLite & ChromaDB | ✅ Complete |
| **2. Agent 1 & UI** | Query router, CRAG pipeline, HITL ticket flow, FastAPI, Employee Portal, auth | ✅ Complete |
| **3. Autonomous R&D** | Agent 2 (Tavily web research), Agent 3 (Docker sandbox), command allowlist policy | ⚠️ Coded & Tested *(Live keys pending)* |
| **4. Knowledge Loop** | Agent 4 (article drafting, style linting, deduplication), approval/publish API | ✅ Complete (API) |
| **5. Ops & Admin** | Developer Portal, stuck-work recovery, upload retention jobs, rate limiting | ⚠️ Coded & Tested *(Live keys pending)* |

> **Note on Live Validation:** All 166 unit and integration tests pass using isolated temporary storage and scripted LLM/sandbox fakes. Live end-to-end validation with production OpenAI/Tavily keys and Docker—along with tuning `CRAG_UPPER`, `CRAG_LOWER`, and `DUP_THRESHOLD`—is detailed in `HANDOFF.md` (§2).

---

## 📂 Repository Structure

```text
├── api/
│   ├── main.py             # Employee-facing routes (chat, tickets, uploads, threads, profile)
│   ├── routes_admin.py     # Developer-only /admin/* routes (draft review, queue ops, tables)
│   └── deps.py             # Token authentication and role-based access dependencies
├── app/
│   ├── agents/             # agent1_crag, agent2_research, agent3_sandbox, agent4_docs, router
│   ├── memory/             # Thread message history, rolling summaries, user profile facts
│   ├── prompts/            # Prompt templates for all agents and relevance graders
│   ├── sandbox/            # Command policy enforcement, Docker runner, simulated runner
│   ├── tools/              # Directory lookup, tickets, Tavily web search, SMTP/demo email, KB publisher
│   ├── auth.py             # Password hashing, signed tokens, demo user management
│   ├── recovery.py         # Automatic recovery for stalled background worker tasks
│   ├── retention.py        # Scheduled cleanup for expired user uploads
│   └── workers.py          # Queue polling loop orchestrating Agents 2, 3, and 4
├── docs/
│   ├── DESIGN_v1_base.md   # Initial architecture specification
│   ├── DESIGN_v2_full.md   # Full system design (Sections 18–26 override earlier sections)
│   ├── DEMO.md             # Guided end-to-end demonstration script
│   └── DEMO_QUERIES.md     # 20 curated evaluation queries
├── kb/
│   ├── seed_qa.csv         # 40 baseline Q&A pairs for seeding
│   ├── articles/           # Source Markdown articles
│   ├── published/          # Approved articles generated by Agent 4
│   └── seed.py             # Vector & SQLite seeding utility
├── scripts/
│   ├── init_db.py          # Database schema initialization
│   ├── validate_live.py    # Live end-to-end query validation runner
│   └── run_safety_tests.py # Automated security & guardrail audit runner
├── tests/                  # 166 unit and integration tests with scripted fakes
├── ui/
│   ├── user_app.py         # Employee chat & ticket portal (Port 8501)
│   └── dev_app.py          # Developer KB review & operations portal (Port 8502)
├── launcher.py             # Cross-platform one-command orchestrator
├── run.bat / run.sh        # OS-specific wrapper scripts
└── azure.yaml / main.py    # Optional Azure AI Foundry entry point (Port 8088)
```

---

## 🧪 Testing & Validation

```bash
# Run the full automated test suite (166 tests, isolated temp storage)
pytest -q tests

# Run live validation against the 20 demo queries (requires API keys)
python scripts/validate_live.py

# Run live validation against all 40 seeded KB questions or full pipeline loop
python scripts/validate_live.py --kb40
python scripts/validate_live.py --full-loop

# Execute safety & prompt-injection test suite (generates docs/SAFETY_TESTS.md)
python scripts/run_safety_tests.py

# Purge uploaded files older than 30 days (recommended as a daily cron/scheduled task)
python -m app.retention --days 30
```

---

## 🔒 Security & Guardrails

* **Zero-Trust Identity:** Every route (except health checks and sign-in) requires a cryptographically signed bearer token. Request payloads cannot spoof user IDs.
* **Strict Table Isolation:** Developer inspection endpoints expose only six operational tables, ensuring user password hashes and secrets are never accessible via API.
* **Brute-Force Protection:** Sign-in is rate-limited to **5 failed attempts per email per 10 minutes**.
* **PII & Secret Scrubbing:** API keys, passwords, and sensitive tokens typed into chat are redacted before database storage, LLM inference, or telemetry tracing.
* **Prompt Injection Defense:** External web pages (Tavily) and user-uploaded documents are wrapped in untrusted-data delimiters before entering any prompt.
* **Air-Gapped Sandbox Execution:** Agent 3 validates fixes inside a network-disabled container governed by a strict command allowlist that blocks destructive commands, privilege escalation, credential access, and shell redirection.
* **Mandatory Human Checkpoints:** Tickets are never filed without explicit employee consent, and KB articles are never published without developer sign-off.

---

## ☁️ Azure AI Foundry Deployment

An optional Foundry-compatible entry point is included on port `8088`:

```bash
pip install -r requirements-foundry.txt
python main.py
# Or deploy/run via Azure Developer CLI:
azd ai agent run
```

See `azure.yaml` for service configuration details.

---

## 📌 Current Limitations & Roadmap

Full details are documented in `HANDOFF.md` (§6):

1. **Live Calibration:** End-to-end execution has been verified with scripted fakes; live LLM/Tavily keys and Docker are needed to calibrate `CRAG_UPPER`, `CRAG_LOWER`, and `DUP_THRESHOLD`.
2. **Demo Accounts:** Built-in demo credentials (`asha@corp.example`, `dev@corp.example`) must be disabled prior to shared or production deployment.
3. **Token Lifecycle:** Token revocation/blocklisting and per-request LLM token/cost accounting are not yet implemented.
4. **UI Enhancements:** Navigation hover menus currently render as a horizontal bar, and the developer draft approval screen displays the edited article without a side-by-side diff view.

---

## 📖 Documentation

* **Full System Design:** [`docs/DESIGN_v2_full.md`](docs/DESIGN_v2_full.md) *(Sections 18–26 override earlier sections)*
* **Project Handover & Status:** [`HANDOFF.md`](HANDOFF.md)
* **Demo Walkthrough:** [`docs/DEMO.md`](docs/DEMO.md)
* **Sample Evaluation Queries:** [`docs/DEMO_QUERIES.md`](docs/DEMO_QUERIES.md)