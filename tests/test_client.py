"""NijamClient at the monthly test limit (HTTP 402): what it logs, and what it stops sending."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from email.message import Message

import pytest

from nijam_pytest import log
from nijam_pytest.client import NijamClient
from nijam_pytest.limit import limit_notice
from nijam_pytest.models import FinalizeRunPayload, PlanRunPayload, RunStats

# What the API answers at the monthly test limit (HTTP 402).
LIMIT_BODY = json.dumps(
    {
        "error": {
            "code": "USAGE_LIMIT_REACHED",
            "message": "Monthly test limit reached for this organization.",
            "details": {"limit": 100, "tests": 112, "resetsAt": "2026-12-15T00:00:00.000Z"},
        }
    }
).encode()
# Older API versions: same status, no `details`.
NO_DETAILS_BODY = json.dumps(
    {"error": {"code": "USAGE_LIMIT_REACHED", "message": "Monthly test limit reached."}}
).encode()

REACHED = "Monthly test limit reached for this organization"
NOT_RECORDED = "Results past the limit were not recorded."
SELF_HOST = (
    "Your test run is unaffected. No limit on your own instance: https://nijam.dev/self-host"
)


class FakeApi:
    """Stands in for `urllib.request.urlopen`: records each request and answers it
    with `status` and `body`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.status = 200
        self.body = b'{"ok":true}'

    def __call__(self, req: urllib.request.Request, timeout: float = 0) -> io.BytesIO:
        self.calls.append((req.get_method(), req.full_url))
        if self.status >= 400:
            raise urllib.error.HTTPError(
                req.full_url, self.status, "error", Message(), io.BytesIO(self.body)
            )
        return io.BytesIO(self.body)

    def answer(self, status: int, body: bytes) -> None:
        self.status = status
        self.body = body


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    fake = FakeApi()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    log.set_silent(False)
    return fake


def logged(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().err.splitlines()


def test_nijam_dev_logs_all_three_lines_each_prefixed_once(
    api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.answer(402, LIMIT_BODY)
    client = NijamClient("key")

    client.send_executions("run-1", [])

    assert logged(capsys) == [
        f"[nijam] {REACHED} (112 of 100).",
        f"[nijam] {NOT_RECORDED} Reporting resumes Dec 15, 2026.",
        f"[nijam] {SELF_HOST}",
    ]


def test_another_host_leaves_the_nijam_dev_line_out(
    api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.answer(402, LIMIT_BODY)
    client = NijamClient("key", "https://nijam.example.com")

    client.send_executions("run-1", [])

    assert logged(capsys) == [
        f"[nijam] {REACHED} (112 of 100).",
        f"[nijam] {NOT_RECORDED} Reporting resumes Dec 15, 2026.",
    ]


def test_no_details_falls_back_to_the_short_lines(
    api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.answer(402, NO_DETAILS_BODY)
    client = NijamClient("key")

    client.send_executions("run-1", [])

    assert logged(capsys) == [
        f"[nijam] {REACHED}.",
        f"[nijam] {NOT_RECORDED}",
        f"[nijam] {SELF_HOST}",
    ]


def test_non_json_body_falls_back_to_the_short_lines(
    api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.answer(402, b"<html><body>402 Payment Required</body></html>")
    client = NijamClient("key", "http://localhost:8787")

    client.send_executions("run-1", [])

    assert logged(capsys) == [f"[nijam] {REACHED}.", f"[nijam] {NOT_RECORDED}"]


def test_after_the_first_402_results_are_skipped_silently_and_the_run_is_still_finalized(
    api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.answer(402, LIMIT_BODY)
    client = NijamClient("key")
    assert client.limit_reached is False

    client.send_executions("run-1", [])
    assert client.limit_reached is True
    assert len(api.calls) == 1
    assert len(logged(capsys)) == 3

    client.send_executions("run-1", [])
    client.upload_source("run-1", "test_a.py", "def test_a(): ...")
    client.plan("run-1", PlanRunPayload(plannedTotal=1, plannedFiles=["test_a.py"]))
    assert len(api.calls) == 1
    assert logged(capsys) == []

    api.answer(200, b'{"ok":true}')
    client.finalize_run(
        "run-1",
        FinalizeRunPayload(status="passed", finishedAt="2026-12-09T10:00:00Z", stats=RunStats()),
    )
    assert api.calls[1:] == [("PATCH", "https://api.nijam.dev/v1/runs/run-1")]
    assert logged(capsys) == []


def test_other_error_statuses_keep_their_warning_and_do_not_stop_reporting(
    api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.answer(500, b"nope")
    client = NijamClient("key")

    client.send_executions("run-1", [])
    client.send_executions("run-1", [])

    assert client.limit_reached is False
    assert len(api.calls) == 2
    assert logged(capsys) == [
        "[nijam] POST /v1/runs/run-1/executions -> 500",
        "[nijam] POST /v1/runs/run-1/executions -> 500",
    ]


def body(details: object) -> bytes:
    return json.dumps({"error": {"code": "USAGE_LIMIT_REACHED", "details": details}}).encode()


def test_limit_notice_missing_tests_shows_the_limit_on_both_sides() -> None:
    lines = limit_notice(body({"limit": 100}), "https://selfhosted.test")
    assert lines == [f"{REACHED} (100 of 100).", NOT_RECORDED]


def test_limit_notice_missing_limit_drops_the_parentheses() -> None:
    lines = limit_notice(body({"tests": 112}), "https://selfhosted.test")
    assert lines == [f"{REACHED}.", NOT_RECORDED]


def test_limit_notice_wrongly_typed_details_are_ignored() -> None:
    details = {"limit": "100", "tests": None, "resetsAt": 1765756800000}
    lines = limit_notice(body(details), "https://selfhosted.test")
    assert lines == [f"{REACHED}.", NOT_RECORDED]


def test_limit_notice_whole_floats_print_as_integers() -> None:
    lines = limit_notice(body({"limit": 100.0, "tests": 0}), "https://selfhosted.test")
    assert lines[0] == f"{REACHED} (0 of 100)."


@pytest.mark.parametrize(
    ("resets_at", "expected"),
    [
        ("2027-01-05T00:00:00.000Z", "Jan 5, 2027"),
        # 02:00 at +05:30 is still the 14th in UTC.
        ("2026-12-15T02:00:00+05:30", "Dec 14, 2026"),
        ("2026-12-15", "Dec 15, 2026"),
    ],
)
def test_limit_notice_reset_date_is_the_utc_date_with_no_leading_zero(
    resets_at: str, expected: str
) -> None:
    lines = limit_notice(body({"limit": 100, "resetsAt": resets_at}), "https://selfhosted.test")
    assert lines[1] == f"{NOT_RECORDED} Reporting resumes {expected}."


@pytest.mark.parametrize(
    "resets_at", ["", "soon", "2026-13-45T00:00:00.000Z", "2026-12-15T00:00:00"]
)
def test_limit_notice_unparseable_reset_date_is_left_out(resets_at: str) -> None:
    lines = limit_notice(body({"limit": 100, "resetsAt": resets_at}), "https://selfhosted.test")
    assert lines[1] == NOT_RECORDED


@pytest.mark.parametrize(
    ("api_url", "count"),
    [
        ("https://api.nijam.dev", 3),
        ("https://nijam.dev", 3),
        ("https://API.NIJAM.DEV/", 3),
        ("https://notnijam.dev", 2),
        ("https://nijam.dev.example.com", 2),
        ("http://localhost:8787", 2),
        ("not a url", 2),
    ],
)
def test_limit_notice_only_nijam_dev_and_its_subdomains_get_the_self_host_line(
    api_url: str, count: int
) -> None:
    assert len(limit_notice(LIMIT_BODY, api_url)) == count


@pytest.mark.parametrize(
    "raw",
    [b"", b"null", b"[]", b'"402"', b'{"error":null}', b'{"error":{"details":[]}}', b"\xff\xfe"],
)
def test_limit_notice_odd_bodies_never_raise(raw: bytes) -> None:
    assert limit_notice(raw, "https://selfhosted.test") == [f"{REACHED}.", NOT_RECORDED]
