"""Optional native video transitions. Only track-wide counts are observable."""

from __future__ import annotations

from adobe.core.errors import CapabilityError, MethodNotFoundError
from adobe.premiere import Premiere

from . import operations as ops
from .clip_edits import _sequence, _Timeline
from .operations import PremiereOperationError

_UNAVAILABLE = "Native video transitions require a matching AdobePy SDK and Premiere bridge."


def _match_names(project):
    discover = getattr(project, "get_video_transition_match_names", None)
    if not callable(discover):
        raise PremiereOperationError(_UNAVAILABLE)
    try:
        names = discover()
    except (CapabilityError, MethodNotFoundError) as error:
        raise PremiereOperationError(_UNAVAILABLE) from error
    if not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names):
        raise PremiereOperationError("Expected video transition match names from Premiere")
    return names


def list_video_transitions(*, offset=0, limit=200, app_factory=Premiere):
    offset = ops._integer(offset, "offset", 0, 1_000_000)
    limit = ops._integer(limit, "limit", 1, ops.MAX_LIST_RESULTS)
    names = _match_names(ops._project(ops._app(app_factory)))
    page = names[offset : offset + limit]
    return {
        "match_names": page,
        "total": len(names),
        "offset": offset,
        "limit": limit,
        "truncated": offset + len(page) < len(names),
    }


def _edit(clip, position, settings, expected_project_guid, expected_project_path, app_factory):
    if not isinstance(clip, dict) or clip.get("media_type") != "video":
        raise PremiereOperationError("Pass a video clip snapshot from inspect_sequence")
    if position not in ("start", "end"):
        raise PremiereOperationError("position must be start or end")
    guards = ops._parse_expected_project(expected_project_guid, expected_project_path)
    app = ops._app(app_factory)
    project = ops._guarded_project(app, *guards)
    if not all(isinstance(v, str) and v.strip() for v in (project.guid, project.path)):
        raise PremiereOperationError("A saved project with a GUID and path is required")
    remove = settings is None
    method = "remove_video_transition" if remove else "add_video_transition"
    edit = getattr(project, method, None)
    if not callable(edit):
        raise PremiereOperationError(_UNAVAILABLE)
    if not remove and settings["match_name"] not in _match_names(project):
        raise PremiereOperationError("Use an exact match_name from list_video_transitions")

    sequence = _sequence(project, clip.get("sequence_id"))
    timeline = _Timeline(app)
    key, live, span = timeline.resolve(sequence, clip)
    if not remove:
        frame = ops._frame_ticks(sequence.timebase)
        edge = span.start if position == "start" else span.end
        duration = settings.get("duration_frames")
        if edge % frame or (duration is not None and duration * frame > span.end - span.start):
            raise PremiereOperationError("Transition exceeds the clip or edge is off frame")

    # The SDK revalidates the cut, neighbor and project before the single native action.
    result = None
    outcome = "unknown"
    try:
        result = edit(sequence, live, position, **(settings or {}))
        if (
            not isinstance(result, dict)
            or result.get("committed") is not True
            or result.get("editCommitted") is not True
        ):
            raise ValueError("Missing transition commit acknowledgement")
        outcome = "committed_unverified"
        before = result.get("trackTransitionCountBefore")
        after = result.get("trackTransitionCountAfter")
        if (
            type(result.get("trackIndex")) is not int
            or result["trackIndex"] != key[2]
            or result.get("readbackConfirmed") is not False
            or result.get("readbackDetailAvailable") is not False
            or type(before) is not int
            or before < 0
            or type(after) is not int
            or after < 0
        ):
            raise ValueError("Incomplete or inconsistent transition receipt")
        # Replacement may leave the total unchanged. Neither delta proves the edited edge.
        plausible = after == before - 1 if remove else after in (before, before + 1) and after > 0
        if not plausible:
            raise ValueError("Unexpected track transition count change")
        timeline.verify()
        if not ops._same_project(app.project, project.guid, project.path):
            raise ValueError("Active project changed during verification")
    except Exception as error:
        raise ops.ClipEditError(outcome, result, str(error)) from error
    return {
        "outcome": "committed",
        "host_result": result,
        "track_transition_count_before": before,
        "track_transition_count_after": after,
        "readback_detail_available": False,
        "readback_confirmed": False,
        "prompt": "Only track totals are observable. Verify the cut visually before any retry.",
    }


def set_video_transition(
    *,
    clip,
    position,
    match_name,
    duration_frames=None,
    force_single_sided=None,
    alignment=None,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    ops._text(match_name, "match_name")
    if duration_frames is not None:
        ops._integer(duration_frames, "duration_frames", 1, 2**53 - 1)
    if force_single_sided is not None and type(force_single_sided) is not bool:
        raise PremiereOperationError("force_single_sided must be a boolean")
    if alignment is not None and ops._number(alignment, "alignment") > 1:
        raise PremiereOperationError("alignment must be between 0 and 1")
    settings = {
        "match_name": match_name,
        "duration_frames": duration_frames,
        "force_single_sided": force_single_sided,
        "alignment": alignment,
    }
    settings = {name: value for name, value in settings.items() if value is not None}
    return _edit(
        clip, position, settings, expected_project_guid, expected_project_path, app_factory
    )


def remove_video_transition(
    *,
    clip,
    position,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    return _edit(clip, position, None, expected_project_guid, expected_project_path, app_factory)
