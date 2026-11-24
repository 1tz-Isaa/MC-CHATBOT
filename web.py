"""Browser chat page for the school assistant.

Run `python web.py` and open http://127.0.0.1:8000. This file is only the
"front door": every answer is produced by the same functions the terminal
chatbot in main.py uses, so the two can never disagree.

How a question travels:

1. The page (web/app.js) POSTs {"question": "..."} to /api/chat.
2. answer_events() below does the same steps as main.answer_question(), but
   instead of print() it *yields* small dictionaries called events.
3. Each event is sent to the browser as one line of JSON as soon as it is
   ready, so the answer appears word by word.

Event types: status, notice, token, sources, error, done.

Protection when other people can reach the page:

- Login: if CHATBOT_PASSWORD is set (in .env or the environment), the page
  asks for that password and every /api/ request needs the sign-in cookie.
- Host check: requests must be addressed to this computer by a name in
  ALLOWED_HOSTS. This stops other websites from reaching the server through
  a trick called DNS rebinding. Add names with --allow-host.
- Feedback: thumbs up/down and "report wrong info" are saved, one JSON object
  per line, to .private/feedback.jsonl. Read them with show_feedback.py.
"""

import argparse
import hmac
import json
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import main as chatbot
from sync_data import BackgroundSync, source_status


WEB_DIR = Path(__file__).resolve().parent / "web"
FEEDBACK_FILE = chatbot.PROJECT_DIR / ".private" / "feedback.jsonl"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
SESSION_COOKIE = "mc_session"
SESSION_SECONDS = 7 * 24 * 3600
LOGIN_LIMIT = 10           # failed passwords allowed per address...
LOGIN_WINDOW = 15 * 60     # ...in this many seconds

# Set by main() from the command line and .env; tests change them directly.
PASSWORD = ""
ALLOWED_HOSTS = set(LOOPBACK_HOSTS)

_background: BackgroundSync | None = None
_sync_enabled = True
_chain = None
_chain_lock = threading.Lock()
_sessions: dict[str, float] = {}       # sign-in token -> expiry time
_failed_logins: dict[str, list[float]] = {}
_auth_lock = threading.Lock()
_feedback_lock = threading.Lock()


def _get_chain():
    """Build the Ollama chain once and share it between requests."""
    global _chain
    with _chain_lock:
        if _chain is None:
            _chain = chatbot.build_chain()
        return _chain


def _answer_steps(question: str):
    # Sports schedule questions are answered straight from the saved
    # calendar, without Ollama. The text already contains its source link.
    calendar_answer = chatbot.calendar_answer_for_question(question)
    if calendar_answer is not None:
        yield {"type": "token", "text": calendar_answer}
        return

    from Vector import get_retriever

    yield {"type": "status", "text": "Searching school records…"}
    documents = get_retriever().invoke(question)
    if not documents:
        yield {"type": "token", "text": "I don't have matching information in the school database."}
        return

    blocks, sources = chatbot.select_records(documents)
    if any(doc.metadata.get("dataset") == "Outlook News" for doc in documents):
        outlook = source_status()["outlook"]
        yield {"type": "notice", "text": (
            f"Outlook: {outlook['message']} Last update: {outlook.get('last_success') or 'unknown'}"
        )}

    yield {"type": "status", "text": "Writing the answer…"}
    for chunk in _get_chain().stream({
        "current_date": datetime.now(chatbot.SCHOOL_TZ).date().isoformat(),
        "data": "\n\n---\n\n".join(blocks),
        "question": question,
    }):
        text = chatbot._chunk_text(chunk)
        if text:
            yield {"type": "token", "text": text}
    # The browser never needs file paths from this computer.
    yield {"type": "sources", "sources": [
        {key: entry[key] for key in ("number", "source", "row", "url", "notes")}
        for entry in sources
    ]}


def answer_events(question: str):
    """Yield the steps of one answer as dictionaries (see module docstring)."""
    from Vector import IndexNotReady

    try:
        yield from _answer_steps(question)
    except IndexNotReady as error:
        yield {"type": "error", "text": str(error)}
    except Exception as error:
        # Same message as the terminal; details stay out of the browser.
        yield {"type": "error", "text": (
            f"Could not finish this answer ({type(error).__name__}). "
            "Check that Ollama is running and try again."
        )}
    yield {"type": "done"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the background data refresh with the server and stop it afterwards."""
    global _background
    if _sync_enabled:
        _background = BackgroundSync()
        _background.start()
    yield
    if _background:
        _background.stop()


app = FastAPI(title="MC Chatbot", lifespan=lifespan, docs_url=None, redoc_url=None)


# ---------- Host check and login ----------

def _hostname(value: str) -> str:
    """'example.org:8000' -> 'example.org'; '[::1]:8000' -> '::1'."""
    try:
        return (urlsplit(f"//{value}").hostname or "").lower()
    except ValueError:
        return ""


def _signed_in(request: Request) -> bool:
    if not PASSWORD:
        return True
    token = request.cookies.get(SESSION_COOKIE, "")
    with _auth_lock:
        expiry = _sessions.get(token)
        if expiry and expiry > time.time():
            return True
        _sessions.pop(token, None)
    return False


@app.middleware("http")
async def protect(request: Request, call_next):
    if _hostname(request.headers.get("host", "")) not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "Unknown host name."}, status_code=400)
    # A page on another website must not be able to send questions or
    # refreshes here, even to a copy running without a password.
    origin = request.headers.get("origin")
    if request.method == "POST" and origin and _hostname(urlsplit(origin).netloc) not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "Requests from other websites are not allowed."}, status_code=403)
    path = request.url.path
    if path.startswith("/api/") and path not in ("/api/session", "/api/login") and not _signed_in(request):
        return JSONResponse({"detail": "Please sign in."}, status_code=401)
    return await call_next(request)


class LoginRequest(BaseModel):
    password: str = Field(max_length=200)


@app.get("/api/session")
def session(request: Request):
    return {"login_required": bool(PASSWORD), "signed_in": _signed_in(request)}


@app.post("/api/login")
def login(body: LoginRequest, request: Request, response: Response):
    address = request.client.host if request.client else "unknown"
    now = time.time()
    with _auth_lock:
        recent = [t for t in _failed_logins.get(address, []) if t > now - LOGIN_WINDOW]
        _failed_logins[address] = recent
        if len(recent) >= LOGIN_LIMIT:
            return JSONResponse({"detail": "Too many wrong passwords. Try again in 15 minutes."},
                                status_code=429)
    if not PASSWORD or not hmac.compare_digest(body.password.encode(), PASSWORD.encode()):
        time.sleep(1)  # slows down guessing
        with _auth_lock:
            _failed_logins.setdefault(address, []).append(now)
        return JSONResponse({"detail": "That password is not right."}, status_code=401)
    token = secrets.token_urlsafe(32)
    with _auth_lock:
        # Forget expired sign-ins so the table cannot grow forever.
        for old in [key for key, expiry in _sessions.items() if expiry <= now]:
            del _sessions[old]
        _sessions[token] = now + SESSION_SECONDS
        _failed_logins.pop(address, None)
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        samesite="strict", secure=request.url.scheme == "https")
    return {"signed_in": True}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    with _auth_lock:
        _sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
    response.delete_cookie(SESSION_COOKIE)
    return {"signed_in": False}


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


@app.post("/api/chat")
def chat(request: ChatRequest):
    def lines():
        for event in answer_events(request.question.strip()):
            yield json.dumps(event, ensure_ascii=False) + "\n"

    # no-cache/no-buffering so each line reaches the page immediately.
    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


class FeedbackSource(BaseModel):
    number: int
    source: str = Field(max_length=300)
    row: int | None = None


class FeedbackRequest(BaseModel):
    rating: Literal["up", "down", "report"]
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(max_length=20000)
    note: str = Field(default="", max_length=2000)
    sources: list[FeedbackSource] = Field(default_factory=list, max_length=20)


@app.post("/api/feedback")
def feedback(body: FeedbackRequest):
    """Save a rating or a report of wrong information for the school to review."""
    record = {"received": datetime.now(timezone.utc).isoformat(), **body.model_dump()}
    line = json.dumps(record, ensure_ascii=False) + "\n"
    FEEDBACK_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _feedback_lock:
        descriptor = os.open(FEEDBACK_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
            stream.write(line)
    if body.rating == "up":
        return {"message": "Thanks for the feedback!"}
    return {"message": "Thanks! Your report was saved so the school records can be checked."}


@app.get("/api/status")
def status():
    """Same information as the terminal's /status command."""
    return {
        name: {
            "status": item.get("status", "unknown"),
            "message": item.get("message", ""),
            "last_success": item.get("last_success"),
        }
        for name, item in source_status().items()
    }


@app.post("/api/sync")
def sync():
    """Same as the terminal's /sync command: refresh in the background."""
    global _background
    if _background is None:
        _background = BackgroundSync()
        _background.start()
    else:
        _background.request()
    return {"message": "Checking for updates in the background."}


@app.get("/")
def index():
    return FileResponse(WEB_DIR / "index.html")


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


def main() -> int:
    global _sync_enabled, PASSWORD, ALLOWED_HOSTS
    import uvicorn
    from dotenv import load_dotenv

    load_dotenv(chatbot.PROJECT_DIR / ".env")
    parser = argparse.ArgumentParser(description="Serve the MC Chatbot web page.")
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to listen on (default: this computer only; 0.0.0.0 for the network)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                        help="a name people use to reach this computer, e.g. mc-chatbot.local (repeatable)")
    parser.add_argument("--no-sync", action="store_true", help="use saved data without background refresh")
    args = parser.parse_args()
    _sync_enabled = not args.no_sync
    PASSWORD = os.environ.get("CHATBOT_PASSWORD", "")
    extra = args.allow_host + [name for name in os.environ.get("CHATBOT_ALLOWED_HOSTS", "").split(",")]
    ALLOWED_HOSTS = LOOPBACK_HOSTS | {name.strip().lower() for name in extra if name.strip()}
    if args.host not in LOOPBACK_HOSTS and args.host not in ("0.0.0.0", "::"):
        ALLOWED_HOSTS.add(args.host.lower())

    if args.host not in LOOPBACK_HOSTS and not PASSWORD:
        print("Refusing to open the chatbot to other computers without a password.\n"
              "Set CHATBOT_PASSWORD in .env (see .env.example), then start it again.")
        return 2
    if args.host in ("0.0.0.0", "::") and ALLOWED_HOSTS == LOOPBACK_HOSTS:
        print("Note: other computers can only connect using a name given with --allow-host "
              "(for example --allow-host mc-chatbot.local or the computer's IP address).")
    print(f"MC Chatbot is running at http://{args.host}:{args.port}  (Ctrl+C to stop)")
    if PASSWORD:
        print("A password is required to use the page.")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
