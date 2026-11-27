"""SQLite layer: DDL for DB-1/2/3, drafts, tickets, notifications, threads, messages, docs, audit.
Status machine helpers (claim_next / set_status) give Agents 2-4 safe queue semantics."""
import csv
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .config import settings

DDL = """
CREATE TABLE IF NOT EXISTS knowledge_gaps (
  gap_id TEXT PRIMARY KEY, ticket_id TEXT, query TEXT, rewritten_query TEXT, category TEXT,
  crag_verdict TEXT, best_score REAL, kb_hits_json TEXT, user_email TEXT,
  status TEXT DEFAULT 'new', attempts INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS research_findings (
  finding_id TEXT PRIMARY KEY, gap_id TEXT, payload_json TEXT, confidence REAL,
  status TEXT DEFAULT 'new', attempts INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS verified_fixes (
  fix_id TEXT PRIMARY KEY, gap_id TEXT, ticket_id TEXT, result TEXT, payload_json TEXT,
  status TEXT DEFAULT 'new', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS kb_drafts (
  article_id TEXT PRIMARY KEY, fix_id TEXT, payload_json TEXT, status TEXT DEFAULT 'pending_review',
  reviewer TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS tickets (ticket_id TEXT PRIMARY KEY, payload_json TEXT, status TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, recipient TEXT, ticket_id TEXT, body TEXT, sent_at TEXT);
CREATE TABLE IF NOT EXISTS threads (
  thread_id TEXT PRIMARY KEY, user_id TEXT, title TEXT, summary TEXT, status TEXT DEFAULT 'active',
  created_at TEXT, updated_at TEXT, last_ticket_id TEXT);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT, role TEXT, content TEXT, route TEXT, citations_json TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS thread_docs (
  doc_id TEXT PRIMARY KEY, thread_id TEXT, filename TEXT, mime TEXT, pages INTEGER, chunks INTEGER,
  redactions INTEGER DEFAULT 0, status TEXT, uploaded_at TEXT);
CREATE TABLE IF NOT EXISTS llm_audit (
  run_id TEXT, agent TEXT, step TEXT, input_hash TEXT, output_json TEXT, latency_ms INTEGER, ok INTEGER, ts TEXT);
CREATE TABLE IF NOT EXISTS users (
  user_id TEXT PRIMARY KEY, email TEXT UNIQUE, name TEXT, department TEXT, role TEXT DEFAULT 'user',
  pw_hash TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS user_facts (
  user_id TEXT, key TEXT, value TEXT, updated_at TEXT, PRIMARY KEY (user_id, key));
CREATE INDEX IF NOT EXISTS ix_gaps_status ON knowledge_gaps(status);
CREATE INDEX IF NOT EXISTS ix_find_status ON research_findings(status);
CREATE INDEX IF NOT EXISTS ix_fix_status ON verified_fixes(status);
CREATE INDEX IF NOT EXISTS ix_msg_thread ON messages(thread_id);
"""

# queue tables: name -> (pk, payload columns are free-form)
QUEUES = {"knowledge_gaps": "gap_id", "research_findings": "finding_id", "verified_fixes": "fix_id", "kb_drafts": "article_id"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


@contextmanager
def conn(path: Path | None = None):
    c = sqlite3.connect(str(path or settings.db_path), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    try:
        yield c
        c.commit()
    finally:
        c.close()


# additive migrations for databases created before part 2 (CREATE TABLE IF NOT EXISTS cannot add columns)
MIGRATIONS = [("threads", "summarised_count", "INTEGER DEFAULT 0"),
              ("knowledge_gaps", "note", "TEXT"),
              ("verified_fixes", "attempts", "INTEGER DEFAULT 0")]


def init_db(path: Path | None = None):
    with conn(path) as c:
        c.executescript(DDL)
        for table, col, decl in MIGRATIONS:
            cols = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def insert(table: str, row: dict, path: Path | None = None):
    cols = ", ".join(row)
    q = ", ".join("?" for _ in row)
    with conn(path) as c:
        c.execute(f"INSERT INTO {table} ({cols}) VALUES ({q})",
                  [json.dumps(v) if isinstance(v, (dict, list)) else v for v in row.values()])


def fetch(table: str, where: str = "", args: tuple = (), limit: int = 200, path: Path | None = None) -> list[dict]:
    with conn(path) as c:
        cur = c.execute(f"SELECT * FROM {table} {('WHERE ' + where) if where else ''} ORDER BY rowid DESC LIMIT ?", (*args, limit))
        return [dict(r) for r in cur.fetchall()]


def claim_next(table: str, from_status: str, to_status: str, path: Path | None = None) -> dict | None:
    """Atomically take the oldest row in `from_status` and move it to `to_status` (queue pop for Agents 2-4)."""
    pk = QUEUES[table]
    with conn(path) as c:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute(f"SELECT * FROM {table} WHERE status=? ORDER BY rowid ASC LIMIT 1", (from_status,)).fetchone()
        if not r:
            return None
        c.execute(f"UPDATE {table} SET status=?, attempts=COALESCE(attempts,0)+1, updated_at=? WHERE {pk}=?"
                  if "attempts" in r.keys() else f"UPDATE {table} SET status=?, updated_at=? WHERE {pk}=?",
                  (to_status, now(), r[pk]))
        return dict(r)


def set_status(table: str, row_id: str, status: str, path: Path | None = None):
    pk = QUEUES[table]
    with conn(path) as c:
        c.execute(f"UPDATE {table} SET status=?, updated_at=? WHERE {pk}=?", (status, now(), row_id))


def queue_depths(path: Path | None = None) -> dict:
    with conn(path) as c:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t} WHERE status IN ('new','pending_review')").fetchone()[0] for t in QUEUES}


def export_csv(table: str, out_dir: Path | None = None, path: Path | None = None) -> Path:
    out_dir = out_dir or settings.db_path.parent / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = fetch(table, limit=100000, path=path)
    f = out_dir / f"{table}.csv"
    with open(f, "w", newline="", encoding="utf-8") as fh:
        if rows:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader(); w.writerows(rows)
    return f


def audit(run_id: str, agent: str, step: str, input_hash: str, output: object, latency_ms: int, ok: bool = True):
    insert("llm_audit", {"run_id": run_id, "agent": agent, "step": step, "input_hash": input_hash,
                         "output_json": json.dumps(output, default=str)[:20000], "latency_ms": latency_ms,
                         "ok": int(ok), "ts": now()})


def set_gap(gap_id: str, status: str, note: str | None = None, path: Path | None = None) -> None:
    """Gap status plus a short human note (why research or validation stopped). Used by Agents 2 and 3."""
    with conn(path) as c:
        c.execute("UPDATE knowledge_gaps SET status=?, note=?, updated_at=? WHERE gap_id=?",
                  (status, (note or None) and note[:300], now(), gap_id))
