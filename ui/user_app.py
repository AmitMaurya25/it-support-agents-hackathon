"""User portal (port 8501): chat only, multi-thread, document upload.
Run:  streamlit run user_app.py --server.port 8501      (needs streamlit>=1.43)
Backend: set API_URL (default http://localhost:8000). If the API is not running, a demo responder is used.
Ticket steps: /ticket/consent -> /ticket/email -> /ticket/confirm (nothing is created before the final confirm).
"""
import os
import re
import uuid
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://localhost:8000")
DEMO_USER = {"user_id": "u123", "name": "Asha K.", "email": "asha@corp.example", "role": "user"}
FILE_TYPES = ["pdf", "docx", "txt", "md", "csv", "png", "jpg", "jpeg"]

st.set_page_config(page_title="IT Assist", page_icon="🛠️", layout="wide", initial_sidebar_state="expanded")

CSS = """
<style>
header[data-testid="stHeader"], footer, #MainMenu {visibility:hidden; height:0}
.stApp {background:#FAF9F5; color:#1F1E1D}
.block-container {max-width:820px; padding-top:1.2rem; padding-bottom:6rem}
section[data-testid="stSidebar"] {background:#F3F1E8; border-right:0.5px solid #E8E6DC}
section[data-testid="stSidebar"] .stButton>button {width:100%; text-align:left; justify-content:flex-start; background:transparent;
  border:none; color:#4A4945; border-radius:8px; padding:6px 10px; font-weight:400}
section[data-testid="stSidebar"] .stButton>button:hover {background:#E6E2D3; color:#1F1E1D}
section[data-testid="stSidebar"] .stButton>button[kind="primary"] {background:#E6E2D3; color:#1F1E1D}
.brand {font-family:Georgia,'Times New Roman',serif; font-size:20px; display:flex; align-items:center; gap:8px; margin-bottom:10px}
.brand span {width:24px; height:24px; border-radius:6px; background:#C96442; color:#fff; display:inline-flex; align-items:center; justify-content:center; font-size:14px}
.small-label {font-size:11px; color:#8A887F; margin:12px 0 4px}
.userchip {display:flex; align-items:center; gap:8px; padding-top:10px; border-top:0.5px solid #DDD9CB; margin-top:18px}
.userchip b {width:28px; height:28px; border-radius:50%; background:#C96442; color:#fff; display:inline-flex; align-items:center; justify-content:center; font-size:11px; font-weight:400}
.topbar {display:flex; justify-content:space-between; padding:6px 2px 10px; border-bottom:0.5px solid #E8E6DC; margin-bottom:12px; font-size:14px}
.topbar .muted {color:#6B6A68}
.hello {font-family:Georgia,'Times New Roman',serif; font-size:30px; text-align:center; margin:90px 0 6px}
.sub {text-align:center; color:#6B6A68; margin-bottom:40px}
div[data-testid="stChatMessage"] {background:transparent; padding:4px 0}
div[data-testid="stChatMessage"][class*="user"] {flex-direction:row-reverse}
div[data-testid="stChatMessageContent"] p, div[data-testid="stChatMessageContent"] li {font-size:15px; line-height:1.6}
.msg-assistant p, .msg-assistant li {font-family:Georgia,'Times New Roman',serif; font-size:15.5px}
.bubble {background:#EFEBDD; border-radius:14px; padding:9px 14px; display:inline-block}
.chip {display:inline-block; font-size:11.5px; background:#F5E6DF; color:#8F3F22; border-radius:6px; padding:2px 8px; margin:6px 4px 0 0}
.card {background:#fff; border:0.5px solid #DDD9CB; border-radius:12px; padding:12px 14px; margin:8px 0}
.stButton>button[kind="primary"] {background:#1F1E1D; color:#fff; border:none; border-radius:8px}
.stButton>button[kind="secondary"] {background:#fff; border:0.5px solid #CFCBBC; border-radius:8px; color:#1F1E1D}
div[data-testid="stChatInput"] {border-radius:16px; border:0.5px solid #DDD9CB; background:#fff}
div[data-testid="stChatInput"] button {background:#C96442; color:#fff; border-radius:8px}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


# ---------- state ----------
OFFLINE = "offline"
PENDING_FROM_ACTION = {"offer_ticket": "consent", "ask_email": "email", "confirm_ticket": "confirm"}


def new_thread():
    tid = uuid.uuid4().hex[:8]
    st.session_state.threads[tid] = {"title": "New chat", "messages": [], "docs": [], "pending": None,
                                     "draft": None, "last_query": ""}
    st.session_state.active = tid


def load_threads_from_api():
    """Restore this user's threads and messages from the API (newest first). Returns False if offline."""
    data, err = api_call("get", "/threads")
    if err or not data:
        return False
    for t in reversed(data):  # oldest first, so the newest ends up at the top of the sidebar
        msgs, _ = api_call("get", f"/threads/{t['thread_id']}/messages")
        st.session_state.threads[t["thread_id"]] = {
            "title": t["title"], "docs": [], "pending": None, "draft": None, "last_query": "",
            "messages": [{"role": m["role"], "content": m["content"], "citations": m.get("citations", [])}
                         for m in (msgs or [])]}
    st.session_state.active = data[0]["thread_id"]
    return True


# ---------- backend (API first, demo fallback) ----------
IT_WORDS = r"vpn|wifi|wi-fi|password|mfa|outlook|email|printer|print|laptop|software|install|teams|zoom|docker|bitlocker|okta|sap|network|login|account|monitor|bluetooth"
GAP_WORDS = r"docker|bitlocker|okta|sap|zoom rooms|wsl"


def api_call(method, path, **kw):
    """Returns (json, None) on success, (None, message) on a handled error, (None, OFFLINE) if unreachable.
    Sends the signed-in user's bearer token; the API decides who the user is from it."""
    headers = {"Authorization": f"Bearer {st.session_state.token}"} if st.session_state.get("token") else {}
    try:
        r = requests.request(method, f"{API_URL}{path}", timeout=60, headers=headers, **kw)
    except requests.RequestException:
        return None, OFFLINE
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", "Something went wrong.")
        except ValueError:
            detail = "Something went wrong."
        return None, str(detail)
    return r.json(), None


def demo_chat(text):
    low = text.lower()
    if re.search(GAP_WORDS, low):
        return {"answer": "I couldn't find this in the knowledge base. Want me to raise a ticket for the IT team?",
                "citations": [], "route": "it_kb", "action": "offer_ticket"}
    if "vpn" in low:
        return {"answer": "Try these in order:\n\n1. Disconnect and reconnect the VPN.\n2. Run `ipconfig /flushdns` in Command Prompt.\n3. Open the site by its full name, not an IP address.",
                "citations": ["KB0008 §2"], "route": "it_kb", "action": None}
    if re.search(IT_WORDS, low):
        return {"answer": "Which device are you on, Windows or Mac? That changes the steps.", "citations": [],
                "route": "it_kb", "action": None}
    return {"answer": "Happy to help with that. I'm mainly an IT support assistant, so for anything about your devices or accounts just ask.",
            "citations": [], "route": "general", "action": None}


def ask(thread_id, text):
    res, err = api_call("post", "/chat", json={"thread_id": thread_id, "message": text})
    return res if res else demo_chat(text)


def upload(thread_id, f):
    """Returns a short status line for the chat, or None."""
    res, err = api_call("post", "/upload", data={"thread_id": thread_id},
                        files={"file": (f.name, f.getvalue())})
    if err == OFFLINE:
        return None
    if err:
        return f"I couldn't add {f.name}: {err}"
    line = f"Added {f.name} to this chat ({res['chunks']} section(s) indexed)."
    if res.get("redactions"):
        line += f" I removed {res['redactions']} password or secret(s) from it before indexing."
    return line


def login_gate():
    """Sign-in screen when the API is reachable. If the API is down, continue in demo mode as the demo user."""
    if st.session_state.get("user"):
        return
    _, err = api_call("get", "/health")
    if err == OFFLINE:
        st.session_state.user = DEMO_USER
        return
    st.markdown('<div class="hello">Sign in to IT Assist</div><div class="sub">Use your work email and password.</div>',
                unsafe_allow_html=True)
    st.text_input("Work email", key="login_email", placeholder="name@company.com")
    st.text_input("Password", key="login_pw", type="password")
    if st.button("Sign in", type="primary"):
        res, err = api_call("post", "/auth/login", json={"email": st.session_state.login_email,
                                                         "password": st.session_state.login_pw})
        if res:
            st.session_state.token = res["token"]
            st.session_state.user = res["user"]
            st.session_state.pop("login_pw", None)
            st.rerun()
        st.error(err or "Sign-in failed.")
    st.stop()


login_gate()
_u = st.session_state.user
USER = {**_u, "id": _u["user_id"], "initials": "".join(w[0] for w in _u["name"].split()[:2]).upper() or "U"}

# first load: restore threads from the API, else start one
if "threads" not in st.session_state:
    st.session_state.threads = {}
    st.session_state.search = ""
    if not load_threads_from_api():
        new_thread()

T = lambda: st.session_state.threads[st.session_state.active]


# ---------- callbacks ----------
def say(role, content, citations=None):
    T()["messages"].append({"role": role, "content": content, "citations": citations or []})


def apply_step(res):
    """Show a step's answer and set what the user must answer next (consent, email or confirm)."""
    say("assistant", res["answer"], res.get("citations"))
    T()["pending"] = PENDING_FROM_ACTION.get(res.get("action"))
    T()["draft"] = res.get("draft")


def consent(yes):
    tid = st.session_state.active
    res, err = api_call("post", "/ticket/consent", json={"thread_id": tid, "yes": yes})
    if err == OFFLINE:  # demo mode
        res = ({"answer": "Thanks. What email address should I send the ticket confirmation to?", "action": "ask_email"}
               if yes else {"answer": "No problem. I won't raise a ticket. Ask me anything else.", "action": None})
    elif err:
        res = {"answer": f"I couldn't do that: {err}", "action": None}
    apply_step(res)


def submit_email():
    email = st.session_state.get("email_in", "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        st.session_state.email_err = "Enter a valid email address."
        return
    st.session_state.email_err = ""
    tid = st.session_state.active
    res, err = api_call("post", "/ticket/email", json={"thread_id": tid, "user_email": email})
    if err == OFFLINE:  # demo mode: a draft the user can still review
        res = {"answer": "Please check the ticket details below. Shall I create it?", "action": "confirm_ticket",
               "draft": {"user_email": email, "category": "other", "priority": "P3",
                         "short_description": T()["last_query"][:90], "assignment_group": "Service-Desk-L1"}}
    elif err:
        res = {"answer": f"I couldn't do that: {err}", "action": None}
    apply_step(res)


def confirm_ticket(yes):
    tid = st.session_state.active
    res, err = api_call("post", "/ticket/confirm", json={"thread_id": tid, "confirm": yes})
    if err == OFFLINE:
        ticket = "INC" + str(uuid.uuid4().int)[:7]
        res = {"answer": f"Ticket **{ticket}** has been raised and the IT team has been alerted.", "action": None}
    elif err:
        res = {"answer": f"I couldn't do that: {err}", "action": None}
    apply_step(res)


# ---------- main ----------
th = T()

# ---------- sidebar ----------
with st.sidebar:
    st.markdown('<div class="brand"><span>⚙</span>IT Assist</div>', unsafe_allow_html=True)
    st.button("＋  New chat", on_click=new_thread, width="stretch")
    st.text_input("Search chats", key="search", label_visibility="collapsed", placeholder="Search chats")
    st.markdown('<div class="small-label">Recent</div>', unsafe_allow_html=True)
    q = st.session_state.search.lower()
    for tid, t in reversed(list(st.session_state.threads.items())):
        if q and q not in t["title"].lower():
            continue
        if st.button(t["title"], key=f"t_{tid}", type="primary" if tid == st.session_state.active else "secondary"):
            st.session_state.active = tid
            st.rerun()
    with st.expander("My details"):
        facts, _ = api_call("get", "/me/facts")
        facts = facts or {}
        os_in = st.text_input("Operating system", value=facts.get("os", ""), placeholder="e.g. Windows 11")
        dev_in = st.text_input("Device", value=facts.get("device", ""), placeholder="e.g. Dell Latitude 7440")
        if st.button("Save details"):
            res, err = api_call("put", "/me/facts", json={"os": os_in, "device": dev_in})
            st.toast("Saved." if res else (err or "Could not save."))
    st.markdown(f'<div class="userchip"><b>{USER["initials"]}</b>{USER["name"]}</div>', unsafe_allow_html=True)
    if st.session_state.get("token") and st.button("Sign out"):
        st.session_state.pop("token", None)
        st.session_state.pop("user", None)
        st.session_state.pop("threads", None)  # next sign-in reloads this user's threads
        st.session_state.pop("active", None)
        st.rerun()

st.markdown(f'<div class="topbar"><span>{th["title"]}</span><span class="muted">{len(th["docs"])} file(s) in this chat</span></div>',
            unsafe_allow_html=True)

if not th["messages"]:
    st.markdown('<div class="hello">How can I help with IT today?</div><div class="sub">Ask a question, or attach a log or screenshot.</div>',
                unsafe_allow_html=True)

for m in th["messages"]:
    with st.chat_message(m["role"], avatar="🧑" if m["role"] == "user" else "🛠️"):
        if m["role"] == "user":
            st.markdown(f'<span class="bubble">{m["content"]}</span>', unsafe_allow_html=True)
        else:
            st.markdown(f'<div class="msg-assistant">\n\n{m["content"]}\n\n</div>', unsafe_allow_html=True)
            if m["citations"]:
                st.markdown("".join(f'<span class="chip">{c}</span>' for c in m["citations"]), unsafe_allow_html=True)

if th["pending"] == "consent":
    c1, c2, _ = st.columns([1.3, 1, 3])
    c1.button("Yes, raise a ticket", type="primary", on_click=consent, args=(True,))
    c2.button("No thanks", on_click=consent, args=(False,))
elif th["pending"] == "email":
    st.markdown('<div class="card">Where should we send the confirmation?</div>', unsafe_allow_html=True)
    st.text_input("Email", key="email_in", placeholder="name@company.com", label_visibility="collapsed")
    st.button("Send ticket", type="primary", on_click=submit_email)
    if st.session_state.get("email_err"):
        st.error(st.session_state.email_err)
elif th["pending"] == "confirm" and th.get("draft"):
    d = th["draft"]
    st.markdown(f'<div class="card"><b>Ticket summary</b><br>Contact: {d.get("user_email", "")}<br>'
                f'Category: {d.get("category", "")} · Priority: {d.get("priority", "")}<br>'
                f'Issue: {d.get("short_description", "")}<br>Assigned to: {d.get("assignment_group", "")}</div>',
                unsafe_allow_html=True)
    c1, c2, _ = st.columns([1.3, 1, 3])
    c1.button("Create ticket", type="primary", on_click=confirm_ticket, args=(True,))
    c2.button("Cancel", on_click=confirm_ticket, args=(False,))

prompt = st.chat_input("Ask about IT, or just chat", accept_file="multiple", file_type=FILE_TYPES)
if prompt:
    text = prompt if isinstance(prompt, str) else (prompt.text or "")
    files = [] if isinstance(prompt, str) else (prompt.files or [])
    upload_notes = []
    for f in files:
        note = upload(st.session_state.active, f)
        th["docs"].append(f.name)
        if note:
            upload_notes.append(note)
    if text or files:
        shown = text or "(attached: " + ", ".join(f.name for f in files) + ")"
        say("user", shown)
        if th["title"] == "New chat":
            th["title"] = shown[:32]
        th["last_query"] = text
        if th["pending"]:  # typing instead of answering cancels the pending step, as the API does
            th["pending"] = None
        if text:
            apply_step(ask(st.session_state.active, text))
        else:
            say("assistant", " ".join(upload_notes) or "Got your file. What would you like to know about it?")
        st.rerun()
