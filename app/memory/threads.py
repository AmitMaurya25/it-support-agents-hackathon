"""Thread memory (design section 23): persisted chat, auto-title, rolling summary, per-thread ownership.
Graph state (short-term) lives in the LangGraph checkpointer; this module is the durable record and the
summary. Threads never leak across users: every read/write checks the owner."""
import json
from ..db import conn, now
from ..llm import call_json, load_prompt
from ..schemas import ThreadSummary

SUMMARY_EVERY = 12   # messages
KEEP_VERBATIM = 6
NEW_TITLE = "New chat"


class ForbiddenThread(PermissionError):
    pass


def ensure_thread(thread_id: str, user_id: str) -> dict:
    with conn() as c:
        row = c.execute("SELECT * FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
        if row is None:
            t = now()
            c.execute("INSERT INTO threads (thread_id, user_id, title, summary, status, created_at, updated_at) "
                      "VALUES (?, ?, ?, '', 'active', ?, ?)", (thread_id, user_id, NEW_TITLE, t, t))
            return {"thread_id": thread_id, "user_id": user_id, "title": NEW_TITLE, "summary": ""}
        if row["user_id"] != user_id:
            raise ForbiddenThread("thread belongs to another user")
        return dict(row)


def set_title_from_message(thread_id: str, text: str) -> None:
    title = " ".join(text.split())[:40] or NEW_TITLE
    with conn() as c:
        c.execute("UPDATE threads SET title=?, updated_at=? WHERE thread_id=? AND title=?",
                  (title, now(), thread_id, NEW_TITLE))


def save_message(thread_id: str, role: str, content: str, route: str | None = None,
                 citations: list[str] | None = None) -> None:
    with conn() as c:
        c.execute("INSERT INTO messages (thread_id, role, content, route, citations_json, ts) VALUES (?,?,?,?,?,?)",
                  (thread_id, role, content, route, json.dumps(citations or []), now()))
        c.execute("UPDATE threads SET updated_at=? WHERE thread_id=?", (now(), thread_id))


def list_messages(thread_id: str) -> list[dict]:
    with conn() as c:
        rows = c.execute("SELECT role, content, route, citations_json, ts FROM messages WHERE thread_id=? "
                         "ORDER BY id ASC", (thread_id,)).fetchall()
    return [{"role": r["role"], "content": r["content"], "route": r["route"],
             "citations": json.loads(r["citations_json"] or "[]"), "ts": r["ts"]} for r in rows]


def recent_user_messages(thread_id: str, n: int = 3) -> list[str]:
    with conn() as c:
        rows = c.execute("SELECT content FROM messages WHERE thread_id=? AND role='user' ORDER BY id DESC LIMIT ?",
                         (thread_id, n)).fetchall()
    return [r["content"] for r in reversed(rows)]


def list_threads(user_id: str) -> list[dict]:
    with conn() as c:
        rows = c.execute("SELECT thread_id, title, updated_at FROM threads WHERE user_id=? AND status='active' "
                         "ORDER BY updated_at DESC", (user_id,)).fetchall()
    return [dict(r) for r in rows]


def check_owner(thread_id: str, user_id: str) -> None:
    with conn() as c:
        row = c.execute("SELECT user_id FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
    if row is None:
        raise KeyError(thread_id)
    if row["user_id"] != user_id:
        raise ForbiddenThread("thread belongs to another user")


def delete_thread_rows(thread_id: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM messages WHERE thread_id=?", (thread_id,))
        c.execute("DELETE FROM threads WHERE thread_id=?", (thread_id,))


def maybe_summarize(thread_id: str, llm=None) -> bool:
    """Each time the thread crosses another multiple of SUMMARY_EVERY messages, fold the latest window into
    threads.summary. Runs at most once per window (tracked in summarised_count), even if called repeatedly.
    The window overlaps the verbatim tail on purpose: no message is left out of the summary."""
    msgs = list_messages(thread_id)
    count = len(msgs)
    with conn() as c:
        row = c.execute("SELECT summary, summarised_count FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
    if row is None or count < SUMMARY_EVERY or count // SUMMARY_EVERY <= (row["summarised_count"] or 0) // SUMMARY_EVERY:
        return False
    window = "\n".join(f"{m['role']}: {m['content']}" for m in msgs[-SUMMARY_EVERY:])
    out = call_json("memory", "summarise_thread", load_prompt("thread_summary"),
                    {"previous_summary": row["summary"] or "", "messages": window}, ThreadSummary, llm=llm)
    with conn() as c:
        c.execute("UPDATE threads SET summary=?, summarised_count=?, updated_at=? WHERE thread_id=?",
                  (out.summary, count, now(), thread_id))
    return True


def get_summary(thread_id: str) -> str:
    with conn() as c:
        r = c.execute("SELECT summary FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
    return (r["summary"] if r else "") or ""
