"""Mock mode (IG_MOCK_MODE, mock_mode.py): the job finder offline, on mock data."""

import html
import json
import re
import socket
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import pytest
import requests
from fastapi.testclient import TestClient

import api
import gmail_client
import job_search
import mock_mode
import resume_ai
from job_store import FirestoreJobStore, get_job_store

NOW = datetime(2026, 11, 15, 12, 30, 0, tzinfo=timezone.utc)
SHIPPED_RESPONSES = [mock_mode.HERE / "mock_responses.json", mock_mode.HERE / "mock_responses_real.json"]


@pytest.fixture
def mock_on(monkeypatch, tmp_path):
    """Mock mode, with its working data in a temporary directory."""
    monkeypatch.setenv(mock_mode.MOCK_ENV_VAR, "1")
    monkeypatch.delenv(mock_mode.STATE_DIR_ENV_VAR, raising=False)
    monkeypatch.setattr(mock_mode, "STATE_DIR", tmp_path / "mock_state")
    return tmp_path / "mock_state"


@pytest.fixture
def small_seed(monkeypatch, tmp_path):
    """A small stand-in for mock_firestore.json: one saved job and its skills."""
    seed = tmp_path / "seed.json"
    full = json.loads(mock_mode.SEED_DB_PATH.read_text())
    job_id = "accenture-14820099"
    seed.write_text(json.dumps({
        "jobs": {job_id: full["jobs"][job_id]},
        "job_descriptions": {job_id: full["job_descriptions"][job_id]},
        "settings": full["settings"],
    }))
    monkeypatch.setattr(mock_mode, "SEED_DB_PATH", seed)
    return seed


@pytest.fixture
def no_network(monkeypatch):
    """Fail any attempt to open a network connection."""

    def refuse(*args, **kwargs):
        raise AssertionError(f"mock mode tried to use the network: {args[1:] or kwargs}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


# --- Turning it on ------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["1", "true", "TRUE", " yes ", "on"])
def test_these_values_turn_it_on(value):
    assert mock_mode.enabled({"IG_MOCK_MODE": value})
    assert mock_mode.mode({"IG_MOCK_MODE": value}) == "mock"


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
def test_anything_else_leaves_it_off(value):
    assert not mock_mode.enabled({"IG_MOCK_MODE": value})
    assert mock_mode.mode({"IG_MOCK_MODE": value}) == "live"
    assert not mock_mode.enabled({})


# --- Dates ------------------------------------------------------------------------------


@pytest.mark.parametrize("fmt, expected", [
    ("iso", "2026-11-13T12:30:00+00:00"),
    ("date", "2026-11-13"),
    ("datetime", "2026-11-13 12:30:00"),
    ("rfc822", "Fri, 13 Nov 2026 12:30:00 +0000"),
])
def test_date_placeholders_are_filled_in_relative_to_now(fmt, expected):
    assert mock_mode.fill_dates(f"{{{{days_ago:2|{fmt}}}}}", NOW) == expected


def test_an_epoch_placeholder_on_its_own_becomes_a_number():
    two_days_ago = NOW - timedelta(days=2)
    assert mock_mode.fill_dates({"epoch": "{{days_ago:2|epoch}}"}, NOW) == {"epoch": int(two_days_ago.timestamp())}
    assert mock_mode.fill_dates(["{{days_ago:2|epoch_ms}}"], NOW) == [int(two_days_ago.timestamp() * 1000)]


def test_placeholders_inside_longer_text_are_replaced_in_place():
    assert mock_mode.fill_dates("Posted {{days_ago:0|date}}, closes never", NOW) == "Posted 2026-11-15, closes never"
    body = "<item><pubDate>{{days_ago:1|rfc822}}</pubDate></item>"
    assert mock_mode.fill_dates_in_text(body, NOW) == "<item><pubDate>Sat, 14 Nov 2026 12:30:00 +0000</pubDate></item>"


# --- Job boards --------------------------------------------------------------------------


@pytest.fixture
def responses_file(tmp_path):
    path = tmp_path / "responses.json"
    path.write_text(json.dumps({"responses": [
        {"name": "one job", "method": "GET", "url_pattern": r"https://boards\.example\.com/v1/acme/jobs",
         "json": {"jobs": [{"id": 1, "updated_at": "{{days_ago:3|iso}}"}]}},
        {"name": "every other board", "method": "GET", "url_pattern": r"https://boards\.example\.com/v1/[^/]+/jobs",
         "json": {"jobs": []}},
        {"name": "search", "method": "POST", "url_pattern": r"https://boards\.example\.com/search",
         "json": {"total": 1}},
        {"name": "feed", "method": "GET", "url_pattern": r"https://feeds\.example\.com/.+\.rss",
         "content_type": "application/rss+xml", "body": "<rss><pubDate>{{days_ago:0|rfc822}}</pubDate></rss>"},
    ]}))
    return path


def test_the_first_entry_for_the_method_whose_pattern_matches_the_whole_url_answers(responses_file):
    responses = mock_mode.MockResponses(responses_file)

    assert responses.find("GET", "https://boards.example.com/v1/acme/jobs?content=true")["name"] == "one job"
    assert responses.find("GET", "https://boards.example.com/v1/globex/jobs")["name"] == "every other board"
    assert responses.find("POST", "https://boards.example.com/search")["name"] == "search"
    assert responses.find("GET", "https://boards.example.com/search") is None  # wrong method
    assert responses.find("GET", "https://boards.example.com/v1/acme/jobs/1") is None  # not the whole URL


def test_a_session_in_mock_mode_answers_from_the_responses(mock_on, monkeypatch, responses_file, no_network):
    monkeypatch.setenv(mock_mode.RESPONSES_ENV_VAR, str(responses_file))

    with job_search.build_session() as session:
        board = session.get("https://boards.example.com/v1/acme/jobs", params={"content": "true"}, timeout=5)
        feed = session.get("https://feeds.example.com/jobs.rss", timeout=5)
        missing = session.get("https://boards.example.com/v1/acme/jobs/1", timeout=5)

    assert board.status_code == 200
    assert board.headers["Content-Type"].startswith("application/json")
    job = board.json()["jobs"][0]
    assert datetime.fromisoformat(job["updated_at"]).date() == (datetime.now(timezone.utc) - timedelta(days=3)).date()
    assert feed.headers["Content-Type"] == "application/rss+xml"
    assert "{{" not in feed.text and "<pubDate>" in feed.text
    # No entry: a 404, which the search treats like a closed posting.
    assert missing.status_code == 404
    with pytest.raises(requests.HTTPError):
        missing.raise_for_status()


def test_relative_response_paths_are_from_the_backend_directory(monkeypatch):
    monkeypatch.setenv(mock_mode.RESPONSES_ENV_VAR, "mock_responses_real.json")
    assert mock_mode.responses_path() == mock_mode.HERE / "mock_responses_real.json"
    monkeypatch.delenv(mock_mode.RESPONSES_ENV_VAR)
    assert mock_mode.responses_path() == mock_mode.HERE / "mock_responses.json"


def test_a_missing_responses_file_says_which_variable_to_set(tmp_path):
    with pytest.raises(RuntimeError, match="IG_MOCK_RESPONSES"):
        mock_mode.MockResponses(tmp_path / "nope.json")


@pytest.mark.parametrize("path", SHIPPED_RESPONSES, ids=lambda p: p.name)
def test_the_shipped_responses_load_and_every_date_is_filled_in(path):
    responses = mock_mode.MockResponses(path)

    assert responses.entries
    for _, _, entry in responses.entries:
        status, _, body = responses.render(entry, NOW)
        assert status == 200 and body, entry["name"]
        assert b"{{days_ago" not in body, entry["name"]
    # Every placeholder is one mock mode knows (a typo would be left in the response).
    responses_text = json.dumps(json.loads(path.read_text())["responses"])
    assert not re.search(r"\{\{(?!days_ago:\d+\|(iso|date|epoch_ms|epoch|datetime|rfc822)\}\})", responses_text)


@pytest.mark.parametrize("path", SHIPPED_RESPONSES, ids=lambda p: p.name)
def test_the_shipped_responses_answer_every_configured_board(path, mock_on, monkeypatch):
    """Every board in JOB_SEARCH_URLS gets an answer (maybe an empty board), not a 404."""
    monkeypatch.setenv(mock_mode.RESPONSES_ENV_VAR, str(path))
    monkeypatch.setattr(job_search, "JOB_SEARCH_URLS", __import__("job_boards").JOB_SEARCH_URLS)
    with job_search.build_session() as session:
        sites = job_search.resolve_sites(session)
        for site in sites:
            if hasattr(site, "fetch_all"):
                site.fetch_all(session)  # raises on a 404
            else:
                site.fetch_page(session, "Software Engineer", 1)


# --- The database -----------------------------------------------------------------------


def test_mock_mode_always_uses_a_copy_of_the_mock_database(mock_on, small_seed, monkeypatch):
    # Even with Firebase configured for live mode.
    monkeypatch.setenv("IG_STATE_BACKEND", "firestore")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/nonexistent/key.json")
    monkeypatch.setenv("IG_LOCAL_DB_PATH", "/nonexistent/local_firestore.json")
    before = small_seed.read_text()

    store = get_job_store(verbose=False)
    store.update_job("accenture-14820099", status="applied")

    assert store.description.startswith(f"mock database at {mock_on / 'firestore.json'}")
    assert store.get_job("accenture-14820099")["status"] == "applied"
    assert small_seed.read_text() == before  # the mock data itself never changes


def test_the_local_flag_uses_the_mock_database_in_mock_mode(mock_on, small_seed):
    assert FirestoreJobStore.local(verbose=False).get_job("accenture-14820099") is not None
    assert (mock_on / "firestore.json").exists()


def test_deleting_the_working_copy_starts_over_from_the_mock_data(mock_on, small_seed):
    store = get_job_store(verbose=False)
    store.update_job("accenture-14820099", status="applied")

    (mock_on / "firestore.json").unlink()

    assert store.get_job("accenture-14820099")["status"] == "unemailed"


def test_the_working_copy_is_only_made_once(tmp_path):
    seed, target = tmp_path / "seed.json", tmp_path / "state" / "db.json"
    seed.write_text('{"jobs": {}}')

    mock_mode.seed_copy(seed, target)
    target.write_text('{"jobs": {"changed": {}}}')
    mock_mode.seed_copy(seed, target)

    assert target.read_text() == '{"jobs": {"changed": {}}}'
    assert [p.name for p in target.parent.iterdir()] == ["db.json"]  # no temporary files left


def test_live_mode_is_unchanged(monkeypatch, tmp_path):
    monkeypatch.delenv(mock_mode.MOCK_ENV_VAR, raising=False)
    monkeypatch.setenv("IG_STATE_BACKEND", "local")
    monkeypatch.setenv("IG_LOCAL_DB_PATH", str(tmp_path / "local.json"))

    store = get_job_store(verbose=False)

    assert store.description == f"local Firestore stand-in at {tmp_path / 'local.json'}"


def test_the_working_data_can_live_elsewhere(mock_on, small_seed, monkeypatch, tmp_path):
    elsewhere = tmp_path / "e2e-state"
    monkeypatch.setenv(mock_mode.STATE_DIR_ENV_VAR, str(elsewhere))

    get_job_store(verbose=False).update_job("accenture-14820099", status="applied")

    assert (elsewhere / "firestore.json").exists()
    assert not mock_on.exists()
    assert mock_mode.outbox_dir() == elsewhere / "outbox"
    monkeypatch.setenv(mock_mode.STATE_DIR_ENV_VAR, "e2e-state")
    assert mock_mode.state_dir() == mock_mode.HERE / "e2e-state"  # relative to backend/


# --- Gmail ------------------------------------------------------------------------------


def test_emails_go_to_the_outbox(mock_on, monkeypatch):
    monkeypatch.delenv("IG_EMAIL_TO", raising=False)
    service, recipient = job_search._email_setup()

    message_id = gmail_client.send_email(service, "Job search: 2 new", "<p>Two jobs</p>", recipient, html=True)

    assert re.fullmatch(r"mock-[0-9a-f]{16}", message_id)
    assert recipient == mock_mode.MOCK_EMAIL_TO
    outbox = mock_on / "outbox"
    assert (outbox / f"{message_id}.html").read_text() == "<p>Two jobs</p>"
    eml = (outbox / f"{message_id}.eml").read_text()
    assert "Subject: Job search: 2 new" in eml and f"To: {mock_mode.MOCK_EMAIL_TO}" in eml


def test_emails_go_to_your_address_when_one_is_set(mock_on, monkeypatch):
    monkeypatch.setenv("IG_EMAIL_TO", "me@example.org")
    assert job_search._email_setup()[1] == "me@example.org"


def test_plain_text_emails_are_shown_as_text(mock_on):
    message_id = gmail_client.send_email(mock_mode.MockGmailService(), "Hi", "a < b", "me@example.org")
    assert (mock_on / "outbox" / f"{message_id}.html").read_text() == "<pre>a &lt; b</pre>"


# --- AI ---------------------------------------------------------------------------------

RESUME = """Jane Doe
Experience
Senior Engineer, Acme Corp
Jan 2019 - Present
Built services in Python and React on AWS.
Engineer, Initech
Jun 2015 - Dec 2018
Java and SQL.
Skills
Python, React, Java, SQL, AWS"""


def test_ai_is_set_up_without_a_key(mock_on, monkeypatch):
    for var in resume_ai.API_KEY_ENV_VARS.values():
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv(resume_ai.PROVIDER_ENV_VAR, raising=False)

    assert resume_ai.ai_status() == {"configured": True, "provider": "anthropic", "model": "mock", "problem": None}


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_reading_with_ai_answers_in_the_providers_format_without_calling_it(provider, mock_on, monkeypatch, no_network):
    monkeypatch.setenv(resume_ai.PROVIDER_ENV_VAR, provider)
    monkeypatch.setenv(resume_ai.API_KEY_ENV_VARS[provider], "a-real-key-that-must-not-be-used")

    analysis = resume_ai.read_resume_with_ai(RESUME, ["Python"], now=NOW)

    assert (analysis.method, analysis.provider, analysis.model) == ("ai", provider, "mock")
    assert [(p.title, p.end) for p in analysis.positions] == [("Senior Engineer, Acme Corp", None), ("Engineer, Initech", 2018 * 12 + 11)]
    assert analysis.years_basis == "positions"
    python = next(skill for skill in analysis.skills if skill.name == "Python")
    assert python.level_reason.startswith("Mock AI: ")


# --- The API ----------------------------------------------------------------------------


class FakeSearch:
    def __call__(self, sites, include_unmarked):
        return job_search.RunSummary(total_matches=0, new_matches=0, emailed_matches=0, email_sent=False)


def _client():
    return TestClient(api.create_app(manager=api.RunManager(search=FakeSearch()), store_factory=lambda: None))


def test_health_says_which_mode_the_api_is_in(mock_on):
    assert _client().get("/health").json() == {"status": "ok", "mode": "mock"}


@pytest.mark.parametrize("api_mode, dashboard_mode", [("mock", "live"), ("live", "mock")])
def test_the_api_refuses_a_dashboard_in_the_other_mode(api_mode, dashboard_mode, monkeypatch):
    monkeypatch.setenv(mock_mode.MOCK_ENV_VAR, "1" if api_mode == "mock" else "0")
    client = _client()

    response = client.post("/runs", headers={mock_mode.MODE_HEADER: dashboard_mode})

    assert response.status_code == 409
    assert response.json()["error"].startswith(
        f"The dashboard is in {dashboard_mode} mode but the search API is in {api_mode} mode, so nothing was done."
    )
    assert client.get("/runs").json() == {"runs": []}  # no search was started


def test_the_api_serves_a_dashboard_in_its_own_mode_and_callers_that_dont_say(mock_on):
    client = _client()

    assert client.post("/runs", headers={mock_mode.MODE_HEADER: "mock"}).status_code == 202
    assert client.get("/runs/latest").status_code == 200  # curl, scripts: no header


# --- A whole run --------------------------------------------------------------------------


@pytest.mark.real_boards
@pytest.mark.job_pages
def test_a_search_runs_end_to_end_without_the_network(mock_on, small_seed, monkeypatch, no_network):
    monkeypatch.delenv(mock_mode.RESPONSES_ENV_VAR, raising=False)
    monkeypatch.setattr(job_search, "RECHECK_SAVED_JOBS", True)

    summary = job_search.main()

    assert summary.email_sent and summary.new_matches == summary.total_matches > 0
    store = get_job_store(verbose=False)
    saved = dict(store.list_job_documents())
    new = {job_id: job for job_id, job in saved.items() if job.get("gmail_message_id") == summary.gmail_message_id}
    assert len(new) == summary.total_matches
    assert all(job["status"] == "emailed" for job in new.values())
    # Every kind of board in mock_responses.json found something.
    for prefix in ("insight-global-", "accenture-", "gitlab-", "supabase-", "himalayas-", "remote-ok-",
                   "jobicy-", "we-work-remotely-"):
        assert any(job_id.startswith(prefix) for job_id in new), prefix
    # The filters ran: this Insight Global job says it's on-site in its description.
    assert "insight-global-900103" not in saved
    digest = (mock_on / "outbox" / f"{summary.gmail_message_id}.html").read_text()
    assert all(html.escape(job["title"]) in digest for job in new.values())
    # A second run finds the same jobs and emails nothing.
    again = job_search.main()
    assert (again.total_matches, again.new_matches, again.email_sent) == (summary.total_matches, 0, False)


def test_rfc822_dates_round_trip():
    assert parsedate_to_datetime(mock_mode.render_date(0, "rfc822", NOW)) == NOW
