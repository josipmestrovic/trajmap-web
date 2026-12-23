"""Headless Chromium tests for app/static/analyze.js.

Upload, job create, and job poll are mocked. The page itself is the real
Flask app. A missing Chromium skips these tests on a laptop and fails in CI.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from browser_helpers import (  # noqa: E402
    CHILD_TOKEN,
    TOKEN,
    AnalyzeApi,
    install_api,
    require_chromium,
    start_live_server,
)

SECTIONS = {
    "preprocessing": "preprocess-section",
    "map": "map-section",
    "shift": "shift-section",
    "average": "average-section",
    "difference": "difference-section",
}


@pytest.fixture(scope="module")
def chromium_ready():
    require_chromium()


@pytest.fixture
def live_server(chromium_ready):
    server, base = start_live_server()
    try:
        yield base
    finally:
        server.shutdown()


@pytest.fixture
def page(live_server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context()
        opened = context.new_page()
        opened.base_url = live_server
        try:
            yield opened
        finally:
            context.close()
            browser.close()


@pytest.fixture
def api(page):
    mocked = AnalyzeApi()
    install_api(page, mocked)
    return mocked


def _goto(page, path="/analyze"):
    page.goto(page.base_url + path, wait_until="domcontentloaded")
    page.wait_for_selector("#tab-map")


def _visible(page, analysis):
    section = page.locator("#" + SECTIONS[analysis])
    assert section.is_visible()
    assert page.locator("#tab-" + analysis).get_attribute("aria-selected") == "true"
    for key, section_id in SECTIONS.items():
        if key != analysis:
            assert page.locator("#" + section_id).is_hidden()


def _tiny(tmp_path, name, text="ATOM\n"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _csv(tmp_path, name):
    return _tiny(tmp_path, name, "1,2\n,3\n")


def _wait_for_result_redirect(page):
    page.wait_for_url("**/result/**")


def test_plain_analyze_starts_with_no_analysis_selected(page):
    _goto(page)
    assert page.locator("#analysis-empty").is_visible()
    assert page.locator("#analyze-layout").is_hidden()
    for analysis in SECTIONS:
        assert page.locator("#tab-" + analysis).get_attribute("aria-selected") == "false"
        assert page.locator("#" + SECTIONS[analysis]).is_hidden()
    page.locator("#tab-map").click()
    _visible(page, "map")
    assert page.locator("#analysis-empty").is_hidden()


def test_tabs_switch_between_the_five_analyses(page):
    _goto(page)
    for analysis in ("map", "shift", "average", "difference", "preprocessing"):
        page.locator("#tab-" + analysis).click()
        _visible(page, analysis)


def test_type_shift_opens_the_shift_tab(page):
    _goto(page, "/analyze?type=shift")
    _visible(page, "shift")


def test_an_unknown_type_selects_no_analysis(page):
    _goto(page, "/analyze?type=unknown")
    assert page.locator("#analysis-empty").is_visible()
    assert page.locator("#analyze-layout").is_hidden()
    assert page.locator("#tab-preprocessing").get_attribute("aria-selected") == "false"


def test_the_multi_chain_dialog_opens_and_closes(page):
    _goto(page, "/analyze?type=preprocessing")
    dialog = page.locator("#multi-chain-dialog")
    assert dialog.is_hidden()
    page.locator("#multi-chain-open").click()
    assert dialog.is_visible()
    page.locator("#multi-chain-dialog button").click()
    assert dialog.is_hidden()


def test_preprocessing_uses_the_topology_when_the_trajectory_is_empty(page, api, tmp_path):
    api.upload_body = {
        "path": "uploads/mock_topology.pdb",
        "name": "topology.pdb",
        "size_bytes": 12,
        "detected": {"n_residues": 60, "n_frames": 50},
    }
    _goto(page, "/analyze?type=preprocessing")
    page.locator("#topology-file").set_input_files(_tiny(tmp_path, "topology.pdb"))
    page.wait_for_selector("text=Detected: 60 residues × 50 frames.")
    page.locator("#pdb-both").check()
    page.locator("#preproc-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["function"] == "preprocess"
    assert api.jobs[0]["params"]["topology_path"] == "uploads/mock_topology.pdb"
    assert api.jobs[0]["params"]["trajectory_path"] == "uploads/mock_topology.pdb"


def test_preprocessing_says_it_is_redirecting_and_opens_the_result(page, api, tmp_path):
    _goto(page, "/analyze?type=preprocessing")
    page.locator("#topology-file").set_input_files(_tiny(tmp_path, "topology.pdb"))
    page.wait_for_selector(".upload-note")
    page.locator("#pdb-both").check()
    page.locator("#preproc-run").click()
    page.wait_for_selector("text=Redirecting to result page")
    assert page.locator("#preproc-run").is_disabled()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["function"] == "preprocess"


def test_seismic_colormap_keeps_a_symmetric_range(page):
    _goto(page)
    page.locator("#tab-map").click()
    page.locator("#map-cmap").select_option("1")
    assert page.locator("#map-vmin").input_value() == "-7"
    assert page.locator("#map-vmax").input_value() == "7"
    page.locator("#map-vmax").fill("3")
    page.locator("#map-vmax").dispatch_event("input")
    assert page.locator("#map-vmin").input_value() == "-3"
    assert page.locator("#map-vmax").input_value() == "3"
    page.locator("#map-cmap").select_option("3")
    assert page.locator("#map-vmin").input_value() == "-3"
    page.locator("#map-cmap").select_option("0")
    assert page.locator("#map-vmin").input_value() == "-3"
    page.locator("#map-cmap").select_option("1")
    page.locator("#map-vmin").fill("-7")
    page.locator("#map-vmax").fill("7")
    page.reload()
    page.locator("#tab-map").click()
    page.locator("#map-cmap").select_option("1")
    page.locator("#map-cmap").select_option("2")
    assert page.locator("#map-vmin").input_value() == "0"
    assert page.locator("#map-vmax").input_value() == "7"


def test_from_mode_hides_other_analyses_and_prefills_the_shift(page, api):
    api.poll_body = {
        "status": "finished",
        "metadata": {"n_residues": 60, "n_frames": 50},
        "outputs": [{"id": "matrix.csv", "label": "matrix.csv", "size_bytes": 8}],
    }
    _goto(page, f"/analyze?from={TOKEN}")
    page.wait_for_selector("#from-note")
    assert page.locator("#from-note").inner_text() == (
        "The matrix comes from the finished preprocessing result."
    )
    assert page.locator("#tab-preprocessing").is_hidden()
    assert page.locator("#tab-average").is_hidden()
    assert page.locator("#tab-difference").is_hidden()
    assert page.locator("#map-section .input-files").is_visible()
    assert page.locator("#map-section .matrix-file").is_hidden()
    assert page.locator("#map-section .from-preload").is_visible()
    assert "matrix.csv" in page.locator("#map-section .from-preload").inner_text()
    assert "Preloaded automatically from the previous analysis." in page.locator(
        "#map-section .from-preload"
    ).inner_text()
    _visible(page, "map")
    page.locator("#tab-shift").click()
    assert page.locator("#shift-section .input-files").is_visible()
    assert page.locator("#shift-section .from-preload").is_visible()
    page.wait_for_function("document.getElementById('res2').value === '60'")
    assert page.locator("#res1").input_value() == "1"
    assert page.locator("#res2").input_value() == "60"
    assert page.locator("#time1").input_value() == "2"
    assert page.locator("#time2").input_value() == "51"


def test_difference_continuation_opens_the_map_with_seismic(page, api):
    api.poll_body = {
        "status": "finished",
        "function": "matrix_subtract",
        "outputs": [{"id": "difference.csv", "label": "difference.csv", "size_bytes": 9}],
    }
    _goto(page, f"/analyze?from={TOKEN}")
    page.wait_for_selector("#from-note")
    _visible(page, "map")
    assert page.locator("#tab-shift").is_hidden()
    assert page.locator("#map-cmap").input_value() == "1"
    assert page.locator("#map-vmin").input_value() == "-7"
    assert page.locator("#map-vmax").input_value() == "7"
    assert "difference.csv" in page.locator("#map-section .from-preload").inner_text()


def test_average_continuation_prefills_the_shift_range(page, api):
    api.poll_body = {
        "status": "finished",
        "function": "matrix_average",
        "metadata": {"n_residues": 40, "n_frames": 250},
        "outputs": [{"id": "average.csv", "label": "average.csv", "size_bytes": 9}],
    }
    _goto(page, f"/analyze?from={TOKEN}&type=shift")
    page.wait_for_selector("#from-note")
    _visible(page, "shift")
    page.wait_for_function("document.getElementById('res2').value === '40'")
    assert page.locator("#res1").input_value() == "1"
    assert page.locator("#res2").input_value() == "40"
    assert page.locator("#time1").input_value() == "2"
    assert page.locator("#time2").input_value() == "251"


def test_from_and_type_shift_opens_the_shift_tab(page, api):
    api.poll_body = {
        "status": "finished",
        "metadata": {"n_residues": 12, "n_frames": 9},
    }
    _goto(page, f"/analyze?from={TOKEN}&type=shift")
    page.wait_for_selector("#from-note")
    _visible(page, "shift")


def test_from_mode_submits_from_token_for_map_and_shift(page, api):
    api.poll_body = {
        "status": "finished",
        "metadata": {"n_residues": 8, "n_frames": 6},
    }
    _goto(page, f"/analyze?from={TOKEN}")
    page.wait_for_selector("#from-note")
    page.locator("#map-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["function"] == "matrix2map"
    assert api.jobs[0]["from_token"] == TOKEN
    assert "csv_path" not in api.jobs[0]["params"]

    api.jobs.clear()
    _goto(page, f"/analyze?from={TOKEN}&type=shift")
    page.wait_for_selector("#from-note")
    page.locator("#shift-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["function"] == "shift"
    assert api.jobs[0]["from_token"] == TOKEN


def test_a_single_residue_shift_shows_a_res2_error_beside_the_residue_field(page, api, tmp_path):
    api.create_status = 422
    api.create_body = {
        "error": "Residue 2 is outside the matrix.",
        "fields": {"res2": "Residue 2 is outside the matrix."},
    }
    _goto(page)
    page.locator("#tab-shift").click()
    page.locator("#shift-csv-file").set_input_files(_csv(tmp_path, "matrix.csv"))
    page.wait_for_selector("#shift-section .upload-note")
    page.locator("#shift-mode-single").check()
    page.locator("#shift-run").click()
    slot = page.locator('#shift-section [data-error-for="res1"]')
    slot.wait_for()
    assert slot.inner_text() == "Residue 2 is outside the matrix."
    assert page.locator("#res2-row").is_hidden()


def test_shift_payload_sends_title_label_roll_avg_and_optional_limits(page, api, tmp_path):
    _goto(page)
    page.locator("#tab-shift").click()
    page.locator("#shift-csv-file").set_input_files(_csv(tmp_path, "matrix.csv"))
    page.wait_for_selector("#shift-section .upload-note")
    page.locator("#shift-title").fill("Residues 1-2")
    page.locator("#shift-label").fill("pair")
    assert page.locator("#roll-avg-row").is_hidden()
    page.locator("#shift-mode-single").check()
    page.locator("#y-min").fill("0")
    page.locator("#y-max").fill("2")
    page.locator("#shift-color").select_option("purple")
    page.locator("#shift-run").click()
    _wait_for_result_redirect(page)
    params = api.jobs[0]["params"]
    assert params["title"] == "Residues 1-2"
    assert params["label"] == "pair"
    assert params["roll_avg"] == 0
    assert params["y_min"] == 0
    assert params["y_max"] == 2
    assert params["color"] == "purple"


def test_average_reads_the_cap_and_stops_at_the_limit(page):
    _goto(page)
    page.locator("#tab-average").click()
    cap = int(page.locator("#average-section").get_attribute("data-average-cap"))
    page.wait_for_function(
        "cap => document.getElementById('average-intro').textContent.includes(String(cap))",
        arg=cap,
    )
    while page.locator("#average-extra .average-row").count() + 2 < cap:
        page.locator("#average-add").click()
    assert page.locator("#average-add").is_disabled()
    assert page.locator("#average-limit").is_visible()
    page.locator("#average-extra .remove-row").first.click()
    assert page.locator("#average-add").is_enabled()
    assert page.locator("#average-limit").is_hidden()


def test_average_shows_indexed_errors_and_clears_them_on_edit(page, api, tmp_path):
    api.create_status = 422
    api.create_body = {
        "error": "Matrix A is not a matrix.",
        "fields": {
            "csv_paths[0]": "Matrix A failed.",
            "csv_paths[1]": "Matrix B failed.",
            "csv_paths[2]": "Matrix C failed.",
            "csv_paths": "The matrices do not match.",
        },
    }
    _goto(page)
    page.locator("#tab-average").click()
    page.locator("#average-add").click()
    page.locator("#matrix-a-file").set_input_files(_csv(tmp_path, "a.csv"))
    page.locator("#matrix-b-file").set_input_files(_csv(tmp_path, "b.csv"))
    page.locator("#average-extra input[type=file]").set_input_files(_csv(tmp_path, "c.csv"))
    page.locator("#average-comparable").check()
    page.locator("#average-run").click()
    page.wait_for_selector("#average-section [data-error-for='csv_paths[0]']:not([hidden])")
    assert page.locator("#average-section [data-error-for='csv_paths[0]']").inner_text() == "Matrix A failed."
    assert page.locator("#average-section [data-error-for='csv_paths[1]']").inner_text() == "Matrix B failed."
    assert page.locator("#average-section [data-error-for='csv_paths[2]']").inner_text() == "Matrix C failed."
    assert page.locator("#average-section [data-error-for='csv_paths']").inner_text() == (
        "The matrices do not match."
    )
    page.locator("#matrix-a-file").set_input_files(_csv(tmp_path, "a2.csv"))
    page.wait_for_function(
        "document.querySelector(\"#average-section [data-error-for='csv_paths[0]']\").hidden"
    )
    assert page.locator("#average-section [data-error-for='csv_paths']").is_hidden()


def test_an_empty_added_matrix_keeps_average_submit_disabled(page, tmp_path):
    _goto(page)
    page.locator("#tab-average").click()
    page.locator("#matrix-a-file").set_input_files(_csv(tmp_path, "a.csv"))
    page.locator("#matrix-b-file").set_input_files(_csv(tmp_path, "b.csv"))
    page.locator("#average-comparable").check()
    page.wait_for_function("document.getElementById('average-run').disabled === false")
    page.locator("#average-add").click()
    assert page.locator("#average-run").is_disabled()
    assert page.locator("#average-hint").inner_text() == "Add a CSV file for every matrix."
    page.locator("#average-extra .remove-row").click()
    page.wait_for_function("document.getElementById('average-run').disabled === false")


def test_a_checked_rolling_average_rejects_a_zero_window(page, tmp_path):
    _goto(page)
    page.locator("#tab-shift").click()
    page.locator("#shift-csv-file").set_input_files(_csv(tmp_path, "matrix.csv"))
    page.wait_for_selector("#shift-section .upload-note")
    page.locator("#roll-avg-on").check()
    page.locator("#roll-avg").fill("0")
    assert page.locator("#shift-run").is_disabled()
    assert page.locator("#shift-hint").inner_text() == "Set a rolling average window of at least 1."
    page.locator("#roll-avg").fill("3")
    page.wait_for_function("document.getElementById('shift-run').disabled === false")


def test_average_navigates_when_average_csv_is_present(page, api, tmp_path):
    api.poll_body = {
        "status": "finished",
        "outputs": [{"id": "average.csv", "label": "average.csv", "size_bytes": 9}],
    }
    _goto(page)
    page.locator("#tab-average").click()
    page.locator("#matrix-a-file").set_input_files(_csv(tmp_path, "a.csv"))
    page.locator("#matrix-b-file").set_input_files(_csv(tmp_path, "b.csv"))
    page.locator("#average-comparable").check()
    page.locator("#average-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["params"]["comparable_confirmed"] is True
    assert len(api.jobs[0]["params"]["csv_paths"]) == 2


def test_average_opens_the_result_page_after_the_job_is_accepted(page, api, tmp_path):
    _goto(page)
    page.locator("#tab-average").click()
    page.locator("#matrix-a-file").set_input_files(_csv(tmp_path, "a.csv"))
    page.locator("#matrix-b-file").set_input_files(_csv(tmp_path, "b.csv"))
    page.locator("#average-comparable").check()
    page.locator("#average-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["function"] == "matrix_average"


def test_difference_uploads_both_matrices_and_opens_the_result(page, api, tmp_path):
    api.poll_body = {
        "status": "finished",
        "outputs": [{"id": "difference.csv", "label": "difference.csv", "size_bytes": 9}],
    }
    _goto(page)
    page.locator("#tab-difference").click()
    page.locator("#diff-a-file").set_input_files(_csv(tmp_path, "a.csv"))
    page.locator("#diff-b-file").set_input_files(_csv(tmp_path, "b.csv"))
    page.locator("#difference-comparable").check()
    page.locator("#subtract-run").click()
    _wait_for_result_redirect(page)
    params = api.jobs[0]["params"]
    assert api.jobs[0]["function"] == "matrix_subtract"
    assert params["comparable_confirmed"] is True
    assert params["csv_path_a"]
    assert params["csv_path_b"]


def test_sample_map_fills_the_form_and_does_not_run(page, api):
    _goto(page, "/analyze?sample=map")
    page.wait_for_selector("#sample-banner:not([hidden])")
    assert "SAMPLE DATA LOADED" in page.locator("#sample-banner").inner_text()
    assert page.locator("#sample-banner-read").get_attribute("href") == "/example/map"
    _visible(page, "map")
    sample_note = page.locator("#map-section .upload-note").inner_text()
    assert "protein_matrix.csv" in sample_note
    assert "Detected: 60 residues × 50 frames." in sample_note
    assert page.locator("#map-csv-file").is_hidden()
    page.locator("#map-section .sample-remove").click()
    assert page.locator("#map-csv-file").is_visible()
    assert page.locator("#map-section .sample-remove").count() == 0
    assert page.locator("#sample-banner").is_hidden()
    page.goto(page.base_url + "/analyze?sample=map", wait_until="domcontentloaded")
    page.wait_for_selector("#sample-banner:not([hidden])")
    page.locator("#sample-clear").click()
    assert page.locator("#sample-banner").is_hidden()
    page.goto(page.base_url + "/analyze?sample=map", wait_until="domcontentloaded")
    page.wait_for_selector("#sample-banner:not([hidden])")
    assert api.jobs == []
    page.locator("#map-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["params"]["csv_path"] == {"sample": "protein_matrix"}


def test_sample_average_hides_the_comparable_checkbox_until_a_file_is_mixed(page, api, tmp_path):
    api.poll_body = {
        "status": "finished",
        "outputs": [{"id": "average.csv", "label": "average.csv", "size_bytes": 9}],
    }
    _goto(page, "/analyze?sample=average")
    page.wait_for_function(
        "document.getElementById('sample-banner') && !document.getElementById('sample-banner').hidden"
    )
    assert page.locator("#average-comparable").is_hidden()
    page.locator("#average-section .sample-remove").first.click()
    assert page.locator("#average-comparable").is_visible()
    page.locator("#matrix-a-file").set_input_files(_csv(tmp_path, "own.csv"))
    page.wait_for_selector("#average-section .upload-note")
    assert page.locator("#average-comparable").is_visible()
    page.locator("#average-comparable").check()
    page.locator("#average-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["params"]["comparable_confirmed"] is True


def test_sample_average_runs_without_the_comparable_checkbox(page, api):
    api.poll_body = {
        "status": "finished",
        "outputs": [{"id": "average.csv", "label": "average.csv", "size_bytes": 9}],
    }
    _goto(page, "/analyze?sample=average")
    page.wait_for_function(
        "document.getElementById('sample-banner') && !document.getElementById('sample-banner').hidden"
    )
    assert page.locator("#average-comparable").is_hidden()
    page.locator("#average-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["params"]["comparable_confirmed"] is True
    assert api.jobs[0]["params"]["csv_paths"] == [
        {"sample": "avg1A"},
        {"sample": "avg2A"},
        {"sample": "avg3A"},
    ]


def test_sample_difference_hides_the_comparable_checkbox(page, api):
    _goto(page, "/analyze?sample=difference")
    page.wait_for_function(
        "document.getElementById('sample-banner') && !document.getElementById('sample-banner').hidden"
    )
    assert page.locator("#difference-comparable").is_hidden()
    assert api.jobs == []


def test_sample_average_fills_three_matrices_and_does_not_run(page, api):
    _goto(page, "/analyze?sample=average")
    page.wait_for_function(
        "document.getElementById('sample-banner') && !document.getElementById('sample-banner').hidden"
    )
    _visible(page, "average")
    notes = page.locator("#average-section .upload-note").all_inner_texts()
    assert "avg1A.csv" in notes[0]
    assert "avg2A.csv" in notes[1]
    assert "avg3A.csv" in notes[2]
    assert page.locator("#average-comparable").is_hidden()
    assert api.jobs == []


def test_a_conflict_shows_the_existing_result_link(page, api):
    api.create_status = 409
    api.create_body = {
        "error": "A continuation for this result already exists.",
        "token": CHILD_TOKEN,
    }
    api.poll_body = {"status": "finished", "metadata": {"n_residues": 8, "n_frames": 6}}
    _goto(page, f"/analyze?from={TOKEN}")
    page.wait_for_selector("#from-note")
    page.locator("#map-run").click()
    link = page.locator("#map-status a", has_text="Open the existing result")
    link.wait_for()
    assert link.get_attribute("href") == f"/result/{CHILD_TOKEN}"
    assert "already exists" in page.locator("#map-status").inner_text()


def test_a_failed_job_still_opens_the_result_page(page, api, tmp_path):
    api.poll_body = {"status": "failed", "error_message": "The analysis failed."}
    _goto(page, "/analyze?type=preprocessing")
    page.locator("#topology-file").set_input_files(_tiny(tmp_path, "topology.pdb"))
    page.wait_for_selector(".upload-note")
    page.locator("#pdb-both").check()
    page.locator("#preproc-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["function"] == "preprocess"


def test_a_timed_out_job_still_opens_the_result_page(page, api, tmp_path):
    api.poll_body = {"status": "timeout"}
    _goto(page, "/analyze?type=preprocessing")
    page.locator("#topology-file").set_input_files(_tiny(tmp_path, "topology.pdb"))
    page.wait_for_selector(".upload-note")
    page.locator("#pdb-both").check()
    page.locator("#preproc-run").click()
    _wait_for_result_redirect(page)
    assert api.jobs[0]["function"] == "preprocess"


def test_submit_stays_disabled_until_the_required_files_are_ready(page, tmp_path):
    _goto(page, "/analyze?type=preprocessing")
    assert page.locator("#pdb-both").is_checked() is False
    assert page.locator("#trajectory-slot").is_visible()
    assert page.locator("#preproc-run").is_disabled()
    assert page.locator("#preproc-hint").inner_text() == "Add a topology file."
    page.locator("#topology-file").set_input_files(_tiny(tmp_path, "topology.pdb"))
    page.wait_for_function("document.getElementById('preproc-hint').textContent === 'Add a trajectory file.'")
    assert page.locator("#preproc-run").is_disabled()
    page.locator("#pdb-both").check()
    page.wait_for_function("document.getElementById('preproc-run').disabled === false")
    assert page.locator("#preproc-hint").inner_text() == ""
    page.locator("#pdb-both").uncheck()
    assert page.locator("#preproc-run").is_disabled()
    assert page.locator("#preproc-hint").inner_text() == "Add a trajectory file."


def test_a_gro_topology_cannot_reuse_the_same_file_as_trajectory(page, api, tmp_path):
    _goto(page, "/analyze?type=preprocessing")
    assert page.locator("#pdb-both").is_checked() is False
    assert page.locator("#trajectory-slot").is_visible()
    page.locator("#topology-file").set_input_files(_tiny(tmp_path, "topology.gro"))
    page.locator("#gro-trajectory-note").wait_for()
    assert page.locator("#pdb-both").is_disabled()
    assert page.locator("#trajectory-slot").is_visible()
    page.locator("#pdb-both").evaluate("el => { el.disabled = false; el.checked = true; }")
    page.locator("#topology-file").set_input_files(_tiny(tmp_path, "topology.pdb"))
    page.wait_for_function("document.getElementById('pdb-both').disabled === false")
    page.locator("#pdb-both").check()
    assert page.locator("#trajectory-slot").is_hidden()
    assert page.locator("#gro-trajectory-note").is_hidden()


def test_a_rejected_upload_shows_the_error_once(page, api, tmp_path):
    message = '".png" is not supported for matrix. Accepted: .csv.'
    api.upload_status = 400
    api.upload_body = {"error": message}
    _goto(page, "/analyze?type=difference")
    page.locator("#diff-a-file").set_input_files(_tiny(tmp_path, "bad.png"))
    slot = page.locator('#difference-section [data-error-for="csv_path_a"]')
    slot.wait_for()
    assert slot.inner_text() == message
    assert page.locator("#difference-section").inner_text().count(message) == 1
    assert page.locator("#difference-section .upload-note.error").count() == 0

    _goto(page, "/analyze?type=average")
    page.locator("#matrix-b-file").set_input_files(_tiny(tmp_path, "bad-b.png"))
    average_slot = page.locator('#average-section [data-error-for="csv_paths[1]"]')
    average_slot.wait_for()
    assert average_slot.inner_text() == message
    assert page.locator('#average-section [data-error-for="csv_paths"]').is_hidden()
    assert page.locator("#average-section").inner_text().count(message) == 1
