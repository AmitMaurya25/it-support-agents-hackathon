import os
import tempfile

# Point all storage at a throwaway directory BEFORE the app modules read settings, so tests never touch data/.
_TMP = tempfile.mkdtemp(prefix="itsupport-test-")
os.environ["DB_PATH"] = os.path.join(_TMP, "app.db")
os.environ["CHROMA_DIR"] = os.path.join(_TMP, "chroma")
os.environ["UPLOAD_DIR"] = os.path.join(_TMP, "uploads")
os.environ["PUBLISHED_DIR"] = os.path.join(_TMP, "published")

import pytest
from app.db import init_db, conn
from kb import seed
from app import auth

RELATIONAL_TABLES = ["threads", "messages", "thread_docs", "tickets", "notifications", "knowledge_gaps",
                     "research_findings", "verified_fixes", "kb_drafts", "llm_audit", "user_facts"]


@pytest.fixture(scope="session", autouse=True)
def _setup():
    init_db()
    seed.main(reset=True)
    auth.ensure_demo_users()
    # clean relational state so re-running the suite is deterministic (Chroma index is reset by seed)
    with conn() as c:
        for t in RELATIONAL_TABLES:
            c.execute(f"DELETE FROM {t}")
