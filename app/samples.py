"""The public sample catalog.

The manifest lists every committed catalog file. A download may send only a
path that the manifest names, and only when that path is a regular file
inside app/sample_data. A symlink is rejected. The size and SHA-256 are the
bytes on disk, so checkout must not change those files' line endings.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .core.errors import TrajMapError

SAMPLE_DIR = Path(__file__).resolve().parent / "sample_data"
MANIFEST_PATH = SAMPLE_DIR / "manifest.json"

_ANALYSES = {"preprocessing", "map", "shift", "average", "difference"}
_ROLES = {"topology", "trajectory", "matrix"}
_PUBLIC_KEYS = (
    "id",
    "filename",
    "display_name",
    "size_bytes",
    "roles",
    "dimensions",
    "description",
    "analyses",
    "sha256",
)


def _bad(message: str) -> None:
    raise TrajMapError(message)


def _safe_relative(relative: str) -> Path:
    if not isinstance(relative, str) or not relative or relative.startswith(("/", "\\")):
        _bad("Sample path is not allowed.")
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or path.drive:
        _bad("Sample path is not allowed.")
    return path


def load_manifest() -> list[dict]:
    """Validated manifest entries. Raises TrajMapError when the file is wrong."""
    try:
        raw = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TrajMapError("The sample manifest could not be read.") from exc
    entries = raw.get("files") if isinstance(raw, dict) else None
    if not isinstance(entries, list) or not entries:
        _bad("The sample manifest has no files.")
    seen = set()
    checked = []
    root = SAMPLE_DIR.resolve()
    for entry in entries:
        if not isinstance(entry, dict):
            _bad("The sample manifest has a bad entry.")
        sample_id = entry.get("id")
        if not isinstance(sample_id, str) or not sample_id or sample_id in seen:
            _bad("Sample ids must be unique.")
        seen.add(sample_id)
        relative = _safe_relative(entry.get("rel_path"))
        filename = entry.get("filename")
        if not isinstance(filename, str) or filename != Path(filename).name or "/" in filename or "\\" in filename:
            _bad("Sample filename is not allowed.")
        path = SAMPLE_DIR / relative
        if path.is_symlink() or not path.is_file():
            _bad("Sample file is missing.")
        resolved = path.resolve()
        if root not in resolved.parents:
            _bad("Sample path is not allowed.")
        data = path.read_bytes()
        if entry.get("size_bytes") != len(data):
            _bad("Sample size does not match the manifest.")
        if entry.get("sha256") != hashlib.sha256(data).hexdigest():
            _bad("Sample hash does not match the manifest.")
        roles = entry.get("roles")
        if not isinstance(roles, list) or not roles or any(role not in _ROLES for role in roles):
            _bad("Sample roles are not allowed.")
        analyses = entry.get("analyses")
        if not isinstance(analyses, list) or not analyses or any(item not in _ANALYSES for item in analyses):
            _bad("Sample analyses are not allowed.")
        checked.append(entry)
    return checked


def public_manifest() -> list[dict]:
    """Manifest fields that may be sent to a browser. No filesystem path."""
    public = []
    for entry in load_manifest():
        public.append({key: entry[key] for key in _PUBLIC_KEYS})
    return public


def bundle_path() -> Path:
    """The generated zip. Read at call time so a test can move DATA_DIR."""
    from . import config

    return Path(config.DATA_DIR) / "samples" / "trajmap-sample-data.zip"


def path_for(sample_id: str) -> Path | None:
    """The catalog file for one manifest id, or None."""
    if not isinstance(sample_id, str) or not sample_id:
        return None
    for entry in load_manifest():
        if entry["id"] == sample_id:
            path = SAMPLE_DIR / entry["rel_path"]
            if path.is_symlink() or not path.is_file():
                return None
            return path
    return None


def entry_for(sample_id: str) -> dict | None:
    if not isinstance(sample_id, str) or not sample_id:
        return None
    for entry in load_manifest():
        if entry["id"] == sample_id:
            return entry
    return None


EXAMPLE_KEYS = ("preprocessing", "map", "shift", "average", "difference")

EXAMPLE_COPY = {
    "preprocessing": (
        "A short simulation of a single-chain protein: 60 residues, 50 frames. "
        "Preprocessing turns the trajectory into a residue-by-frame CSV matrix. "
        "The first frame is the reference, so the matrix shows frames 2-51."
    ),
    "map": (
        "The trajectory map of the same protein. Each row is a residue, each "
        "column a frame, and the colour shows how far the residue moved from "
        "the reference frame."
    ),
    "shift": (
        "How residues 46-47 of the protein move over the whole simulation, "
        "with a 3-frame rolling average."
    ),
    "average": (
        "Three independent simulations of the same double-stranded DNA, "
        "averaged into one map, so features that appear in only one run fade out."
    ),
    "difference": (
        "The difference between the averaged maps of two DNA structures. "
        "Positive values mean structure 30223 moved more, negative that 30671 did."
    ),
}


def examples_dir() -> Path:
    """Generated example outputs. Read at call time so a test can move DATA_DIR."""
    from . import config

    return Path(config.DATA_DIR) / "samples" / "examples"


def load_examples() -> dict | None:
    """examples.json, or None when the examples have not been built."""
    path = examples_dir() / "examples.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    analyses = raw.get("analyses") if isinstance(raw, dict) else None
    if not isinstance(analyses, dict):
        return None
    return analyses


def example_record(analysis: str) -> dict | None:
    if analysis not in EXAMPLE_KEYS:
        return None
    analyses = load_examples()
    if analyses is None:
        return None
    record = analyses.get(analysis)
    if not isinstance(record, dict):
        return None
    return record


_FUNCTION_ANALYSIS = {
    "preprocess": "preprocessing",
    "matrix2map": "map",
    "shift": "shift",
    "matrix_average": "average",
    "matrix_subtract": "difference",
}
_KEY_ROLE = {
    "topology_path": "topology",
    "trajectory_path": "trajectory",
    "csv_path": "matrix",
    "csv_paths": "matrix",
    "csv_path_a": "matrix",
    "csv_path_b": "matrix",
}


def sample_id_of(value) -> str | None:
    """The catalog id when value is {"sample": "<id>"}, otherwise None."""
    if not isinstance(value, dict) or set(value) != {"sample"}:
        return None
    sample_id = value.get("sample")
    if not isinstance(sample_id, str) or not sample_id:
        return None
    return sample_id


def input_path(sample_id: str) -> Path | None:
    """Read-only catalog path for a job input. Same checks as a download."""
    return path_for(sample_id)


def params_use_sample(params: dict) -> bool:
    if not isinstance(params, dict):
        return False
    for value in params.values():
        if sample_id_of(value) is not None:
            return True
        if isinstance(value, list) and any(sample_id_of(item) is not None for item in value):
            return True
    return False


def sample_input_error(value, *, role: str, analysis: str) -> str | None:
    """None when value is not a sample ref or the sample may fill this slot."""
    if not isinstance(value, dict):
        return None
    sample_id = sample_id_of(value)
    if sample_id is None:
        return "Unknown sample file."
    entry = entry_for(sample_id)
    path = input_path(sample_id)
    if entry is None or path is None:
        return "Unknown sample file."
    if role not in entry.get("roles", []):
        return "This sample file cannot fill that input."
    if analysis not in entry.get("analyses", []):
        return "This sample file cannot fill that input."
    return None


def check_sample_inputs(function: str, params: dict) -> dict[str, str]:
    """400 field errors for sample refs. Strings are left to the path checks."""
    errors: dict[str, str] = {}
    if not isinstance(params, dict):
        return errors
    analysis = _FUNCTION_ANALYSIS.get(function)
    keys = []
    if function == "preprocess":
        keys = ["topology_path", "trajectory_path"]
    elif function in {"validate_csv", "matrix2map", "shift"}:
        keys = ["csv_path"]
    elif function == "matrix_average":
        keys = ["csv_paths"]
    elif function == "matrix_subtract":
        keys = ["csv_path_a", "csv_path_b"]
    for key in keys:
        value = params.get(key)
        values = value if key == "csv_paths" and isinstance(value, list) else [value]
        for index, item in enumerate(values):
            if not isinstance(item, dict):
                continue
            field = f"csv_paths[{index}]" if key == "csv_paths" else key
            if analysis is None:
                errors[field] = "This sample file cannot fill that input."
                if key != "csv_paths":
                    break
                continue
            message = sample_input_error(item, role=_KEY_ROLE[key], analysis=analysis)
            if message:
                errors[field] = message
                if key != "csv_paths":
                    break
    return errors


def resolve_input(session_id: str, value) -> Path:
    """A session path or a catalog sample. Raises ValueError or TrajMapError."""
    from . import sessions

    sample_id = sample_id_of(value)
    if sample_id is not None:
        path = input_path(sample_id)
        if path is None:
            raise TrajMapError("Unknown sample file.")
        return path
    if isinstance(value, dict):
        raise TrajMapError("Unknown sample file.")
    return sessions.resolve_within_session(session_id, value)


def example_output_path(analysis: str, filename: str) -> Path | None:
    """One published example file, or None."""
    if not isinstance(filename, str) or not filename or filename != Path(filename).name:
        return None
    if "/" in filename or "\\" in filename or ".." in filename:
        return None
    record = example_record(analysis)
    if record is None:
        return None
    outputs = record.get("outputs")
    if not isinstance(outputs, list):
        return None
    names = [item.get("name") for item in outputs if isinstance(item, dict)]
    if filename not in names:
        return None
    folder = (examples_dir() / analysis).resolve()
    path = folder / filename
    if path.is_symlink() or not path.is_file():
        return None
    resolved = path.resolve()
    if folder not in resolved.parents and resolved != folder:
        return None
    return path
