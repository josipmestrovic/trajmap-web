import sys
import types
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
CORE_DIR = ROOT / "vendor" / "trajmap"


def _load_core(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    monkeypatch.setitem(sys.modules, "mdtraj", types.ModuleType("mdtraj"))
    monkeypatch.syspath_prepend(str(CORE_DIR))
    monkeypatch.delitem(sys.modules, "TM_CORE", raising=False)
    import TM_CORE

    return TM_CORE


def test_app_imports():
    from app import create_app

    app = create_app()
    assert isinstance(app, Flask)


def test_public_pages_render_the_shared_shell():
    from app import create_app

    client = create_app().test_client()
    for path in ("/", "/analyze", "/samples", "/help"):
        response = client.get(path)
        assert response.status_code == 200, path
        text = response.get_data(as_text=True)
        assert 'id="main"' in text
        assert "css/tokens.css" in text
        assert "Skip to content" in text


_FUNDING = (
    "This work was supported by the MI-DNA Disc project, funded by the "
    "European Commission under the Horizon Europe – European Innovation "
    "Council (EIC) Transition Programme (Grant Agreement No. 101115215). "
    "This research was also supported by the European Union – "
    "NextGenerationEU, through the National Recovery and Resilience Plan "
    "2021–2026, under the institutional grants of the University of Zagreb, "
    "Faculty of Science."
)


def test_landing_has_the_citation_hero_and_funding_banner():
    from app import create_app

    client = create_app().test_client()
    page = client.get("/").get_data(as_text=True)
    assert "M. Kožić and B. Bertoša" in page
    assert "NAR Genomics and Bioinformatics" in page
    assert 'class="citation-bar"' in page
    assert page.index('class="citation-bar"') < page.index('class="hero"')
    assert 'href="https://doi.org/10.1093/nargab/lqad114"' in page
    assert "Please cite:" in page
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
    assert "TrajMap scientific core by M. Kožić &amp; B. Bertoša · Web application by" in page
    assert (
        '<a href="https://www.e-com.hr" target="_blank" rel="noopener noreferrer">E-COM</a>'
    ) in page
    assert "(PMF)" not in page
    assert 'class="site-footer-credit"' in page
    assert "img/trajmap-hero-map.webp" in page
    assert "img/unizg-logo.webp" in page
    assert "img/pmf-logo.webp" in page
    assert "img/funded-by-eu.webp" in page
    assert _FUNDING in page
    assert "Start analysis" in page
    assert "Browse samples" in page
    assert 'class="text-link"' in page
    assert 'class="text-link card-start"' in page
    assert 'class="text-link external-link"' in page
    assert "btn--ghost" not in page
    assert "Privacy &amp; data retention" in page
    assert 'href="https://github.com/josipmestrovic/trajmap-web/blob/main/LICENSE"' in page
    assert "Read full license" in page
    assert 'target="_blank"' in page
    assert "external-link-icon" in page
    assert 'rel="noopener noreferrer"' in page
    assert "CSV file" in page
    assert "Upload &amp; set parameters" in page
    assert "Get a private result link" in page
    assert "/analyze?sample=map" in page
    for key in ("preprocessing", "map", "shift", "average", "difference"):
        assert "/analyze?type=" + key in page
        assert "/analyze?sample=" + key in client.get("/samples").get_data(as_text=True)
    for path in (
        "/static/img/trajmap-hero-map.webp",
        "/static/img/unizg-logo.webp",
        "/static/img/pmf-logo.webp",
        "/static/img/funded-by-eu.webp",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.data, path


def test_landing_shows_the_live_average_cap_and_retention(monkeypatch):
    from app import config, create_app

    monkeypatch.setattr(config, "MAX_AVERAGE_MATRICES", 3)
    monkeypatch.setattr(config, "SESSION_RETENTION_DAYS", 12)
    page = create_app().test_client().get("/").get_data(as_text=True)
    assert "2 to 3" in page
    assert "kept for 12 days" in page


def test_unknown_browser_path_is_html_and_unknown_api_path_is_json():
    from app import create_app

    client = create_app().test_client()
    page = client.get("/does-not-exist")
    assert page.status_code == 404
    text = page.get_data(as_text=True)
    assert "Page not found" in text
    assert 'id="main"' in text
    assert "Skip to content" in text
    assert 'class="site-header"' in text
    assert 'href="/"' in text
    assert 'href="/analyze"' in text
    assert "New analysis" in text
    assert 'class="site-footer"' not in text
    api = client.get("/api/does-not-exist")
    assert api.status_code == 404
    assert api.is_json
    assert api.get_json() == {"error": "Not found."}
    result = client.get("/result/abc")
    result_text = result.get_data(as_text=True)
    assert result.status_code == 404
    assert "Result not found. Check the link you were given." in result_text
    assert "Page not found" not in result_text
    assert result.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert result.headers["Referrer-Policy"] == "no-referrer"
    assert result.headers["Cache-Control"] == "no-store"
    assert 'class="site-footer"' not in result_text


def test_analyze_page_has_tabs_dialog_and_average_error_slots():
    from app import create_app

    page = create_app().test_client().get("/analyze").get_data(as_text=True)
    for section_id in (
        "preprocess-section",
        "map-section",
        "shift-section",
        "average-section",
        "difference-section",
    ):
        assert f'id="{section_id}"' in page
    assert 'role="tablist"' in page
    assert 'id="tab-preprocessing"' in page
    assert "New analysis" in page
    assert "Choose an analysis" in page
    assert "Select an analysis above" in page
    assert 'id="preprocess-section"' in page
    assert 'id="analysis-empty"' in page
    assert "Drag &amp; drop a file, or browse" in page
    assert "Submit analysis" in page
    assert "Output: PNG (800 DPI)." in page
    assert 'href="/samples"' in page
    assert "Current limits" in page
    assert "About this analysis" in page
    assert 'id="about-help"' in page
    assert 'id="multi-chain-dialog"' in page
    assert 'href="/help#multi-chain"' in page
    assert 'id="average-comparable"' in page
    assert 'id="difference-comparable"' in page
    average_html = page.split('id="average-section"', 1)[1].split('id="difference-section"', 1)[0]
    difference_html = page.split('id="difference-section"', 1)[1]
    assert "Parameters" not in average_html
    assert "Parameters" not in difference_html.split("submit-box", 1)[0]
    assert average_html.index('id="average-comparable"') < average_html.index("submit-box")
    assert difference_html.index('id="difference-comparable"') < difference_html.index("submit-box")
    assert 'data-error-for="csv_paths[0]"' in page
    assert 'data-error-for="csv_paths[1]"' in page
    assert 'data-error-for="csv_paths"' in page
    assert 'id="shift-title"' in page
    assert 'id="shift-label"' in page
    assert "n_residues" not in page
    assert "/results/" not in page
    assert 'class="site-footer"' not in page


def test_funding_banner_is_landing_only():
    from app import create_app

    client = create_app().test_client()
    for path in ("/samples", "/help", "/analyze"):
        page = client.get(path).get_data(as_text=True)
        assert _FUNDING not in page
        assert "img/unizg-logo.webp" not in page
        assert "img/pmf-logo.webp" not in page
        assert "img/funded-by-eu.webp" not in page


def test_action_links_share_the_tertiary_text_link_style():
    from app import create_app

    client = create_app().test_client()
    landing = client.get("/").get_data(as_text=True)
    analyze = client.get("/analyze").get_data(as_text=True)
    samples = client.get("/samples").get_data(as_text=True)
    help_page = client.get("/help").get_data(as_text=True)
    css = (
        (ROOT / "app" / "static" / "css" / "components.css").read_text(encoding="utf-8")
        + (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    )

    assert landing.count('class="text-link card-start"') == 5
    assert 'href="/samples">Browse samples</a>' in landing
    assert 'class="btn btn--ghost"' not in landing
    assert 'class="text-link" href="/samples">Browse samples</a>' in analyze
    assert 'id="sample-banner-read" class="text-link"' in analyze
    assert 'id="about-help" class="text-link"' in analyze
    assert 'class="text-link" href="/help#multi-chain"' in analyze
    assert samples.count('class="text-link" href="/example/') == 5
    assert 'class="text-link" href="/samples/files/' in samples
    assert 'class="text-link" href="/samples">Browse the sample catalog</a>' in help_page
    assert ".text-link" in css
    assert ".text-link:hover" in css
    assert "text-decoration: underline" in css.split(".text-link:hover", 1)[1][:180]
    assert ".btn--ghost" not in css
    secondary_hover = css.split("\n.btn--secondary:hover {", 1)[1][:180]
    assert "background: rgb(39 35 96 / 0.08)" in secondary_hover
    assert "border-color: rgb(39 35 96 / 0.08)" in secondary_hover
    assert "color: var(--brand-primary)" in secondary_hover
    assert "opacity:" not in secondary_hover


def test_page_background_headings_and_header_nav_are_refined():
    from app import create_app

    client = create_app().test_client()
    style = client.get("/static/style.css").get_data(as_text=True)
    components = client.get("/static/css/components.css").get_data(as_text=True)
    tokens = client.get("/static/css/tokens.css").get_data(as_text=True)

    assert "background: #fdfdfd" in style or "--bg-page: #fdfdfd" in tokens
    heading_rule = style.split("h1, h2, h3", 1)[1][:220]
    assert "font-weight: 500" in heading_rule or "font-weight: var(--font-weight-medium)" in heading_rule
    nav_hover = components.split(".site-nav a:hover", 1)[1][:280]
    assert "text-decoration: underline" in nav_hover
    assert "background:" not in nav_hover.split("}", 1)[0]
    assert "color: var(--brand-accent)" not in nav_hover.split("}", 1)[0]


def test_buttons_use_the_pill_shape():
    from app import create_app

    client = create_app().test_client()
    components = client.get("/static/css/components.css").get_data(as_text=True).replace("\r\n", "\n")
    style = client.get("/static/style.css").get_data(as_text=True).replace("\r\n", "\n")
    btn_rule = components.split(".btn,\n.button {", 1)[1][:400]
    assert "border-radius: 999px" in btn_rule
    assert "padding: 0.5rem 2rem" in btn_rule
    assert "letter-spacing: 0.02em" in btn_rule
    file_btn = style.split(".file-like-btn {", 1)[1][:360]
    assert "border-radius: 999px" in file_btn
    assert "letter-spacing: 0.02em" in file_btn


def test_analyze_choose_section_has_extra_top_spacing():
    from app import create_app

    client = create_app().test_client()
    page = client.get("/analyze").get_data(as_text=True)
    style = client.get("/static/style.css").get_data(as_text=True).replace("\r\n", "\n")
    assert 'id="choose-heading"' in page
    assert 'class="choose-analysis"' in page
    rule = style.split(".choose-analysis {", 1)[1][:160]
    assert "margin-top: var(--space-6)" in rule


def test_form_controls_share_width_chevron_and_radio_spacing():
    from app import create_app

    client = create_app().test_client()
    analyze = client.get("/analyze").get_data(as_text=True)
    components = client.get("/static/css/components.css").get_data(as_text=True).replace("\r\n", "\n")
    style = client.get("/static/style.css").get_data(as_text=True).replace("\r\n", "\n")

    for select_id in ("molecule-type", "map-cmap", "shift-color"):
        assert f'id="{select_id}"' in analyze
    select_rule = components.split(".field select {", 1)[1][:420]
    assert "appearance: none" in select_rule
    assert "padding-right:" in select_rule
    assert "background-image:" in select_rule
    width_rule = components.split(".field input[type=\"text\"]", 1)[1][:280]
    assert "width: 100%" in width_rule
    tab_rule = style.split(".analysis-tab {", 1)[1][:220]
    assert "gap: var(--space-3)" in tab_rule or "gap: var(--space-4)" in tab_rule


def test_core_import_does_not_prompt_or_write(monkeypatch, tmp_path):
    before = set(tmp_path.iterdir())
    core = _load_core(monkeypatch, tmp_path)
    assert core.matrix_average
    assert set(tmp_path.iterdir()) == before


def test_matrix_average_rejects_one_matrix(monkeypatch, tmp_path):
    core = _load_core(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="At least two matrices are required."):
        core.matrix_average(object())
