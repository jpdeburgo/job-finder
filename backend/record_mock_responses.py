"""Record real job board responses for mock mode.

Run this on a computer with internet (not in the sandbox):

    cd backend
    pipenv run python record_mock_responses.py
    pipenv run python record_mock_responses.py --per-board 5 --output mock_responses_real.json

It reads one board of each kind in JOB_SEARCH_URLS (Insight Global, Workday,
Greenhouse, Lever, Ashby, Himalayas, Remote OK, Jobicy, We Work Remotely)
through the same site classes the search uses, so it records exactly the
requests the search makes. Each board is cut down to a few jobs (engineering
titles first), and their dates become ``{{days_ago:N|format}}`` placeholders
so the recording doesn't go stale. Every other board of a kind gets an empty
response, so a mock run answers all of JOB_SEARCH_URLS.

The output has the same format as mock_responses.json (see its "_how_to_match"
and "_dates" notes). Nothing is written until every board has been tried; a
board that fails is left out and reported.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from typing import Any

import requests

import job_search
import mock_mode
from job_sites import InsightGlobalSite, JobSite, Posting, WholeBoardSite, WorkdaySite

HERE = Path(__file__).resolve().parent
DEFAULT_OUTPUT = HERE / "mock_responses_real.json"
DEFAULT_PER_BOARD = 3
SEARCH_TERM = "Software Engineer"
ENGINEERING_TITLE = re.compile(r"engineer|developer|programmer", re.IGNORECASE)

# Every other board of each kind gets an empty response from these.
EMPTY_BOARDS = [
    {
        "name": "Workday search (every other board: no jobs)",
        "method": "POST",
        "url_pattern": r"https://[^/]+\.myworkdayjobs\.com/wday/cxs/[^/]+/[^/]+/jobs",
        "json": {"total": 0, "jobPostings": [], "facets": [{
            "facetParameter": "locationCountry",
            "values": [{"descriptor": job_search.JOB_COUNTRY, "id": "mock-country-id", "count": 0}],
        }]},
    },
    {
        "name": "Greenhouse board (every other board: no jobs)",
        "method": "GET",
        "url_pattern": r"https://boards-api\.greenhouse\.io/v1/boards/[^/]+/jobs",
        "json": {"jobs": [], "meta": {"total": 0}},
    },
    {
        "name": "Lever board (every other board: no jobs)",
        "method": "GET",
        "url_pattern": r"https://api(?:\.eu)?\.lever\.co/v0/postings/[^/]+",
        "json": [],
    },
    {
        "name": "Ashby board (every other board: no jobs)",
        "method": "GET",
        "url_pattern": r"https://api\.ashbyhq\.com/posting-api/job-board/[^/]+",
        "json": {"apiVersion": "1", "jobs": []},
    },
    {
        "name": "We Work Remotely (every other feed: no jobs)",
        "method": "GET",
        "url_pattern": r"https://weworkremotely\.com/.+\.rss",
        "content_type": "application/rss+xml",
        "body": '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
                "<title>We Work Remotely</title></channel></rss>",
    },
]


# --- Recording ------------------------------------------------------------------------


class RecordingSession:
    """Passes requests through to a real session and keeps every response."""

    def __init__(self, session: requests.Session):
        self.session = session
        self.headers = session.headers
        self.records: list[dict[str, Any]] = []

    def _record(self, method: str, url: str, response: requests.Response) -> requests.Response:
        self.records.append({
            "method": method,
            "url": response.request.url.split("?", 1)[0] if response.request else url.split("?", 1)[0],
            "status": response.status_code,
            "content_type": response.headers.get("Content-Type", ""),
            "text": response.text,
        })
        return response

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        return self._record("GET", url, self.session.get(url, **kwargs))

    def post(self, url: str, **kwargs: Any) -> requests.Response:
        return self._record("POST", url, self.session.post(url, **kwargs))


def pick_boards(sites: list[JobSite]) -> list[JobSite]:
    """The first board of each kind."""
    chosen: dict[str, JobSite] = {}
    for site in sites:
        chosen.setdefault(site.kind or type(site).__name__, site)
    return list(chosen.values())


def pick_postings(postings: list[Posting], count: int) -> list[Posting]:
    """Engineering titles first, then jobs marked remote, keeping the site's order."""
    ranked = sorted(
        enumerate(postings),
        key=lambda pair: (not ENGINEERING_TITLE.search(pair[1].title), pair[1].is_remote is not True, pair[0]),
    )
    return [posting for _, posting in ranked[:count]]


def record_board(site: JobSite, session: requests.Session, count: int) -> tuple[RecordingSession, list[Posting]]:
    recorder = RecordingSession(session)
    if isinstance(site, WholeBoardSite):
        postings = site.fetch_all(recorder)
    else:
        postings = site.fetch_page(recorder, SEARCH_TERM, 1).postings
    kept = pick_postings(postings, count)
    for posting in kept:
        detailed = site.fetch_details(recorder, posting)
        if isinstance(site, InsightGlobalSite) and hasattr(site, "check_job_page"):
            try:
                site.check_job_page(recorder, detailed)
            except requests.RequestException:
                pass  # the page is optional; the search copes without it
    return recorder, kept


# --- Cutting a board down to the kept jobs ---------------------------------------------------


def _keeps(item: Any, kept: list[Posting]) -> bool:
    text = json.dumps(item, ensure_ascii=False)
    return any(
        (posting.detail_key and posting.detail_key in text) or (posting.url and posting.url in text)
        for posting in kept
    )


def trim_json(payload: Any, kept: list[Posting]) -> Any:
    """Keep only the kept jobs in a search or board response, fixing up its counts."""
    if isinstance(payload, list):  # Remote OK (a legal notice first) or Lever
        jobs = [item for item in payload if isinstance(item, dict) and _keeps(item, kept)]
        notice = [item for item in payload[:1] if isinstance(item, dict) and "legal" in item]
        return notice + jobs
    if not isinstance(payload, dict):
        return payload
    for key in ("jobs", "jobPostings"):
        if isinstance(payload.get(key), list):
            payload = dict(payload)
            payload[key] = [item for item in payload[key] if _keeps(item, kept)]
            count = len(payload[key])
            for total_key in ("total", "totalCount", "jobCount"):
                if total_key in payload:
                    payload[total_key] = count
            if "pageMetadata" in payload:
                payload["pageMetadata"] = {**(payload["pageMetadata"] or {}), "totalPages": 1,
                                           "totalElements": count}
            if "meta" in payload and isinstance(payload["meta"], dict):
                payload["meta"] = {**payload["meta"], "total": count}
            if "offset" in payload:
                payload["offset"] = 0
    return payload


def trim_rss(text: str, kept: list[Posting]) -> str:
    items = re.findall(r"<item>.*?</item>", text, flags=re.DOTALL)
    wanted = [item for item in items if any(p.url and p.url in item for p in kept)]
    start = text.find("<item>")
    end = text.rfind("</item>")
    if start == -1 or end == -1:
        return text
    return text[:start] + "\n".join(wanted) + text[end + len("</item>"):]


# --- Dates -> placeholders -------------------------------------------------------------------

ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
DATETIME = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
DATE_KEYS = {
    "postedDate", "startDate", "first_published", "updated_at", "createdAt", "publishedAt",
    "pubDate", "epoch", "date", "last_updated", "postedOn_iso",
}


def _days_ago(when: datetime, now: datetime) -> int:
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, round((now - when).total_seconds() / 86400))


def to_placeholder(value: Any, now: datetime) -> Any:
    """A date value as {{days_ago:N|format}}, or the value unchanged."""
    try:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            if value > 1e12:
                when = datetime.fromtimestamp(value / 1000, timezone.utc)
                return f"{{{{days_ago:{_days_ago(when, now)}|epoch_ms}}}}"
            if value > 1e9:
                when = datetime.fromtimestamp(value, timezone.utc)
                return f"{{{{days_ago:{_days_ago(when, now)}|epoch}}}}"
            return value
        if not isinstance(value, str):
            return value
        text = value.strip()
        if ISO.fullmatch(text):
            return f"{{{{days_ago:{_days_ago(datetime.fromisoformat(text.replace('Z', '+00:00')), now)}|iso}}}}"
        if DATETIME.fullmatch(text):
            when = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            return f"{{{{days_ago:{_days_ago(when, now)}|datetime}}}}"
        if DATE.fullmatch(text):
            when = datetime.strptime(text, "%Y-%m-%d")
            return f"{{{{days_ago:{_days_ago(when, now)}|date}}}}"
        if re.fullmatch(r"\d{9,13}", text):  # an epoch sent as a string
            return to_placeholder(int(text), now)
    except ValueError:
        pass
    return value


def placeholder_dates(value: Any, now: datetime, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: placeholder_dates(v, now, k) for k, v in value.items()}
    if isinstance(value, list):
        return [placeholder_dates(v, now, key) for v in value]
    if key in DATE_KEYS:
        return to_placeholder(value, now)
    return value


def placeholder_rss_dates(text: str, now: datetime) -> str:
    def replace(match: re.Match[str]) -> str:
        try:
            when = parsedate_to_datetime(match.group(1).strip())
        except (TypeError, ValueError):
            return match.group(0)
        return f"<pubDate>{{{{days_ago:{_days_ago(when, now)}|rfc822}}}}</pubDate>"

    return re.sub(r"<pubDate>(.*?)</pubDate>", replace, text, flags=re.DOTALL)


# --- Building entries ------------------------------------------------------------------------


def entries_for(site: JobSite, recorder: RecordingSession, kept: list[Posting], now: datetime) -> list[dict[str, Any]]:
    """One entry per distinct request, the search/board response cut down to ``kept``."""
    by_request: dict[tuple[str, str], dict[str, Any]] = {}
    for record in recorder.records:
        if record["status"] >= 400:
            continue
        key = (record["method"], record["url"])
        previous = by_request.get(key)
        # Workday asks the same URL twice (a country probe, then the search):
        # keep the one with jobs, but carry the probe's facets over.
        if previous and isinstance(site, WorkdaySite):
            merged = json.loads(record["text"])
            earlier = json.loads(previous["text"])
            if not merged.get("facets") and earlier.get("facets"):
                merged["facets"] = earlier["facets"]
            record = {**record, "text": json.dumps(merged)}
        by_request[key] = record

    entries = []
    for (method, url), record in by_request.items():
        entry: dict[str, Any] = {
            "name": f"{site.name}: {method} {url}",
            "method": method,
            "url_pattern": re.escape(url),
        }
        is_xml = "xml" in record["content_type"] or record["text"].lstrip().startswith("<?xml")
        try:
            payload = None if is_xml else json.loads(record["text"])
        except json.JSONDecodeError:
            payload = None
        if payload is not None:
            entry["json"] = placeholder_dates(trim_json(payload, kept), now)
        else:
            body = record["text"]
            if is_xml:
                body = placeholder_rss_dates(trim_rss(body, kept), now)
            entry["content_type"] = record["content_type"] or "text/html"
            entry["body"] = body
        entries.append(entry)
    return entries


def build_file(entries: list[dict[str, Any]], now: datetime, boards: list[str]) -> dict[str, Any]:
    return {
        "_about": [
            f"Real job board responses recorded {now.date().isoformat()} by "
            "record_mock_responses.py, for running job-finder with no network (mock mode).",
            f"Recorded boards: {', '.join(boards)}. Each was cut down to a few jobs; every other "
            "board of the same kind returns no jobs.",
            "Job descriptions are the employers' own text, copied from their public listings.",
        ],
        "_how_to_match": [
            "For each request, use the first entry whose method matches and whose url_pattern "
            "(a regular expression) matches the whole URL without its query string.",
            "Query parameters and request bodies are ignored, so every search term gets the "
            "same results.",
            "Entries are ordered most specific first; later wildcard entries return an empty "
            "board for every other company of that type.",
            "A request no entry matches should get a 404.",
            "An entry has either 'json' (a JSON response) or 'body' (text, with 'content_type').",
        ],
        "_dates": [
            "Dates are written as {{days_ago:N|format}} so the jobs never go stale. Replace "
            "each one with the time N days before now (UTC) when loading the file.",
            "Formats: iso (2026-11-13T15:04:05+00:00), date (2026-11-13), epoch (seconds, as a "
            "JSON number), epoch_ms (milliseconds, as a JSON number), datetime "
            "(2026-11-13 15:04:05), rfc822 (Fri, 13 Nov 2026 15:04:05 +0000).",
            "When a placeholder is a whole JSON string value with format epoch or epoch_ms, "
            "replace the string with a number. Inside text bodies, replace it in place.",
        ],
        "responses": entries + EMPTY_BOARDS,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--per-board", type=int, default=DEFAULT_PER_BOARD,
                        help=f"jobs to keep from each board (default {DEFAULT_PER_BOARD})")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"where to write the file (default {DEFAULT_OUTPUT.name})")
    args = parser.parse_args(argv)
    if mock_mode.enabled():
        print(f"{mock_mode.MOCK_ENV_VAR} is on, so this would only record the mock responses. "
              "Run it without mock mode, on a computer with internet.")
        return 2

    now = datetime.now(timezone.utc)
    session = job_search.build_session()
    boards = pick_boards(job_search.resolve_sites(session))
    entries: list[dict[str, Any]] = []
    recorded: list[str] = []
    failed: list[str] = []
    for site in boards:
        print(f"Recording {site.name} ({site.kind})...", flush=True)
        try:
            recorder, kept = record_board(site, session, args.per_board)
        except (requests.RequestException, ValueError) as error:
            print(f"  FAILED: {type(error).__name__}: {error}")
            failed.append(site.name)
            continue
        board_entries = entries_for(site, recorder, kept, now)
        print(f"  kept {len(kept)} job(s), {len(board_entries)} response(s)")
        entries.extend(board_entries)
        recorded.append(site.name)

    if not entries:
        print("Nothing was recorded; no file written.")
        return 1
    args.output.write_text(json.dumps(build_file(entries, now, recorded), indent=2, ensure_ascii=False) + "\n")
    print(f"\nWrote {args.output} ({len(entries)} recorded responses + {len(EMPTY_BOARDS)} empty boards).")
    if failed:
        print(f"Not recorded (see errors above): {', '.join(failed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
