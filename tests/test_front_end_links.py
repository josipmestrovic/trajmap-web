"""Browser pages must not keep the old result URLs.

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


def test_result_js_reads_the_panel_urls():
    text = (ROOT / "app" / "static" / "result.js").read_text(encoding="utf-8")
    assert "panel.dataset.renderUrl" in text
    assert "panel.dataset.latestUrl" in text
    assert "panel.dataset.fileUrl" in text
    assert "/api/jobs/" not in text
    assert "previewPanel && latest && latest.revision < accepted" in text
    assert "pollSeq" in text
    assert 'fullSize.href = url + (url.includes("?") ? "&" : "?") + "inline=1"' in text


def test_the_progress_bar_respects_reduced_motion():
    text = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    assert "@media (prefers-reduced-motion: reduce)" in text
    assert ".progress-indeterminate::before" in text
    block = text.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "animation: none" in block
    assert "width: 100%" in block


def test_the_front_end_has_no_old_result_links():
    paths = list((ROOT / "app" / "static").glob("*.js"))
    paths += list((ROOT / "app" / "templates").glob("*.html"))
    offenders = [path.name for path in paths if _old_result_link(path.read_text(encoding="utf-8"))]
    assert offenders == []


_EXTERNAL_FONT = (
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "googleapis.com",
    "cdn.jsdelivr.net",
    "unpkg.com",
)


def _frontend_text_files():
    static = ROOT / "app" / "static"
    paths = list(static.glob("*.css"))
    paths += list((static / "css").glob("*.css"))
    paths += list(static.glob("*.js"))
    paths += list((ROOT / "app" / "templates").glob("*.html"))
    return paths


def test_the_shell_uses_self_hosted_assets_and_the_brand_links():
    from app import create_app

    client = create_app().test_client()
    landing = client.get("/").get_data(as_text=True)
    analyze = client.get("/analyze").get_data(as_text=True)
    samples = client.get("/samples").get_data(as_text=True)
    help_page = client.get("/help").get_data(as_text=True)

    for page in (landing, analyze, samples, help_page):
        assert 'href="#main"' in page
        assert "Skip to content" in page
        assert 'class="site-header"' in page
        assert 'class="brand"' in page
        assert 'src="/static/img/trajmap-logo.svg"' in page
        assert 'alt="TrajMap"' in page
        assert ">TrajMap</a>" not in page
        assert "TrajMap" in page
        assert 'href="/"' in page
        assert ">Home</a>" in page
        assert 'alt="MI-DNA Disc"' in page
        assert 'href="https://www.midnadisc.eu/"' in page
        assert 'target="_blank"' in page
        assert 'rel="noopener noreferrer"' in page
        assert "img/mi-dna-disc-negative-colour.webp" in page
        assert 'class="header-divider"' in page
        assert page.index('class="site-nav"') < page.index('class="header-divider"')
        assert page.index('class="header-divider"') < page.index('class="header-logo"')
        assert "img/favicon.png" in page
        assert "img/favicon-192.png" in page
        assert "css/tokens.css" in page
        assert "css/components.css" in page
        assert "TrajMap webserver" not in page

    for page in (landing, samples, help_page):
        assert "University of Zagreb, Faculty of Science · MI-DNA Disc" in page
        assert "Please cite:" in page
        assert "No login · No tracking · No third-party cookies" in page
        assert ">GitHub</a>" in page
        assert ">MIT License</a>" in page
        assert ">NAR 2024</a>" in page
        assert (
            '<a href="https://github.com/josipmestrovic/trajmap-web" '
            'target="_blank" rel="noopener noreferrer">GitHub</a>'
        ) in page
        assert (
            '<a href="https://github.com/josipmestrovic/trajmap-web/blob/main/LICENSE" '
            'target="_blank" rel="noopener noreferrer">MIT License</a>'
        ) in page
        assert (
            '<a href="https://doi.org/10.1093/nargab/lqad114" '
            'target="_blank" rel="noopener noreferrer">NAR 2024</a>'
        ) in page
        assert 'href="/analyze">Analyze</a>' in page
        assert 'href="/samples">Samples</a>' in page
        assert 'href="/help">Help</a>' in page
        assert "TrajMap scientific core by M. Kožić &amp; B. Bertoša · Web application by" in page
        assert (
            '<a href="https://www.e-com.hr" target="_blank" rel="noopener noreferrer">E-COM</a>'
        ) in page
        assert "(PMF)" not in page
        assert 'class="site-footer-credit"' in page
    assert 'class="site-footer"' not in analyze
    assert "Please cite:" not in analyze
    assert "Web application by" not in analyze

    assert 'href="/" aria-current="page"' in landing
    assert 'href="/analyze" aria-current="page"' in analyze
    assert 'href="/samples" aria-current="page"' in samples
    assert 'href="/help" aria-current="page"' in help_page
    assert 'href="/" aria-current="page"' not in analyze
    assert 'href="/" aria-current="page"' not in samples
    assert 'href="/" aria-current="page"' not in help_page

    for path in (
        "/static/css/tokens.css",
        "/static/css/components.css",
        "/static/style.css",
        "/static/fonts/Inter-Regular.woff2",
        "/static/fonts/Inter-Medium.woff2",
        "/static/fonts/Inter-SemiBold.woff2",
        "/static/fonts/Inter-Bold.woff2",
        "/static/fonts/OFL.txt",
        "/static/img/favicon.png",
        "/static/img/favicon-192.png",
        "/static/img/mi-dna-disc-negative-colour.webp",
        "/static/img/trajmap-hero-map.webp",
        "/static/img/unizg-logo.webp",
        "/static/img/pmf-logo.webp",
        "/static/img/funded-by-eu.webp",
        "/static/img/trajmap-wordmark-white.webp",
        "/static/img/trajmap-wordmark-dark.webp",
        "/static/img/trajmap-logo.svg",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.data, path


def test_frontend_files_do_not_load_external_fonts_or_cdns():
    offenders = []
    for path in _frontend_text_files():
        text = path.read_text(encoding="utf-8")
        if any(host in text for host in _EXTERNAL_FONT):
            offenders.append(path.name)
    assert offenders == []
    footer_css = (ROOT / "app" / "static" / "css" / "components.css").read_text(encoding="utf-8")
    divider = footer_css.split(".header-divider", 1)[1][:220]
    assert "width: 2px" in divider
    assert "rgba(255, 255, 255, 0.5)" in divider
    assert ".site-footer-credit" in footer_css
    assert "text-align: center" in footer_css.split(".site-footer-credit", 1)[1][:200]
    tokens = (ROOT / "app" / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
    assert 'font-family: "Inter"' in tokens
    assert "font-display: swap" in tokens
    assert "--brand-primary: #272360" in tokens
    assert "--brand-accent: #19b59f" in tokens
    assert "--brand-accent-dark: #0f6b5c" in tokens
    assert (ROOT / "app" / "static" / "fonts" / "OFL.txt").read_text(encoding="utf-8").startswith(
        "Copyright (c) 2016 The Inter Project Authors"
    )
