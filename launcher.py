"""ONE COMMAND to run everything:   run.bat (Windows)   |   ./run.sh (macOS/Linux)   |   python launcher.py
Does, in order: dependencies -> .env (asks for the OpenAI key once, stored only in the git-ignored .env) ->
database -> knowledge base seeding -> optional live model check -> API (8000), employee portal (8501),
developer portal (8502), background worker (agents 2-4). Ctrl+C stops everything.
Flags: --check (preflight only) --no-browser --no-worker --reseed --skip-llm-check --demo-data
"""
import argparse
import getpass
import hashlib
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
PY = sys.executable
LOGS = ROOT / "data" / "logs"
PORTS = {"api": 8000, "user": 8501, "dev": 8502}


def say(msg=""):
    print(msg, flush=True)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.exists() else ""


def run(cmd, **kw):
    return subprocess.run(cmd, cwd=ROOT, **kw)


def ensure_deps():
    marker = ROOT / "data" / ".deps_hash"
    marker.parent.mkdir(exist_ok=True)
    want = sha(ROOT / "requirements.txt")
    if marker.exists() and marker.read_text().strip() == want:
        return
    say("[1/6] Installing dependencies (first run takes a few minutes)...")
    r = run([PY, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", "requirements.txt"])
    if r.returncode != 0:
        sys.exit("Dependency install failed. Check your internet connection and Python version (3.10-3.13).")
    marker.write_text(want)


def set_env_value(text: str, key: str, value: str) -> str:
    line = f"{key}={value}"
    if re.search(rf"^{key}=.*$", text, flags=re.M):
        return re.sub(rf"^{key}=.*$", lambda _m: line, text, count=1, flags=re.M)
    return text + f"\n{line}\n"


def get_env_value(text: str, key: str) -> str:
    m = re.search(rf"^{key}=([^#\n]*)", text, flags=re.M)
    return m.group(1).strip() if m else ""


def ensure_env():
    env = ROOT / ".env"
    if not env.exists():
        env.write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
        say("[2/6] Created .env from .env.example")
    text = env.read_text(encoding="utf-8")
    changed = False
    if not get_env_value(text, "AUTH_SECRET"):
        text = set_env_value(text, "AUTH_SECRET", secrets.token_urlsafe(48))
        changed = True
    if not get_env_value(text, "OPENAI_API_KEY") and not os.getenv("OPENAI_API_KEY"):
        if sys.stdin.isatty():
            say("\nOPENAI_API_KEY is not set. Paste the organizer-provided key (input is hidden).")
            say("It is saved only in the local .env file, which is git-ignored. Press Enter to skip.")
            key = getpass.getpass("OPENAI_API_KEY: ").strip()
            if key:
                text = set_env_value(text, "OPENAI_API_KEY", key)
                changed = True
        else:
            say("WARNING: OPENAI_API_KEY is not set; chat answers will fail until you add it to .env")
    if changed:
        env.write_text(text, encoding="utf-8")
    from dotenv import load_dotenv
    load_dotenv(env, override=True)
    for k, v in list(os.environ.items()):
        if v.strip().startswith("#"):
            os.environ[k] = ""
    if not os.getenv("OPENAI_API_KEY"):
        say("NOTE: running without an OpenAI key. Portals start, but model steps will report an error.")


def ensure_data(force_reseed: bool):
    say("[3/6] Preparing database and knowledge base...")
    r = run([PY, "-m", "scripts.init_db"], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("Database setup failed:\n" + r.stderr[-1500:])
    from app.config import settings  # after .env is loaded
    marker = ROOT / "data" / ".seeded"
    want = f"{settings.embeddings_provider}:{sha(ROOT / 'kb' / 'seed_qa.csv')}"
    if force_reseed or not marker.exists() or marker.read_text().strip() != want:
        say(f"      seeding 40 articles (embeddings: {settings.embeddings_provider}; model: {settings.llm_model})")
        r = run([PY, "-m", "kb.seed", "--reset"], capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit("Knowledge base seeding failed:\n" + (r.stderr or r.stdout)[-1500:])
        marker.write_text(want)


def llm_check() -> bool:
    if not os.getenv("OPENAI_API_KEY"):
        return False
    say("[4/6] Checking the OpenAI key with one tiny call...")
    try:
        from app.llm import get_chat_model
        get_chat_model().invoke("Reply with the single word OK")
        say("      model reachable")
        return True
    except Exception as e:  # noqa: BLE001
        name = type(e).__name__
        say(f"      MODEL CHECK FAILED ({name}). Check the key, model name and network. Details: {str(e)[:200]}")
        return False


def port_free(p: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", p)) != 0


def wait_http(url: str, timeout: int = 90) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(1)
    return False


def start(name, cmd, procs):
    LOGS.mkdir(parents=True, exist_ok=True)
    log = open(LOGS / f"{name}.log", "w", encoding="utf-8")
    env = {**os.environ, "API_URL": f"http://127.0.0.1:{PORTS['api']}", "PYTHONUNBUFFERED": "1",
           "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false"}
    procs[name] = (subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env), log)


def stop_all(procs):
    for p, _ in procs.values():
        if p.poll() is None:
            p.terminate()
    end = time.time() + 8
    for p, _ in procs.values():
        try:
            p.wait(max(0.1, end - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()
    for _, f in procs.values():
        f.close()


def tail(name, n=15):
    try:
        return "\n".join((LOGS / f"{name}.log").read_text(encoding="utf-8", errors="ignore").splitlines()[-n:])
    except Exception:  # noqa: BLE001
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="preflight only, start nothing")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-worker", action="store_true")
    ap.add_argument("--reseed", action="store_true")
    ap.add_argument("--skip-llm-check", action="store_true")
    ap.add_argument("--demo-data", action="store_true", help="pre-create one demo ticket and gap (synthetic)")
    a = ap.parse_args()

    say("=== IT Support Multi-Agent System: starting ===")
    ensure_deps()
    ensure_env()
    ensure_data(a.reseed)
    ok = True if a.skip_llm_check else llm_check()
    if a.check:
        say("Preflight finished." + ("" if ok else " (model check did not pass)"))
        return 0 if ok else 2
    busy = [f"{k}:{v}" for k, v in PORTS.items() if not port_free(v)]
    if busy:
        sys.exit(f"Port(s) already in use: {', '.join(busy)}. Close the other copy first.")

    procs = {}
    say("[5/6] Starting services...")
    start("api", [PY, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", str(PORTS["api"])], procs)
    if not wait_http(f"http://127.0.0.1:{PORTS['api']}/health", 90):
        say("API did not start:\n" + tail("api"))
        stop_all(procs)
        return 1
    st = ["--server.headless", "true", "--server.address", "127.0.0.1", "--browser.gatherUsageStats", "false"]
    start("user", [PY, "-m", "streamlit", "run", "ui/user_app.py", "--server.port", str(PORTS["user"]), *st], procs)
    start("dev", [PY, "-m", "streamlit", "run", "ui/dev_app.py", "--server.port", str(PORTS["dev"]), *st], procs)
    if not a.no_worker:
        start("worker", [PY, "-m", "app.workers", "--loop", "15"], procs)
    for name, port in (("user", PORTS["user"]), ("dev", PORTS["dev"])):
        if not wait_http(f"http://127.0.0.1:{port}/_stcore/health", 90):
            say(f"{name} portal did not start:\n" + tail(name))
            stop_all(procs)
            return 1

    pw = os.getenv("DEMO_PASSWORD", "demo-pass-123")
    say("[6/6] READY\n")
    say(f"  Employee portal   http://localhost:{PORTS['user']}   sign in: asha@corp.example / {pw}")
    say(f"  Developer portal  http://localhost:{PORTS['dev']}   sign in: dev@corp.example  / {pw}")
    say(f"  API docs          http://localhost:{PORTS['api']}/docs")
    say(f"  Logs              {LOGS}")
    say("  Demo script       docs/DEMO.md        Stop everything: Ctrl+C\n")
    if not a.no_browser:
        webbrowser.open(f"http://localhost:{PORTS['user']}")
        time.sleep(1)
        webbrowser.open(f"http://localhost:{PORTS['dev']}")
    def _graceful(*_):
        raise KeyboardInterrupt
    for sig in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), _graceful)
    try:
        while True:
            for name, (p, _) in procs.items():
                if p.poll() is not None:
                    say(f"\n'{name}' stopped unexpectedly (exit {p.returncode}). Last log lines:\n{tail(name)}")
                    stop_all(procs)
                    return 1
            time.sleep(2)
    except KeyboardInterrupt:
        say("\nStopping...")
        stop_all(procs)
        say("Stopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
