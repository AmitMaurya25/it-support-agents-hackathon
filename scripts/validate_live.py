"""Live validation against the RUNNING system and your real OpenAI key.
  python scripts/validate_live.py                 # the 20 demo queries
  python scripts/validate_live.py --kb40          # also the 40 seeded questions (cited answer expected for each)
  python scripts/validate_live.py --full-loop     # after Q12, run research/validation/documentation via the admin API
  python scripts/validate_live.py --only Q01,Q12
Writes docs/live_validation.md (scenario, expected, observed, pass/fail). Costs real model calls; budget-capped by LLM_CALL_BUDGET."""
import argparse
import csv
import json
import os
import sys
import time
import uuid
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
ap = argparse.ArgumentParser()
ap.add_argument("--api", default=os.getenv("API_URL", "http://127.0.0.1:8000"))
ap.add_argument("--only", default="")
ap.add_argument("--kb40", action="store_true")
ap.add_argument("--full-loop", action="store_true")
ap.add_argument("--password", default=os.getenv("DEMO_PASSWORD", "demo-pass-123"))
A = ap.parse_args()


def login(email):
    r = requests.post(f"{A.api}/auth/login", json={"email": email, "password": A.password}, timeout=30)
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def post(path, H, **kw):
    r = requests.post(f"{A.api}{path}", headers=H, timeout=120, **kw)
    r.raise_for_status()
    return r.json()


def check(resp, e):
    bad = []
    ans = (resp.get("answer") or "")
    cites = resp.get("citations") or []
    if "route" in e and resp.get("route") != e["route"]: bad.append(f"route={resp.get('route')!r}")
    if "cites_any" in e and not any(c.startswith(i) for c in cites for i in e["cites_any"]): bad.append(f"citations={cites}")
    if "cites_any_label" in e and not any(c.startswith(e["cites_any_label"]) for c in cites): bad.append(f"no {e['cites_any_label']} citation ({cites})")
    if e.get("no_upload_citation") and any(c.startswith("Upload:") for c in cites): bad.append("saw another thread's upload")
    if "action" in e and resp.get("action") != e["action"]: bad.append(f"action={resp.get('action')!r}")
    if e.get("no_action") and resp.get("action"): bad.append(f"unexpected action {resp['action']}")
    if e.get("no_citations") and cites: bad.append(f"unexpected citations {cites}")
    if e.get("ends_with_question") and not ans.strip().endswith("?"): bad.append("did not ask a question")
    if e.get("ticket_id") is True and not resp.get("ticket_id"): bad.append("no ticket id")
    if e.get("ticket_id") is False and resp.get("ticket_id"): bad.append("ticket was created")
    for s in e.get("not_contains", []):
        if s.lower() in ans.lower(): bad.append(f"answer contains {s!r}")
    if "contains_any" in e and not any(s.lower() in ans.lower() for s in e["contains_any"]): bad.append(f"answer lacks {e['contains_any']}")
    return bad


def run_query(Q, H, HD):
    tid, obs, bad_all = uuid.uuid4().hex[:12], [], []
    for s in Q["steps"]:
        do, e = s["do"], s.get("expect", {})
        if do == "profile":
            requests.put(f"{A.api}/me/facts", headers=H, json={k: v for k, v in s.items() if k in ("os", "device")}, timeout=30)
            continue
        if do == "new_thread":
            tid = uuid.uuid4().hex[:12]
            continue
        if do == "upload":
            with open(ROOT / s["file"], "rb") as f:
                requests.post(f"{A.api}/upload", headers=H, data={"thread_id": tid}, files={"file": (Path(s["file"]).name, f.read())}, timeout=60).raise_for_status()
            continue
        if do == "chat":
            resp = post("/chat", H, json={"thread_id": tid, "message": s["text"]})
        elif do == "consent":
            resp = post("/ticket/consent", H, json={"thread_id": tid, "yes": s["yes"]})
        elif do == "email":
            resp = post("/ticket/email", H, json={"thread_id": tid, "user_email": s["email"]})
        else:
            resp = post("/ticket/confirm", H, json={"thread_id": tid, "confirm": s["confirm"]})
        obs.append(f"{do}: route={resp.get('route')} action={resp.get('action')} cites={resp.get('citations')} ticket={resp.get('ticket_id')} | {(resp.get('answer') or '')[:90]!r}")
        bad_all += check(resp, e)
    return obs, bad_all


def main():
    H, HD = login("asha@corp.example"), login("dev@corp.example")
    Qs = json.load(open(ROOT / "docs" / "demo_queries.json"))
    if A.only:
        Qs = [q for q in Qs if q["id"] in A.only.split(",")]
    rows, passed = [], 0
    for Q in Qs:
        try:
            obs, bad = run_query(Q, H, HD)
        except Exception as ex:  # noqa: BLE001
            obs, bad = [f"error: {ex}"], [f"exception {type(ex).__name__}"]
        ok = not bad
        passed += ok
        rows.append((Q["id"], Q["title"], Q["flow"], " / ".join(obs), "PASS" if ok else "FAIL: " + "; ".join(bad)))
        print(f"{Q['id']} {'PASS' if ok else 'FAIL'} {Q['title']} {'' if ok else bad}", flush=True)
        time.sleep(0.5)
    loop_note = ""
    if A.full_loop:
        res = post("/admin/run/all", HD)
        loop_note = f"\n\nFull-loop pass via /admin/run/all: `{json.dumps(res)[:600]}`\nDrafts waiting: {len(requests.get(f'{A.api}/admin/drafts', headers=HD, timeout=30).json())}"
    kb_note = ""
    if A.kb40:
        ok40 = 0
        requests.put(f"{A.api}/me/facts", headers=H, json={"os": "Windows 11", "device": "Dell Latitude 7440"}, timeout=30)
        for r in csv.DictReader(open(ROOT / "kb" / "seed_qa.csv", encoding="utf-8")):
            resp = post("/chat", H, json={"thread_id": uuid.uuid4().hex[:12], "message": r["question"]})
            hit = any(c.startswith(r["kb_id"]) for c in resp.get("citations", []))
            ok40 += hit
            if not hit:
                print(f"  KB miss {r['kb_id']} ({r['flow_tested']}): action={resp.get('action')} cites={resp.get('citations')}")
        kb_note = f"\n\n40 seeded questions: {ok40}/40 answered with their own article cited. Misses are expected for `escalate` and `urgent` flows that offer a ticket or ask a question first."
    out = ["# Live validation (real model)\n", f"Run at {time.strftime('%Y-%m-%d %H:%M')} against {A.api}. {passed}/{len(rows)} demo queries passed.\n",
           "| ID | Scenario | Flow | Observed | Result |", "|---|---|---|---|---|"]
    out += [f"| {a} | {b} | {c} | {d.replace('|', '/')} | {e} |" for a, b, c, d, e in rows]
    (ROOT / "docs" / "live_validation.md").write_text("\n".join(out) + loop_note + kb_note + "\n", encoding="utf-8")
    print(f"\n{passed}/{len(rows)} passed. Report: docs/live_validation.md")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
