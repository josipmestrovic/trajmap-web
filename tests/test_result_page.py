"""The public result page. No worker and no spawned process."""

from flask import request
from werkzeug.routing import Rule

from app import db, sessions


def _ready():
    db.init_db()


def test_a_static_file_does_not_refresh_a_stored_cookie():
    from app import create_app

    _ready()
    app = create_app()
    warmed = app.test_client()
    assert warmed.get("/").headers.getlist("Set-Cookie")
    response = warmed.get("/static/style.css")
    assert response.status_code == 200
    assert response.headers.getlist("Set-Cookie") == []


def test_is_token_request_includes_every_result_page():
    from app import create_app

    _ready()
    app = create_app()
    seen = {}

    @app.before_request
    def record():
        seen[request.path] = sessions.is_token_request()

    client = app.test_client()
    client.get("/")
    client.get("/results/" + ("ab" * 16))
    client.get("/api/jobs/" + ("ab" * 16))
    assert seen["/"] is False
    assert seen["/results/" + ("ab" * 16)] is False
    assert seen["/api/jobs/" + ("ab" * 16)] is True

    with app.test_request_context("/result/abc"):
        request.url_rule = Rule("/result/<path:token>", endpoint="pages.result_page")
        for args in ({"token": "abc"}, {"token": "A" * 43}, {"token": "ab" * 16}, None, {}):
            request.view_args = args
            assert sessions.is_token_request() is True


def test_an_old_results_url_is_not_found():
    from app import create_app

    _ready()
    response = create_app().test_client().get("/results/" + ("ab" * 16))
    assert response.status_code == 404
    assert b"Result not found" not in response.data


_PRIVATE = {
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
_NOT_FOUND = "Result not found. Check the link you were given."
_EXPIRED = (
    "Session expired. Your files and results are no longer available. "
    "Please upload your files again to start a new analysis."
)


def _clients(app):
    fresh = app.test_client()
    warmed = app.test_client()
    assert warmed.get("/").headers.getlist("Set-Cookie")
    return fresh, warmed


def _private(response):
    assert response.headers.getlist("Set-Cookie") == []
    for name, value in _PRIVATE.items():
        assert response.headers[name] == value
    assert b'<meta name="robots" content="noindex, nofollow">' in response.get_data()


def test_result_not_found_pages_are_identical():
    from app import create_app, jobs

    _ready()
    app = create_app()
    job_id = jobs.create_job("cd" * 16, "matrix2map", {})
    token = jobs.get_job(job_id)["token"]
    paths = (
        "/result/abc",
        "/result/" + ("B" * 43),
        "/result/" + job_id,
        "/result/" + token + "/x",
    )
    for client in _clients(app):
        bodies = []
        for path in paths:
            response = client.get(path)
            assert response.status_code == 404
            _private(response)
            text = response.get_data(as_text=True)
            assert _NOT_FOUND in text
            assert job_id not in text
            assert token not in text
            assert "abc" not in text
            assert "sessions/" not in text
            bodies.append(response.get_data())
        assert bodies[0] == bodies[1] == bodies[2] == bodies[3]


def test_a_trailing_slash_result_matches_the_page():
    from app import create_app, jobs

    _ready()
    app = create_app()
    job_id = jobs.create_job("cd" * 16, "matrix2map", {})
    token = jobs.get_job(job_id)["token"]
    for client in _clients(app):
        plain = client.get("/result/" + token)
        slashed = client.get("/result/" + token + "/")
        assert plain.status_code == slashed.status_code == 200
        assert plain.get_data() == slashed.get_data()
        _private(plain)
        _private(slashed)


def test_an_expired_or_tombstoned_result_shows_the_figma_sentence():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "cd" * 16
    expired_id = jobs.create_job(
        session_id, "matrix2map", {}, expires_at="2000-01-01T00:00:00+00:00"
    )
    live_id = jobs.create_job(session_id, "matrix2map", {})
    live = jobs.get_job(live_id)
    jobs.add_tombstone(live["token"], live["expires_at"])
    cases = (
        jobs.get_job(expired_id)["token"],
        live["token"],
    )
    for client in _clients(app):
        for token in cases:
            response = client.get("/result/" + token)
            assert response.status_code == 200
            _private(response)
            text = response.get_data(as_text=True)
            assert text.count(_EXPIRED) == 1
            assert "Status:" not in text
            assert expired_id not in text
            assert live_id not in text
            assert session_id not in text
            assert "sessions/" not in text


def _stamp(job_id: str, created_at: str) -> None:
    conn = db.get_connection()
    try:
        conn.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (created_at, job_id))
        conn.commit()
    finally:
        conn.close()


def test_each_result_state_shows_only_public_fields(tmp_path):
    import re

    from app import create_app, jobs
    from app.result_view import build_result

    _ready()
    app = create_app()
    session_id = "cd" * 16
    running_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.claim_next_job()
    first = jobs.create_job(session_id, "matrix2map", {})
    second = jobs.create_job(session_id, "matrix2map", {})
    _stamp(first, "2026-01-01T00:00:00+00:00")
    _stamp(second, "2026-01-02T00:00:00+00:00")
    fresh, warmed = _clients(app)
    for client in (fresh, warmed):
        earlier = client.get("/result/" + jobs.get_job(first)["token"])
        later = client.get("/result/" + jobs.get_job(second)["token"])
        assert earlier.status_code == later.status_code == 200
        _private(earlier)
        _private(later)
        earlier_text = earlier.get_data(as_text=True)
        later_text = later.get_data(as_text=True)
        assert "You are next." in earlier_text
        assert "1 job ahead." in later_text
        assert "This page updates automatically." in earlier_text
        minutes = build_result(jobs.get_job(first)["token"])["max_runtime_minutes"]
        assert f"Maximum run time: {minutes} minutes." in earlier_text
        assert "Expires:" in earlier_text
        assert first not in earlier_text
        assert session_id not in earlier_text
        assert str(tmp_path) not in earlier_text
        running = client.get("/result/" + jobs.get_job(running_id)["token"])
        assert running.status_code == 200
        _private(running)
        running_text = running.get_data(as_text=True)
        assert re.search(
            r'data-started="\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z"',
            running_text,
        )
        assert "step" not in running_text.lower()
        assert running_id not in running_text
        assert session_id not in running_text
    failures = (
        ("failed", "The analysis failed.", "secret-code"),
        ("timeout", "The job took longer than 1 minute and was stopped.", None),
        ("interrupted", "The server stopped while this job was running. Please run it again.", None),
        ("resource_limit", "The job ran out of space.", "disk"),
    )
    client = app.test_client()
    for status, message, code in failures:
        job_id = jobs.create_job(session_id, "matrix2map", {})
        jobs.mark_ended(job_id, status, message, error_code=code)
        response = client.get("/result/" + jobs.get_job(job_id)["token"])
        assert response.status_code == 200
        _private(response)
        text = response.get_data(as_text=True)
        assert message in text
        assert f"Reference ID: {job_id}" in text
        labels = {
            "failed": "Failed",
            "timeout": "Timed out",
            "interrupted": "Interrupted",
            "resource_limit": "Stopped: resource limit",
        }
        assert labels[status] in text
        assert text.count(labels[status]) == 1
        api = client.get("/api/jobs/" + jobs.get_job(job_id)["token"]).get_json()
        assert api["status"] == status
        if code:
            assert code not in text
        assert session_id not in text
    blank = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_ended(blank, "failed", None)
    blank_text = client.get("/result/" + jobs.get_job(blank)["token"]).get_data(as_text=True)
    assert "The job ended with status failed." in blank_text
    assert f"Reference ID: {blank}" in blank_text


def test_a_finished_map_links_the_file_and_shows_the_image(tmp_path):
    from app import config, create_app, jobs

    _ready()
    app = create_app()
    session_id = "ef" * 16
    job_id = jobs.create_job(
        session_id,
        "matrix2map",
        {"csv_path": f"uploads/{'a' * 32}_matrix.csv"},
    )
    jobs.mark_finished(job_id, ["map.png"], {"secret": "hidden"})
    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "map.png").write_bytes(b"png")
    token = jobs.get_job(job_id)["token"]
    link = "/api/results/" + token + "/map.png"
    for client in _clients(app):
        response = client.get("/result/" + token)
        assert response.status_code == 200
        _private(response)
        text = response.get_data(as_text=True)
        assert "map.png" in text
        assert ">3 B</span>" in text
        assert "matrix.csv" in text
        assert f'href="{link}"' in text
        assert f'src="{link}"' in text
        assert 'class="result-image"' in text
        assert 'alt="Trajectory map"' in text
        assert text.index('class="result-image"') < text.index("<li>")
        assert "Open full size" in text
        assert 'id="open-full-size"' in text
        assert link + "?inline=1" in text
        assert f'href="{link}"' in text
        assert 'class="result-line"' in text
        assert 'href="/api/results/files' not in text
        assert job_id not in text
        assert session_id not in text
        assert "sessions/" not in text
        assert f"http://localhost/result/{token}" in text
        assert 'class="btn btn--primary" id="copy-result-link"' in text
        assert "This page opens with the link alone. No login is required." in text
        assert (
            "Save or bookmark this link. If you close this page and lose the link, "
            "you cannot return to this result."
        ) in text
        stripped_link = text.replace(f"http://localhost/result/{token}", "")
        assert "http://" not in stripped_link
        shell_https = (
            "https://www.midnadisc.eu/",
            "https://github.com/josipmestrovic/trajmap-web/blob/main/LICENSE",
            "https://github.com/josipmestrovic/trajmap-web",
            "https://doi.org/10.1093/nargab/lqad114",
            "https://www.e-com.hr",
        )
        stripped = text
        for url in shell_https:
            stripped = stripped.replace(url, "")
        assert "https://" not in stripped
        assert 'class="field-error error"' in text
        assert " hidden>" in text
        assert str(tmp_path) not in text


def test_a_finished_graph_shows_the_shift_image():
    from app import config, create_app, jobs

    _ready()
    app = create_app()
    session_id = "ef" * 16
    job_id = jobs.create_job(session_id, "shift2graph", {})
    jobs.mark_finished(job_id, ["graph.png"], {})
    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "graph.png").write_bytes(b"png")
    token = jobs.get_job(job_id)["token"]
    link = "/api/results/" + token + "/graph.png"
    text = app.test_client().get("/result/" + token).get_data(as_text=True)
    assert f'href="{link}"' in text
    assert f'src="{link}"' in text
    assert 'alt="Shift graph"' in text
    assert text.index('class="result-image"') < text.index("<li>")
    assert "Open full size" in text
    assert link + "?inline=1" in text
    assert job_id not in text
    assert session_id not in text


def test_continue_links_appear_only_for_a_finished_preprocess_job():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "ab" * 16
    finished = jobs.create_job(session_id, "preprocess", {})
    jobs.mark_finished(finished, ["matrix.csv"], {})
    finished_token = jobs.get_job(finished)["token"]
    running = jobs.create_job(session_id, "preprocess", {})
    jobs.claim_next_job()
    queued = jobs.create_job(session_id, "preprocess", {})
    failed = jobs.create_job(session_id, "preprocess", {})
    jobs.mark_ended(failed, "failed", "stopped")
    expired = jobs.create_job(
        session_id, "preprocess", {}, expires_at="1999-01-01T00:00:00+00:00"
    )
    jobs.mark_finished(expired, ["matrix.csv"], {})
    other = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(other, ["map.png"], {})
    client = app.test_client()
    finished_page = client.get("/result/" + finished_token).get_data(as_text=True)
    analyze = "/analyze?from=" + finished_token
    assert f'href="{analyze}"' in finished_page
    assert "Continue to trajectory map" in finished_page
    assert f'href="{analyze}&amp;type=shift"' in finished_page
    assert "Continue to shift graph" in finished_page
    assert "View trajectory map" not in finished_page
    assert "View shift graph" not in finished_page
    for job_id in (queued, running, failed, other):
        text = client.get("/result/" + jobs.get_job(job_id)["token"]).get_data(as_text=True)
        assert "Continue to trajectory map" not in text
        assert "Continue to shift graph" not in text
    expired_page = client.get("/result/" + jobs.get_job(expired)["token"]).get_data(as_text=True)
    assert "Session expired." in expired_page
    assert "Continue to trajectory map" not in expired_page


def test_a_live_child_replaces_its_continue_link():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "ab" * 16
    parent = jobs.create_job(session_id, "preprocess", {})
    jobs.mark_finished(parent, ["matrix.csv"], {})
    child = jobs.create_job(session_id, "matrix2map", {}, parent_job_id=parent)
    parent_token = jobs.get_job(parent)["token"]
    child_token = jobs.get_job(child)["token"]
    text = app.test_client().get("/result/" + parent_token).get_data(as_text=True)
    assert f'href="/result/{child_token}"' in text
    assert "View trajectory map" in text
    assert f'href="/analyze?from={parent_token}&amp;type=shift"' in text
    assert "Continue to shift graph" in text
    assert "Continue to trajectory map" not in text


def test_a_child_page_links_back_to_the_parent_and_keeps_the_source():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "ab" * 16
    parent = jobs.create_job(
        session_id,
        "preprocess",
        {"trajectory_path": "uploads/" + ("ef" * 16) + "_run.dcd"},
    )
    jobs.mark_finished(parent, ["matrix.csv"], {})
    child = jobs.create_job(
        session_id,
        "matrix2map",
        {"csv_from_job": parent},
        parent_job_id=parent,
    )
    jobs.mark_finished(child, ["map.png"], {})
    parent_token = jobs.get_job(parent)["token"]
    child_token = jobs.get_job(child)["token"]
    text = app.test_client().get("/result/" + child_token).get_data(as_text=True)
    assert f'href="/result/{parent_token}">view source job</a>' in text
    assert "From job" in text
    assert "Source: run.dcd" in text
    assert parent not in text
    assert child not in text


def test_a_finished_shift_names_the_matrix_file():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "cd" * 16
    prefix = "ab" * 16
    job_id = jobs.create_job(
        session_id,
        "shift",
        {"csv_path": f"uploads/{prefix}_sample_matrix.csv"},
    )
    jobs.mark_finished(job_id, ["shift.csv", "graph.png"], {"n_points": 3})
    token = jobs.get_job(job_id)["token"]
    text = app.test_client().get("/result/" + token).get_data(as_text=True)
    assert "Shift graph" in text
    assert "Function:" not in text
    assert "Source: sample_matrix.csv" in text
    assert "uploads/" not in text
    assert session_id not in text
    assert job_id not in text
    assert "params_summary" not in text


def test_a_stored_shift_graph_names_its_csv():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "cd" * 16
    job_id = jobs.create_job(
        session_id,
        "shift2graph",
        {"shift_csv_path": "results/oldjob/shift.csv"},
    )
    jobs.mark_finished(job_id, ["graph.png"], {})
    token = jobs.get_job(job_id)["token"]
    response = app.test_client().get("/result/" + token)
    text = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Shift graph" in text
    assert "Function:" not in text
    assert "Source: shift.csv" in text
    assert "shift2graph" not in text
    assert "Shift graph" in text


def test_a_finished_job_with_no_input_name_omits_the_source_line():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "cd" * 16
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["map.png"], {})
    token = jobs.get_job(job_id)["token"]
    text = app.test_client().get("/result/" + token).get_data(as_text=True)
    assert "Trajectory map" in text
    assert "Function:" not in text
    assert "Source:" not in text


def test_the_edit_panel_is_only_on_a_finished_map_or_shift():
    from app import create_app, jobs

    _ready()
    app = create_app()
    client = app.test_client()
    session_id = "cd" * 16
    map_id = jobs.create_job(session_id, "matrix2map", {"title": "Map", "label": "region"})
    jobs.mark_finished(map_id, ["map.png"], {})
    map_token = jobs.get_job(map_id)["token"]
    map_page = client.get("/result/" + map_token).get_data(as_text=True)
    assert 'id="edit-panel"' in map_page
    assert 'data-field="cmap"' in map_page
    assert 'data-error-for="vmax"' in map_page
    assert "/static/result.js" in map_page

    shift_id = jobs.create_job(
        session_id, "shift", {"res1": 1, "res2": 2, "time1": 2, "time2": 4, "label": "pair"}
    )
    jobs.mark_finished(shift_id, ["shift.csv", "graph.png"], {})
    shift_page = client.get("/result/" + jobs.get_job(shift_id)["token"]).get_data(as_text=True)
    assert 'id="edit-panel"' in shift_page
    assert 'data-field="label"' in shift_page
    assert 'value="pair"' in shift_page
    bare_id = jobs.create_job(
        session_id, "shift", {"res1": 1, "res2": 2, "time1": 2, "time2": 4}
    )
    jobs.mark_finished(bare_id, ["shift.csv", "graph.png"], {})
    bare_page = client.get("/result/" + jobs.get_job(bare_id)["token"]).get_data(as_text=True)
    assert 'data-field="label" value=""' in bare_page
    assert 'value="region"' not in bare_page

    diff_id = jobs.create_job(session_id, "matrix_subtract", {})
    jobs.mark_finished(diff_id, ["difference.csv"], {})
    diff_page = client.get("/result/" + jobs.get_job(diff_id)["token"]).get_data(as_text=True)
    assert 'id="edit-panel"' not in diff_page

    pre_id = jobs.create_job(session_id, "preprocess", {})
    jobs.mark_finished(pre_id, ["matrix.csv"], {})
    pre_page = client.get("/result/" + jobs.get_job(pre_id)["token"]).get_data(as_text=True)
    assert 'id="edit-panel"' not in pre_page

    expired_id = jobs.create_job(
        session_id, "matrix2map", {"title": "Old"}, expires_at="2000-01-01T00:00:00+00:00"
    )
    jobs.mark_finished(expired_id, ["map.png"], {})
    expired_page = client.get("/result/" + jobs.get_job(expired_id)["token"]).get_data(as_text=True)
    assert 'id="edit-panel"' not in expired_page


def test_a_finished_map_shows_the_last_good_render_image():
    from app import config, create_app, jobs
    from app.renders import mark_render_finished, request_render, claim_next_render

    _ready()
    app = create_app()
    session_id = "cd" * 16
    job_id = jobs.create_job(session_id, "matrix2map", {"title": "Map"})
    jobs.mark_finished(job_id, ["map.png"], {})
    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "map.png").write_bytes(b"original")
    request_render(job_id, {"title": "Again"})
    claimed = claim_next_render()
    render_dir = folder / "render" / "1"
    render_dir.mkdir(parents=True)
    (render_dir / "map.png").write_bytes(b"render")
    mark_render_finished(claimed["id"], ["map.png"])
    token = jobs.get_job(job_id)["token"]
    text = app.test_client().get("/result/" + token).get_data(as_text=True)
    assert f"/api/results/{token}/render/1/map.png" in text
    assert text.count('class="result-image"') == 1
    assert ">6 B</span>" in text


def test_a_finished_difference_has_a_link_and_no_image():
    from app import config, create_app, jobs

    _ready()
    app = create_app()
    session_id = "ef" * 16
    job_id = jobs.create_job(session_id, "matrix_subtract", {})
    jobs.mark_finished(job_id, ["difference.csv"], {})
    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "difference.csv").write_bytes(b"a,b\n")
    token = jobs.get_job(job_id)["token"]
    text = app.test_client().get("/result/" + token).get_data(as_text=True)
    assert "/api/results/" + token + "/difference.csv" in text
    assert 'class="result-image"' not in text
    assert text.count("<img") == 2
    assert "trajmap-logo.png" in text
    assert "mi-dna-disc-negative-colour.webp" in text
    assert job_id not in text
    assert session_id not in text


def test_an_aligned_trajectory_uses_the_pdb_wording():
    from app import config, create_app, jobs

    _ready()
    app = create_app()
    session_id = "ef" * 16
    job_id = jobs.create_job(session_id, "preprocess", {})
    jobs.mark_finished(job_id, ["traj2pdb_output.pdb"], {})
    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "traj2pdb_output.pdb").write_bytes(b"ATOM\n")
    token = jobs.get_job(job_id)["token"]
    text = app.test_client().get("/result/" + token).get_data(as_text=True)
    assert "Aligned trajectory (PDB)" in text
    assert "/api/results/" + token + "/traj2pdb_output.pdb" in text
    assert 'class="result-image"' not in text
    assert text.count("<img") == 2
    assert "trajmap-logo.png" in text
    assert "mi-dna-disc-negative-colour.webp" in text
    assert job_id not in text
    assert session_id not in text


def test_a_queued_result_page_polls_the_token_status():
    import json

    from app import create_app, jobs
    from app.result_view import build_result

    _ready()
    app = create_app()
    session_id = "cd" * 16
    queued_id = jobs.create_job(session_id, "matrix2map", {})
    queued_token = jobs.get_job(queued_id)["token"]
    view = build_result(queued_token)
    finished_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(finished_id, [], {})
    client = app.test_client()
    queued = client.get("/result/" + queued_token).get_data(as_text=True)
    script = queued.split("<script>", 1)[1].split("</script>", 1)[0]
    assert '"/api/jobs/"' in script
    assert json.dumps(queued_token) in script
    assert "const renderedStatus = " + json.dumps(view["status"]) in script
    assert "const renderedAhead = " + json.dumps(view["jobs_ahead"]) in script
    assert "2000" in script
    finished = client.get("/result/" + jobs.get_job(finished_id)["token"]).get_data(as_text=True)
    assert '"/api/jobs/"' not in finished


def test_average_and_difference_results_offer_next_step_links():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "ab" * 16
    average_id = jobs.create_job(session_id, "matrix_average", {})
    jobs.mark_finished(average_id, ["average.csv"], {})
    difference_id = jobs.create_job(session_id, "matrix_subtract", {})
    jobs.mark_finished(difference_id, ["difference.csv"], {})
    client = app.test_client()
    average_token = jobs.get_job(average_id)["token"]
    difference_token = jobs.get_job(difference_id)["token"]
    average_page = client.get("/result/" + average_token).get_data(as_text=True)
    difference_page = client.get("/result/" + difference_token).get_data(as_text=True)
    assert "Next step" in average_page
    assert f'href="/analyze?from={average_token}"' in average_page
    assert f'href="/analyze?from={average_token}&amp;type=shift"' in average_page
    assert "Continue to trajectory map" in average_page
    assert "Continue to shift graph" in average_page
    assert "Plot the averaged CSV" not in average_page
    assert "Next step" in difference_page
    assert f'href="/analyze?from={difference_token}"' in difference_page
    assert "Continue to trajectory map" in difference_page
    assert "Continue to shift graph" not in difference_page
    assert "seismic" in difference_page
