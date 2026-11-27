"""Mock mode: run the whole job finder offline, against made-up or recorded data.

Turn it on with an environment variable (in the shell or ``backend/.env``)::

    IG_MOCK_MODE=1 pipenv run uvicorn api:app --reload
    IG_MOCK_MODE=1 pipenv run python job_search.py

Everything runs exactly as in live mode: the same searches, filters, scoring,
saving, emailing, and resume reading. Only the four things that reach outside
this machine are replaced, each at the lowest level so the code above them
can't tell the difference:

* **Job boards**: every ``requests`` session the search builds
  (``job_search.build_session``) answers from ``mock_responses.json`` instead
  of the internet (``MockAdapter``). Point ``IG_MOCK_RESPONSES`` at another
  recording, such as ``mock_responses_real.json`` from
  ``record_mock_responses.py``. A request no entry matches gets a 404, like a
  closed posting.
* **The database**: a working copy of ``mock_firestore.json`` in
  ``mock_state/firestore.json``, made the first time it's needed and used
  instead of Firebase or ``local_firestore.json`` (the dashboard started with
  ``--mock`` uses the same copy). ``mock_firestore.json`` itself is never
  changed; delete ``mock_state/`` to start over from it.
* **Gmail**: the digest is built and "sent" as usual, but lands in
  ``mock_state/outbox/`` (``<id>.eml`` and ``<id>.html``) with a
  ``mock-...`` message ID. ``IG_EMAIL_TO`` defaults to ``MOCK_EMAIL_TO``.
* **AI**: reading a resume with AI gets its answer from a stand-in model
  that reads the resume with the parser and answers in the provider's own
  format, so the rest of ``resume_ai`` runs as usual. No API key is needed
  (and one that is set isn't used).
"""

from __future__ import annotations

import base64
import html
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.utils import format_datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any, Mapping

import requests
from requests.adapters import HTTPAdapter
from urllib3 import HTTPResponse

MOCK_ENV_VAR = "IG_MOCK_MODE"
RESPONSES_ENV_VAR = "IG_MOCK_RESPONSES"
# Where mock mode keeps what it writes, instead of STATE_DIR (the dashboard
# reads it too). The end-to-end tests use it to start from fresh mock data
# without touching yours.
STATE_DIR_ENV_VAR = "IG_MOCK_STATE_DIR"
# Same words as the dashboard (frontend/src/lib/mock.ts).
TRUE_WORDS = ("1", "true", "yes", "on")
# Sent by the dashboard with every call to api.py, so the two can't be run in
# different modes by mistake (see api.py's check_mode).
MODE_HEADER = "X-Job-Finder-Mode"

HERE = Path(__file__).resolve().parent
SEED_DB_PATH = HERE / "mock_firestore.json"
DEFAULT_RESPONSES_PATH = HERE / "mock_responses.json"
# Everything mock mode writes (unless IG_MOCK_STATE_DIR says otherwise).
# Git-ignored; delete it to start over.
STATE_DIR = HERE / "mock_state"
DB_FILENAME = "firestore.json"
OUTBOX_DIRNAME = "outbox"

MOCK_EMAIL_TO = "you@example.com"
MOCK_MESSAGE_ID_PREFIX = "mock-"
MOCK_AI_MODEL = "mock"


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether ``IG_MOCK_MODE`` turns mock mode on."""
    env = os.environ if env is None else env
    return env.get(MOCK_ENV_VAR, "").strip().lower() in TRUE_WORDS


def mode(env: Mapping[str, str] | None = None) -> str:
    """``"mock"`` or ``"live"``."""
    return "mock" if enabled(env) else "live"


# --- The database -----------------------------------------------------------------------


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    """``IG_MOCK_STATE_DIR`` (relative paths are from this directory), or ``STATE_DIR``."""
    env = os.environ if env is None else env
    configured = env.get(STATE_DIR_ENV_VAR, "").strip()
    if not configured:
        return STATE_DIR
    path = Path(configured).expanduser()
    return path if path.is_absolute() else HERE / path


def db_path() -> Path:
    """The working copy of the mock database. The store makes it from
    ``mock_firestore.json`` (``seed_copy``) whenever it's missing."""
    return state_dir() / DB_FILENAME


def seed_copy(seed: Path, target: Path) -> Path:
    """Copy ``seed`` to ``target`` unless ``target`` exists; return ``target``.

    The copy appears all at once (a hard link to a finished temporary copy),
    so the dashboard and the API can both get here first without one reading
    a half-written file or overwriting the other's changes.
    """
    if target.exists():
        return target
    if not seed.exists():
        raise RuntimeError(f"Mock mode needs {seed.name} in {seed.parent}, and it's missing.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".seed-", delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        shutil.copyfile(seed, temporary_path)
        try:
            os.link(temporary_path, target)
        except FileExistsError:
            pass  # the dashboard (or another process) made it first
        except OSError:
            # A file system without hard links: fall back to a plain rename.
            if not target.exists():
                temporary_path.replace(target)
    finally:
        temporary_path.unlink(missing_ok=True)
    return target


# --- Job boards: mock_responses.json ----------------------------------------------------------

PLACEHOLDER = re.compile(r"\{\{days_ago:(\d+)\|(iso|date|epoch_ms|epoch|datetime|rfc822)\}\}")


def responses_path(env: Mapping[str, str] | None = None) -> Path:
    """``IG_MOCK_RESPONSES`` (relative paths are from this directory), or
    ``mock_responses.json``."""
    env = os.environ if env is None else env
    configured = env.get(RESPONSES_ENV_VAR, "").strip()
    if not configured:
        return DEFAULT_RESPONSES_PATH
    path = Path(configured).expanduser()
    return path if path.is_absolute() else HERE / path


def render_date(days_ago: int, fmt: str, now: datetime) -> str | int:
    """The time ``days_ago`` days before ``now`` in one of the placeholder formats."""
    when = now - timedelta(days=days_ago)
    if fmt == "iso":
        return when.isoformat(timespec="seconds")
    if fmt == "date":
        return when.date().isoformat()
    if fmt == "epoch":
        return int(when.timestamp())
    if fmt == "epoch_ms":
        return int(when.timestamp() * 1000)
    if fmt == "datetime":
        return when.strftime("%Y-%m-%d %H:%M:%S")
    return format_datetime(when)  # rfc822


def fill_dates_in_text(text: str, now: datetime) -> str:
    """Replace every ``{{days_ago:N|format}}`` in ``text``."""
    return PLACEHOLDER.sub(lambda m: str(render_date(int(m.group(1)), m.group(2), now)), text)


def fill_dates(value: Any, now: datetime) -> Any:
    """Replace the placeholders in a JSON value. A string that is only an
    epoch placeholder becomes a number, like the site would send."""
    if isinstance(value, dict):
        return {key: fill_dates(item, now) for key, item in value.items()}
    if isinstance(value, list):
        return [fill_dates(item, now) for item in value]
    if isinstance(value, str):
        whole = PLACEHOLDER.fullmatch(value)
        if whole:
            return render_date(int(whole.group(1)), whole.group(2), now)
        return fill_dates_in_text(value, now) if "{{" in value else value
    return value


class MockResponses:
    """The responses in a mock_responses.json file (see its ``_how_to_match``)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise RuntimeError(
                f"Mock mode can't find {path} (set {RESPONSES_ENV_VAR} to a mock_responses file)."
            ) from None
        entries = data.get("responses") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise ValueError(f"{path} has no \"responses\" list.")
        self.entries: list[tuple[str, re.Pattern[str], dict[str, Any]]] = []
        for index, entry in enumerate(entries):
            if "json" not in entry and "body" not in entry:
                raise ValueError(f"{path}: response {index} ({entry.get('name')!r}) has neither 'json' nor 'body'.")
            self.entries.append(
                (str(entry.get("method") or "GET").upper(), re.compile(entry["url_pattern"]), entry)
            )

    def find(self, method: str, url: str) -> dict[str, Any] | None:
        """The first entry for this method whose pattern matches the whole URL
        (without its query string), or None."""
        address = url.split("?", 1)[0].split("#", 1)[0]
        for entry_method, pattern, entry in self.entries:
            if entry_method == method.upper() and pattern.fullmatch(address):
                return entry
        return None

    def respond(self, method: str, url: str, now: datetime | None = None) -> tuple[int, str, bytes]:
        """``(status, content type, body)`` for a request, dates filled in."""
        entry = self.find(method, url)
        if entry is None:
            body = {"error": f"Mock mode: no response in {self.path.name} for {method} {url.split('?', 1)[0]}"}
            return 404, "application/json", json.dumps(body).encode()
        return self.render(entry, now)

    @staticmethod
    def render(entry: dict[str, Any], now: datetime | None = None) -> tuple[int, str, bytes]:
        """``(status, content type, body)`` for one entry, dates filled in."""
        now = now or datetime.now(timezone.utc)
        status = int(entry.get("status") or 200)
        if "json" in entry:
            content = json.dumps(fill_dates(entry["json"], now), ensure_ascii=False)
            return status, "application/json; charset=utf-8", content.encode("utf-8")
        content_type = str(entry.get("content_type") or "text/html; charset=utf-8")
        return status, content_type, fill_dates_in_text(str(entry["body"]), now).encode("utf-8")


_responses_cache: dict[tuple[Path, int], MockResponses] = {}
_responses_lock = threading.Lock()


def load_responses(path: Path | None = None) -> MockResponses:
    """The responses file, read once (and again whenever it changes)."""
    path = path or responses_path()
    try:
        key = (path, path.stat().st_mtime_ns)
    except FileNotFoundError:
        key = (path, -1)
    with _responses_lock:
        if key not in _responses_cache:
            _responses_cache.clear()
            _responses_cache[key] = MockResponses(path)
        return _responses_cache[key]


class MockAdapter(HTTPAdapter):
    """A transport adapter that answers from the mock responses instead of
    the network. Mounted on the search's sessions, so ``raise_for_status``,
    ``.json()``, ``.text``, and the rest behave exactly as with a real reply."""

    def send(self, request: requests.PreparedRequest, *args: Any, **kwargs: Any) -> requests.Response:
        status, content_type, body = load_responses().respond(request.method or "GET", request.url or "")
        try:
            reason = HTTPStatus(status).phrase
        except ValueError:
            reason = ""
        raw = HTTPResponse(
            body=io.BytesIO(body),
            headers={"Content-Type": content_type, "Content-Length": str(len(body))},
            status=status,
            reason=reason,
            preload_content=False,
            decode_content=False,
        )
        return self.build_response(request, raw)


def mount(session: requests.Session) -> requests.Session:
    """Send every request ``session`` makes to the mock responses."""
    adapter = MockAdapter()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


# --- Gmail: the outbox ------------------------------------------------------------------


def outbox_dir() -> Path:
    return state_dir() / OUTBOX_DIRNAME


def email_recipient(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return env.get("IG_EMAIL_TO", "").strip() or MOCK_EMAIL_TO


class _Request:
    def __init__(self, execute: Any) -> None:
        self.execute = execute


class MockGmailService:
    """Stands in for the Gmail API client (``get_gmail_service()``). Only
    ``users().messages().send(userId=..., body={"raw": ...}).execute()``, the
    one call ``gmail_client.send_email`` makes, is supported: the message is
    saved to the outbox instead of sent."""

    def __init__(self, outbox: Path | None = None) -> None:
        self.outbox = outbox or outbox_dir()

    def users(self) -> "MockGmailService":
        return self

    def messages(self) -> "MockGmailService":
        return self

    def send(self, userId: str, body: dict[str, Any]) -> _Request:  # noqa: N803 - Gmail's name
        return _Request(lambda: {"id": self._save(body["raw"]), "labelIds": ["SENT"]})

    def _save(self, raw: str) -> str:
        message_bytes = base64.urlsafe_b64decode(raw.encode("ascii"))
        message_id = f"{MOCK_MESSAGE_ID_PREFIX}{secrets.token_hex(8)}"
        self.outbox.mkdir(parents=True, exist_ok=True)
        (self.outbox / f"{message_id}.eml").write_bytes(message_bytes)
        message = message_from_bytes(message_bytes)
        part = next((p for p in message.walk() if p.get_content_type() in ("text/html", "text/plain")), message)
        content = part.get_payload(decode=True) or b""
        text = content.decode(part.get_content_charset() or "utf-8", errors="replace")
        if part.get_content_type() != "text/html":
            text = f"<pre>{html.escape(text)}</pre>"
        (self.outbox / f"{message_id}.html").write_text(text, encoding="utf-8")
        print(f"[mock gmail] To {message['To']}: {message['Subject']!r} saved to {self.outbox / message_id}.html")
        return message_id


# --- AI: a stand-in model -------------------------------------------------------------------


def ai_answer(text: str, your_skills: list[str], now: datetime) -> dict[str, Any]:
    """What the stand-in model answers for a resume, in ``resume_ai.RESPONSE_SCHEMA``:
    the parser's reading of the work history and skills, worded like a model's."""
    from resume_parser import month_label, parse_resume

    parsed = parse_resume(text, your_skills, now=now)
    return {
        "positions": [
            {
                "title": position.title,
                "company": position.company,
                "start": month_label(position.start),
                "end": month_label(position.end) if position.end is not None else None,
                "skills": list(position.skills),
            }
            for position in parsed.positions
        ],
        "skills": [
            {
                "name": skill.name,
                "category": skill.category,
                "level": skill.level,
                "level_reason": f"Mock AI: {skill.level_reason or 'read from the resume'}",
            }
            for skill in parsed.skills
        ],
    }


class _AiResponse:
    def __init__(self, data: dict[str, Any]) -> None:
        self.status_code = 200
        self._data = data

    def json(self) -> dict[str, Any]:
        return self._data


class MockAiSession:
    """Stands in for ``requests`` when reading a resume with AI: answers the
    provider's API call with ``ai_answer`` in that provider's own format."""

    def __init__(self, text: str, your_skills: list[str], now: datetime) -> None:
        self._answer = ai_answer(text, your_skills, now)

    def post(self, url: str, **_kwargs: Any) -> _AiResponse:
        from resume_ai import ANTHROPIC_URL, TOOL_NAME

        if url == ANTHROPIC_URL:
            return _AiResponse({
                "type": "message",
                "role": "assistant",
                "model": MOCK_AI_MODEL,
                "stop_reason": "tool_use",
                "content": [{"type": "tool_use", "id": "mock", "name": TOOL_NAME, "input": self._answer}],
            })
        return _AiResponse({
            "object": "chat.completion",
            "model": MOCK_AI_MODEL,
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(self._answer), "refusal": None},
            }],
        })


# --- Describing it ------------------------------------------------------------------------


def describe() -> str:
    """One line for the logs saying what mock mode is using."""
    return (
        f"MOCK MODE ({MOCK_ENV_VAR}): job boards answer from {responses_path().name}, the database is "
        f"{db_path()}, email goes to {outbox_dir()}, and AI is simulated. Nothing leaves this machine."
    )
