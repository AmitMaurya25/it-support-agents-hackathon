# 5-minute demo script

Before the demo (once): `.env` has an LLM key, `TAVILY_API_KEY`, `AUTH_SECRET`, and Docker is running for real sandbox results. Without Docker the sandbox step reports "not run" and no fix is recorded, so say so openly if it happens.

```bash
python -m scripts.init_db && python -m kb.seed --reset
uvicorn api.main:app --port 8000
streamlit run ui/user_app.py --server.port 8501     # employee view
streamlit run ui/dev_app.py --server.port 8502      # IT team view
```

Accounts: `asha@corp.example` (employee) and `dev@corp.example` (IT team), password from `DEMO_PASSWORD`.

| Time | Show | Say | What to point at |
|---|---|---|---|
| 0:00 | Sign in as Asha, set "My details": Windows 11, Dell Latitude | "The assistant knows my device, so steps match my setup." | My details panel |
| 0:45 | Ask: "VPN connects but I can't open internal sites" | "Answered from the knowledge base, with citations." | Citation chip `KB0008 §2` |
| 1:30 | Ask: "Docker licence error on my laptop" | "Nothing in our knowledge base. It offers a ticket and asks first." | Consent card |
| 2:00 | Yes → email → review the ticket summary → Create | "Nothing is created until I confirm." | Summary card |
| 2:30 | Developer portal, Overview then Traces with the ticket ID | "One ticket, followed through the pipeline." | Timeline |
| 3:00 | Agents → Run research, then Run validation | "Web research, then a sandbox test. A fix counts only if the sandbox proves it." | Stage results; Sandbox label |
| 3:45 | Approvals: open the draft | "Lint and duplicate checks ran. Commands must match what ran in the sandbox." | Checks column, verified commands |
| 4:15 | Approve and publish | "Nothing reaches the knowledge base without a developer's approval." | Published as KB0041 |
| 4:30 | Back in the employee portal, ask the first question again | "Now answered from the new article, with its citation." | Citation `KB0041 §2` |

Known limitations to state honestly: the demo accounts and password are for demonstration only; traces show token counts as not recorded; the duplicate threshold was tuned for demo data only; there is no manager role separate from the developer role.
