"""HTTP client for the Nijam API, stdlib urllib only (no requests).

Every call is soft-fail: on any error it logs a `[nijam]` warning and returns
None/!ok. The plugin must never break a user's test run, so nothing here raises.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from . import log
from .limit import limit_notice
from .models import CreateRunPayload, FinalizeRunPayload, PlanRunPayload, TestExecution

_DEFAULT_API_URL = "https://api.nijam.dev"
_TIMEOUT_S = 30


class NijamClient:
    def __init__(self, api_key: str, api_url: str | None = None) -> None:
        self._api_key = api_key
        # Treat an unset OR blank api_url as "use the default".
        base = (api_url or "").strip() or _DEFAULT_API_URL
        self._base_url = base.rstrip("/")
        # Set by the first HTTP 402 (monthly test limit reached). From then on the only
        # request still sent is the one that finalizes the run, so it is not left open.
        self._limit_reached = False

    @property
    def limit_reached(self) -> bool:
        """True once the API has answered 402: results are no longer being sent."""
        return self._limit_reached

    def _send(
        self, method: str, path: str, body: object, *, after_limit: bool = False
    ) -> bytes | None:
        """POST/PATCH a JSON body. Returns response bytes on success, else None.

        Once the monthly test limit is reached nothing is sent (None, no request, no
        log) unless the caller passes `after_limit=True`.
        """
        if self._limit_reached and not after_limit:
            return None
        url = f"{self._base_url}{path}"
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as res:
                return bytes(res.read())
        except urllib.error.HTTPError as err:
            if err.code == 402:
                self._report_limit(err)
            else:
                log.warn(f"{method} {path} -> {err.code}")
            return None
        except Exception as err:  # URLError, timeout, DNS, TLS, …
            log.warn(f"{method} {url} failed: {err}")
            return None

    def _report_limit(self, err: urllib.error.HTTPError) -> None:
        """HTTP 402: the organization's monthly test limit is reached. Say so once per
        run, then stop sending results. The test run itself is never affected."""
        if self._limit_reached:
            return
        self._limit_reached = True
        try:
            body = bytes(err.read())
        except Exception:
            body = b""
        for line in limit_notice(body, self._base_url):
            log.warn(line)

    def _get(self, path: str) -> bytes | None:
        """GET a path. Returns response bytes on success, else None (soft-fail)."""
        url = f"{self._base_url}{path}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={"Authorization": f"Bearer {self._api_key}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as res:
                return bytes(res.read())
        except urllib.error.HTTPError as err:
            log.warn(f"GET {path} -> {err.code}")
            return None
        except Exception as err:  # URLError, timeout, DNS, TLS, …
            log.warn(f"GET {url} failed: {err}")
            return None

    def fetch_failed_tests(
        self, project_id: str, ci_run_id: str, attempt: int | None = None
    ) -> dict[str, object] | None:
        """Fetch the previous run's failed tests for a CI run (re-run only those).

        Returns the parsed {runId, ciRunId, attempt, tests} or None on any failure
        (the caller then runs the full suite).
        """
        query = {"ciRunId": ci_run_id}
        if attempt is not None:
            query["attempt"] = str(attempt)
        qs = urllib.parse.urlencode(query)
        raw = self._get(f"/v1/projects/{project_id}/failed-tests?{qs}")
        if raw is None:
            return None
        try:
            data: dict[str, object] = json.loads(raw)
            return data
        except Exception:
            log.warn("GET /failed-tests returned an unparseable body")
            return None

    def create_run(self, payload: CreateRunPayload) -> dict[str, object] | None:
        """Open a run. Returns {id, url?} or None if the call failed."""
        raw = self._send("POST", "/v1/runs", payload.to_dict())
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except Exception:
            log.warn("POST /v1/runs returned an unparseable body")
            return None
        run_id = data.get("id") or (data.get("run") or {}).get("id")
        if not run_id:
            log.warn("POST /v1/runs returned no run id")
            return None
        return {"id": run_id, "url": data.get("url")}

    def plan(self, run_id: str, payload: PlanRunPayload) -> None:
        """Report the run's planned total + test files up front. Soft-fails like the rest."""
        self._send("POST", f"/v1/runs/{run_id}/plan", payload.to_dict())

    def send_executions(self, run_id: str, executions: list[TestExecution]) -> None:
        """Flush a batch of executions. Failed flushes drop the batch (no retry)."""
        body = {"executions": [e.to_dict() for e in executions]}
        self._send("POST", f"/v1/runs/{run_id}/executions", body)

    def upload_source(self, run_id: str, file: str, content: str) -> None:
        """Upload a test file's source for a run (opt-in). Soft-fails like the rest."""
        self._send("POST", f"/v1/runs/{run_id}/source", {"file": file, "content": content})

    def finalize_run(self, run_id: str, payload: FinalizeRunPayload) -> None:
        """Finalize a run with its summary + status. Sent even after the monthly test
        limit is reached, otherwise the run would stay open on the server."""
        self._send("PATCH", f"/v1/runs/{run_id}", payload.to_dict(), after_limit=True)
