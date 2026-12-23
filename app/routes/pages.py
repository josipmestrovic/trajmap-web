"""Server-rendered pages (Jinja). No frontend build step.

/robots.txt allows the homepage and static files, and disallows the other
routes. /result/<token> is the public result page. It does not look up a session.
A miss and an extra path segment share one HTML 404. An expired job shows
only the expiry sentence. The page shows a readable status label; the job
API still returns the raw status. A finished page links each output and
shows the map and the shift graph. A finished preprocess or average job
also links on to a map and a shift, and a finished difference job links on
to a map, or to the child that already exists. A child links back to its
parent.
"""

from __future__ import annotations

from flask import Blueprint, Response, abort, render_template, request, send_file

from ..limits import current_limits
from ..result_view import build_result, edit_panel, example_edit_panel

pages_bp = Blueprint("pages", __name__)

# Ids are the anchors in help.html. The contents list uses this same tuple.
HELP_SECTIONS = (
    ("overview", "Overview"),
    ("input-formats", "Input formats and preprocessing"),
    ("analyses", "Analyses (workflows)"),
    ("parameters", "Parameters"),
    ("trajectory-map", "Trajectory map"),
    ("shift-graph", "Shift graph"),
    ("matrix-average", "Matrix average"),
    ("difference", "Difference"),
    ("multi-chain", "Multi-chain structures"),
    ("limits", "Limits"),
    ("privacy", "Privacy and retention"),
    ("license", "License and citation"),
)


def _utc_label(value: str | None) -> str | None:
    """YYYY-MM-DD HH:MM:SS UTC from the public timestamp with a Z suffix."""
    if not value or "T" not in value:
        return None
    date, _, clock = value.partition("T")
    clock = clock.split(".", 1)[0].replace("Z", "").replace("+00:00", "")
    return f"{date} {clock} UTC"


_STATUS_LABELS = {
    "queued": "Queued",
    "running": "Running",
    "finished": "Finished",
    "failed": "Failed",
    "timeout": "Timed out",
    "interrupted": "Interrupted",
    "resource_limit": "Stopped: resource limit",
}
_FUNCTION_LABELS = {
    "preprocess": "Preprocessing",
    "matrix2map": "Trajectory map",
    "shift": "Shift graph",
    "shift2graph": "Shift graph",
    "matrix_average": "Matrix average",
    "matrix_subtract": "Difference",
}
_STATUS_BADGES = {
    "queued": "queued",
    "running": "running",
    "finished": "finished",
    "failed": "failed",
    "timeout": "warning",
    "interrupted": "warning",
    "resource_limit": "failed",
}

_NOT_FOUND = "Result not found. Check the link you were given."
_EXPIRED = (
    "Session expired. Your files and results are no longer available. "
    "Please upload your files again to start a new analysis."
)


_ROBOTS_TXT = """User-agent: *
Allow: /$
Allow: /static/
Disallow: /analyze
Disallow: /samples
Disallow: /help
Disallow: /example
Disallow: /result
Disallow: /api
"""


@pages_bp.route("/robots.txt")
def robots_txt():
    """Crawler rules: only the homepage is meant to be indexed."""
    return Response(_ROBOTS_TXT, mimetype="text/plain")


@pages_bp.route("/")
def landing():
    return render_template("landing.html", limits=current_limits())


@pages_bp.route("/analyze")
def analyze():
    return render_template("analyze.html", limits=current_limits())


@pages_bp.route("/help")
def help_page():
    """Help, including the limits read at request time."""
    return render_template(
        "help.html",
        sections=HELP_SECTIONS,
        limits=current_limits(),
    )


_SAMPLE_TYPES = {
    ".csv": "text/csv",
    ".pdb": "chemical/x-pdb",
}
_EXAMPLE_TYPES = {
    ".csv": "text/csv",
    ".png": "image/png",
}


@pages_bp.route("/samples", strict_slashes=False)
def samples_page():
    """Public list of the sample catalog."""
    from ..samples import public_manifest

    return render_template("samples.html", files=public_manifest())


@pages_bp.route("/samples/bundle.zip", strict_slashes=False)
def download_sample_bundle():
    """The generated sample zip. A missing zip is 404, not 500."""
    import logging

    from ..samples import bundle_path

    path = bundle_path()
    if path.is_symlink() or not path.is_file():
        logging.getLogger("trajmap").warning(
            "Sample zip is missing. Run python scripts/build_samples.py zip."
        )
        abort(404)
    response = send_file(
        path,
        as_attachment=True,
        download_name="trajmap-sample-data.zip",
        mimetype="application/zip",
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@pages_bp.route("/samples/files/<path:sample_id>", strict_slashes=False)
def download_sample_file(sample_id: str):
    """One catalog file. An unknown id, a path, or a symlink is 404."""
    from ..samples import entry_for, path_for

    if not sample_id or "/" in sample_id or "\\" in sample_id or ".." in sample_id:
        abort(404)
    entry = entry_for(sample_id)
    path = path_for(sample_id)
    if entry is None or path is None:
        abort(404)
    mimetype = _SAMPLE_TYPES.get(path.suffix.lower())
    if mimetype is None:
        abort(404)
    response = send_file(
        path,
        as_attachment=True,
        download_name=entry["filename"],
        mimetype=mimetype,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _missing_examples():
    import logging

    logging.getLogger("trajmap").warning(
        "Sample examples are missing. Run python scripts/build_samples.py examples."
    )
    abort(404)


@pages_bp.route("/example/<analysis>", strict_slashes=False)
def example_page(analysis: str):
    """Example page for one analysis. Unknown keys and a missing build are 404.

    The page sets no session cookie. A visitor who already has a cookie may
    see that visitor's unexpired preview. Map, shift, and average show the
    edit panel. Preprocessing and difference do not.
    """
    from flask import session as flask_session

    from ..samples import EXAMPLE_COPY, EXAMPLE_KEYS, entry_for, example_record, load_examples
    from ..sessions import is_hex_id

    if analysis not in EXAMPLE_KEYS:
        abort(404)
    if load_examples() is None:
        _missing_examples()
    record = example_record(analysis)
    if record is None:
        abort(404)
    inputs = []
    for sample_id in record.get("inputs") or []:
        entry = entry_for(sample_id)
        if entry is None:
            abort(404)
        inputs.append(entry)
    outputs = []
    for item in record.get("outputs") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            outputs.append(item)
    preview_id = flask_session.get("sid")
    if not is_hex_id(preview_id):
        preview_id = None
    edit = example_edit_panel(analysis, preview_id)
    render_sizes = {}
    if edit:
        for item in edit.get("render_files") or []:
            name = item.get("name") or item.get("label")
            if name:
                render_sizes[name] = item.get("size_bytes") or item.get("size")
    page = render_template(
        "example.html",
        analysis=analysis,
        description=EXAMPLE_COPY[analysis],
        inputs=inputs,
        parameters=record.get("parameters") or {},
        outputs=outputs,
        edit=edit,
        render_sizes=render_sizes,
    )
    if edit is None:
        return page
    from flask import make_response

    response = make_response(page)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Cookie"
    return response


@pages_bp.route("/samples/examples/<analysis>/<filename>", strict_slashes=False)
def download_example_file(analysis: str, filename: str):
    """One published example output. Anything else is 404.

    A PNG with inline=1 is shown in the browser. Every other request is a download.
    """
    from ..samples import example_output_path, load_examples

    if load_examples() is None:
        _missing_examples()
    path = example_output_path(analysis, filename)
    if path is None:
        abort(404)
    mimetype = _EXAMPLE_TYPES.get(path.suffix.lower())
    if mimetype is None:
        abort(404)
    inline = request.args.get("inline") == "1" and mimetype == "image/png"
    response = send_file(
        path,
        as_attachment=not inline,
        download_name=filename,
        mimetype=mimetype,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@pages_bp.route("/result/<path:token>", strict_slashes=False)
def result_page(token: str):
    """Public result for one token. There is no session lookup.

    A path converter catches an extra segment, which is not a token, so it
    uses the same page as any other miss. One trailing slash is ignored, so
    /result/<token>/ is this same view.
    """
    if token.endswith("/"):
        token = token[:-1]
    view = build_result(token) if token else None
    if view is None:
        page = render_template("result.html", not_found=True, message=_NOT_FOUND)
        return page, 404
    if view.get("status") == "expired":
        return render_template("result.html", expired=True, message=_EXPIRED)
    status = view.get("status")
    function = view.get("function")
    edit = edit_panel(token)
    render_sizes = {}
    if edit:
        for item in edit.get("render_files") or []:
            name = item.get("label") or item.get("name")
            if name:
                render_sizes[name] = item.get("size_bytes")
    return render_template(
        "result.html",
        view=view,
        when=_utc_label,
        token=token,
        edit=edit,
        render_sizes=render_sizes,
        status_label=_STATUS_LABELS.get(status, status),
        function_label=_FUNCTION_LABELS.get(function, function),
        status_badge=_STATUS_BADGES.get(status, "info"),
    )
