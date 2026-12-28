"""Validation and provenance helpers for the Premiere timeline workflow.

These helpers operate only on caller-supplied allowlisted sidecar JSON and
optional media probing; they never invoke Premiere or execute host code.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

MAX_SIDECAR_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_ENTRIES = 100
MAX_CAPTION_ENTRIES = 500
MAX_TEXT_LENGTH = 512
MAX_ID_LENGTH = 256
MAX_SHA256 = 64
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_TIMECODE_RE = re.compile(r"^(?:(?P<h>\d{1,3}):)?(?P<m>\d{1,2}):(?P<s>\d{1,2}):(?P<f>\d{1,3})$")
HANDOFF_CONTRACT_VERSION = "premiere-ae-handoff/v1"


class WorkflowValidationError(ValueError):
    """An expected, user-correctable workflow input error."""


def _require_dict(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WorkflowValidationError(f"{field} must be an object")
    return value


def _require_list(value: Any, field: str, maximum: int) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise WorkflowValidationError(f"{field} must be a non-empty array")
    if len(value) > maximum:
        raise WorkflowValidationError(f"{field} is limited to {maximum} entries")
    return value


def _require_text(value: Any, field: str, maximum: int = MAX_TEXT_LENGTH) -> str:
    if not isinstance(value, str):
        raise WorkflowValidationError(f"{field} must be a string")
    clean = value.strip()
    if not clean:
        raise WorkflowValidationError(f"{field} must not be empty")
    if len(clean) > maximum:
        raise WorkflowValidationError(f"{field} must be at most {maximum} characters")
    if any(ord(character) < 32 and character not in "\t\n" for character in clean):
        raise WorkflowValidationError(f"{field} contains unsupported control characters")
    return clean


def _require_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise WorkflowValidationError(f"{field} must be a boolean")
    return value


def _require_int(value: Any, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorkflowValidationError(f"{field} must be an integer")
    if value < minimum or value > maximum:
        raise WorkflowValidationError(f"{field} must be between {minimum} and {maximum}")
    return value


def _require_number(value: Any, field: str, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorkflowValidationError(f"{field} must be a number")
    result = float(value)
    if not math.isfinite(result) or result < minimum:
        raise WorkflowValidationError(f"{field} must be finite and at least {minimum}")
    return result


def _optional_sha256(value: Any, field: str) -> Optional[str]:
    if value is None:
        return None
    text = _require_text(value, field, MAX_SHA256)
    if not _SHA256_RE.fullmatch(text):
        raise WorkflowValidationError(f"{field} must be a 64-character hex SHA-256 digest")
    return text.upper()


def load_sidecar(path: Path, field: str) -> dict[str, Any]:
    """Read a bounded JSON sidecar without following unexpected encodings."""
    if not path.is_file():
        raise WorkflowValidationError(f"{field} does not exist: {path.name}")
    if path.stat().st_size > MAX_SIDECAR_BYTES:
        raise WorkflowValidationError(f"{field} exceeds {MAX_SIDECAR_BYTES} bytes")
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise WorkflowValidationError(f"{field} must be UTF-8 JSON: {error}") from error
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise WorkflowValidationError(f"{field} is not valid JSON: {error}") from error
    return _require_dict(data, field)


def validate_media_manifest(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate an explicit media manifest that never moves or copies originals."""
    manifest_version = _require_text(data.get("manifest_version"), "manifest_version", 64)
    if manifest_version != "1":
        raise WorkflowValidationError("unsupported manifest_version; expected '1'")
    entries = []
    seen_ids = set()
    seen_paths = set()
    for index, raw_entry in enumerate(
        _require_list(data.get("media"), "media", MAX_MANIFEST_ENTRIES)
    ):
        prefix = f"media[{index}]"
        entry = _require_dict(raw_entry, prefix)
        asset_id = _require_text(entry.get("asset_id"), f"{prefix}.asset_id", MAX_ID_LENGTH)
        if asset_id in seen_ids:
            raise WorkflowValidationError(f"duplicate asset_id: {asset_id}")
        seen_ids.add(asset_id)
        source_path = _require_text(entry.get("source_path"), f"{prefix}.source_path", 4096)
        key = source_path.casefold()
        if key in seen_paths:
            raise WorkflowValidationError(f"duplicate source_path: {source_path}")
        seen_paths.add(key)
        entries.append(
            {
                "asset_id": asset_id,
                "source_path": source_path,
                "expected_sha256": _optional_sha256(
                    entry.get("expected_sha256"), f"{prefix}.expected_sha256"
                ),
                "relink": _require_bool(entry.get("relink", False), f"{prefix}.relink"),
            }
        )
    return entries


def validate_timeline_sidecar(data: dict[str, Any], frame_rate: float) -> list[dict[str, Any]]:
    """Validate clips and captions with exact source identity and timecode checks."""
    sidecar_version = _require_text(data.get("sidecar_version"), "sidecar_version", 64)
    if sidecar_version != "1":
        raise WorkflowValidationError("unsupported sidecar_version; expected '1'")
    expected_fps = _require_number(data.get("frame_rate"), "frame_rate", 0.001)
    if not math.isclose(expected_fps, frame_rate, rel_tol=1e-6, abs_tol=1e-6):
        raise WorkflowValidationError(
            f"sidecar frame_rate {expected_fps} does not match declared frame_rate {frame_rate}"
        )
    entries = []
    seen_ids = set()
    for index, raw_entry in enumerate(
        _require_list(data.get("entries"), "entries", MAX_CAPTION_ENTRIES)
    ):
        prefix = f"entries[{index}]"
        entry = _require_dict(raw_entry, prefix)
        entry_id = _require_text(entry.get("entry_id"), f"{prefix}.entry_id", MAX_ID_LENGTH)
        if entry_id in seen_ids:
            raise WorkflowValidationError(f"duplicate entry_id: {entry_id}")
        seen_ids.add(entry_id)
        asset_id = _require_text(entry.get("asset_id"), f"{prefix}.asset_id", MAX_ID_LENGTH)
        expected_sha256 = _optional_sha256(
            entry.get("expected_sha256"), f"{prefix}.expected_sha256"
        )
        kind = _require_text(entry.get("kind"), f"{prefix}.kind", 32).lower()
        if kind == "clip":
            video_track = _require_int(entry.get("video_track", 0), f"{prefix}.video_track", 0, 127)
            audio_track = _require_int(entry.get("audio_track", 0), f"{prefix}.audio_track", 0, 127)
            start_frame = _timecode_to_frames(
                entry.get("start_timecode"), frame_rate, f"{prefix}.start_timecode"
            )
            entries.append(
                {
                    "entry_id": entry_id,
                    "kind": "clip",
                    "asset_id": asset_id,
                    "expected_sha256": expected_sha256,
                    "start_timecode": _require_text(
                        entry.get("start_timecode"), f"{prefix}.start_timecode", 32
                    ),
                    "start_frame": start_frame,
                    "start_seconds": start_frame / frame_rate,
                    "duration_seconds": _require_number(
                        entry.get("duration_seconds"), f"{prefix}.duration_seconds", 0.000001
                    ),
                    "video_track": video_track,
                    "audio_track": audio_track,
                }
            )
        elif kind == "caption":
            text = _require_text(entry.get("text"), f"{prefix}.text", MAX_TEXT_LENGTH)
            start_frame = _timecode_to_frames(
                entry.get("start_timecode"), frame_rate, f"{prefix}.start_timecode"
            )
            entries.append(
                {
                    "entry_id": entry_id,
                    "kind": "caption",
                    "asset_id": asset_id,
                    "expected_sha256": expected_sha256,
                    "start_timecode": _require_text(
                        entry.get("start_timecode"), f"{prefix}.start_timecode", 32
                    ),
                    "start_frame": start_frame,
                    "start_seconds": start_frame / frame_rate,
                    "duration_seconds": _require_number(
                        entry.get("duration_seconds"), f"{prefix}.duration_seconds", 0.000001
                    ),
                    "text": text,
                    "video_track": None,
                    "audio_track": None,
                }
            )
        else:
            raise WorkflowValidationError(f"{prefix}.kind must be 'clip' or 'caption'")
    return entries


def timecode_to_seconds(value: Any, frame_rate: float, field: str) -> float:
    """Convert an exact non-drop-frame HH:MM:SS:FF (or MM:SS:FF) timecode to seconds."""
    return _timecode_to_frames(value, frame_rate, field) / frame_rate


def _timecode_to_frames(value: Any, frame_rate: float, field: str) -> int:
    text = _require_text(value, field, 32)
    if ";" in text:
        raise WorkflowValidationError(
            f"{field} uses drop-frame timecode (;), which is not supported; use non-drop-frame ':' timecode"
        )
    match = _TIMECODE_RE.fullmatch(text)
    if match is None:
        raise WorkflowValidationError(
            f"{field} must use HH:MM:SS:FF or MM:SS:FF timecode (e.g. 00:00:02:12)"
        )
    hours = int(match.group("h") or 0)
    minutes = int(match.group("m"))
    seconds = int(match.group("s"))
    frames = int(match.group("f"))
    nominal_rate = round(frame_rate)
    if minutes > 59 or seconds > 59:
        raise WorkflowValidationError(f"{field} has out-of-range minutes or seconds")
    if frames >= nominal_rate:
        raise WorkflowValidationError(f"{field} frame number must be below {nominal_rate}")
    return ((hours * 3600 + minutes * 60 + seconds) * nominal_rate) + frames


def validate_handoff(data: dict[str, Any]) -> dict[str, Any]:
    """Validate an explicit After Effects handoff request."""
    version = _require_text(data.get("handoff_version"), "handoff_version", 64)
    if version != "1":
        raise WorkflowValidationError("unsupported handoff_version; expected '1'")
    project = _require_dict(data.get("project"), "project")
    pref = "project"
    asset_sha = _require_text(project.get("sha256"), f"{pref}.sha256", MAX_SHA256)
    if not _SHA256_RE.fullmatch(asset_sha):
        raise WorkflowValidationError("project.sha256 must be a 64-character hex SHA-256 digest")
    project_data = {
        "path": _require_text(project.get("path"), f"{pref}.path", 4096),
        "sha256": asset_sha.upper(),
    }
    items = []
    asset_ids = set()
    for index, raw_item in enumerate(
        _require_list(data.get("assets"), "assets", MAX_MANIFEST_ENTRIES)
    ):
        prefix = f"assets[{index}]"
        item = _require_dict(raw_item, prefix)
        sha = _require_text(item.get("sha256"), f"{prefix}.sha256", MAX_SHA256)
        if not _SHA256_RE.fullmatch(sha):
            raise WorkflowValidationError(f"{prefix}.sha256 must be a 64-character hex digest")
        asset_id = _require_text(item.get("asset_id"), f"{prefix}.asset_id", MAX_ID_LENGTH)
        if asset_id in asset_ids:
            raise WorkflowValidationError(f"duplicate handoff asset_id: {asset_id}")
        asset_ids.add(asset_id)
        items.append(
            {
                "asset_id": asset_id,
                "source_path": _require_text(
                    item.get("source_path"), f"{prefix}.source_path", 4096
                ),
                "sha256": sha.upper(),
                "role": _require_text(item.get("role"), f"{prefix}.role", 64),
            }
        )
    sequence = _require_dict(data.get("sequence"), "sequence")
    sequence_data = {
        "name": _require_text(sequence.get("name"), "sequence.name", MAX_TEXT_LENGTH),
        "frame_rate": _require_number(sequence.get("frame_rate"), "sequence.frame_rate", 0.001),
        "width": _require_int(sequence.get("width"), "sequence.width", 1, 16384),
        "height": _require_int(sequence.get("height"), "sequence.height", 1, 16384),
    }
    delivery = []
    for index, raw_item in enumerate(
        _require_list(data.get("deliverables"), "deliverables", MAX_MANIFEST_ENTRIES)
    ):
        prefix = f"deliverables[{index}]"
        item = _require_dict(raw_item, prefix)
        asset_id = _require_text(item.get("asset_id"), f"{prefix}.asset_id", MAX_ID_LENGTH)
        if asset_id not in asset_ids:
            raise WorkflowValidationError(
                f"{prefix}.asset_id {asset_id!r} is not declared in assets"
            )
        start_timecode = _require_text(item.get("start_timecode"), f"{prefix}.start_timecode", 32)
        delivery.append(
            {
                "asset_id": asset_id,
                "title": _require_text(item.get("title"), f"{prefix}.title", MAX_TEXT_LENGTH),
                "start_timecode": start_timecode,
                "start_seconds": timecode_to_seconds(
                    start_timecode, sequence_data["frame_rate"], f"{prefix}.start_timecode"
                ),
                "duration_seconds": _require_number(
                    item.get("duration_seconds"), f"{prefix}.duration_seconds", 0.000001
                ),
                "return_to_premiere": _require_bool(
                    item.get("return_to_premiere", True), f"{prefix}.return_to_premiere"
                ),
            }
        )
    return {
        "handoff_contract": HANDOFF_CONTRACT_VERSION,
        "project": project_data,
        "sequence": sequence_data,
        "assets": items,
        "deliverables": delivery,
    }


def probe_render(path: Path, probe_command: Optional[list[str]] = None) -> dict[str, Any]:
    """Read duration, dimensions, and frame rate from a rendered media file.

    Prefers PyAV when installed; falls back to an explicit ffprobe command.
    Returns ``available=False`` when neither reader is present so the caller
    never claims a verified duration without evidence.
    """
    try:
        import av  # type: ignore[import-not-found]
    except ImportError:
        av = None
    if av is not None:
        try:
            with av.open(str(path)) as container:
                duration = float(container.duration / av.time_base) if container.duration else None
                streams = [
                    stream for stream in container.streams if stream.type in {"video", "audio"}
                ]
                video = next((stream for stream in streams if stream.type == "video"), None)
                audio = next((stream for stream in streams if stream.type == "audio"), None)
                rate = None
                if video is not None and video.average_rate is not None:
                    rate = float(video.average_rate)
                return {
                    "available": True,
                    "backend": "pyav",
                    "duration_seconds": duration,
                    "width": video.width if video is not None else None,
                    "height": video.height if video is not None else None,
                    "frame_rate": rate,
                    "video_stream": video is not None,
                    "audio_stream": audio is not None,
                }
        except Exception as error:
            return {"available": False, "backend": "pyav", "reason": str(error)[:300]}
    command = probe_command or (["ffprobe"] if shutil.which("ffprobe") else None)
    if command is None:
        return {"available": False, "backend": None, "reason": "no media probe backend available"}
    try:
        completed = subprocess.run(
            [
                *command,
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_type,width,height,avg_frame_rate",
                "-of",
                "json",
                str(path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return {"available": False, "backend": "ffprobe", "reason": str(error)[:300]}
    if completed.returncode != 0:
        return {
            "available": False,
            "backend": "ffprobe",
            "reason": completed.stderr.strip()[:300] or "ffprobe failed",
        }
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        return {"available": False, "backend": "ffprobe", "reason": str(error)[:300]}
    streams = data.get("streams") or []
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    duration_raw = (data.get("format") or {}).get("duration")
    rate = None
    if video and video.get("avg_frame_rate"):
        numerator, _, denominator = str(video["avg_frame_rate"]).partition("/")
        try:
            rate = float(numerator) / float(denominator) if denominator else float(numerator)
        except (ValueError, ZeroDivisionError):
            rate = None
    return {
        "available": True,
        "backend": "ffprobe",
        "duration_seconds": float(duration_raw) if duration_raw not in (None, "N/A") else None,
        "width": int(video["width"]) if video and video.get("width") else None,
        "height": int(video["height"]) if video and video.get("height") else None,
        "frame_rate": rate,
        "video_stream": video is not None,
        "audio_stream": audio is not None,
    }
