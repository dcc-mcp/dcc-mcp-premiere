"""Bounded Premiere operations built on the typed adobepy facade."""

from __future__ import annotations

import hashlib
import json
import math
import ntpath
import os
import posixpath
import re
import stat
import time
from collections import deque
from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional, Sequence

from adobe.core.errors import (
    AdobePythonError,
    CapabilityError,
    HostScriptError,
    MethodNotFoundError,
)
from adobe.premiere import Premiere

from . import workflow

MAX_TEXT = 512
MAX_COMMENT = 4096
MAX_MEDIA_FILES = 100
MAX_LIST_RESULTS = 1000
MAX_SCAN_ITEMS = 10_000
MAX_FOOTAGE_SCAN_ITEMS = 5_000
MAX_TRACKS = 128
MAX_CLIPS = 2000
MAX_FILE_BYTES = 64 * 1024 * 1024 * 1024
MAX_TOTAL_IMPORT_BYTES = 256 * 1024 * 1024 * 1024
HASH_CHUNK_BYTES = 1024 * 1024
FRAME_EXTENSIONS = {".jpeg", ".jpg", ".png", ".tif", ".tiff"}
SAFE_EXPORT_EXTENSION = re.compile(r"^\.[a-z0-9]{1,10}$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_ASCII_UPPER_TABLE = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


class PremiereOperationError(ValueError):
    """An expected, user-correctable Premiere operation error."""


class ClipEditError(RuntimeError):
    """A dispatched edit that cannot be reported as verified."""

    def __init__(self, outcome, host_result, reason):
        super().__init__(reason)
        self.outcome = outcome
        self.host_result = host_result


def _workflow_error(error: Exception) -> PremiereOperationError:
    return PremiereOperationError(str(error))


def _app(app_factory=Premiere):
    return app_factory()


def _project(app: Any) -> Any:
    project = app.project
    if project is None:
        raise PremiereOperationError("Premiere has no active project")
    return project


def _comparable_path(value: str) -> str:
    """Normalize Windows long-path prefixes and separators for project-path comparison.

    Avoids ``str.casefold()`` so Unicode sequences like ``ß`` and ``ss`` are never
    merged, and avoids collapsing ``..`` segments that may cross symlinks.
    """
    cleaned = value.strip()
    slashed = cleaned.replace("/", "\\")
    upper = slashed.upper()
    is_windows = False
    if upper.startswith("\\\\?\\UNC\\"):
        cleaned = "\\\\" + slashed[8:]
        is_windows = True
    elif slashed.startswith("\\\\?\\"):
        cleaned = slashed[4:]
        is_windows = True
    elif slashed.startswith("\\\\") or _WINDOWS_DRIVE_RE.match(slashed):
        cleaned = slashed
        is_windows = True
    if is_windows:
        normalized = cleaned if ".." in cleaned.split("\\") else ntpath.normpath(cleaned)
        return normalized.translate(_ASCII_UPPER_TABLE)
    return cleaned if ".." in cleaned.split("/") else posixpath.normpath(cleaned)


def _parse_expected_project(
    guid: Optional[str], path: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    expected_guid = _text(guid, "expected_project_guid", 256) if guid is not None else None
    expected_path = (
        _comparable_path(_text(path, "expected_project_path", 4096)) if path is not None else None
    )
    return expected_guid, expected_path


def _check_project(
    project: Any, expected_guid: Optional[str], expected_path: Optional[str]
) -> None:
    if expected_guid is not None:
        actual_guid = project.guid.strip() if isinstance(project.guid, str) else ""
        if not actual_guid or actual_guid != expected_guid:
            raise PremiereOperationError(
                f"the active project is {project.name!r} (guid {project.guid!r}), not the expected project; nothing was changed"
            )
    if expected_path is not None:
        actual_raw = project.path.strip() if isinstance(project.path, str) else ""
        if not actual_raw or _comparable_path(actual_raw) != expected_path:
            raise PremiereOperationError(
                f"the active project is {project.path!r}, not the expected project; nothing was changed"
            )


def _guarded_project(app: Any, expected_guid: Optional[str], expected_path: Optional[str]) -> Any:
    project = _project(app)
    _check_project(project, expected_guid, expected_path)
    return project


def _text(value: Any, field: str, maximum: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        raise PremiereOperationError(f"{field} must be a string")
    clean = value.strip()
    if not clean:
        raise PremiereOperationError(f"{field} must not be empty")
    if len(clean) > maximum:
        raise PremiereOperationError(f"{field} must be at most {maximum} characters")
    if any(ord(character) < 32 and character not in "\t\n" for character in clean):
        raise PremiereOperationError(f"{field} contains unsupported control characters")
    return clean


def _integer(value: Any, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PremiereOperationError(f"{field} must be an integer")
    if value < minimum or value > maximum:
        raise PremiereOperationError(f"{field} must be between {minimum} and {maximum}")
    return value


def _number(value: Any, field: str, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PremiereOperationError(f"{field} must be a number")
    result = float(value)
    if not math.isfinite(result) or result < minimum:
        raise PremiereOperationError(f"{field} must be finite and at least {minimum}")
    return result


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in list(value.items())[:100]}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in list(value)[:100]]
    return str(value)


def _project_data(project: Any) -> dict[str, Any]:
    return {
        "id": _json_value(project.id),
        "guid": project.guid,
        "name": project.name,
        "path": project.path,
        "item_count": int(project.item_count),
    }


def _sequence_data(sequence: Any) -> dict[str, Any]:
    return {
        "id": _json_value(sequence.id),
        "sequence_id": _json_value(sequence.sequence_id),
        "name": sequence.name,
        "duration": _json_value(sequence.duration),
        "timebase": _json_value(sequence.timebase),
        "typename": sequence.typename,
    }


def _track_data(
    track: Any, sequence_id: Any, *, include_clips: bool, clip_limit: int
) -> dict[str, Any]:
    data = {
        "id": _json_value(track.id),
        "name": track.name,
        "index": track.index,
        "media_type": track.media_type,
        "locked": track.is_locked,
        "muted": track.is_muted,
        "targeted": track.is_targeted,
        "typename": track.typename,
    }
    if include_clips:
        clips = list(track.clips)
        data.update(
            clips=[
                dict(
                    _clip_data(clip),
                    sequence_id=sequence_id,
                    media_type=track.media_type,
                    track=track.index,
                )
                for clip in clips[:clip_limit]
            ],
            clip_count=len(clips),
            clips_truncated=len(clips) > clip_limit,
        )
    return data


def _clip_data(clip: Any) -> dict[str, Any]:
    return {
        "id": _json_value(clip.id),
        "name": clip.name,
        "project_item_id": _json_value(clip.project_item_id),
        "media_path": clip.media_path,
        "start": _json_value(clip.start),
        "end": _json_value(clip.end),
        "in_point": _json_value(clip.in_point),
        "out_point": _json_value(clip.out_point),
        "duration": _json_value(clip.duration),
        "enabled": clip.is_enabled,
        "selected": clip.is_selected,
        "typename": clip.typename,
    }


def _marker_data(marker: Any) -> dict[str, Any]:
    return {
        "id": _json_value(marker.id),
        "name": marker.name,
        "comments": marker.comments,
        "start": _json_value(marker.start),
        "end": _json_value(marker.end),
        "duration": _json_value(marker.duration),
        "marker_type": marker.marker_type,
        "typename": marker.typename,
    }


def _item_data(item: Any, *, depth: Optional[int] = None) -> dict[str, Any]:
    data = {
        "id": _json_value(item.id),
        "name": item.name,
        "item_type": item.item_type,
        "path": item.path,
        "media_path": item.media_path,
        "tree_path": item.tree_path,
        "parent_id": _json_value(item.parent_id),
        "child_count": int(item.child_count),
        "is_bin": bool(item.is_bin),
        "is_clip": bool(item.is_clip),
        "is_sequence": bool(item.is_sequence),
        "can_proxy": item.can_proxy,
        "has_proxy": item.has_proxy,
        "offline": item.is_offline,
        "typename": item.typename,
    }
    if depth is not None:
        data["depth"] = depth
    return data


def _job_data(job: Any) -> dict[str, Any]:
    return {
        "id": _json_value(job.id),
        "job_id": _json_value(job.job_id),
        "status": job.status,
        "output_path": job.output_path,
        "preset_path": job.preset_path,
        "source_id": _json_value(job.source_id),
        "source_name": job.source_name,
        "export_type": job.export_type,
        "remove_on_completion": job.remove_on_completion,
        "started": job.started,
        "typename": job.typename,
    }


def _sequence(project: Any, key: Any = None) -> Any:
    sequences = list(project.sequences)
    if key is None:
        active = project.active_sequence
        if active is None:
            raise PremiereOperationError("Premiere has no active sequence")
        return active
    matches = [
        sequence
        for sequence in sequences
        if str(key)
        in {
            str(sequence.id),
            str(sequence.sequence_id),
            str(sequence.name),
        }
    ]
    if not matches:
        raise PremiereOperationError(f"Sequence not found: {key}")
    if len(matches) > 1:
        raise PremiereOperationError(f"Sequence key is ambiguous: {key}")
    return matches[0]


def _walk_items(root: Any, scan_limit: int) -> tuple[list[tuple[Any, int]], bool]:
    queue = deque((child, 0) for child in root.children)
    values = []
    seen = set()
    while queue and len(values) < scan_limit:
        item, depth = queue.popleft()
        identity = str(item.id or item.tree_path or item.media_path or item.name)
        if identity in seen:
            continue
        seen.add(identity)
        values.append((item, depth))
        if item.is_bin and depth < 32:
            queue.extend((child, depth + 1) for child in item.children)
    return values, bool(queue)


def _project_item(project: Any, key: Any, *, require_bin: bool = False) -> Any:
    root = project.root_item
    if root is None:
        raise PremiereOperationError("Premiere project has no root item")
    values, truncated = _walk_items(root, MAX_SCAN_ITEMS)
    candidates = [root, *(item for item, _depth in values)]
    matches = [
        item
        for item in candidates
        if str(key)
        in {
            str(item.id),
            str(item.name),
            str(item.tree_path),
            str(item.media_path),
        }
    ]
    if not matches:
        suffix = " within the bounded scan" if truncated else ""
        raise PremiereOperationError(f"Project item not found{suffix}: {key}")
    exact_identity = [
        item
        for item in matches
        if str(key) in {str(item.id), str(item.tree_path), str(item.media_path)}
    ]
    if exact_identity:
        matches = exact_identity
    if len(matches) > 1:
        raise PremiereOperationError(f"Project item key is ambiguous: {key}")
    item = matches[0]
    if require_bin and not item.is_bin:
        raise PremiereOperationError(f"Project item is not a bin: {key}")
    return item


def _roots(variable: str) -> list[Path]:
    values = [value.strip() for value in os.getenv(variable, "").split(os.pathsep) if value.strip()]
    if not values:
        values = [str(Path.home())]
    roots = []
    for value in values:
        root = Path(value).expanduser()
        if not root.is_absolute():
            raise PremiereOperationError(f"{variable} must contain only absolute paths")
        roots.append(root.resolve(strict=False))
    return roots


def _allowed_path(
    value: str,
    *,
    variable: str,
    field: str,
    must_exist: bool,
    extensions: Optional[set[str]] = None,
) -> Path:
    original = Path(_text(value, field, 4096)).expanduser()
    if not original.is_absolute():
        raise PremiereOperationError(f"{field} must be absolute")
    # Resolve the caller's path before normalising it: this is the true target that the
    # allow-list must guard, and links cannot escape a root this way.
    resolved = original.resolve(strict=False)
    # Keep the caller's spelling for the path handed to Premiere. On Windows resolve()
    # turns a mapped drive (S:\...) into its UNC target (\\server\share\...), which
    # Premiere would then store in the project. Collapse redundant separators and ".."
    # lexically, but only when that does not change which file the path selects: a
    # segment before ".." may be a link, so "link/../shot.mov" need not be "shot.mov".
    path = Path(os.path.normpath(os.path.abspath(original)))
    if path.resolve(strict=False) != resolved:
        raise PremiereOperationError(f"{field} normalisation changes the path target")
    if not any(resolved == root or root in resolved.parents for root in _roots(variable)):
        raise PremiereOperationError(f"{field} is outside {variable}")
    if extensions is not None and path.suffix.lower() not in extensions:
        raise PremiereOperationError(f"{field} must use one of: {', '.join(sorted(extensions))}")
    if must_exist and not path.is_file():
        raise PremiereOperationError(f"{field} does not exist: {path.name}")
    return path


def _validate_output(
    value: str,
    *,
    extensions: Optional[set[str]],
    overwrite: bool,
    create_parents: bool,
) -> Path:
    if not isinstance(overwrite, bool) or not isinstance(create_parents, bool):
        raise PremiereOperationError("overwrite and create_parents must be booleans")
    path = _allowed_path(
        value,
        variable="DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS",
        field="output_path",
        must_exist=False,
        extensions=extensions,
    )
    if path.exists() and not overwrite:
        raise PremiereOperationError("output already exists; set overwrite=true to replace it")
    if path.exists() and not path.is_file():
        raise PremiereOperationError("output path exists but is not a file")
    if not path.parent.exists() and not create_parents:
        raise PremiereOperationError("output parent directory does not exist")
    if path.parent.exists() and not path.parent.is_dir():
        raise PremiereOperationError("output parent is not a directory")
    return path


def _ensure_output_parent(path: Path, *, create_parents: bool) -> Path:
    if not path.parent.exists():
        if not create_parents:
            raise PremiereOperationError("output parent directory does not exist")
        path.parent.mkdir(parents=True, exist_ok=True)
    if not path.parent.is_dir():
        raise PremiereOperationError("output parent is not a directory")
    return path


def _prepare_output(
    value: str,
    *,
    extensions: Optional[set[str]],
    overwrite: bool,
    create_parents: bool,
) -> Path:
    path = _validate_output(
        value,
        extensions=extensions,
        overwrite=overwrite,
        create_parents=create_parents,
    )
    return _ensure_output_parent(path, create_parents=create_parents)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _file_evidence(path: Path) -> dict[str, Any]:
    size = path.stat().st_size
    if size <= 0:
        raise RuntimeError("Premiere created an empty output file")
    return {
        "path": str(path),
        "bytes": size,
        "sha256": _sha256(path),
    }


def _file_state(path: Path) -> tuple[int, int] | None:
    if not path.is_file():
        return None
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def _verified_changed_output(path: Path, previous: tuple[int, int] | None) -> dict[str, Any]:
    current = _file_state(path)
    if current is None:
        raise RuntimeError("Premiere reported success but the output file was not created")
    if previous is not None and current == previous:
        raise RuntimeError("Premiere reported success but the existing output file did not change")
    return _file_evidence(path)


def get_status(*, app_factory=Premiere) -> dict[str, Any]:
    app = _app(app_factory)
    project = app.project
    active = app.active_sequence
    encoder = app.encoder
    return {
        "version": str(app.version),
        "bridge": "adobepy-uxp",
        "project": _project_data(project) if project is not None else None,
        "active_sequence": _sequence_data(active) if active is not None else None,
        "sequence_count": len(project.sequences) if project is not None else 0,
        "ame_installed": encoder.is_ame_installed,
    }


def inspect_project(*, app_factory=Premiere) -> dict[str, Any]:
    app = _app(app_factory)
    project = _project(app)
    active = project.active_sequence
    result: dict[str, Any] = {
        "project": _project_data(project),
        "active_sequence": _sequence_data(active) if active is not None else None,
    }
    # Premiere 25.6's UXP bridge can fail to read the Project panel selection
    # ("collection read is unavailable"). Return the rest of the project summary
    # and report the selection as unavailable instead of failing the whole call.
    try:
        all_selected = list(project.selected_items)
    except (CapabilityError, HostScriptError, MethodNotFoundError) as error:
        result.update(
            selected_items=None,
            selected_count=None,
            selected_truncated=False,
            selected_items_error=str(error)[:300],
        )
        return result
    selected = all_selected[:MAX_LIST_RESULTS]
    result.update(
        selected_items=[_item_data(item) for item in selected],
        selected_count=len(all_selected),
        selected_truncated=len(all_selected) > MAX_LIST_RESULTS,
    )
    return result


def list_sequences(*, offset: int = 0, limit: int = 200, app_factory=Premiere) -> dict[str, Any]:
    offset = _integer(offset, "offset", 0, 1_000_000)
    limit = _integer(limit, "limit", 1, MAX_LIST_RESULTS)
    sequences = list(_project(_app(app_factory)).sequences)
    page = sequences[offset : offset + limit]
    return {
        "sequences": [_sequence_data(sequence) for sequence in page],
        "total": len(sequences),
        "offset": offset,
        "limit": limit,
        "truncated": offset + len(page) < len(sequences),
    }


def inspect_sequence(
    *,
    sequence: Any = None,
    include_clips: bool = True,
    clip_limit: int = 500,
    app_factory=Premiere,
) -> dict[str, Any]:
    if not isinstance(include_clips, bool):
        raise PremiereOperationError("include_clips must be a boolean")
    clip_limit = _integer(clip_limit, "clip_limit", 1, MAX_CLIPS)
    value = _sequence(_project(_app(app_factory)), sequence)
    all_video = list(value.video_tracks)
    all_audio = list(value.audio_tracks)
    all_markers = list(value.markers)
    video = all_video[:MAX_TRACKS]
    audio = all_audio[:MAX_TRACKS]
    markers = all_markers[:MAX_LIST_RESULTS]
    return {
        "sequence": _sequence_data(value),
        "video_tracks": [
            _track_data(track, value.id, include_clips=include_clips, clip_limit=clip_limit)
            for track in video
        ],
        "audio_tracks": [
            _track_data(track, value.id, include_clips=include_clips, clip_limit=clip_limit)
            for track in audio
        ],
        "markers": [_marker_data(marker) for marker in markers],
        "video_track_count": len(all_video),
        "video_tracks_truncated": len(all_video) > MAX_TRACKS,
        "audio_track_count": len(all_audio),
        "audio_tracks_truncated": len(all_audio) > MAX_TRACKS,
        "marker_count": len(all_markers),
        "markers_truncated": len(all_markers) > MAX_LIST_RESULTS,
    }


def list_project_items(
    *,
    query: Optional[str] = None,
    item_type: Optional[str] = None,
    offset: int = 0,
    limit: int = 200,
    scan_limit: int = 5000,
    app_factory=Premiere,
) -> dict[str, Any]:
    clean_query = _text(query, "query", 256).casefold() if query is not None else None
    clean_type = _text(item_type, "item_type", 64).casefold() if item_type is not None else None
    offset = _integer(offset, "offset", 0, 1_000_000)
    limit = _integer(limit, "limit", 1, MAX_LIST_RESULTS)
    scan_limit = _integer(scan_limit, "scan_limit", 1, MAX_SCAN_ITEMS)
    root = _project(_app(app_factory)).root_item
    if root is None:
        raise PremiereOperationError("Premiere project has no root item")
    walked, scan_truncated = _walk_items(root, scan_limit)
    filtered = []
    for item, depth in walked:
        if clean_query is not None and clean_query not in str(item.name or "").casefold():
            continue
        if clean_type is not None and clean_type != str(item.item_type or "").casefold():
            continue
        filtered.append((item, depth))
    page = filtered[offset : offset + limit]
    return {
        "items": [_item_data(item, depth=depth) for item, depth in page],
        "total_matches": len(filtered),
        "scanned": len(walked),
        "scan_truncated": scan_truncated,
        "page_truncated": offset + len(page) < len(filtered),
        "offset": offset,
        "limit": limit,
    }


def list_selected_clips(*, sequence: Any = None, app_factory=Premiere) -> dict[str, Any]:
    value = _sequence(_project(_app(app_factory)), sequence)
    clips = list(value.selected_clips)
    return {
        "sequence": _sequence_data(value),
        "clips": [_clip_data(clip) for clip in clips[:MAX_LIST_RESULTS]],
        "clip_count": len(clips),
        "truncated": len(clips) > MAX_LIST_RESULTS,
    }


def _footage_rate_result(
    status: str,
    *,
    frame_rate: Optional[float] = None,
    reason: Optional[str] = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build a stable result envelope for the footage interpretation reader."""
    verified = status == "available" and frame_rate is not None
    result = {
        "status": status,
        "frame_rate": frame_rate,
        "source": "dom.clip_project_item.footage_interpretation.get_frame_rate"
        if verified
        else None,
        "interpretation_semantics": "footage_interpretation" if verified else None,
        "reason": reason,
    }
    result.update(extra)
    return result


def _validate_footage_rate(value: Any) -> Optional[float]:
    """Return an exact, finite, positive FPS value, or None when invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        return None
    return result


def _footage_item_type(value: Any) -> str:
    """Normalize ProjectItem.type for the string-based host representations."""
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip().upper()


def _try_folder_cast(item: Any, folder_class: Any, dom_object_type: Any, track: Any) -> Any:
    """Return a FolderItem for a bin/root, or None for a non-folder item.

    Premiere 25.6 reports ProjectItem.type as a number, so the string names of
    ProjectItemType (documented from 27.0) cannot be the sole traversal guard.
    A successful cast is representation-independent and also rejects bins for
    the footage read. Only the SDK's expected non-folder rejection is swallowed;
    timeouts and transport failures propagate so the caller cannot report a
    complete scan when a bin was never read.
    """
    if not isinstance(folder_class, dom_object_type):
        return None
    try:
        folder = folder_class.call("cast", item)
    except HostScriptError:
        # A cast rejection is the expected outcome for clips/sequences.
        return None
    if isinstance(folder, dom_object_type):
        return track(folder)
    return None


def _guid_text(value: Any, dom_object_type: Any, track: Any) -> Optional[str]:
    """Normalize a project GUID to a canonical lowercase string.

    Premiere 25.6 exposes ``Project.guid`` as a native ``Guid`` object, which
    the bridge encodes as a DOM reference. Stringifying that wrapper yields a
    reference token, not the GUID, so reference values are resolved with the
    native ``toString()`` before comparison. Values that cannot be canonical
    are reported as unavailable rather than compared as opaque tokens.
    """
    if isinstance(value, dom_object_type):
        track(value)
        try:
            value = value.call("toString")
        except Exception:
            return None
    if isinstance(value, bool) or not isinstance(value, str):
        return None
    text = value.strip().strip("{}")
    if not text or "DomObject(reference=" in text or "$adobepyRef" in text:
        return None
    return text.casefold()


def get_media_frame_rate(
    *,
    project_item_id: Any,
    scan_limit: int = 5000,
    app_factory=Premiere,
    _clock=time.monotonic,
    _time_budget_secs: float = 10.0,
) -> dict[str, Any]:
    """Read Premiere's footage interpretation FPS for one exact project item.

    The value comes only from the native typed DOM read path
    ``ClipProjectItem.getFootageInterpretation().getFrameRate()``. Sequence
    timebase, timeline clip duration, and media-file probing are never used.
    The returned float is preserved exactly; fractional rates are not rounded.
    """
    if project_item_id is None or isinstance(project_item_id, bool):
        raise PremiereOperationError("project_item_id must be a non-empty string or integer")
    key = str(project_item_id).strip()
    if not key:
        raise PremiereOperationError("project_item_id must be a non-empty string or integer")
    scan_limit = _integer(scan_limit, "scan_limit", 1, MAX_FOOTAGE_SCAN_ITEMS)

    # Import lazily so the typed facade remains the default path when DOM is absent.
    from adobe.core.dom import DomObject
    from adobe.core.errors import CapabilityError

    app = _app(app_factory)
    project = _project(app)
    project_guid = _guid_text(project.guid, DomObject, lambda value: value)

    require_method = getattr(app, "require_method", None)
    if require_method is not None:
        try:
            for method in ("root", "get", "call", "release"):
                require_method("dom", method)
        except CapabilityError as error:
            return _footage_rate_result(
                "unavailable",
                reason="dom_capability_unavailable: " + str(error),
                project_guid=project_guid,
                project_item_id=key,
            )

    dom = getattr(app, "dom", None)
    if dom is None:
        return _footage_rate_result(
            "unavailable",
            reason="dom_namespace_unavailable",
            project_guid=project_guid,
            project_item_id=key,
        )

    tracked: list[Any] = []
    tracked_ids: set[int] = set()
    deadline = _clock() + _time_budget_secs
    depth_limited = False
    cast_failed = False
    traversal_interrupted = False
    queue: deque[tuple[Any, int]] = deque()
    scanned = 0

    def track(value: Any) -> Any:
        if isinstance(value, DomObject) and id(value) not in tracked_ids:
            tracked_ids.add(id(value))
            tracked.append(value)
        return value

    def truncated() -> bool:
        """A scan omitted work if anything was left unread, including a failed cast."""
        return bool(queue) or depth_limited or cast_failed or traversal_interrupted

    def release_tracked() -> None:
        # Idempotent: refs released before the final budget check must not be
        # released a second time by the enclosing finally block.
        while tracked:
            reference = tracked.pop()
            try:
                dom.release(reference)
            except Exception:
                pass

    try:
        # Pinned adobepy 0.20.0 structured DOM path: module -> static Project
        # class -> getActiveProject()/getRootItem(). Static casts come from the
        # same module, mirroring the documented Premiere UXP object model.
        module = track(dom.root("module"))
        project_class = track(module.get("Project"))
        folder_class = track(module.get("FolderItem"))
        clip_class = track(module.get("ClipProjectItem"))
        if not isinstance(project_class, DomObject):
            return _footage_rate_result(
                "unavailable",
                reason="dom_project_api_unavailable",
                project_guid=project_guid,
                project_item_id=key,
            )
        dom_project = track(project_class.call("getActiveProject"))
        if not isinstance(dom_project, DomObject):
            return _footage_rate_result(
                "unavailable",
                reason="dom_project_unavailable",
                project_guid=project_guid,
                project_item_id=key,
            )
        # The facade and DOM projects must identify the same active project;
        # otherwise a switch between the two acquisitions would attach the
        # wrong GUID to the returned rate. GUIDs are compared as canonical
        # strings, never as stringified DOM reference wrappers.
        dom_guid = _guid_text(dom_project.get("guid"), DomObject, track)
        if project_guid is None or dom_guid is None or project_guid != dom_guid:
            return _footage_rate_result(
                "unavailable",
                reason="project_changed_during_read",
                project_guid=project_guid,
                project_item_id=key,
            )
        root_item = track(dom_project.call("getRootItem"))
        if not isinstance(root_item, DomObject):
            return _footage_rate_result(
                "unavailable",
                reason="dom_root_item_unavailable",
                project_guid=project_guid,
                project_item_id=key,
            )

        # Start with the root's children at depth zero, matching
        # list_project_items: the root is a container, not a scanned item, and
        # must not consume the scan budget or a depth level.
        root_folder = _try_folder_cast(root_item, folder_class, DomObject, track)
        if root_folder is None:
            return _footage_rate_result(
                "unavailable",
                reason="dom_root_item_unavailable",
                project_guid=project_guid,
                project_item_id=key,
            )
        target: Optional[Any] = None
        timed_out = False

        # Track every child as soon as it is acquired so an early match, a
        # scan limit or a timeout cannot leave a bridge reference unreleased.
        def enqueue_children(children: Any, depth: int) -> None:
            nonlocal depth_limited
            if not isinstance(children, (list, tuple)):
                return
            for child in children:
                if isinstance(child, DomObject):
                    track(child)
                    if depth < 32:
                        queue.append((child, depth + 1))
                    else:
                        depth_limited = True

        def read_children(folder: Any, depth: int) -> None:
            # A failed getItems() leaves that container's children unread even
            # though the bin is already off the queue. Mark the scan truncated
            # and re-raise so the existing SDK handler keeps its tagged reason.
            nonlocal traversal_interrupted
            try:
                children = folder.call("getItems")
            except (AdobePythonError, TimeoutError):
                traversal_interrupted = True
                raise
            enqueue_children(children, depth)

        # Root children start at depth 0; the helper stores children at
        # parent_depth + 1, so the root container is passed as depth -1.
        read_children(root_folder, -1)
        while queue and scanned < scan_limit:
            if _clock() > deadline:
                timed_out = True
                break
            item, depth = queue.popleft()
            scanned += 1
            item = track(item)
            item_id = item.call("getId")
            if item_id is not None and str(item_id) == key:
                target = item
                break
            # A native FolderItem cast recognizes bins/roots across Premiere
            # versions (25.6 reports ProjectItem.type as a number). It keeps
            # clips and sequences out of the folder cast path. A failed cast
            # due to timeout or transport error must not be treated as a
            # complete scan.
            try:
                folder = _try_folder_cast(item, folder_class, DomObject, track)
            except AdobePythonError as error:
                cast_failed = True
                cast_error = str(error)
                break
            if folder is not None:
                read_children(folder, depth)

        if target is None:
            if cast_failed:
                reason = "folder_cast_failed: " + cast_error
            elif timed_out or _clock() > deadline:
                reason = "time_budget_exceeded"
            elif queue:
                reason = "scan_limit_exceeded"
            elif depth_limited:
                reason = "depth_limit_exceeded"
            else:
                reason = "project_item_not_found"
            return _footage_rate_result(
                "unavailable",
                reason=reason,
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )

        # Bins and sequences are not source video. The named type constants
        # only exist from Premiere 27.0, so the string check is a fast path and
        # the native FolderItem cast confirms folders on 25.6 numeric types.
        item_type = _footage_item_type(target.get("type"))
        if item_type in {"BIN", "ROOT", "SEQUENCE"}:
            return _footage_rate_result(
                "not_applicable",
                reason="project_item_is_not_media",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )
        try:
            target_folder = _try_folder_cast(target, folder_class, DomObject, track)
        except AdobePythonError as error:
            return _footage_rate_result(
                "unavailable",
                reason="folder_cast_failed: " + str(error),
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )
        if target_folder is not None:
            return _footage_rate_result(
                "not_applicable",
                reason="project_item_is_not_media",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )

        if not isinstance(clip_class, DomObject):
            return _footage_rate_result(
                "unavailable",
                reason="dom_clip_api_unavailable",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )
        try:
            clip = track(clip_class.call("cast", target))
        except (AttributeError, TypeError) as error:
            return _footage_rate_result(
                "unavailable",
                reason="unsupported_host_api: " + str(error),
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )
        if not isinstance(clip, DomObject):
            return _footage_rate_result(
                "not_applicable",
                reason="not_a_clip_project_item",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )

        # Sequences are clip project items in the UXP object model, so the
        # type guard alone cannot exclude them. Ask the native API before any
        # footage interpretation read.
        # Only treat a missing/incompatible API as unsupported. SDK timeouts
        # and transport failures must reach the outer handler so they are
        # classified as sdk_error, matching getFrameRate and the cast paths.
        try:
            is_sequence = clip.call("isSequence")
        except (AttributeError, TypeError) as error:
            return _footage_rate_result(
                "unavailable",
                reason="unsupported_host_api: " + str(error),
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )
        if is_sequence:
            return _footage_rate_result(
                "not_applicable",
                reason="project_item_is_not_media",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )

        try:
            interpretation = track(clip.call("getFootageInterpretation"))
            if not isinstance(interpretation, DomObject):
                return _footage_rate_result(
                    "unavailable",
                    reason="footage_interpretation_unavailable",
                    project_guid=project_guid,
                    project_item_id=key,
                    scanned=scanned,
                    scan_truncated=truncated(),
                )
            raw_rate = interpretation.call("getFrameRate")
        except (AttributeError, TypeError) as error:
            return _footage_rate_result(
                "unavailable",
                reason="unsupported_host_api: " + str(error),
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )

        rate = _validate_footage_rate(raw_rate)
        if rate is None:
            return _footage_rate_result(
                "unavailable",
                reason="invalid_frame_rate",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )

        # Reacquire the active project before accepting the rate. Retained
        # handles can still identify the old project while a different project
        # is now active, so only a freshly acquired facade + DOM pair is
        # authoritative. A failed refresh (including an SDK timeout) is a
        # distinct outcome from a confirmed switch: neither may return the
        # cached rate.
        try:
            active_project = _project(app)
            refreshed_dom_project = track(project_class.call("getActiveProject"))
            refreshed_guid = (
                _guid_text(refreshed_dom_project.get("guid"), DomObject, track)
                if isinstance(refreshed_dom_project, DomObject)
                else None
            )
            refresh_error = None
        except (PremiereOperationError, AdobePythonError) as error:
            active_project, refreshed_guid, refresh_error = None, None, str(error)
        if refresh_error is not None:
            return _footage_rate_result(
                "unavailable",
                reason="project_refresh_failed: " + refresh_error,
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )
        if (
            active_project is None
            or _guid_text(active_project.guid, DomObject, lambda value: value) != project_guid
            or refreshed_guid != dom_guid
        ):
            return _footage_rate_result(
                "unavailable",
                reason="project_changed_during_read",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )
        confirm_id = target.call("getId")
        if confirm_id is None or str(confirm_id) != key:
            return _footage_rate_result(
                "unavailable",
                reason="project_item_changed_during_read",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )

        # Release bridge references before the final budget check so that
        # cleanup time is counted against the same deadline as the scan.
        release_tracked()
        if _clock() > deadline:
            return _footage_rate_result(
                "unavailable",
                reason="time_budget_exceeded",
                project_guid=project_guid,
                project_item_id=key,
                scanned=scanned,
                scan_truncated=truncated(),
            )

        return _footage_rate_result(
            "available",
            frame_rate=rate,
            project_guid=project_guid,
            project_item_id=key,
            scanned=scanned,
            scan_truncated=truncated(),
        )
    except (AdobePythonError, TimeoutError) as error:
        # SDK failures from getFrameRate/getItems/getId and other typed DOM
        # calls must surface as a tagged unavailable result, not leak into
        # skill_support's generic exception path. Both SDK TimeoutError
        # (an AdobePythonError subclass) and a bridge-level builtin TimeoutError
        # are covered. The specialized folder_cast_failed /
        # project_refresh_failed handlers above return before reaching this
        # handler and keep their distinct reasons.
        return _footage_rate_result(
            "unavailable",
            reason="sdk_error: " + str(error),
            project_guid=project_guid,
            project_item_id=key,
            scanned=scanned,
            scan_truncated=truncated(),
        )
    finally:
        release_tracked()


def create_bin(
    *,
    name: str,
    parent: Any = None,
    make_unique: bool = True,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    if not isinstance(make_unique, bool):
        raise PremiereOperationError("make_unique must be a boolean")
    project = _guarded_project(_app(app_factory), expected_guid, expected_path)
    parent_item = (
        project.root_item if parent is None else _project_item(project, parent, require_bin=True)
    )
    if parent_item is None:
        raise PremiereOperationError("Premiere project has no root bin")
    created = parent_item.create_bin(
        _text(name, "name", 256),
        make_unique=make_unique,
        command_name="DCC-MCP create bin",
    )
    return {"bin": _item_data(created), "created": True}


def import_media(
    *,
    paths: Sequence[str],
    target_bin: Any = None,
    as_numbered_stills: bool = False,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    if not isinstance(paths, list) or not paths:
        raise PremiereOperationError("paths must be a non-empty array")
    if len(paths) > MAX_MEDIA_FILES:
        raise PremiereOperationError(f"paths is limited to {MAX_MEDIA_FILES} files")
    if not isinstance(as_numbered_stills, bool):
        raise PremiereOperationError("as_numbered_stills must be a boolean")
    resolved = [
        _allowed_path(
            path,
            variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
            field="input path",
            must_exist=True,
        )
        for path in paths
    ]
    total_bytes = 0
    for path in resolved:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise PremiereOperationError(f"input file exceeds 64 GiB: {path.name}")
        total_bytes += size
    if total_bytes > MAX_TOTAL_IMPORT_BYTES:
        raise PremiereOperationError("combined media input exceeds 256 GiB")
    project = _guarded_project(_app(app_factory), expected_guid, expected_path)
    bin_item = (
        project.root_item
        if target_bin is None
        else _project_item(project, target_bin, require_bin=True)
    )
    imported = project.import_files(
        [str(path) for path in resolved],
        target_bin=bin_item,
        suppress_ui=True,
        as_numbered_stills=as_numbered_stills,
        command_name="DCC-MCP import media",
    )
    return {
        "items": [_item_data(item) for item in imported[:MAX_MEDIA_FILES]],
        "imported_count": len(imported),
        "input_bytes": total_bytes,
    }


def create_sequence(
    *,
    name: str,
    preset_path: Optional[str] = None,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    preset = None
    if preset_path is not None:
        preset = _allowed_path(
            preset_path,
            variable="DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS",
            field="preset_path",
            must_exist=True,
            extensions={".sqpreset"},
        )
    created = _guarded_project(_app(app_factory), expected_guid, expected_path).create_sequence(
        _text(name, "name", 256),
        preset_path=str(preset) if preset is not None else None,
        command_name="DCC-MCP create sequence",
    )
    return {"sequence": _sequence_data(created), "created": True}


_TICKS_PER_SECOND = 254_016_000_000


def _frame_ticks(timebase: Any) -> int:
    """The bridge usually reports ticks/frame; also accept seconds/frame or fps."""
    try:
        value = Fraction(str(timebase))
        if value >= 1_000_000 and value.denominator == 1:
            return int(value)
        if 0 < value <= 240:
            ticks = round(_TICKS_PER_SECOND * (value if value < 1 else 1 / value))
            if ticks > 0:
                return ticks
    except (ValueError, ZeroDivisionError):
        pass
    raise PremiereOperationError("Cannot align placement: unknown sequence timebase")


def _read_ticks(value: Any) -> int:
    if isinstance(value, dict):
        if value.get("ticks") is not None:
            return int(str(value["ticks"]))
        value = value.get("seconds")
    # A bare string is a tick count in the Premiere facade, not seconds.
    if isinstance(value, str):
        return int(value)
    return round(Fraction(str(value)) * _TICKS_PER_SECOND)


def _placement_candidates(sequence, item_id, tracks, start, *, checked_tracks=None):
    """Snapshot only this item's slots at the requested time, not the whole timeline."""
    found = {}
    for kind, index in tracks:
        lanes = (checked_tracks or {}).get(kind)
        if lanes is None:
            lanes = getattr(sequence, kind + "_tracks")
        track = next((t for t in lanes if t.index == index), None)
        if track is None:
            continue
        clips = track.clips
        if len(clips) > MAX_CLIPS:
            raise ValueError("target track exceeds the clip scan limit")
        for clip in clips:
            if clip.project_item_id != item_id:
                continue
            actual_start = _read_ticks(clip.start)
            if abs(actual_start - start) > 1:
                continue
            if (kind, index) in found:
                raise ValueError("ambiguous clips on the same target track")
            found[kind, index] = (
                actual_start,
                _read_ticks(clip.end),
                _read_ticks(clip.in_point),
                _read_ticks(clip.out_point),
            )
    return found


def _placement_readback(
    result, before, sequence, item_id, tracks, start, frame, source_in, source_out
):
    observed = []
    try:
        if not isinstance(result, dict) or result.get("edited") is not True:
            raise ValueError("host did not acknowledge the edit")
        if isinstance(before, Exception):
            raise ValueError(f"no pre-edit snapshot: {before}")
        after = _placement_candidates(sequence, item_id, tracks, start)
        ranges = []
        for (kind, index), signature in after.items():
            actual_start, end, actual_in, actual_out = signature
            observed.append(
                {
                    "media_type": kind,
                    "track_index": index,
                    "start_ticks": str(actual_start),
                    "end_ticks": str(end),
                    "source_in_ticks": str(actual_in),
                    "source_out_ticks": str(actual_out),
                }
            )
            if signature == before.get((kind, index)):
                continue  # An unchanged clip is not evidence for this edit.
            if (
                end <= actual_start
                or actual_out <= actual_in
                or abs((end - actual_start) - (actual_out - actual_in)) > frame
            ):
                raise ValueError("timeline and source spans disagree")
            if any(
                requested is not None and abs(_read_ticks(requested) - actual) > 1
                for requested, actual in ((source_in, actual_in), (source_out, actual_out))
            ):
                raise ValueError("placed source marks differ from the requested range")
            ranges.append((actual_in, actual_out))
        if not ranges:
            raise ValueError("no new or changed matching placement on the target tracks")
        if (source_in is not None or source_out is not None) and len(ranges) == 2:
            if any(abs(a - b) > frame for a, b in zip(*ranges)):
                raise ValueError("audio and video source ranges disagree")
    except Exception as exc:
        # Reading tracks cannot undo the write. Keep the host response even if the session drops.
        return {
            "confirmed": False,
            "clips": observed,
            "warning": f"Placement not confirmed: {exc}. Inspect before retrying.",
        }
    return {"confirmed": True, "clips": observed}


def _edit_project_item(
    *,
    mode: str,
    project_item: Any,
    sequence: Any = None,
    time: float = 0,
    video_track: int = 0,
    audio_track: int = 0,
    limit_shift: bool = False,
    source_in: Optional[float] = None,
    source_out: Optional[float] = None,
    scale_to_frame_size: bool = False,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    if not isinstance(limit_shift, bool):
        raise PremiereOperationError("limit_shift must be a boolean")
    if not isinstance(scale_to_frame_size, bool):
        raise PremiereOperationError("scale_to_frame_size must be a boolean")
    if source_in is not None:
        source_in = _number(source_in, "source_in")
    if source_out is not None:
        source_out = _number(source_out, "source_out")
        if source_out <= (source_in or 0):
            raise PremiereOperationError("source_out must be greater than source_in")
    project = _guarded_project(_app(app_factory), expected_guid, expected_path)
    target_sequence = _sequence(project, sequence)
    item = _project_item(project, project_item)
    seconds = _number(time, "time")
    video_index = _integer(video_track, "video_track", 0, MAX_TRACKS - 1)
    audio_index = _integer(audio_track, "audio_track", 0, MAX_TRACKS - 1)
    tracks = (("video", video_index), ("audio", audio_index))
    checked_tracks = {}
    for kind, index in tracks:
        # Premiere can append one track, so a larger index can land on the wrong track.
        if index == 0:
            continue
        checked_tracks[kind] = getattr(target_sequence, kind + "_tracks")
        count = len(checked_tracks[kind])
        if index > count:
            raise PremiereOperationError(
                f"{kind}_track {index} skips tracks. Use an existing track or {count} to append one."
            )
    with_options = source_in is not None or source_out is not None or scale_to_frame_size
    options = {}
    placement = seconds
    if with_options:
        if item.id is None:
            raise PremiereOperationError("Cannot verify placement without a project item ID")
        frame_ticks = _frame_ticks(target_sequence.timebase)
        start_ticks = ((_read_ticks(seconds) + frame_ticks // 2) // frame_ticks) * frame_ticks
        placement = {"ticks": str(start_ticks)}
        try:
            before = _placement_candidates(
                target_sequence, item.id, tracks, start_ticks, checked_tracks=checked_tracks
            )
        except Exception as exc:
            before = exc  # Still allow the edit, but do not confirm an unreadable change.
        options.update(
            source_in=source_in, source_out=source_out, scale_to_frame_size=scale_to_frame_size
        )
    if mode == "insert":
        edit = target_sequence.insert_project_item
        options["limit_shift"] = limit_shift
    else:
        edit = target_sequence.overwrite_project_item
    # Capture display metadata before editing: a failed read after a committed write must not mask it.
    sequence_data, item_data = _sequence_data(target_sequence), _item_data(item)
    result = edit(
        item,
        time=placement,
        video_track=video_index,
        audio_track=audio_index,
        command_name=f"DCC-MCP {mode} project item",
        **options,
    )
    response = {
        "mode": mode,
        "sequence": sequence_data,
        "project_item": item_data,
        "time": seconds,
        "video_track": video_index,
        "audio_track": audio_index,
        "host_result": _json_value(result),
    }
    if with_options:
        response["placement_ticks"] = str(start_ticks)
        response["readback"] = _placement_readback(
            result,
            before,
            target_sequence,
            item.id,
            tracks,
            start_ticks,
            frame_ticks,
            source_in,
            source_out,
        )
    return response


def insert_project_item(**kwargs: Any) -> dict[str, Any]:
    return _edit_project_item(mode="insert", **kwargs)


def overwrite_project_item(**kwargs: Any) -> dict[str, Any]:
    return _edit_project_item(mode="overwrite", **kwargs)


def create_marker(
    *,
    name: str,
    start: float,
    sequence: Any = None,
    comments: Optional[str] = None,
    duration: Optional[float] = None,
    marker_type: Optional[str] = None,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    value = _sequence(_guarded_project(_app(app_factory), expected_guid, expected_path), sequence)
    clean_comments = _text(comments, "comments", MAX_COMMENT) if comments is not None else None
    clean_type = _text(marker_type, "marker_type", 64) if marker_type is not None else None
    marker = value.create_marker(
        _text(name, "name", 256),
        start=_number(start, "start"),
        comments=clean_comments,
        duration=_number(duration, "duration", 0.000001) if duration is not None else None,
        marker_type=clean_type,
        command_name="DCC-MCP create marker",
    )
    return {"marker": _marker_data(marker), "created": True}


def save_project(
    *,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    saved = _guarded_project(_app(app_factory), expected_guid, expected_path).save(
        command_name="DCC-MCP save project"
    )
    path = Path(saved.path).resolve(strict=False) if saved.path else None
    evidence = _file_evidence(path) if path is not None and path.is_file() else None
    return {
        "project": _project_data(saved),
        "saved": True,
        "file_verified": evidence is not None,
        "file": evidence,
    }


def save_project_as(
    *,
    path: str,
    overwrite: bool = False,
    create_parents: bool = False,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    target = _validate_output(
        path,
        extensions={".prproj"},
        overwrite=overwrite,
        create_parents=create_parents,
    )
    project = _guarded_project(_app(app_factory), expected_guid, expected_path)
    _ensure_output_parent(target, create_parents=create_parents)
    previous = _file_state(target)
    saved = project.save_as(str(target), command_name="DCC-MCP save project as")
    evidence = _verified_changed_output(target, previous)
    return {"project": _project_data(saved), "saved": True, "file": evidence}


def list_encoder_presets(
    *, offset: int = 0, limit: int = 200, app_factory=Premiere
) -> dict[str, Any]:
    offset = _integer(offset, "offset", 0, 1_000_000)
    limit = _integer(limit, "limit", 1, MAX_LIST_RESULTS)
    presets = list(_app(app_factory).encoder.presets)
    page = presets[offset : offset + limit]
    return {
        "presets": [
            {
                "name": preset.name,
                "path": preset.path,
                "format": preset.format,
                "extension": preset.extension,
                "typename": preset.typename,
            }
            for preset in page
        ],
        "total": len(presets),
        "offset": offset,
        "limit": limit,
        "truncated": offset + len(page) < len(presets),
    }


def queue_sequence_export(
    *,
    output_path: str,
    preset_path: str,
    sequence: Any = None,
    overwrite: bool = False,
    create_parents: bool = False,
    start_queue_immediately: bool = True,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    if not isinstance(start_queue_immediately, bool):
        raise PremiereOperationError("start_queue_immediately must be a boolean")
    preset = _allowed_path(
        preset_path,
        variable="DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS",
        field="preset_path",
        must_exist=True,
        extensions={".epr"},
    )
    app = _app(app_factory)
    target_sequence = _sequence(_guarded_project(app, expected_guid, expected_path), sequence)
    raw_extension = app.encoder.get_export_file_extension(target_sequence, str(preset))
    extension = str(raw_extension).strip().lower() if raw_extension else ""
    if extension and not extension.startswith("."):
        extension = "." + extension
    if not SAFE_EXPORT_EXTENSION.fullmatch(extension):
        raise PremiereOperationError("encoder preset did not report a safe output extension")
    target = _prepare_output(
        output_path,
        extensions={extension},
        overwrite=overwrite,
        create_parents=create_parents,
    )
    preexisting = target.is_file()
    job = target_sequence.export(
        str(target),
        preset_path=str(preset),
        export_type="QUEUE_TO_AME",
        export_full=True,
        remove_on_completion=True,
        start_queue_immediately=start_queue_immediately,
        command_name="DCC-MCP queue sequence export",
    )
    exists_after_queue = target.is_file()
    generated_during_call = exists_after_queue and not preexisting
    return {
        "job": _job_data(job),
        "queued": True,
        "output_preexisted": preexisting,
        "output_exists_after_queue": exists_after_queue,
        "output_generated_during_call": generated_during_call,
        "output": _file_evidence(target) if generated_during_call else {"path": str(target)},
    }


def export_frame(
    *,
    output_path: str,
    time: float,
    sequence: Any = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    overwrite: bool = False,
    create_parents: bool = False,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    if (width is None) != (height is None):
        raise PremiereOperationError("width and height must be provided together")
    if width is not None:
        width = _integer(width, "width", 1, 16_384)
        height = _integer(height, "height", 1, 16_384)
        if width * height > 100_000_000:
            raise PremiereOperationError("frame dimensions exceed 100 million pixels")
    frame_time = _number(time, "time")
    target = _validate_output(
        output_path,
        extensions=FRAME_EXTENSIONS,
        overwrite=overwrite,
        create_parents=create_parents,
    )
    value = _sequence(_guarded_project(_app(app_factory), expected_guid, expected_path), sequence)
    _ensure_output_parent(target, create_parents=create_parents)
    previous = _file_state(target)
    job = value.export_frame(
        str(target),
        time=frame_time,
        width=width,
        height=height,
        command_name="DCC-MCP export frame",
    )
    evidence = _verified_changed_output(target, previous)
    return {"job": _job_data(job), "exported": True, "file": evidence}


# ---------------------------------------------------------------------------
# Workflow operations: manifest import/relink, sequence settings, sidecar
# authoring, post-export probe, and explicit After Effects handoff.
# ---------------------------------------------------------------------------


def _manifest_path(value: str, field: str) -> Path:
    return _allowed_path(
        value,
        variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
        field=field,
        must_exist=True,
        extensions={".json"},
    )


def _workflow_frame_rate(value: Any) -> float:
    rate = _number(value, "frame_rate", 0.001)
    if rate > 240:
        raise PremiereOperationError("frame_rate must be at most 240")
    return rate


def _read_sequence_settings(settings: Any) -> dict[str, Any]:
    """Read back declared settings through the UXP SequenceSettings getters."""
    values: dict[str, Any] = {}
    for method, field in (
        ("getVideoFrameWidth", "width"),
        ("getVideoFrameHeight", "height"),
        ("getVideoFrameRate", "frame_rate"),
        ("getAudioChannelCount", "audio_channels"),
    ):
        values[field] = settings.call(method)
    return values


def _set_sequence_settings(
    app: Any,
    project: Any,
    sequence: Any,
    *,
    width: int,
    height: int,
    frame_rate: float,
    channels: int,
) -> dict[str, Any]:
    """Apply declared sequence settings through the typed DOM UXP settings API.

    Premiere 25.6+ UXP exposes ``SequenceSettings`` getter/setter methods and
    applies them via ``sequence.createSetSettingsAction(settings)`` followed by
    ``app.executeCommand(action)``. When the active adobepy/host runtime does
    not expose that transaction, return ``applied=False`` with an explicit
    reason rather than issuing invalid calls or claiming an unverified write.
    """
    unsupported = {
        "applied": False,
        "reason": "unsupported_host_api: UXP SequenceSettings transaction is unavailable in the active host/bridge",
    }
    from adobe.core.dom import DomObject

    require_method = getattr(app, "require_method", None)
    if require_method is not None:
        try:
            for method in ("root", "get", "set", "call", "release"):
                require_method("dom", method)
        except AdobePythonError as error:
            return {"applied": False, "reason": "dom_capability_unavailable: " + str(error)}
    dom = getattr(app, "dom", None)
    if dom is None:
        return {"applied": False, "reason": "dom_namespace_unavailable"}
    tracked: list[Any] = []

    def track(value: Any) -> Any:
        if isinstance(value, DomObject):
            tracked.append(value)
        return value

    def is_dom(value: Any) -> bool:
        return isinstance(value, DomObject)

    try:
        module = track(dom.root("module"))
        project_class = track(module.get("Project"))
        sequence_class = track(module.get("Sequence"))
        if not is_dom(project_class) or not is_dom(sequence_class):
            return {"applied": False, "reason": "dom_sequence_api_unavailable"}
        dom_project = track(project_class.call("getActiveProject"))
        if not is_dom(dom_project):
            return {"applied": False, "reason": "dom_project_unavailable"}
        expected_guid = _guid_text(project.guid, DomObject, track)
        dom_guid = _guid_text(dom_project.get("guid"), DomObject, track)
        if expected_guid is None or dom_guid is None or expected_guid != dom_guid:
            return {"applied": False, "reason": "project_changed_during_read"}
        dom_sequence = track(sequence_class.call("fromId", str(sequence.id)))
        if not is_dom(dom_sequence):
            return {"applied": False, "reason": "dom_sequence_unavailable"}
        app_root = track(dom.root("app"))
        execute = track(app_root.get("executeCommand"))
        settings = track(dom_sequence.call("getSettings"))
        if not is_dom(settings) or not is_dom(execute):
            return {"applied": False, "reason": "dom_sequence_settings_unavailable"}
        for getter_name in (
            "getVideoFrameWidth",
            "getVideoFrameHeight",
            "getVideoFrameRate",
            "getAudioChannelCount",
        ):
            if not is_dom(track(settings.get(getter_name))):
                return unsupported
        # Mutate settings first, then create the action from the updated object.
        for setter_name, value in (
            ("setVideoFrameWidth", width),
            ("setVideoFrameHeight", height),
            ("setVideoFrameRate", frame_rate),
            ("setAudioChannelCount", channels),
        ):
            settings.call(setter_name, value, mutating=True)
        action = track(dom_sequence.call("createSetSettingsAction", settings))
        if not is_dom(action):
            return unsupported
        result = app_root.call("executeCommand", action, mutating=True)
        if result is False:
            return {"applied": False, "reason": "sequence_settings_command_rejected"}
        refreshed = track(dom_sequence.call("getSettings"))
        if not is_dom(refreshed):
            return {"applied": False, "reason": "sequence_settings_readback_unavailable"}
        readback = _read_sequence_settings(refreshed)
        expected = {
            "width": width,
            "height": height,
            "frame_rate": frame_rate,
            "audio_channels": channels,
        }
        for key, want in expected.items():
            got = readback.get(key)
            if isinstance(got, (int, float)) and not isinstance(got, bool):
                if not math.isclose(float(got), float(want), rel_tol=1e-6, abs_tol=1e-6):
                    return {
                        "applied": False,
                        "reason": f"sequence_settings_readback_mismatch: {key}",
                    }
            elif got != want:
                return {"applied": False, "reason": f"sequence_settings_readback_mismatch: {key}"}
        return {
            "applied": True,
            "width": width,
            "height": height,
            "frame_rate": frame_rate,
            "audio_channels": channels,
            "readback": readback,
            "source": "dom.sequence.createSetSettingsAction",
        }
    except (AdobePythonError, AttributeError, TypeError, TimeoutError) as error:
        return {"applied": False, "reason": "unsupported_host_api: " + str(error)}
    finally:
        for reference in tracked:
            try:
                dom.release(reference)
            except Exception:
                pass


def import_media_manifest(
    *,
    manifest_path: str,
    target_bin: Any = None,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    """Import or relink media from an explicit manifest without moving originals."""
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    manifest_file = _manifest_path(manifest_path, "manifest_path")
    try:
        entries = workflow.validate_media_manifest(
            workflow.load_sidecar(manifest_file, "manifest_path")
        )
    except workflow.WorkflowValidationError as error:
        raise _workflow_error(error) from error
    if any(entry["relink"] for entry in entries):
        raise PremiereOperationError(
            "relink is not supported by the pinned adobepy facade without moving originals; clear relink to import or reuse media"
        )
    resolved = []
    total_bytes = 0
    for entry in entries:
        path = _allowed_path(
            entry["source_path"],
            variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
            field=f"media[{entry['asset_id']}].source_path",
            must_exist=True,
        )
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise PremiereOperationError(f"input file exceeds 64 GiB: {path.name}")
        total_bytes += size
        if total_bytes > MAX_TOTAL_IMPORT_BYTES:
            raise PremiereOperationError("combined media input exceeds 256 GiB")
        try:
            digest = _sha256(path)
        except OSError as error:
            raise PremiereOperationError(
                f"media asset {entry['asset_id']} cannot be read from disk: {error}"
            ) from error
        if entry["expected_sha256"] is not None and digest != entry["expected_sha256"]:
            raise PremiereOperationError(
                f"media asset {entry['asset_id']} SHA-256 does not match the manifest"
            )
        resolved.append((entry, path, digest))

    app = _app(app_factory)
    project = _guarded_project(app, expected_guid, expected_path)
    bin_item = (
        project.root_item
        if target_bin is None
        else _project_item(project, target_bin, require_bin=True)
    )
    root = project.root_item
    if bin_item is None or root is None:
        raise PremiereOperationError("Premiere project has no root bin")

    existing: dict[str, Any] = {}
    walked, truncated = _walk_items(root, MAX_SCAN_ITEMS)
    if truncated:
        raise PremiereOperationError(
            "project item scan exceeded its bound; narrow the project before importing a manifest"
        )
    for item, _depth in walked:
        key = _comparable_path(str(item.media_path or item.path or ""))
        if key:
            existing.setdefault(key, item)

    results = []
    imported_count = 0
    reused_count = 0
    for entry, path, digest in resolved:
        key = _comparable_path(str(path))
        match = existing.get(key)
        if match is not None:
            results.append(
                {
                    "asset_id": entry["asset_id"],
                    "source_path": str(path),
                    "sha256": digest,
                    "project_item_id": _json_value(match.id),
                    "name": match.name,
                    "action": "reused",
                }
            )
            reused_count += 1
            continue
        imported = project.import_files(
            [str(path)],
            target_bin=bin_item,
            suppress_ui=True,
            command_name="DCC-MCP import media manifest",
        )
        if not imported:
            raise PremiereOperationError(f"Premiere did not import media asset {entry['asset_id']}")
        item = imported[0]
        existing[key] = item
        imported_count += 1
        results.append(
            {
                "asset_id": entry["asset_id"],
                "source_path": str(path),
                "sha256": digest,
                "project_item_id": _json_value(item.id),
                "name": item.name,
                "action": "imported",
            }
        )
    return {
        "items": results,
        "imported_count": imported_count,
        "reused_count": reused_count,
        "scan_truncated": truncated,
        "input_bytes": total_bytes,
        "originals_moved": False,
    }


def create_configured_sequence(
    *,
    name: str,
    width: int,
    height: int,
    frame_rate: float,
    audio_channels: int = 2,
    preset_path: Optional[str] = None,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    """Create a sequence from declared width, height, frame rate, and audio settings."""
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    clean_name = _text(name, "name", 256)
    clean_width = _integer(width, "width", 16, 16384)
    clean_height = _integer(height, "height", 16, 16384)
    if clean_width * clean_height > 100_000_000:
        raise PremiereOperationError("frame dimensions exceed 100 million pixels")
    clean_rate = _workflow_frame_rate(frame_rate)
    clean_channels = _integer(audio_channels, "audio_channels", 1, 8)
    preset = None
    if preset_path is not None:
        preset = _allowed_path(
            preset_path,
            variable="DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS",
            field="preset_path",
            must_exist=True,
            extensions={".sqpreset"},
        )
    app = _app(app_factory)
    project = _guarded_project(app, expected_guid, expected_path)
    created = project.create_sequence(
        clean_name,
        preset_path=str(preset) if preset is not None else None,
        command_name="DCC-MCP create configured sequence",
    )
    settings = _set_sequence_settings(
        app,
        project,
        created,
        width=clean_width,
        height=clean_height,
        frame_rate=clean_rate,
        channels=clean_channels,
    )
    return {
        "sequence": _sequence_data(created),
        "settings": settings,
        "declared": {
            "width": clean_width,
            "height": clean_height,
            "frame_rate": clean_rate,
            "audio_channels": clean_channels,
        },
        "created": True,
    }


def _index_manifest_items(
    app: Any, manifest_path: str, expected_guid: Optional[str], expected_path: Optional[str]
) -> tuple[Any, dict[str, dict[str, Any]], dict[str, str]]:
    manifest_file = _manifest_path(manifest_path, "manifest_path")
    try:
        entries = workflow.validate_media_manifest(
            workflow.load_sidecar(manifest_file, "manifest_path")
        )
    except workflow.WorkflowValidationError as error:
        raise _workflow_error(error) from error
    project = _guarded_project(app, expected_guid, expected_path)
    root = project.root_item
    if root is None:
        raise PremiereOperationError("Premiere project has no root bin")
    walked, truncated = _walk_items(root, MAX_SCAN_ITEMS)
    if truncated:
        raise PremiereOperationError(
            "project item scan exceeded its bound; narrow the project before building a timeline"
        )
    by_path: dict[str, Any] = {}
    for item, _depth in walked:
        key = _comparable_path(str(item.media_path or item.path or ""))
        if key:
            by_path.setdefault(key, item)
    assets: dict[str, dict[str, Any]] = {}
    ids: dict[str, str] = {}
    for entry in entries:
        path = _allowed_path(
            entry["source_path"],
            variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
            field=f"media[{entry['asset_id']}].source_path",
            must_exist=True,
        )
        try:
            digest = _sha256(path)
        except OSError as error:
            raise PremiereOperationError(
                f"media asset {entry['asset_id']} cannot be read from disk: {error}"
            ) from error
        if entry["expected_sha256"] is not None and digest != entry["expected_sha256"]:
            raise PremiereOperationError(
                f"media asset {entry['asset_id']} SHA-256 does not match the manifest"
            )
        item = by_path.get(_comparable_path(str(path)))
        if item is None:
            raise PremiereOperationError(
                f"media asset {entry['asset_id']} is not in the active project; import it first"
            )
        assets[entry["asset_id"]] = {
            "path": path,
            "name": item.name,
            "sha256": digest,
            "item": item,
        }
        ids[entry["asset_id"]] = str(item.id)
    return project, assets, ids


def _plan_sidecar_clips(target, clips, frame_rate, app=None):
    if not clips:
        return
    frame = _frame_ticks(target.timebase)
    if not math.isclose(_TICKS_PER_SECOND / frame, frame_rate, rel_tol=1.1e-6):
        raise PremiereOperationError("sidecar frame_rate does not match the target sequence")
    occupied = {}
    for clip in clips:
        # The declared rate may be rounded (23.976). NDF counts whole target frames.
        start = clip["start_frame"] * frame
        clip["start_seconds"] = start / _TICKS_PER_SECOND
        duration = _read_ticks(clip["duration_seconds"])
        if duration < frame or duration % frame:
            raise PremiereOperationError(
                f"sidecar start and duration must span whole sequence frames: {clip['entry_id']}"
            )
        clip["frame_ticks"] = frame
        clip["start_ticks"] = start
        clip["end_ticks"] = start + duration
        clip["tracks"] = (("video", clip["video_track"]), ("audio", clip["audio_track"]))
        for kind, index in clip["tracks"]:
            if start < occupied.get((kind, index), 0):
                raise PremiereOperationError(
                    f"overlapping sidecar clips on {kind}_track {index}: {clip['entry_id']}"
                )
            occupied[kind, index] = start + duration

    # The project-item facade has no source duration. Check each allowlisted
    # source once, before even an earlier caption can change the sequence.
    probes = {}
    interpreted_rates = {}
    lanes = {"video": target.video_tracks, "audio": target.audio_tracks}
    projected_counts = {kind: len(track_list) for kind, track_list in lanes.items()}
    has_dom = app is not None and getattr(app, "dom", None) is not None
    for clip in clips:
        asset = clip["asset"]
        path = asset["path"]
        if path not in probes:
            probes[path] = workflow.probe_render(path)
        probe = probes[path]
        duration = probe.get("duration_seconds")
        tracks = [k for k in clip["tracks"] if probe.get(k[0] + "_stream")]
        item = asset["item"]
        encoded_rate = probe.get("frame_rate")
        rate = encoded_rate
        if probe.get("video_stream") and has_dom and item.id is not None:
            item_key = str(item.id)
            if item_key not in interpreted_rates:
                interpreted = get_media_frame_rate(project_item_id=item.id, app_factory=lambda: app)
                candidate = (
                    interpreted.get("frame_rate")
                    if interpreted.get("status") == "available"
                    else None
                )
                interpreted_rates[item_key] = (
                    candidate
                    if isinstance(candidate, (int, float))
                    and not isinstance(candidate, bool)
                    and math.isfinite(candidate)
                    and candidate > 0
                    else None
                )
            if interpreted_rates[item_key] is not None:
                rate = interpreted_rates[item_key]
        if probe.get("video_stream") and rate:
            frames = rate * clip["duration_seconds"]
            if not math.isfinite(frames) or abs(frames - round(frames)) > 1e-6:
                raise PremiereOperationError(
                    f"Sidecar duration cuts a source frame: {clip['entry_id']}"
                )
        # PyAV (AV_TIME_BASE) and ffprobe (format=duration) both quantize
        # container durations to microsecond precision (1e-6 s).
        effective_duration = duration
        duration_tol = 1e-6
        if (
            duration is not None
            and math.isfinite(duration)
            and encoded_rate
            and rate
            and not math.isclose(encoded_rate, rate, rel_tol=1e-9, abs_tol=1e-9)
        ):
            scale = encoded_rate / rate
            effective_duration = duration * scale
            duration_tol = 1e-6 * max(1.0, scale)
        if (
            not probe.get("available")
            or not tracks
            or effective_duration is None
            or not math.isfinite(effective_duration)
            or clip["duration_seconds"] > effective_duration + duration_tol
            or item.id is None
            or item.is_offline
        ):
            raise PremiereOperationError(f"Cannot confirm sidecar source range: {clip['entry_id']}")
        for kind, index in tracks:
            if index > projected_counts[kind]:
                raise PremiereOperationError(f"sidecar {kind}_track {index} skips tracks")
        clip["tracks"] = tracks
        clip["item_id"] = item.id
        try:
            existing = _placement_candidates(
                target, item.id, tracks, clip["start_ticks"], checked_tracks=lanes
            )
        except ValueError as exc:
            raise PremiereOperationError(f"Cannot inspect sidecar target: {exc}") from exc
        if existing:
            raise PremiereOperationError(f"Sidecar source already at target: {clip['entry_id']}")
        for kind, index in tracks:
            projected_counts[kind] = max(projected_counts[kind], index + 1)


def _place_sidecar_clip(target, entry):
    item = entry["asset"]["item"]
    start = entry["start_ticks"]
    duration = entry["duration_seconds"]
    try:
        result = target.insert_project_item(
            item,
            time={"ticks": str(start)},
            video_track=entry["video_track"],
            audio_track=entry["audio_track"],
            # Preserve the planned whole-frame span through Premiere's source mark API.
            source_in={"ticks": "0"},
            source_out={"ticks": str(entry["end_ticks"] - start)},
            command_name="DCC-MCP place sidecar clip",
        )
    except Exception as exc:
        reason = f"Sidecar insert outcome unknown: {entry['entry_id']}"
        warning = "failed to restore temporary project item marks"
        if isinstance(exc, HostScriptError) and warning in str(exc):
            reason += (
                f". Premiere {warning}. Check the source item's In/Out points before retrying."
            )
        raise ClipEditError("unknown", None, reason) from exc
    readback = _placement_readback(
        result,
        {},
        target,
        entry["item_id"],
        entry["tracks"],
        start,
        entry["frame_ticks"],
        0,
        duration,
    )
    observed = readback["clips"]
    if len(observed) != len(entry["tracks"]) or any(
        abs(int(c["end_ticks"]) - entry["end_ticks"]) > 1 for c in observed
    ):
        readback["confirmed"] = False
        readback.setdefault(
            "warning", "Missing stream or unexpected timeline end. Inspect before retrying."
        )
    if not readback["confirmed"]:
        raise ClipEditError(
            "committed_unverified"
            if isinstance(result, dict) and result.get("edited") is True
            else "unknown",
            {"entry_id": entry["entry_id"], "receipt": _json_value(result), "readback": readback},
            f"Sidecar clip placement not confirmed: {entry['entry_id']}",
        )
    return _json_value(result), readback


def build_timeline_from_sidecar(
    *,
    manifest_path: str,
    sidecar_path: str,
    sequence: Any = None,
    frame_rate: float,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    """Place clips and caption markers from a validated sidecar with source checks."""
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    clean_rate = _workflow_frame_rate(frame_rate)
    sidecar_file = _manifest_path(sidecar_path, "sidecar_path")
    try:
        sidecar = workflow.load_sidecar(sidecar_file, "sidecar_path")
    except workflow.WorkflowValidationError as error:
        raise _workflow_error(error) from error
    app = _app(app_factory)
    project, assets, _ids = _index_manifest_items(app, manifest_path, expected_guid, expected_path)
    try:
        entries = workflow.validate_timeline_sidecar(sidecar, clean_rate)
    except workflow.WorkflowValidationError as error:
        raise _workflow_error(error) from error
    target = _sequence(project, sequence)

    # Validate every reference, hash, and track collision before the first write.
    for entry in entries:
        asset = assets.get(entry["asset_id"])
        if asset is None:
            raise PremiereOperationError(f"sidecar references unknown asset: {entry['asset_id']}")
        if entry["expected_sha256"] is not None and asset["sha256"] != entry["expected_sha256"]:
            raise PremiereOperationError(
                f"sidecar source identity mismatch for asset {entry['asset_id']}"
            )
        entry["asset"] = asset
    clips = sorted(
        (entry for entry in entries if entry["kind"] == "clip"),
        key=lambda item: (item["start_seconds"], item["entry_id"]),
    )
    _plan_sidecar_clips(target, clips, clean_rate, app=app)
    try:
        seq_frame = _frame_ticks(target.timebase)
    except PremiereOperationError:
        seq_frame = None
    if seq_frame is not None and math.isclose(
        _TICKS_PER_SECOND / seq_frame, clean_rate, rel_tol=1.1e-6
    ):
        for entry in entries:
            if entry["kind"] == "caption":
                entry["start_seconds"] = entry["start_frame"] * seq_frame / _TICKS_PER_SECOND

    ordered = sorted(entries, key=lambda item: (item["start_seconds"], item["entry_id"]))
    placed = []
    for entry in ordered:
        asset = entry["asset"]
        if entry["kind"] == "clip":
            result, readback = _place_sidecar_clip(target, entry)
            placed.append(
                {
                    "entry_id": entry["entry_id"],
                    "kind": "clip",
                    "asset_id": entry["asset_id"],
                    "sha256": asset["sha256"],
                    "start_timecode": entry["start_timecode"],
                    "start_seconds": entry["start_seconds"],
                    "video_track": entry["video_track"],
                    "audio_track": entry["audio_track"],
                    "duration_seconds": entry["duration_seconds"],
                    "host_result": result,
                    "readback": readback,
                }
            )
        else:
            marker = target.create_marker(
                entry["text"],
                start=entry["start_seconds"],
                comments=entry["text"],
                duration=entry["duration_seconds"],
                marker_type="Caption",
                command_name="DCC-MCP place sidecar caption",
            )
            placed.append(
                {
                    "entry_id": entry["entry_id"],
                    "kind": "caption",
                    "asset_id": entry["asset_id"],
                    "sha256": asset["sha256"],
                    "start_timecode": entry["start_timecode"],
                    "start_seconds": entry["start_seconds"],
                    "duration_seconds": entry["duration_seconds"],
                    "marker": _marker_data(marker),
                }
            )
    return {
        "sequence": _sequence_data(target),
        "frame_rate": clean_rate,
        "placed": placed,
        "clip_count": sum(item["kind"] == "clip" for item in placed),
        "caption_count": sum(item["kind"] == "caption" for item in placed),
    }


def verify_export(
    *,
    output_path: str,
    expected_duration_seconds: float,
    tolerance_seconds: float = 0.1,
    allow_missing_audio: bool = False,
    probe_command: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Probe a rendered file and verify existence, duration, and video stream."""
    expected = _number(expected_duration_seconds, "expected_duration_seconds", 0.000001)
    tolerance = _number(tolerance_seconds, "tolerance_seconds", 0.0)
    if not isinstance(allow_missing_audio, bool):
        raise PremiereOperationError("allow_missing_audio must be a boolean")
    target = _allowed_path(
        output_path,
        variable="DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS",
        field="output_path",
        must_exist=True,
    )
    evidence = _file_evidence(target)
    probe = workflow.probe_render(target, probe_command=probe_command)
    if not probe.get("available"):
        raise PremiereOperationError(
            "rendered file duration could not be probed: " + str(probe.get("reason"))
        )
    duration = probe.get("duration_seconds")
    if duration is None or abs(float(duration) - expected) > tolerance:
        raise PremiereOperationError(
            f"rendered duration {duration} does not match expected {expected} +/- {tolerance} seconds"
        )
    if not probe.get("video_stream"):
        raise PremiereOperationError("rendered file contains no video stream")
    if not allow_missing_audio and not probe.get("audio_stream"):
        raise PremiereOperationError(
            "rendered file contains no audio stream; set allow_missing_audio=true to accept video-only output"
        )
    return {
        "file": evidence,
        "probe": probe,
        "expected_duration_seconds": expected,
        "tolerance_seconds": tolerance,
        "duration_verified": True,
        "audio_verified": bool(probe.get("audio_stream")),
    }


def prepare_ae_handoff(
    *,
    handoff_path: str,
    output_path: str,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    """Emit a provenance-bound After Effects handoff bundle for title/chapter graphics.

    This adapter does not drive After Effects directly. It verifies the exported
    project and source assets and writes a typed contract that an AE adapter can
    consume, including explicit return-to-Premiere linkage for each deliverable.
    """
    expected_guid, expected_path = _parse_expected_project(
        expected_project_guid, expected_project_path
    )
    handoff_file = _manifest_path(handoff_path, "handoff_path")
    try:
        contract = workflow.validate_handoff(workflow.load_sidecar(handoff_file, "handoff_path"))
    except workflow.WorkflowValidationError as error:
        raise _workflow_error(error) from error
    target = _prepare_output(
        output_path,
        extensions={".json"},
        overwrite=False,
        create_parents=False,
    )
    project = _guarded_project(_app(app_factory), expected_guid, expected_path)
    project_path = _comparable_path(str(project.path or ""))
    if not project_path or project_path != _comparable_path(contract["project"]["path"]):
        raise PremiereOperationError("handoff project does not match the active Premiere project")
    try:
        project_digest = _sha256(Path(project.path))
    except OSError as error:
        raise PremiereOperationError(
            f"handoff project cannot be read from disk: {error}"
        ) from error
    if contract["project"]["sha256"] != project_digest:
        raise PremiereOperationError(
            "handoff project SHA-256 does not match the active project on disk"
        )
    active_sequence = project.active_sequence
    if active_sequence is None or str(active_sequence.name) != contract["sequence"]["name"]:
        raise PremiereOperationError("handoff sequence does not match the active Premiere sequence")
    if contract["sequence"]["frame_rate"] <= 0:
        raise PremiereOperationError("handoff sequence frame_rate must be positive")

    checked_assets = []
    for asset in contract["assets"]:
        path = _allowed_path(
            asset["source_path"],
            variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
            field="handoff asset source_path",
            must_exist=True,
        )
        try:
            digest = _sha256(path)
        except OSError as error:
            raise PremiereOperationError(
                f"handoff asset {asset['asset_id']} cannot be read from disk: {error}"
            ) from error
        if digest != asset["sha256"]:
            raise PremiereOperationError(
                f"handoff asset {asset['asset_id']} SHA-256 does not match the file on disk"
            )
        checked_assets.append({**asset, "source_path": str(path), "sha256": digest})

    bundle = {
        "handoff_contract": workflow.HANDOFF_CONTRACT_VERSION,
        "direction": "premiere_to_after_effects",
        "status": "ready_for_after_effects",
        "return_to_premiere": {
            "project_path": str(project.path),
            "project_guid": project.guid,
            "sequence_name": str(active_sequence.name),
            "sequence_id": _json_value(active_sequence.id),
        },
        "project": {
            "path": str(project.path),
            "sha256": contract["project"]["sha256"],
        },
        "sequence": contract["sequence"],
        "assets": checked_assets,
        "deliverables": contract["deliverables"],
    }
    target.write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "handoff": bundle,
        "file": _file_evidence(target),
        "prepared": True,
        "after_effects_execution": "deferred_to_ae_adapter",
    }


def _same_project(project: Any, guid: str, path: str) -> bool:
    return (
        project is not None
        and project.guid == guid
        and isinstance(project.path, str)
        and bool(project.path.strip())
        and _comparable_path(project.path) == _comparable_path(path)
    )


def _scan_media(project: Any) -> tuple[list[Any], bool]:
    root = project.root_item
    if root is None:
        return [], True
    queue = deque((child, 0) for child in root.children)
    media = []
    seen_ids: set[str] = set()
    scanned = 0
    incomplete = False
    # Unlike the general read tool's scan, never deduplicate unidentified media
    # by its display/tree name: two offline clips can have the same name.
    while queue and scanned < MAX_SCAN_ITEMS:
        item, depth = queue.popleft()
        scanned += 1
        key = str(item.id) if item.id is not None else ""
        if key:
            if key in seen_ids:
                continue
            seen_ids.add(key)
        if item.is_clip and not item.is_sequence:
            media.append(item)
        if item.is_bin:
            if not key or depth >= 32:
                # Without an ID the SDK would resolve the bin by a non-unique
                # fallback name. Do not scan potentially unrelated children.
                incomplete |= bool(item.child_count)
            else:
                queue.extend((child, depth + 1) for child in item.children)
    return media, incomplete or bool(queue)


def _source_path(item: Any) -> Optional[str]:
    value = item.media_path
    return _comparable_path(value) if isinstance(value, str) and value.strip() else None


def open_project(
    *,
    path: str,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    """Open a specific allowlisted project with the native locate/warning/convert dialogs hidden."""
    target = str(
        _allowed_path(
            path,
            variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
            field="path",
            must_exist=True,
            extensions={".prproj"},
        )
    )
    guards = _parse_expected_project(expected_project_guid, expected_project_path)
    app = _app(app_factory)
    # adobepy 0.17 falls back to Project.open(path) if the host lacks OpenProjectOptions.
    # Verify all three native setters on a disposable options object before the real open.
    try:
        with ExitStack() as refs:
            module = app.dom.root("module")
            refs.callback(module.release)
            options = module.construct("OpenProjectOptions")
            refs.callback(options.release)
            for setter in (
                "setShowLocateFileDialog",
                "setShowWarningDialog",
                "setShowConvertProjectDialog",
            ):
                if options.call(setter, False) is False:
                    raise PremiereOperationError(f"host refused {setter}")
    except (AdobePythonError, AttributeError, PremiereOperationError) as error:
        raise PremiereOperationError(
            "Cannot suppress Premiere project dialogs; project not opened."
        ) from error
    if any(guards):
        _guarded_project(app, *guards)
    opened = app.app.open_project(
        target,
        show_locate_file_dialog=False,
        show_warning_dialog=False,
        show_convert_project_dialog=False,
        add_to_mru_list=False,
    )
    # Opening may change the host even if readback fails. Never inspect a different project.
    report = {"status": "unverified", "requested_path": target}
    try:
        guid = opened.guid if opened is not None else None
        if not isinstance(guid, str) or not guid.strip() or not _same_project(opened, guid, target):
            return {**report, "reason": "opened_project_identity_mismatch"}
        active = app.project
        if not _same_project(active, guid, target):
            return {**report, "reason": "target_not_active"}
        items, incomplete = _scan_media(active)
        offline = [item for item in items if item.is_offline is True]
        if not _same_project(app.project, guid, target):
            return {**report, "reason": "active_project_changed"}
        return {
            "status": "opened",
            "project": {"guid": guid, "path": active.path, "name": active.name},
            "offline_items": [
                {"project_item_id": item.id, "name": item.name, "media_path": item.media_path}
                for item in offline[:MAX_LIST_RESULTS]
            ],
            "offline_items_truncated": len(offline) > MAX_LIST_RESULTS or incomplete,
            "offline_state_unknown_count": sum(item.is_offline is None for item in items),
        }
    except AdobePythonError as error:
        return {**report, "reason": f"open readback failed: {error}"}


MAX_RELINK_SEARCH_ENTRIES = 50_000


def _unique_media_files(directory: Path, names: set[str]) -> dict[str, Optional[Path]]:
    """A second match is ambiguous. An incomplete search proves nothing."""
    matches: dict[str, Optional[Path]] = {}
    pending = [directory]
    count = 0
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    count += 1
                    if count > MAX_RELINK_SEARCH_ENTRIES:
                        raise PremiereOperationError(
                            "Media search limit exceeded; no items relinked."
                        )
                    if entry.is_symlink() or (
                        os.name == "nt"
                        and entry.stat(follow_symlinks=False).st_file_attributes
                        & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        name = os.path.normcase(entry.name)
                        if name in names:
                            matches[name] = None if name in matches else Path(entry.path)
    except OSError as error:
        raise PremiereOperationError(
            "Media directory could not be fully scanned; no items relinked."
        ) from error
    return matches


def relink_media(
    *,
    paths_by_id: Optional[dict[str, str]] = None,
    search_dir: Optional[str] = None,
    expected_project_guid: Optional[str] = None,
    expected_project_path: Optional[str] = None,
    app_factory=Premiere,
) -> dict[str, Any]:
    """Relink offline media by exact project item ID or unique original basename."""
    if (paths_by_id is None) == (search_dir is None):
        raise PremiereOperationError("Specify exactly one of paths_by_id or search_dir.")
    input_roots = "DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS"
    targets: dict[str, str] = {}
    skips = []
    app = _app(app_factory)
    project = _guarded_project(
        app, *_parse_expected_project(expected_project_guid, expected_project_path)
    )
    guid, path = project.guid, project.path
    if (
        not isinstance(guid, str)
        or not guid.strip()
        or not isinstance(path, str)
        or not path.strip()
    ):
        raise PremiereOperationError(
            "Relinking needs a saved project with a readable GUID and path."
        )
    items, incomplete = _scan_media(project)
    if incomplete:
        raise PremiereOperationError("Project item scan incomplete; no items relinked.")
    source_paths = {
        str(item.id): _source_path(item)
        for item in items
        if item.id is not None and str(item.id).strip() and item.is_offline is True
    }
    if paths_by_id is not None:
        if not isinstance(paths_by_id, dict) or not 1 <= len(paths_by_id) <= MAX_MEDIA_FILES:
            raise PremiereOperationError(
                f"paths_by_id must map 1 to {MAX_MEDIA_FILES} item IDs to files."
            )
        for key, value in paths_by_id.items():
            if not isinstance(key, str) or not key.strip() or key not in source_paths:
                raise PremiereOperationError(f"Not a known offline project item ID: {key!r}")
            targets[key] = str(
                _allowed_path(value, variable=input_roots, field="media path", must_exist=True)
            )
    else:
        directory = _allowed_path(
            search_dir, variable=input_roots, field="search_dir", must_exist=False
        )
        if not directory.is_dir():
            raise PremiereOperationError("search_dir must be an existing directory.")
        offline_items = [item for item in items if item.is_offline is True]
        if len(offline_items) > MAX_MEDIA_FILES:
            raise PremiereOperationError(
                f"More than {MAX_MEDIA_FILES} offline items; submit explicit ID batches."
            )
        names = {}
        origins: dict[str, set[str]] = {}
        for item in offline_items:
            source = _source_path(item)
            name = os.path.normcase(ntpath.basename(item.media_path or ""))
            if name and source:
                origins.setdefault(name, set()).add(source)
            if item.id is None or not str(item.id).strip() or not name:
                skips.append(
                    {"project_item_id": item.id, "reason": "missing_id_or_original_filename"}
                )
            else:
                names[str(item.id)] = name
        matches = _unique_media_files(directory, set(names.values())) if names else {}
        for key, name in names.items():
            candidate = matches.get(name)
            if len(origins.get(name, ())) > 1:
                skips.append({"project_item_id": key, "reason": "ambiguous"})
            elif candidate is None:
                skips.append(
                    {
                        "project_item_id": key,
                        "reason": "ambiguous" if name in matches else "not_found",
                    }
                )
            else:
                targets[key] = str(
                    _allowed_path(
                        str(candidate), variable=input_roots, field="media path", must_exist=True
                    )
                )
    # Each SDK write is independent. Record the last *verified* item; never retry a write.
    results: dict[str, Any] = {
        "status": "complete",
        "verified": [],
        "skipped": skips,
        "not_attempted": [],
    }
    if search_dir is not None:
        unknown = sum(item.is_offline is None for item in items)
        if unknown:
            results.update(status="incomplete", offline_state_unknown_count=unknown)
    keys = list(targets)
    for index, key in enumerate(keys):
        attempted = False
        try:
            active = app.project
            if not _same_project(active, guid, path):
                raise PremiereOperationError("Active project changed before relink.")
            current_items, incomplete = _scan_media(active)
            current = [
                item for item in current_items if item.id is not None and str(item.id) == key
            ]
            if (
                incomplete
                or len(current) != 1
                or current[0].is_offline is not True
                or _source_path(current[0]) != source_paths[key]
            ):
                raise PremiereOperationError(
                    "Offline project item or its original media path changed before relink."
                )
            if not _same_project(app.project, guid, path):
                raise PremiereOperationError("Active project changed before relink.")
            attempted = True
            receipt = project.change_media_path(
                key, targets[key], override_compatibility_check=False
            )
            actual = receipt.get("mediaPath") if isinstance(receipt, dict) else None
            item = receipt.get("item") if isinstance(receipt, dict) else None
            if (
                not _same_project(app.project, guid, path)
                or not isinstance(item, dict)
                or item.get("id") is None
                or str(item["id"]) != key
                or not isinstance(actual, str)
                or not actual.strip()
                or _comparable_path(actual) != _comparable_path(targets[key])
                or receipt.get("offlineBefore") is not True
                or receipt.get("offlineAfter") is not False
            ):
                raise PremiereOperationError(
                    "Relink readback did not confirm the project, item, path and online state."
                )
        except Exception as error:
            results.update(
                status="incomplete",
                stopped={"project_item_id": key, "attempted": attempted, "reason": str(error)},
                not_attempted=keys[index + int(attempted) :],
            )
            return results
        results["verified"].append({"project_item_id": key, "media_path": actual})
    if skips:
        results["status"] = "incomplete"
    return results
