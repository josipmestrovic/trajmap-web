"""Shared number checks for map axes and the shift graph.

The dispatcher keeps the old private names as aliases and calls them from the
same places. Job submission uses validate_params, added in a later commit.
"""

from __future__ import annotations

import math

from .core.errors import TrajMapError


def whole_number(value, label: str) -> int:
    if isinstance(value, bool) or value is None:
        raise TrajMapError(f"{label} must be a whole number.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise TrajMapError(f"{label} must be a whole number.") from exc
    if not math.isfinite(number) or not number.is_integer():
        raise TrajMapError(f"{label} must be a whole number.")
    return int(number)


def finite_number(value, label: str) -> float:
    if isinstance(value, bool) or value is None:
        raise TrajMapError(f"{label} must be a finite number.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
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
