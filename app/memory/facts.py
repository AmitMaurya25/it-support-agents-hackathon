"""Long-term user facts (design section 23 'Store'): only IT-relevant facts the user gave us. Viewable and clearable."""
from ..db import conn, now

ALLOWED_KEYS = {"os": 40, "device": 80, "department": 60}


def get_facts(user_id: str) -> dict:
    with conn() as c:
        return {r["key"]: r["value"] for r in c.execute(
            "SELECT key, value FROM user_facts WHERE user_id=?", (user_id,)).fetchall()}


def set_facts(user_id: str, facts: dict) -> dict:
    """Only allow-listed keys, length-capped. Empty value clears that key."""
    clean = {k: str(v).strip()[:ALLOWED_KEYS[k]] for k, v in facts.items() if k in ALLOWED_KEYS and v is not None}
    with conn() as c:
        for k, v in clean.items():
            if v == "":
                c.execute("DELETE FROM user_facts WHERE user_id=? AND key=?", (user_id, k))
            else:
                c.execute("INSERT OR REPLACE INTO user_facts (user_id, key, value, updated_at) VALUES (?,?,?,?)",
                          (user_id, k, v, now()))
    return get_facts(user_id)
