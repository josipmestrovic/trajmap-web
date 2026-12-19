"""Shared checks for a job request.

Fields: topology_path, trajectory_path, stride, molecule, csv_path, csv_paths,
csv_path_a, csv_path_b, res1, res2, time1, time2, roll_avg, color, vmin, vmax,
cmap, aspect, x_major, x_minor, y_major, y_minor, x_min, x_max, x_step, y_min,
y_max, y_step, x_tick, y_tick, dpi, comparable_confirmed.

The dispatcher keeps the old private names as aliases and calls them from the
same places. validate_params collects the same messages without running a job.
A later rule runs only after the values it depends on have passed.
check_input_files then requires each named file to be a regular file inside
the session. check_job_budget then rejects too many distinct files or too
large a total. The same resolved path counts once. On an average or a
difference, comparable_confirmed is required
and must be true. A non-boolean keeps its own message. The worker does not
read the flag, so a job queued earlier still runs.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from . import config, sessions
from .core.errors import TrajMapError


def whole_number(value, label: str) -> int:
    if isinstance(value, bool) or value is None:
        raise TrajMapError(f"{label} must be a whole number.")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TrajMapError(f"{label} must be a whole number.") from exc
    if not math.isfinite(number) or not number.is_integer():
        raise TrajMapError(f"{label} must be a whole number.")
    return int(number)


def finite_number(value, label: str) -> float:
    if isinstance(value, bool) or value is None:
        raise TrajMapError(f"{label} must be a finite number.")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TrajMapError(f"{label} must be a finite number.") from exc
    if not math.isfinite(number):
        raise TrajMapError(f"{label} must be a finite number.")
    return number


NICE_STEPS = (
    1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500,
    1000, 2000, 5000, 10000, 20000, 25000, 50000, 100000,
)


def major_step(span: int) -> int:
    """Nice step that puts about five major ticks across the axis."""
    span = max(int(span), 1)
    steps = [step for step in NICE_STEPS if step <= span] or [1]

    def tick_count(step: int) -> int:
        return (span // step) + 1

    in_band = [step for step in steps if 4 <= tick_count(step) <= 6]
    pool = in_band or steps
    return min(pool, key=lambda step: (abs(tick_count(step) - 5), -step))


def minor_step(major: int) -> int:
    """Largest nice step below the major step that divides it."""
    if major <= 1:
        return 1
    for step in reversed(NICE_STEPS):
        if step < major and major % step == 0:
            return step
    return 1


def axis_ticks(params: dict, major_key: str, minor_key: str, span: int) -> tuple[int, int]:
    """Use requested tick steps, or choose them from the matrix size."""
    if major_key in params:
        major = whole_number(params[major_key], major_key)
    else:
        major = major_step(span)
    if minor_key in params:
        minor = whole_number(params[minor_key], minor_key)
    else:
        minor = minor_step(major)
    return major, minor


def map_color_limits(params: dict, cmap: int) -> tuple[float, float]:
    """Range for matrix2map.

    The core draws whatever vmin and vmax it is given. Seismic maps (1 and 3)
    stay symmetric around zero here, including when only one limit was sent.
    """
    seismic = cmap in (1, 3)
    has_min = "vmin" in params
    has_max = "vmax" in params
    if seismic and has_min != has_max:
        if has_min:
            vmin = finite_number(params["vmin"], "vmin")
            return vmin, -vmin
        vmax = finite_number(params["vmax"], "vmax")
        return -vmax, vmax
    if not has_min and not has_max:
        return (-7.0, 7.0) if seismic else (0.0, 7.0)
    vmin = finite_number(params["vmin"], "vmin") if has_min else 0.0
    vmax = finite_number(params["vmax"], "vmax") if has_max else 7.0
    return vmin, vmax


def _keep(errors: dict[str, str], key: str, message: str) -> None:
    if key not in errors:
        errors[key] = message


def _whole(errors: dict[str, str], key: str, value):
    try:
        return whole_number(value, key)
    except TrajMapError as exc:
        _keep(errors, key, str(exc))
        return None


def _finite(errors: dict[str, str], key: str, value):
    try:
        return finite_number(value, key)
    except TrajMapError as exc:
        _keep(errors, key, str(exc))
        return None


def _is_input_ref(value) -> bool:
    from .samples import sample_id_of

    return isinstance(value, str) or sample_id_of(value) is not None


def _path(errors: dict[str, str], params: dict, key: str) -> bool:
    if key not in params:
        _keep(errors, key, f"{key} is required.")
        return False
    if not _is_input_ref(params[key]):
        _keep(errors, key, f"{key} must be a file path.")
        return False
    return True


def _preprocess(params: dict, errors: dict[str, str]) -> None:
    if "topology_path" not in params or "trajectory_path" not in params:
        message = "topology_path and trajectory_path are required."
        _keep(errors, "topology_path", message)
        _keep(errors, "trajectory_path", message)
    else:
        for key in ("topology_path", "trajectory_path"):
            if not _is_input_ref(params[key]):
                _keep(errors, key, f"{key} must be a file path.")
    if "stride" in params:
        try:
            stride = int(params["stride"])
        except (TypeError, ValueError):
            _keep(errors, "stride", "Stride must be a whole number.")
        else:
            if stride < 1:
                _keep(
                    errors,
                    "stride",
                    "stride must be an integer greater than or equal to 1.",
                )
    molecule = params.get("molecule")
    if not isinstance(molecule, str) or molecule.lower() not in {"protein", "dna"}:
        _keep(errors, "molecule", "molecule must be protein or DNA.")


def _explicit_ticks(params: dict, errors: dict[str, str]) -> None:
    for key in ("x_major", "x_minor", "y_major", "y_minor"):
        if key not in params:
            continue
        step = _whole(errors, key, params[key])
        if step is not None and step <= 0:
            _keep(errors, key, f"{key} must be greater than 0.")


def _color_limits(params: dict, errors: dict[str, str], cmap: int | None) -> None:
    vmin = _finite(errors, "vmin", params["vmin"]) if "vmin" in params else None
    vmax = _finite(errors, "vmax", params["vmax"]) if "vmax" in params else None
    if "vmin" in errors or "vmax" in errors or cmap is None:
        return
    seismic = cmap in (1, 3)
    if seismic and ("vmin" in params) != ("vmax" in params):
        # The worker mirrors one limit. A negative vmin or a positive vmax
        # becomes a symmetric pair. The other way fails the core's check.
        if "vmin" in params:
            mirrored_min, mirrored_max, field = vmin, -vmin, "vmin"
        else:
            mirrored_min, mirrored_max, field = -vmax, vmax, "vmax"
        if not (
            mirrored_max > 0
            and math.isclose(mirrored_min, -mirrored_max, rel_tol=0, abs_tol=1e-9)
        ):
            _keep(
                errors,
                field,
                "vmin and vmax must be symmetric around zero for a seismic map.",
            )
        return
    if "vmin" not in params and "vmax" not in params:
        return
    if vmin is None:
        vmin = 0.0
    if vmax is None:
        vmax = 7.0
    if seismic:
        if not (vmax > 0 and math.isclose(vmin, -vmax, rel_tol=0, abs_tol=1e-9)):
            _keep(errors, "vmin", "vmin and vmax must be symmetric around zero for a seismic map.")
    elif vmin >= vmax:
        _keep(errors, "vmin", "vmin must be less than vmax.")


def _map(params: dict, errors: dict[str, str], *, dims, matrix_from_parent: bool) -> None:
    if not matrix_from_parent:
        _path(errors, params, "csv_path")
    if "cmap" in params:
        cmap = _whole(errors, "cmap", params["cmap"])
    else:
        cmap = 0
    if cmap is not None and cmap not in config.ALLOWED_CMAP_CODES:
        _keep(errors, "cmap", "cmap must be a whole number from 0 to 4.")
    _color_limits(params, errors, cmap)
    if "aspect" in params:
        aspect = _whole(errors, "aspect", params["aspect"])
    else:
        aspect = 0
    if aspect is not None and aspect not in (0, 1):
        _keep(errors, "aspect", "aspect must be 0 (auto) or 1 (square pixels).")
    _explicit_ticks(params, errors)
    if dims is not None:
        _tick_density(params, errors, dims)


def _shift_numbers(params: dict, errors: dict[str, str]):
    values = {}
    for key in ("res1", "res2", "time1", "time2"):
        values[key] = _whole(errors, key, params.get(key))
    return values


def _shift_graph(params: dict, errors: dict[str, str], times: dict) -> None:
    if "roll_avg" in params:
        roll = _whole(errors, "roll_avg", params["roll_avg"])
    else:
        roll = 0
    time1 = times.get("time1")
    time2 = times.get("time2")
    if (
        roll is not None
        and time1 is not None
        and time2 is not None
        and "time1" not in errors
        and "time2" not in errors
        and time1 <= time2
    ):
        points = time2 - time1 + 1
        single = points == 1
        if roll < 0 or (not single and roll >= points):
            _keep(
                errors,
                "roll_avg",
                "roll_avg 0 means off. The window must be from 1 to "
                f"{points - 1} (points: {points}).",
            )
    color = params.get("color", "black")
    if not isinstance(color, str) or color not in config.ALLOWED_GRAPH_COLORS:
        allowed = sorted(config.ALLOWED_GRAPH_COLORS)
        _keep(errors, "color", f"Color '{color}' is not allowed. Allowed: {allowed}")
    if "y_step" in params:
        y_step = _finite(errors, "y_step", params["y_step"])
    else:
        y_step = 1.0
    if "x_step" in params:
        x_step = _whole(errors, "x_step", params["x_step"])
    else:
        x_step = 20
    if y_step is not None and x_step is not None and (y_step <= 0 or x_step <= 0):
        key = "y_step" if y_step <= 0 else "x_step"
        _keep(errors, key, "y_step and x_step must be positive.")
    x_min = _finite(errors, "x_min", params["x_min"]) if "x_min" in params else None
    x_max = _finite(errors, "x_max", params["x_max"]) if "x_max" in params else None
    if x_min is not None and x_max is not None and x_min >= x_max:
        _keep(errors, "x_min", "x_min must be less than x_max.")
    y_min = _finite(errors, "y_min", params["y_min"]) if "y_min" in params else 0.0
    y_max = _finite(errors, "y_max", params["y_max"]) if "y_max" in params else None
    if y_min is not None and y_max is not None and y_min >= y_max:
        _keep(errors, "y_min", "y_min must be less than y_max.")
    if "x_tick" in params:
        x_tick = _finite(errors, "x_tick", params["x_tick"])
        if x_tick is not None and x_tick <= 0:
            _keep(errors, "x_tick", "x_tick must be greater than 0.")
    if "y_tick" in params:
        y_tick = _finite(errors, "y_tick", params["y_tick"])
        if y_tick is not None and y_tick <= 0:
            _keep(errors, "y_tick", "y_tick must be greater than 0.")
    if "dpi" in params:
        dpi = _whole(errors, "dpi", params["dpi"])
        if dpi is not None and dpi <= 0:
            _keep(errors, "dpi", "dpi must be greater than 0.")
    x_span_min, x_span_max = _shift_x_span(params, errors, times)
    y_span_min = None if "y_min" in errors else y_min
    y_span_max = None if "y_max" not in params or "y_max" in errors else y_max
    for key, message in shift_tick_errors(
        params,
        x_min=x_span_min,
        x_max=x_span_max,
        y_min=y_span_min,
        y_max=y_span_max,
    ).items():
        if key not in errors:
            errors[key] = message


def _shift_x_span(params: dict, errors: dict[str, str], times: dict):
    """X limits the tick count uses, or (None, None) when the span is unknown.

    A missing bound falls back to time1 or time2. One frame with no explicit
    X limit uses the same half-frame pad the graph draws.
    """
    time1 = times.get("time1")
    time2 = times.get("time2")
    times_ok = (
        type(time1) is int
        and type(time2) is int
        and "time1" not in errors
        and "time2" not in errors
        and time1 <= time2
    )
    if "x_min" in errors or "x_max" in errors:
        return None, None
    if "x_min" in params:
        try:
            x_min = finite_number(params["x_min"], "x_min")
        except TrajMapError:
            return None, None
    elif times_ok:
        x_min = float(time1)
    else:
        return None, None
    if "x_max" in params:
        try:
            x_max = finite_number(params["x_max"], "x_max")
        except TrajMapError:
            return None, None
    elif times_ok:
        x_max = float(time2)
    else:
        return None, None
    if "x_min" not in params and "x_max" not in params and times_ok and time1 == time2:
        x_min -= 0.5
        x_max += 0.5
    return x_min, x_max


def _shift(
    params: dict,
    errors: dict[str, str],
    *,
    matrix_from_parent: bool,
    dims=None,
) -> None:
    if not matrix_from_parent:
        _path(errors, params, "csv_path")
    times = _shift_numbers(params, errors)
    _shift_graph(params, errors, times)
    if dims is not None:
        _shift_range(errors, times, dims)


def _shift_range(errors: dict[str, str], times: dict, dims) -> None:
    """Reject a residue or frame range outside the known matrix.

    A bad residue range is on res1 and res2. A bad frame range is on
    time1 and time2. Both pairs are set when both ranges fail. A value
    that already failed its type check keeps that message.
    """
    n_residues, n_frames = dims
    message = (
        f"This matrix has frames 2-{n_frames + 1} and residues 1-{n_residues} "
        "(frame 1 is the empty reference)."
    )
    res1, res2 = times.get("res1"), times.get("res2")
    if type(res1) is int and type(res2) is int and not (1 <= res1 <= res2 <= n_residues):
        _keep(errors, "res1", message)
        _keep(errors, "res2", message)
    frame1, frame2 = times.get("time1"), times.get("time2")
    if (
        type(frame1) is int
        and type(frame2) is int
        and not (n_frames >= 1 and 2 <= frame1 <= frame2 <= n_frames + 1)
    ):
        _keep(errors, "time1", message)
        _keep(errors, "time2", message)


def shift_tick_errors(
    params: dict, *, x_min, x_max, y_min, y_max,
) -> dict[str, str]:
    """Density messages for shift tick steps the request set.

    A step that was left out is not checked, including the defaults.
    The count is floor(span / step) + 1. A missing or non-positive span
    skips that axis. The limit is read on each call.
    """
    errors: dict[str, str] = {}
    limit = config.MAX_TICKS
    message = f"Too many tick marks (max {limit}). Use a larger step."

    def check(key: str, low, high, parser) -> None:
        if key not in params or low is None or high is None or high <= low:
            return
        try:
            step = parser(params[key], key)
        except TrajMapError:
            return
        if step <= 0:
            return
        # Prefer the span. Subtracting each end divided by the step loses
        # the span when both ends are large. Use the ends only when the
        # span itself overflows to infinity.
        span = high - low
        if math.isfinite(span):
            ratio = span / step
        else:
            ratio = (high / step) - (low / step)
        if not math.isfinite(ratio) or math.floor(ratio) + 1 > limit:
            errors[key] = message

    if x_min is not None and x_max is not None and x_max > x_min:
        check("x_step", x_min, x_max, whole_number)
        check("x_tick", x_min, x_max, finite_number)
    if y_min is not None and y_max is not None and y_max > y_min:
        check("y_step", y_min, y_max, finite_number)
        check("y_tick", y_min, y_max, finite_number)
    return errors


def too_many_ticks(span: int, step: int) -> str | None:
    """Message when major labels would pass the setting.

    The count is span // step + 1, matching plt.xticks / plt.yticks.
    For x, span is the labelled width: data frames, the restored reference
    column, and the core's pad column. For y, span is the residue count.
    A step of 0 or below is left to the positive-step check. The limit is
    read on each call.
    """
    limit = config.MAX_TICKS
    if step > 0 and (int(span) // step) + 1 > limit:
        return f"Too many tick marks (max {limit}). Use a larger step."
    return None


def _visible_minor_count(last: int, minor: int, major: int) -> int:
    """Minor marks from 0 through last that do not sit on a major mark.

    MultipleLocator does not draw a minor mark on top of a major one.
    """
    if minor <= 0 or last < 0:
        return 0
    total = last // minor + 1
    if major <= 0:
        return total
    shared = math.gcd(minor, major)
    both = last // (minor // shared * major) + 1
    return total - both


def _x_minor_last(width: int, major: int) -> int:
    """Last x position matplotlib can label.

    The image view stops half a pixel before the padded edge. Major labels
    reach that edge only when their step divides the width, and the view
    grows to include them.
    """
    if major > 0 and width % major == 0:
        return width
    return max(width - 1, 0)


def _used_major(params: dict, major_key: str, data_span: int) -> int:
    """Major step the worker will draw, or the automatic step if this one is unusable."""
    if major_key in params:
        try:
            major = whole_number(params[major_key], major_key)
        except TrajMapError:
            major = 0
        if major > 0:
            return major
    return major_step(data_span)


def _minor_cap_message(last: int, minor: int, major: int) -> str | None:
    limit = config.MAX_TICKS
    if minor > 0 and _visible_minor_count(last, minor, major) > limit:
        return f"Too many tick marks (max {limit}). Use a larger step."
    return None


def capped_tick_errors(params: dict, *, x_span: int, y_span: int) -> dict[str, str]:
    """Density messages for explicit map steps.

    A minor step the client left out is still checked when they sent the
    major step, because the worker derives that minor step and draws it.
    Automatic steps, when neither step was sent, are not checked.
    """
    errors: dict[str, str] = {}
    axes = (
        ("x_major", "x_minor", x_span, x_span - 2),
        ("y_major", "y_minor", y_span, y_span),
    )
    for major_key, minor_key, span, data_span in axes:
        major = _used_major(params, major_key, data_span)
        last = _x_minor_last(span, major) if major_key == "x_major" else span
        for key in (major_key, minor_key):
            if key not in params:
                continue
            try:
                step = whole_number(params[key], key)
            except TrajMapError:
                continue
            if key == minor_key:
                message = _minor_cap_message(last, step, major)
            else:
                message = too_many_ticks(span, step)
            if message:
                _keep(errors, key, message)
        if major_key not in params or minor_key in params or major_key in errors:
            continue
        try:
            explicit = whole_number(params[major_key], major_key)
        except TrajMapError:
            continue
        if explicit <= 0:
            continue
        message = _minor_cap_message(last, minor_step(explicit), explicit)
        if message:
            _keep(errors, major_key, message)
    return errors


def _comparable(params: dict, errors: dict[str, str]) -> None:
    """Average and difference must confirm the matrices are comparable.

    Checked only at submit. The worker does not call this.
    """
    if "comparable_confirmed" in params and type(params["comparable_confirmed"]) is not bool:
        _keep(
            errors,
            "comparable_confirmed",
            "comparable_confirmed must be true or false.",
        )
        return
    if params.get("comparable_confirmed") is not True:
        _keep(
            errors,
            "comparable_confirmed",
            "Confirm that the matrices are comparable.",
        )


def _tick_density(params: dict, errors: dict[str, str], dims) -> None:
    """Reject map steps that would draw more marks than MAX_TICKS.

    dims is (residues, frames) after the reference column has been dropped.
    A step that already failed a type or sign check keeps that message.
    """
    residues, frames = dims
    for key, message in capped_tick_errors(
        params, x_span=int(frames) + 2, y_span=int(residues),
    ).items():
        if key not in errors:
            errors[key] = message


def validate_params(
    function: str,
    params: dict,
    *,
    dims=None,
    matrix_from_parent: bool = False,
) -> dict[str, str]:
    """Field messages for one job. Empty means the request passed these rules."""
    errors: dict[str, str] = {}
    if function == "preprocess":
        _preprocess(params, errors)
    elif function == "validate_csv":
        _path(errors, params, "csv_path")
    elif function == "matrix2map":
        _map(params, errors, dims=dims, matrix_from_parent=matrix_from_parent)
    elif function == "shift":
        _shift(params, errors, matrix_from_parent=matrix_from_parent, dims=dims)
    elif function == "matrix_average":
        paths = params.get("csv_paths")
        if "csv_paths" not in params or not isinstance(paths, list) or not paths:
            _keep(errors, "csv_paths", "csv_paths is required.")
        else:
            for index, item in enumerate(paths):
                if not _is_input_ref(item):
                    errors[f"csv_paths[{index}]"] = "csv_paths must be a file path."
            count = len(paths)
            if count < 2:
                _keep(errors, "csv_paths", "At least 2 matrices are required for an average.")
            elif count > config.MAX_AVERAGE_MATRICES:
                _keep(
                    errors,
                    "csv_paths",
                    f"You can average at most {config.MAX_AVERAGE_MATRICES} matrices.",
                )
        _comparable(params, errors)
    elif function == "matrix_subtract":
        _path(errors, params, "csv_path_a")
        _path(errors, params, "csv_path_b")
        _comparable(params, errors)
    return errors


_OUTSIDE = "Path is outside the session directory."
_CSV_MISSING = "The CSV file was not found."
_PREPROCESS_MISSING = "Could not read the trajectory or topology file."


def _existing_file(session_id: str, relative, missing: str) -> str | None:
    """None when the path is a regular file inside the session.

    A metadata sidecar is never a job input, even when the file exists.
    A sample ref is checked by check_sample_inputs before this runs.
    """
    from .samples import input_path, sample_id_of

    sample_id = sample_id_of(relative)
    if sample_id is not None:
        return None if input_path(sample_id) is not None else "Unknown sample file."
    if isinstance(relative, str) and relative.lower().endswith(".meta.json"):
        return "A metadata file cannot be used as a job input."
    try:
        resolved = sessions.resolve_within_session(session_id, relative)
    except ValueError as exc:
        if str(exc) == _OUTSIDE:
            return _OUTSIDE
        return missing
    named = sessions.session_dir(session_id) / relative
    if named.is_symlink() or resolved.is_symlink() or not resolved.is_file():
        return missing
    return None


def _keep_file(
    errors: dict[str, str],
    key: str,
    session_id: str,
    relative: str,
    missing: str,
) -> None:
    if key in errors:
        return
    message = _existing_file(session_id, relative, missing)
    if message:
        errors[key] = message


def _whole_pair(value) -> int | None:
    """An int that is not a bool. JSON true must not count as a dimension."""
    if type(value) is int:
        return value
    return None


def dims_for(session_id: str, relative) -> tuple[int, int] | None:
    """Residues and frames stored beside an upload, or None.

    A missing file, a path outside the session, unreadable JSON, or
    detected null returns None and does not raise. The worker checks
    the matrix itself in that case.
    """
    from .samples import input_path, sample_id_of

    sample_id = sample_id_of(relative)
    if sample_id is not None:
        path = input_path(sample_id)
        if path is None:
            return None
        try:
            from .csv_info import detect

            found = detect(path)
        except Exception:
            return None
        return found["n_residues"], found["n_frames"]
    if not isinstance(relative, str):
        return None
    try:
        path = sessions.resolve_within_session(session_id, relative)
    except ValueError:
        return None
    sidecar = path.with_name(path.name + ".meta.json")
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    detected = payload.get("detected")
    if not isinstance(detected, dict):
        return None
    rows = _whole_pair(detected.get("n_residues"))
    frames = _whole_pair(detected.get("n_frames"))
    if rows is None or frames is None:
        return None
    return rows, frames


def dims_from_parent(parent: dict) -> tuple[int, int] | None:
    """Integer residue and frame counts stored on a finished parent.

    Anything else is None. The parent's matrix.csv is not read again.
    """
    stored = parent.get("outputs") if isinstance(parent, dict) else None
    meta = stored.get("metadata") if isinstance(stored, dict) else None
    if not isinstance(meta, dict):
        return None
    rows = _whole_pair(meta.get("n_residues"))
    frames = _whole_pair(meta.get("n_frames"))
    if rows is None or frames is None:
        return None
    return rows, frames


def _average_file_label(session_id: str, relative) -> str:
    """Display name for one average input. Empty when no safe name exists."""
    from . import jobs
    from .samples import entry_for, sample_id_of

    sample_id = sample_id_of(relative)
    if sample_id is not None:
        entry = entry_for(sample_id)
        label = entry["filename"] if entry is not None else sample_id
    elif isinstance(relative, str):
        label = jobs._input_label(relative, session_id, set())
    else:
        label = ""
    if not isinstance(label, str) or not label or "/" in label or "\\" in label:
        return ""
    return label


def _named_average_message(session_id: str, relative, message: str) -> str:
    label = _average_file_label(session_id, relative)
    if not label:
        return message
    return f"{label}: {message}"


def check_input_files(
    function: str,
    params: dict,
    session_id: str,
    *,
    matrix_from_parent: bool = False,
) -> dict[str, str]:
    """File messages for params that already passed validate_params.

    A path outside the session names that fact. A missing file, a directory,
    or a symlink uses the same message the core uses when it cannot open the
    file. A path ending in .meta.json is rejected. Each average file that
    fails is reported on csv_paths[i], with the file's display name and
    never a path. A child that reads the parent matrix has no path to check.
    """
    errors: dict[str, str] = {}
    if function == "preprocess":
        for key in ("topology_path", "trajectory_path"):
            _keep_file(errors, key, session_id, params[key], _PREPROCESS_MISSING)
    elif function == "validate_csv":
        _keep_file(errors, "csv_path", session_id, params["csv_path"], _CSV_MISSING)
    elif function in {"matrix2map", "shift"}:
        if not matrix_from_parent:
            _keep_file(errors, "csv_path", session_id, params["csv_path"], _CSV_MISSING)
    elif function == "matrix_average":
        for index, relative in enumerate(params["csv_paths"]):
            key = f"csv_paths[{index}]"
            message = _existing_file(session_id, relative, _CSV_MISSING)
            if message:
                errors[key] = _named_average_message(session_id, relative, message)
    elif function == "matrix_subtract":
        for key in ("csv_path_a", "csv_path_b"):
            _keep_file(errors, key, session_id, params[key], _CSV_MISSING)
    return errors


def _budget_entries(function: str, params: dict, matrix_from_parent: bool):
    """(field, relative path) pairs. A child matrix has none."""
    if matrix_from_parent:
        return []
    if function == "preprocess":
        return [
            ("topology_path", params["topology_path"]),
            ("trajectory_path", params["trajectory_path"]),
        ]
    if function in {"validate_csv", "matrix2map", "shift"}:
        return [("csv_path", params["csv_path"])]
    if function == "matrix_average":
        return [("csv_paths", path) for path in params["csv_paths"]]
    if function == "matrix_subtract":
        return [
            ("csv_path_a", params["csv_path_a"]),
            ("csv_path_b", params["csv_path_b"]),
        ]
    return []


def _whole_mib(nbytes: int) -> int:
    """Whole MiB, rounded up, at least 1. Matches the upload 413 text."""
    return max(1, (int(nbytes) + 1024 * 1024 - 1) // (1024 * 1024))


def check_job_budget(
    function: str,
    params: dict,
    session_id: str,
    *,
    matrix_from_parent: bool = False,
) -> dict[str, str]:
    """File-count and total-size messages. Empty means the job fits.

    Call this only after check_input_files. Distinct resolved paths count
    once, so a topology reused as the trajectory is one file. A results
    file counts when it is a real file. The message is copied onto every
    file field the request used.
    """
    fields: list[str] = []
    sizes: dict[Path, int] = {}
    crossing = None
    running = 0
    limit = config.MAX_JOB_INPUT_MIB * 1024 * 1024
    for field, relative in _budget_entries(function, params, matrix_from_parent):
        if field not in fields:
            fields.append(field)
        from .samples import resolve_input

        resolved = resolve_input(session_id, relative)
        if resolved in sizes:
            continue
        sizes[resolved] = resolved.stat().st_size
        running += sizes[resolved]
        if crossing is None and running > limit:
            crossing = relative
    if not fields:
        return {}
    count = len(sizes)
    if count > config.MAX_FILES_PER_JOB:
        message = (
            f"This job uses {count} files. The maximum is {config.MAX_FILES_PER_JOB}."
        )
        return {field: message for field in fields}
    total = sum(sizes.values())
    if total > limit:
        message = (
            f"This job's files are {_whole_mib(total)} MiB. "
            f"The maximum is {config.MAX_JOB_INPUT_MIB} MiB."
        )
        if function == "matrix_average" and crossing is not None:
            label = _average_file_label(session_id, crossing)
            if label:
                message = f"{message} {label} pushed the job over the limit."
        return {field: message for field in fields}
    return {}
