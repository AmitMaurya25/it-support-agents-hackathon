"""Developer portal (port 8502): monitoring, runs and approvals for the IT team. Developer role only.
Run:  streamlit run ui/dev_app.py --server.port 8502      (needs the API on API_URL, default http://localhost:8000)
Read-only except: Run stage, Re-index, Approve, Reject and Edit draft. Top navigation is a horizontal menu
(the design's hover dropdowns are a Part 5 deviation, see HANDOFF)."""
import os

import pandas as pd
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://localhost:8000")
st.set_page_config(page_title="IT Assist · Developer", page_icon="🧭", layout="wide")

CSS = """
<style>
header[data-testid="stHeader"], footer, #MainMenu {visibility:hidden; height:0}
.stApp {background:#FAF9F5; color:#1F1E1D}
.block-container {max-width:1200px; padding-top:1rem}
.tile {background:#fff; border:0.5px solid #DDD9CB; border-radius:12px; padding:12px 14px; margin-bottom:8px}
.tile .n {font-family:Georgia,serif; font-size:26px} .tile .l {font-size:12px; color:#6B6A68}
.brand {font-family:Georgia,serif; font-size:20px; margin-bottom:4px}
.muted {color:#6B6A68; font-size:13px}
.dot {display:inline-block; width:9px; height:9px; border-radius:50%; margin-right:6px}
.green {background:#5B9A68} .amber {background:#D9A441} .red {background:#C0524A}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


# ---------- API ----------
def api(method, path, **kw):
    headers = {"Authorization": f"Bearer {st.session_state.token}"} if st.session_state.get("token") else {}
    try:
        r = requests.request(method, f"{API_URL}{path}", timeout=60, headers=headers, **kw)
    except requests.RequestException:
        return None, f"The API is not reachable at {API_URL}. Start it with: uvicorn api.main:app --port 8000"
    if r.status_code >= 400:
        try:
            return None, r.json().get("detail", f"Request failed ({r.status_code})")
        except ValueError:
            return None, f"Request failed ({r.status_code})"
    if "text/csv" in r.headers.get("content-type", ""):
        return r.content, None
    return r.json(), None


def show_error(err):
    st.error(err)


def dot(status):
    return f'<span class="dot {status}"></span>'


def tile(label, value):
    st.markdown(f'<div class="tile"><div class="n">{value}</div><div class="l">{label}</div></div>',
                unsafe_allow_html=True)


# ---------- sign in (developer role only) ----------
if not st.session_state.get("token"):
    st.markdown('<div class="brand">🧭 IT Assist · Developer</div>', unsafe_allow_html=True)
    st.text_input("Work email", key="dev_email")
    st.text_input("Password", key="dev_pw", type="password")
    if st.button("Sign in", type="primary"):
        res, err = api("post", "/auth/login", json={"email": st.session_state.dev_email,
                                                    "password": st.session_state.dev_pw})
        if err:
            show_error(err)
        elif res["user"]["role"] != "dev":
            show_error("This portal is for the IT team (developer role). Use the user portal instead.")
        else:
            st.session_state.token = res["token"]
            st.session_state.user = res["user"]
            st.rerun()
    st.stop()

top_l, top_r = st.columns([5, 1])
top_l.markdown(f'<div class="brand">🧭 IT Assist · Developer</div><div class="muted">Signed in as '
               f'{st.session_state.user["name"]}</div>', unsafe_allow_html=True)
if top_r.button("Sign out"):
    for k in ("token", "user"):
        st.session_state.pop(k, None)
    st.rerun()

PAGES = ["Overview", "Agents", "Performance", "Traces", "Data", "Knowledge", "Approvals"]
page = st.radio("Section", PAGES, horizontal=True, label_visibility="collapsed", key="page")


# ---------- pages ----------
def page_overview():
    data, err = api("get", "/admin/overview")
    if err:
        return show_error(err)
    c = st.columns(4)
    with c[0]:
        tile("Gaps waiting for research", data["queues"]["knowledge_gaps"])
    with c[1]:
        tile("Findings waiting for validation", data["queues"]["research_findings"])
    with c[2]:
        tile("Drafts waiting for review", data["queues"]["kb_drafts"])
    with c[3]:
        tile("Published articles", data["published_articles"])
    c = st.columns(3)
    c[0].markdown(f"**Today:** {data['today']['tickets']} ticket(s), {data['today']['fixes']} fix(es), "
                  f"{data['today']['drafts']} draft(s)")
    gaps = data["gaps_by_status"]
    if gaps:
        st.subheader("Knowledge gaps by status")
        st.bar_chart(pd.Series(gaps, name="gaps"))


def page_agents():
    rows, err = api("get", "/admin/agents")
    if err:
        return show_error(err)
    st.subheader("Agent health (last recorded model calls)")
    for r in rows:
        st.markdown(f"{dot(r['status'])}**{r['agent']}**  ·  {r['calls']} calls · {r['failures']} failed · "
                    f"p95 {r['p95_ms'] or '–'} ms · last {r['last_call'] or 'never'}", unsafe_allow_html=True)
    st.subheader("Run the next stage")
    st.caption("Runs one worker pass now. Use it for demos; production runs the worker CLI in a loop.")
    cols = st.columns(4)
    for col, stage in zip(cols, ["research", "validation", "documentation", "all"]):
        if col.button(f"Run {stage}", key=f"run_{stage}"):
            res, err = api("post", f"/admin/run/{stage}")
            st.json(res) if res else show_error(err)
    st.subheader("Queues")
    q, _ = api("get", "/admin/queues")
    if q:
        st.json(q)


def page_performance():
    m, err = api("get", "/admin/metrics")
    if err:
        return show_error(err)
    llm = m["llm"]
    c = st.columns(4)
    with c[0]:
        tile("Model calls", llm["calls"])
    with c[1]:
        tile("Error rate", f"{(llm['error_rate'] or 0) * 100:.1f}%")
    with c[2]:
        tile("p50 latency (ms)", llm["p50_ms"] or "–")
    with c[3]:
        tile("p95 latency (ms)", llm["p95_ms"] or "–")
    c = st.columns(4)
    with c[0]:
        tile("Validation pass rate", m["validation_pass_rate"] if m["validation_pass_rate"] is not None else "–")
    with c[1]:
        tile("Draft lint pass rate", m["draft_lint_pass_rate"] if m["draft_lint_pass_rate"] is not None else "–")
    with c[2]:
        tile("Approval rate", m["approval_rate"] if m["approval_rate"] is not None else "–")
    with c[3]:
        tile("Median gap → published (min)", m["median_gap_to_published_min"] or "–")
    if m["crag_verdicts"]:
        st.subheader("CRAG verdicts on gaps")
        st.bar_chart(pd.Series(m["crag_verdicts"], name="gaps"))
    st.caption(m["note"])


def page_traces():
    tid = st.text_input("Ticket ID", placeholder="INC1234567", key="trace_id")
    if not tid:
        return st.info("Enter a ticket ID to follow it through every stage.")
    t, err = api("get", f"/admin/traces/{tid.strip()}")
    if err:
        return show_error(err)
    st.subheader("Timeline")
    st.dataframe(pd.DataFrame(t["timeline"]), hide_index=True, width="stretch")
    for key in ["tickets", "gaps", "findings", "fixes", "drafts", "notifications"]:
        with st.expander(f"{key} ({len(t[key])})"):
            st.json(t[key])
    st.caption(f"LangSmith project: {t['langsmith']['project']}. {t['langsmith']['note']}")


TABLES = ["knowledge_gaps", "research_findings", "verified_fixes", "kb_drafts", "tickets", "notifications"]


def page_data():
    table = st.selectbox("Table", TABLES, key="data_table")
    limit = st.number_input("Rows", min_value=10, max_value=5000, value=200, step=50)
    rows, err = api("get", f"/admin/data/{table}", params={"limit": int(limit)})
    if err:
        return show_error(err)
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    csv, err = api("get", f"/admin/data/{table}", params={"limit": int(limit), "format": "csv"})
    if csv:
        st.download_button("Download CSV", data=csv, file_name=f"{table}.csv", mime="text/csv")


def page_knowledge():
    k, err = api("get", "/admin/knowledge")
    if err:
        return show_error(err)
    c = st.columns(2)
    with c[0]:
        tile("Seeded articles", k["seeded_articles"])
    with c[1]:
        tile("Approved articles", len(k["published"]))
    if k["published"]:
        st.subheader("Approved articles")
        st.dataframe(pd.DataFrame(k["published"]), hide_index=True, width="stretch")
    st.subheader("Re-index")
    st.caption("Rebuilds the search index from the seeded Q&A and approved articles.")
    if st.checkbox("I understand this rebuilds the search index", key="reindex_ok") and st.button("Re-index now"):
        res, err = api("post", "/admin/reindex")
        st.success(f"Re-indexed {res['seeded_rows']} seeded articles plus approved articles.") if res else show_error(err)


def page_approvals():
    status = st.selectbox("Show", ["pending_review", "needs_review", "published", "rejected"], key="draft_status")
    drafts, err = api("get", "/admin/drafts", params={"status": status})
    if err:
        return show_error(err)
    if not drafts:
        return st.info(f"No drafts with status {status}.")
    labels = {f"{d['article_id']} · {d['title'][:70]} · {d['ticket_id']}": d["article_id"] for d in drafts}
    choice = st.selectbox("Draft", list(labels), key="draft_choice")
    aid = labels[choice]
    d, err = api("get", f"/admin/drafts/{aid}")
    if err:
        return show_error(err)
    left, right = st.columns([3, 2])
    with left:
        st.subheader("Proposed article")
        st.markdown(d["markdown"].replace("KB-DRAFT", "draft"))
    with right:
        st.subheader("Checks")
        if d["lint_issues"]:
            for issue in d["lint_issues"]:
                st.warning(issue)
        else:
            st.success("Lint passed")
        if d["duplicate_of"]:
            st.warning(f"Possible duplicate of {d['duplicate_of']['kb_id']} (score {d['duplicate_of']['score']})")
        st.markdown("**Verified commands (the only ones this article may contain):**")
        for c_ in d["verified_commands"] or ["(none)"]:
            st.code(c_)
        st.markdown(f"**Validation:** {d['validation_label']}")
        st.markdown("**Sources:** " + (", ".join(d["source_urls"]) or "none"))
    if d["status"] in ("pending_review", "needs_review"):
        b = st.columns(2)
        if b[0].button("Approve and publish", type="primary", key=f"ap_{aid}"):
            res, err = api("post", f"/admin/drafts/{aid}/approve")
            st.success(f"Published as {res['kb_id']}.") if res else show_error(err)
        with st.expander("Edit before deciding"):
            a = d["article"]
            title = st.text_input("Title", a["title"], key=f"t_{aid}")
            verification = st.text_input("Verification", a["verification"], key=f"v_{aid}")
            steps = st.text_area("Resolution steps (one per line)", "\n".join(a["resolution_steps"]), key=f"s_{aid}")
            symptoms = st.text_area("Symptoms (one per line)", "\n".join(a["symptoms"]), key=f"sy_{aid}")
            escalate = st.text_area("Escalate if (one per line)", "\n".join(a["escalate_if"]), key=f"e_{aid}")
            if st.button("Save edits", key=f"save_{aid}"):
                body = {"title": title, "verification": verification,
                        "resolution_steps": [x for x in steps.splitlines() if x.strip()],
                        "symptoms": [x for x in symptoms.splitlines() if x.strip()],
                        "escalate_if": [x for x in escalate.splitlines() if x.strip()]}
                res, err = api("post", f"/admin/drafts/{aid}/edit", json=body)
                if res:
                    st.info(f"Saved. Status now {res['status']}.")
                    if res["lint_issues"]:
                        st.warning("; ".join(res["lint_issues"]))
                else:
                    show_error(err)
        reason = st.text_input("Reason if rejecting (at least 3 characters)", key=f"r_{aid}")
        if b[1].button("Reject", key=f"rj_{aid}"):
            res, err = api("post", f"/admin/drafts/{aid}/reject", json={"reason": reason})
            st.info("Rejected.") if res else show_error(err)


{"Overview": page_overview, "Agents": page_agents, "Performance": page_performance, "Traces": page_traces,
 "Data": page_data, "Knowledge": page_knowledge, "Approvals": page_approvals}[page]()
