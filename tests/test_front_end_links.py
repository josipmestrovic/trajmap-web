"""Browser pages must not keep the old result URLs.

results.html is the old session page. It stays until PR 3f and is not scanned.
A path results/<job id>/<file> with no leading slash is a server input, not a
URL the browser opens. /api/results/<token>/... is the token download, so a
bare check for /results/ would reject it. The old page is /results/ only when
/api does not come immediately before it.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD_DOWNLOAD = re.compile(r"/api/results/files")
OLD_PAGE = re.compile(r"(?<!/api)/results/")
OLD_POLL = re.compile(r"/api/jobs/\$\{(?!encodeURIComponent\(token\))")


def _old_result_link(text: str):
    return OLD_DOWNLOAD.search(text) or OLD_PAGE.search(text) or OLD_POLL.search(text)


def test_the_checker_allows_a_token_download_and_rejects_the_old_page():
    assert _old_result_link("/api/results/${token}/map.png") is None
    assert _old_result_link("/results/${jobId}") is not None


def test_the_front_end_has_no_old_result_links():
    paths = list((ROOT / "app" / "static").glob("*.js"))
    paths += [
        path
        for path in (ROOT / "app" / "templates").glob("*.html")
        if path.name != "results.html"
    ]
    offenders = [path.name for path in paths if _old_result_link(path.read_text(encoding="utf-8"))]
    assert offenders == []
