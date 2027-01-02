from __future__ import annotations

import math
import struct

from adobe.core.errors import CapabilityError, MethodNotFoundError
from adobe.premiere import Premiere
from adobe.premiere.session import ClipProxy

from . import operations as ops
from .clip_edits import _playback, _sequence, _span, _Timeline
from .operations import PremiereOperationError

_MAX_KEYS = 10_000
_MAX_TICK = 2**63 - 1
_MODES = ("linear", "hold", "bezier")
_UNAVAILABLE = "Native clip keyframes require a matching AdobePy SDK and Premiere bridge."


def _ticks(value):
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= 19
        or not value.isascii()
        or not value.isdecimal()
        or str(int(value)) != value
        or int(value) > _MAX_TICK
    ):
        raise PremiereOperationError("Use non-negative decimal tick strings")
    return int(value)


def _index(value, name):
    return ops._integer(value, name, 0, _MAX_KEYS - 1)


def _finite(value):
    if type(value) is int:
        return abs(value) < 2**53
    if type(value) is not float:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _valid_value(value):
    return _finite(value) or (
        isinstance(value, list) and len(value) == 2 and all(_finite(x) for x in value)
    )


def _equal_value(actual, expected):
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and all(_equal_value(a, b) for a, b in zip(actual, expected))
            and len(actual) == len(expected)
        )
    if not _finite(actual):
        return False
    if actual == expected:
        return True
    try:
        return actual == struct.unpack("f", struct.pack("f", expected))[0]
    except (OverflowError, struct.error):
        return False


def _target(clip, app_factory, *, write=False, guid=None, path=None):
    if not isinstance(clip, dict) or clip.get("media_type") not in ("video", "audio"):
        raise PremiereOperationError("Pass a complete clip snapshot from inspect_sequence")
    app = ops._app(app_factory)
    project = ops._guarded_project(app, *ops._parse_expected_project(guid, path))
    if write and not all(isinstance(v, str) and v.strip() for v in (project.guid, project.path)):
        raise PremiereOperationError("A saved project with a GUID and path is required")
    sequence = _sequence(project, clip.get("sequence_id"))
    timeline = _Timeline(app, require_unlocked=write)
    _, live, span = timeline.resolve(sequence, clip)
    return app, project, sequence, timeline, live, span


def _method(project, name):
    method = getattr(project, name, None)
    if not callable(method):
        raise PremiereOperationError(_UNAVAILABLE)
    return method


def _exact_tick(value):
    """Only a named native ticks field is proof of an exact clip boundary."""
    if not isinstance(value, dict):
        return None
    try:
        tick = _ticks(value.get("ticks"))
    except PremiereOperationError:
        return None
    rate = ops._TICKS_PER_SECOND
    if "ticksPerSecond" in value and value["ticksPerSecond"] != str(rate):
        return None
    if "seconds" in value:
        # The native seconds field is a float, not independent exact ticks.
        # Permit one ULP of ordinary floating-point representation error only.
        seconds = value["seconds"]
        expected = tick / rate
        if not _finite(seconds) or seconds < 0 or abs(seconds - expected) > math.ulp(expected):
            return None
    return tick


def _exact_bounds(clip):
    return tuple(_exact_tick(clip.get(name)) for name in ("start", "end", "in_point", "out_point"))


def _conversion_bounds(live, span, requested):
    exact = _exact_bounds(ops._clip_data(live))
    if (
        None in exact
        or exact != _exact_bounds(requested)
        or exact != (span.start, span.end, span.in_point, span.out_point)
        or _playback(live) != (1, False)
        or exact[1] - exact[0] != exact[3] - exact[2]
    ):
        return None
    return exact


def _converter(time_space, live, span, requested):
    if time_space not in ("source", "sequence", "clip_offset"):
        raise PremiereOperationError("time_space must be source, sequence or clip_offset")
    if time_space == "source":
        return lambda value: str(_ticks(value))
    bounds = _conversion_bounds(live, span, requested)
    if bounds is None:
        raise PremiereOperationError(
            "Use source ticks unless all four clip boundaries are exact native ticks "
            "and normal playback is verified. Inspect the sequence again."
        )
    start, _, in_point, _ = bounds
    offset = in_point - start if time_space == "sequence" else in_point

    def convert(value):
        ticks = _ticks(value) + offset
        if not 0 <= ticks <= _MAX_TICK:
            raise PremiereOperationError("Converted source ticks are out of range")
        return str(ticks)

    return convert


def _range(pair, convert):
    if not isinstance(pair, list) or len(pair) != 2:
        raise PremiereOperationError("Use a two-element tick range [start, end)")
    result = [convert(t) for t in pair]
    if int(result[0]) >= int(result[1]):
        raise PremiereOperationError("Tick range must have start < end")
    return result


def _frames(result, sequence, live, span, locator):
    if not isinstance(result, dict) or result.get("timeSpace") != "source":
        raise ValueError("Expected a source-time keyframe result")
    snapshot = result.get("clip")
    if not isinstance(snapshot, dict) or snapshot.get("sequenceId") != sequence.id:
        raise ValueError("Missing or mismatched result clip sequence")
    observed = ClipProxy(snapshot)
    if (
        observed.id != live.id
        or observed.id_source != live.id_source
        or _span(ops._clip_data(observed)) != span
        or _playback(observed) != _playback(live)
    ):
        raise ValueError("Result refers to a different clip snapshot")
    component, parameter = result.get("component"), result.get("parameter")
    if not isinstance(component, dict) or not isinstance(parameter, dict):
        raise ValueError("Missing keyframe parameter identity")
    for row, name in ((component, "component_index"), (parameter, "param_index")):
        if type(row.get("index")) is not int or row["index"] != locator[name]:
            raise ValueError("Unexpected component or parameter index")
    if (
        not isinstance(component.get("matchName"), (str, type(None)))
        or not isinstance(parameter.get("displayName"), str)
        or (
            "expected_match_name" in locator
            and (
                component["matchName"] != locator["expected_match_name"]
                or parameter["displayName"] != locator["expected_param_display_name"]
            )
        )
        or parameter.get("areKeyframesSupported") is not True
        or parameter.get("valueType") not in ("number", "point")
        or type(result.get("isTimeVarying")) is not bool
        or parameter.get("isTimeVarying") is not result["isTimeVarying"]
        or type(result.get("interpolationVerified")) is not bool
        or "trackLocked" not in result
        or not isinstance(result["trackLocked"], (bool, type(None)))
    ):
        raise ValueError("Incomplete or inconsistent keyframe parameter receipt")
    frames = result.get("keyframes")
    if not isinstance(frames, list) or len(frames) > _MAX_KEYS:
        raise ValueError("Missing or oversized keyframe array")
    last = -1
    values = {}
    for frame in frames:
        if not isinstance(frame, dict):
            raise ValueError("Invalid keyframe receipt")
        tick = _ticks(frame.get("sourceTicks"))
        value = frame.get("value")
        mode = frame.get("interpolation")
        expected_type = (
            _finite(value)
            if parameter["valueType"] == "number"
            else (isinstance(value, list) and len(value) == 2 and all(_finite(x) for x in value))
        )
        if (
            tick <= last
            or not expected_type
            or "interpolation" not in frame
            or mode not in (*_MODES, None)
            or (parameter["valueType"] == "point" and mode is not None)
        ):
            raise ValueError("Invalid or duplicate keyframe receipt")
        last = tick
        values[frame["sourceTicks"]] = frame
    if (frames and not result["isTimeVarying"]) or result["interpolationVerified"] != (
        parameter["valueType"] == "number" and all(f["interpolation"] is not None for f in frames)
    ):
        raise ValueError("Inconsistent animation or interpolation readback")
    return values


def _locator(component_index, param_index, match_name=None, param_name=None, *, write=False):
    locator = {
        "component_index": _index(component_index, "component_index"),
        "param_index": _index(param_index, "param_index"),
    }
    if write:
        ops._text(match_name, "expected_match_name", 512)
        if not isinstance(param_name, str) or len(param_name) > 512:
            raise PremiereOperationError(
                "Use the exact expected_param_display_name, including empty names"
            )
        locator.update(expected_match_name=match_name, expected_param_display_name=param_name)
    return locator


def list_keyframes(*, clip, component_index, param_index, app_factory=Premiere):
    locator = _locator(component_index, param_index)
    _, project, sequence, _, live, span = _target(clip, app_factory)
    try:
        result = _method(project, "list_clip_keyframes")(sequence, live, **locator)
        _frames(result, sequence, live, span, locator)
    except (CapabilityError, MethodNotFoundError) as error:
        raise PremiereOperationError(_UNAVAILABLE) from error
    before = _exact_bounds(ops._clip_data(live))
    observed = _exact_bounds(ops._clip_data(ClipProxy(result["clip"])))
    confirmed = tuple(a if a == b else None for a, b in zip(before, observed))
    return {
        **result,
        "sequence_start_ticks": str(confirmed[0]) if confirmed[0] is not None else None,
        "source_in_ticks": str(confirmed[2]) if confirmed[2] is not None else None,
        "coordinate_conversion_available": (
            _conversion_bounds(live, span, clip) is not None and None not in confirmed
        ),
        "speed": live.speed,
        "speed_reversed": live.speed_reversed,
    }


def _prepare_points(keyframes, convert):
    if not isinstance(keyframes, list) or not 0 < len(keyframes) <= _MAX_KEYS:
        raise PremiereOperationError("Provide 1 to 10000 keyframes")
    points = []
    seen = set()
    for row in keyframes:
        if not isinstance(row, dict) or set(row) - {"time_ticks", "value", "interpolation"}:
            raise PremiereOperationError("Use time_ticks, value and/or interpolation")
        tick = convert(row.get("time_ticks"))
        if tick in seen:
            raise PremiereOperationError("Duplicate keyframe time")
        seen.add(tick)
        if "value" not in row and "interpolation" not in row:
            raise PremiereOperationError("A value or interpolation is required")
        if "value" in row and not _valid_value(row["value"]):
            raise PremiereOperationError("Expected a finite scalar or two-number point")
        if "interpolation" in row and row["interpolation"] not in _MODES:
            raise PremiereOperationError("Use linear, hold or bezier")
        points.append({"sourceTicks": tick, **{k: v for k, v in row.items() if k != "time_ticks"}})
    return points


def _verify_requested(result, values, settings, remove):
    if remove:
        selected = settings["source_ticks"] or []
        span = settings["source_range"]
        if any(tick in values for tick in selected) or (
            span and any(int(span[0]) <= int(t) < int(span[1]) for t in values)
        ):
            raise ValueError("Requested keyframes still present")
        if settings["disable_time_varying"] and result["isTimeVarying"]:
            raise ValueError("Animation is still enabled")
    else:
        points = settings["keyframes"]
        new_times = {point["sourceTicks"] for point in points}
        span = settings["clear_range"]
        if span and any(
            int(span[0]) <= int(t) < int(span[1]) and t not in new_times for t in values
        ):
            raise ValueError("Clear range still contains unrequested keys")
        for point in points:
            frame = values.get(point["sourceTicks"])
            if (
                frame is None
                or ("value" in point and not _equal_value(frame["value"], point["value"]))
                or ("interpolation" in point and frame["interpolation"] != point["interpolation"])
            ):
                raise ValueError("Requested keyframe value, time or interpolation not confirmed")
        if settings["enable_time_varying"] and not result["isTimeVarying"]:
            raise ValueError("Animation is not enabled")


def _verify_translated_clip(clip, expected):
    if _exact_bounds(ops._clip_data(clip)) != expected:
        raise ValueError(
            "Exact clip boundaries could not be confirmed after translated keyframe edit"
        )


def _verify_translated_track(observed, live, expected):
    matches = [
        clip for clip, _ in observed if clip.id == live.id and clip.id_source == live.id_source
    ]
    if len(matches) != 1:
        raise ValueError("Translated keyframe clip could not be identified in final track readback")
    _verify_translated_clip(matches[0], expected)


def _submit(target, locator, settings, *, remove, translated=False):
    app, project, sequence, timeline, live, span = target
    expected = _exact_bounds(ops._clip_data(live)) if translated else None
    if expected is not None and None in expected:
        raise PremiereOperationError("Exact native clip boundaries required before conversion")
    edit = _method(project, "remove_clip_keyframes" if remove else "set_clip_keyframes")
    result = None
    outcome = "unknown"
    try:
        result = edit(sequence, live, **locator, **settings)
        if not isinstance(result, dict):
            raise ValueError("Missing keyframe receipt")
        committed, edit_committed = result.get("committed"), result.get("editCommitted")
        if committed is True and edit_committed is True:
            outcome = "committed_unverified"
        elif (
            committed is False
            and edit_committed is False
            and result.get("readbackConfirmed") is True
        ):
            outcome = "unknown"
        else:
            raise ValueError("Missing or inconsistent commit acknowledgement")
        if result.get("readbackConfirmed") is not True:
            raise ValueError("Bridge could not confirm the keyframe edit")
        values = _frames(result, sequence, live, span, locator)
        _verify_requested(result, values, settings, remove)
        if expected is not None:
            _verify_translated_clip(ClipProxy(result["clip"]), expected)
            # Reuse the existing final getClips observation, never issue another RPC.
            timeline.verify(observe=lambda rows: _verify_translated_track(rows, live, expected))
        else:
            timeline.verify()
        if not ops._same_project(app.project, project.guid, project.path):
            raise ValueError("Active project changed during verification")
    except Exception as error:
        raise ops.ClipEditError(outcome, result, str(error)) from error
    return {
        "outcome": "verified" if committed else "no_change",
        "host_result": result,
        "readback_confirmed": True,
        "interpolation_verified": result["interpolationVerified"],
    }


def set_keyframes(
    *,
    clip,
    component_index,
    param_index,
    expected_match_name,
    expected_param_display_name,
    time_space,
    keyframes,
    enable_time_varying=False,
    clear_range=None,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    locator = _locator(
        component_index, param_index, expected_match_name, expected_param_display_name, write=True
    )
    if type(enable_time_varying) is not bool:
        raise PremiereOperationError("enable_time_varying must be a boolean")
    target = _target(
        clip, app_factory, write=True, guid=expected_project_guid, path=expected_project_path
    )
    convert = _converter(time_space, target[4], target[5], clip)
    settings = {
        "keyframes": _prepare_points(keyframes, convert),
        "enable_time_varying": enable_time_varying,
        "clear_range": _range(clear_range, convert) if clear_range is not None else None,
    }
    return _submit(target, locator, settings, remove=False, translated=time_space != "source")


def remove_keyframes(
    *,
    clip,
    component_index,
    param_index,
    expected_match_name,
    expected_param_display_name,
    time_space,
    time_ticks=None,
    time_range=None,
    disable_time_varying=False,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    locator = _locator(
        component_index, param_index, expected_match_name, expected_param_display_name, write=True
    )
    if type(disable_time_varying) is not bool or (time_ticks is None) == (time_range is None):
        raise PremiereOperationError(
            "Use boolean disable_time_varying and exactly one of time_ticks or time_range"
        )
    target = _target(
        clip, app_factory, write=True, guid=expected_project_guid, path=expected_project_path
    )
    convert = _converter(time_space, target[4], target[5], clip)
    if time_ticks is not None:
        if not isinstance(time_ticks, list) or not 0 < len(time_ticks) <= _MAX_KEYS:
            raise PremiereOperationError("Provide 1 to 10000 removal times")
        time_ticks = [convert(t) for t in time_ticks]
        if len(set(time_ticks)) != len(time_ticks):
            raise PremiereOperationError("Duplicate removal time")
    settings = {
        "source_ticks": time_ticks,
        "source_range": _range(time_range, convert) if time_range is not None else None,
        "disable_time_varying": disable_time_varying,
    }
    return _submit(target, locator, settings, remove=True, translated=time_space != "source")
