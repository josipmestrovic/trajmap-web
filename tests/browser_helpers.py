"""Live Flask server and Playwright helpers for the analyze page tests.

The browser tests mock upload, job create, and job poll. The page, static
files, /api/limits, and /api/samples still come from the real app.
"""

from __future__ import annotations

import json
import os
import threading
from urllib.parse import urlparse

import pytest

TOKEN = "A" * 43
CHILD_TOKEN = "B" * 43
JOB_ID = "ab" * 16
_INSTALL = "python -m playwright install chromium"


def require_chromium() -> None:
    """Skip on a laptop without Chromium. Fail in CI, where the browser must run."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _missing("Playwright is not installed.")
        return
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            browser.close()
    except Exception as error:
        _missing(f"Chromium is not installed ({error}). Run `{_INSTALL}`.")


def _missing(message: str) -> None:
    if os.environ.get("CI", "").lower() in {"1", "true", "yes"}:
        pytest.fail(message)
    pytest.skip(message)


class AnalyzeApi:
    """Records mocked analyze requests and returns the answers a test sets."""

    def __init__(self) -> None:
        self.uploads: list[dict] = []
        self.jobs: list[dict] = []
        self.polls: list[str] = []
        self.upload_status = 200
        self.upload_body = {
            "path": "uploads/mock_file",
            "name": "mock_file",
            "size_bytes": 12,
            "detected": {"n_residues": 60, "n_frames": 50},
        }
        self.create_status = 200
        self.create_body = {"job_id": JOB_ID, "status": "queued", "token": TOKEN}
        self.poll_queue: list[dict] = []
        self.poll_body = {
            "status": "finished",
            "metadata": {"n_residues": 60, "n_frames": 50},
            "outputs": [
                {"id": "matrix.csv", "label": "matrix.csv", "size_bytes": 10},
                {"id": "traj2pdb_output.pdb", "label": "traj2pdb_output.pdb", "size_bytes": 20},
            ],
        }

    def handle(self, route) -> None:
        request = route.request
        path = urlparse(request.url).path
        if path == "/api/upload" and request.method == "POST":
            self.uploads.append({"url": request.url})
            route.fulfill(
                status=self.upload_status,
                content_type="application/json",
                body=json.dumps(self.upload_body),
            )
            return
        if path == "/api/jobs" and request.method == "POST":
            payload = request.post_data_json or {}
            self.jobs.append(payload)
            route.fulfill(
                status=self.create_status,
                content_type="application/json",
                body=json.dumps(self.create_body),
            )
            return
        if path.startswith("/api/jobs/") and request.method == "GET":
            token = path.rsplit("/", 1)[-1]
            self.polls.append(token)
            body = self.poll_queue.pop(0) if self.poll_queue else self.poll_body
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(body),
            )
            return
        route.continue_()


def install_api(page, api: AnalyzeApi) -> None:
    page.route("**/api/upload", api.handle)
    page.route("**/api/jobs", api.handle)
    page.route("**/api/jobs/**", api.handle)


def start_live_server():
    """Serve the real app on an ephemeral local port."""
    from werkzeug.serving import make_server

    from app import create_app

    app = create_app()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"
