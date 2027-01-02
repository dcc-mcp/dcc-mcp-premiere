"""Guarded timeline edits through AdobePy's single-transaction batch facade."""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, NamedTuple

from adobe.core.errors import CapabilityError
from adobe.premiere import Premiere
from adobe.premiere.session import ClipProxy, TrackProxy

from . import operations as ops
from .operations import PremiereOperationError

MAX_EDITS = 500


class _Span(NamedTuple):
    item: Any
    start: int
    end: int
    in_point: int
    out_point: int


def _id(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip():
        raise PremiereOperationError(f"Missing or invalid {field}. Inspect the sequence again.")
    return value


def _span(clip):
    item = _id(clip.get("project_item_id"), "project_item_id")
    try:
        span = _Span(
            item, *(ops._read_ticks(clip[k]) for k in ("start", "end", "in_point", "out_point"))
        )
    except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError) as error:
        raise PremiereOperationError(
            "Incomplete clip timing. Inspect the sequence again."
        ) from error
    if span.start >= span.end or span.in_point >= span.out_point:
        raise PremiereOperationError("Invalid clip interval")
    return span


def _tick_time(ticks):
    return {"ticks": str(ticks)}


def _snap(seconds, frame):
    ticks = ops._read_ticks(seconds)
    return ((ticks + frame // 2) // frame) * frame


def _sequence(project, identifier):
    key = _id(identifier, "sequence_id")
    value = ops._sequence(project, key)
    if key not in (value.id, value.sequence_id):
        raise PremiereOperationError("Use a sequence ID, not a name")
    return value


def _playback(clip):
    speed = clip.speed
    if (
        type(speed) not in (int, float)
        or not math.isfinite(speed)
        or not isinstance(clip.speed_reversed, bool)
    ):
        return None
    return speed, clip.speed_reversed


class _Timeline:
    """Read each involved track once, then compare its complete expected contents once."""

    def __init__(self, app, *, require_unlocked=True):
        self.app = app
        self.require_unlocked = require_unlocked
        self.copies = {}
        self.groups = {}
        self.tracks = {}
        self.before = {}
        self.expected = {}
        self.native = {}
        self.ripple_sequence = None

    def track(self, sequence, kind, index):
        if kind not in ("video", "audio"):
            raise PremiereOperationError("Expected a video or audio clip")
        index = ops._integer(index, "track", 0, ops.MAX_TRACKS - 1)
        group = (sequence.id, kind)
        key = (*group, index)
        if key in self.tracks:
            return key
        if group not in self.groups:
            self.groups[group] = getattr(sequence, kind + "_tracks")
        tracks = self.groups[group]
        matches = [t for t in tracks if t.index == index]
        if len(matches) != 1 or matches[0].media_type != kind:
            raise PremiereOperationError(f"Missing or ambiguous {kind} track {index}")
        # Older Premiere UXP hosts do not expose track lock state. Preserve
        # unknown as unknown and only reject a confirmed lock.
        if self.require_unlocked and matches[0].is_locked is True:
            raise PremiereOperationError(f"Locked {kind} track {index}")
        self._snapshot(key, matches[0])
        return key

    def _snapshot(self, key, track):
        self.tracks[key] = track
        self.before[key] = self.read(key)
        self.expected[key] = [state for _, state in self.before[key]]
        self.native[key] = {
            clip.id: state for clip, state in self.before[key] if clip.id_source == "native"
        }

    @staticmethod
    def _track_layout(tracks, kind):
        if len(tracks) > ops.MAX_TRACKS or any(
            t.index != index or t.media_type != kind for index, t in enumerate(tracks)
        ):
            raise PremiereOperationError(f"Missing or ambiguous {kind} track layout")
        ids = [t.id if t.id is not None else t.index for t in tracks]
        if len({str(_id(value, "track id")) for value in ids}) != len(ids):
            raise PremiereOperationError(f"Ambiguous {kind} track IDs")
        return {t.index: t.id for t in tracks}

    def strict_tracks(self, sequence, kind):
        method = "getVideoTracks" if kind == "video" else "getAudioTracks"
        rows = self.app.invoke("sequence", method, sequence.id)
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or type(row.get("index")) is not int for row in rows
        ):
            raise PremiereOperationError("Expected a track array from the requested sequence")
        return [TrackProxy(self.app, sequence.id, kind, row) for row in rows]

    def read(self, key):
        # TrackProxy.clips treats a missing RPC result as an empty track. For an
        # edit, only an actual array can establish free space or confirm removal.
        sequence_id, kind, index = key
        track = self.tracks[key]
        track_key = track.id if track.id is not None else index
        rows = self.app.invoke("track", "getClips", sequence_id, kind, track_key)
        if not isinstance(rows, list):
            raise PremiereOperationError("Expected a clip array from the requested track")
        if len(rows) > ops.MAX_CLIPS:
            raise PremiereOperationError("Track exceeds the clip scan limit")
        clips = []
        for position, row in enumerate(rows):
            if (
                not isinstance(row, dict)
                or row.get("sequenceId", row.get("sequence_id")) != sequence_id
            ):
                raise PremiereOperationError("Missing or mismatched clip sequence identity")
            clip = ClipProxy(row)
            if clip.id_source == "derived":
                if clip.id != f"{sequence_id}/{kind}/{index}/{position}":
                    raise PremiereOperationError(
                        "Clip locator does not match the requested position"
                    )
            elif clip.id_source != "native":
                raise PremiereOperationError("Missing or unknown clip ID source")
            clips.append(clip)
        identities = [_id(clip.id, "clip id") for clip in clips]
        if len(set(identities)) != len(identities):
            raise PremiereOperationError("Ambiguous clip IDs on the requested track")
        return [(clip, _span(ops._clip_data(clip))) for clip in clips]

    def resolve(self, sequence, ref):
        if _id(ref.get("sequence_id"), "sequence_id") != sequence.id:
            raise PremiereOperationError("Clip belongs to a different sequence")
        key = self.track(sequence, ref.get("media_type"), ref.get("track"))
        identity = _id(ref.get("id"), "clip id")
        matches = [(clip, state) for clip, state in self.before[key] if clip.id == identity]
        if len(matches) != 1 or matches[0][1] != _span(ref):
            raise PremiereOperationError("Stale or ambiguous clip. Inspect the sequence again.")
        clip, state = matches[0]
        if any(
            field in ref and ref[field] != getattr(clip, field) for field in ("name", "media_path")
        ):
            raise PremiereOperationError("Clip metadata changed. Inspect the sequence again.")
        if self.expected[key].count(state) != 1:
            raise PremiereOperationError("Ambiguous clip on the requested track")
        return key, clip, state

    def add(self, key, state):
        if any(s.start < state.end and state.start < s.end for s in self.expected[key]):
            raise PremiereOperationError("Destination overlaps another clip")
        self.expected[key].append(state)

    def expect_ripple(self, sequence, selected):
        intervals = {(state.start, state.end) for _, _, state in selected}
        lanes = {key for key, _, _ in selected}
        if len(intervals) != 1 or len(lanes) != len(selected):
            raise PremiereOperationError(
                "Ripple removal requires one aligned interval per selected track"
            )
        start, end = intervals.pop()
        self.ripple_sequence = sequence
        # Include unselected tracks in verification, even if locked. Only selected
        # tracks are submitted to the bridge and must pass the normal edit guards.
        for kind in ("video", "audio"):
            tracks = self.strict_tracks(sequence, kind)
            group = (sequence.id, kind)
            before = self.groups.setdefault(group, tracks)
            if self._track_layout(before, kind) != self._track_layout(tracks, kind):
                raise PremiereOperationError("Track layout changed during ripple preparation")
            for track in tracks:
                key = (*group, track.index)
                if key not in lanes:
                    self._snapshot(key, track)
                elif track.is_locked is True:
                    raise PremiereOperationError(f"Locked {kind} track {track.index}")

        def shift(state):
            if state is None or state.end <= start:
                return state
            if state.start < end:
                raise PremiereOperationError(
                    "Ripple interval overlaps another clip on a selected track"
                )
            duration = end - start
            return state._replace(start=state.start - duration, end=state.end - duration)

        for key in lanes:
            self.expected[key] = [shift(state) for state in self.expected[key]]
            self.native[key] = {i: shift(state) for i, state in self.native[key].items()}

    def verify(self, *, observe=None):
        if self.ripple_sequence is not None:
            for (_, kind), before in self.groups.items():
                after = self.strict_tracks(self.ripple_sequence, kind)
                if self._track_layout(before, kind) != self._track_layout(after, kind):
                    raise ValueError(f"Unexpected {kind} track layout after ripple removal")
        seen_native = set()
        for key, expected in self.expected.items():
            observed = self.read(key)
            actual = {clip.id: state for clip, state in observed if clip.id_source == "native"}
            if Counter(s for _, s in observed) != Counter(expected) or any(
                actual.get(identity) != span for identity, span in self.native[key].items()
            ):
                raise ValueError(f"Unexpected clip ranges on {key[1]} track {key[2]}")
            for clip, state in observed:
                if clip.id_source == "native":
                    # The bridge resolves native IDs by string across the whole sequence.
                    identity = (key[0], str(clip.id))
                    if identity in seen_native:
                        raise ValueError("Ambiguous native clip ID in the sequence")
                    seen_native.add(identity)
                # The overlap guard and range counts identify each new copy uniquely.
                if (key, state) in self.copies:
                    playback = self.copies[key, state]
                    if playback is None or _playback(clip) != playback:
                        raise ValueError("Could not confirm the copied clip's speed and direction")
            if observe is not None:
                observe(observed)


def _trim(clip, old, frame, values):
    if (
        clip.speed not in (None, 1)
        or clip.speed_reversed
        or old.end - old.start != old.out_point - old.in_point
    ):
        raise PremiereOperationError("Trimming requires a normal-speed clip")
    times = {}
    for key, value in values.items():
        ticks = _snap(value, frame) if key in ("start", "end") else ops._read_ticks(value)
        times[key] = ticks
    if "start" in times or "end" in times:
        head = times.get("start", old.start) - old.start
        tail = times.get("end", old.end) - old.end
    else:
        head = times.get("inPoint", old.in_point) - old.in_point
        tail = times.get("outPoint", old.out_point) - old.out_point
    edit = {"op": "trim", "clip": clip, **{k: _tick_time(v) for k, v in times.items()}}
    result = _Span(
        old.item, old.start + head, old.end + tail, old.in_point + head, old.out_point + tail
    )
    if result.start < 0 or result.in_point < 0 or result.start >= result.end:
        raise PremiereOperationError("Invalid trim interval")
    return edit, result


def _commit(app, project, sequence, timeline, edits):
    result = None
    outcome = "unknown"
    try:
        result = sequence.edit_clips(
            edits,
            expected_project_guid=project.guid,
            expected_project_path=project.path,
            command_name="DCC-MCP edit clips",
        )
        if (
            not isinstance(result, dict)
            or result.get("committed") is not True
            or result.get("editCommitted") is not True
        ):
            raise ValueError("Missing batch commit acknowledgement")
        outcome = "committed_unverified"
        received = result.get("project") or {}
        if (
            result.get("readbackWarnings")
            or type(result.get("operations")) is not int
            or result["operations"] != len(edits)
            or type(result.get("actionCount")) is not int
            or result["actionCount"] < 1
            or (result.get("sequence") or {}).get("id") != sequence.id
            or received.get("guid") != project.guid
            or ops._comparable_path(received.get("path") or "")
            != ops._comparable_path(project.path)
        ):
            raise ValueError("Incomplete or inconsistent edit receipt")
        # Each explicit media type contributes one vertical copy and one removal.
        if edits[0]["op"] == "moveToTrack" and (
            result.get("readbackConfirmed") is not True or result["actionCount"] != 2 * len(edits)
        ):
            raise ValueError("Bridge did not confirm the cross-track move")
        timeline.verify()
        if not ops._same_project(app.project, project.guid, project.path):
            raise ValueError("Active project changed during verification")
    except Exception as error:
        # A lost reply may follow a successful transaction. Never reissue the edit.
        raise ops.ClipEditError(outcome, result, str(error)) from error
    return {"outcome": "verified", "host_result": result}


def _edit(
    action,
    refs,
    *,
    move_tracks=None,
    start=None,
    ranges=None,
    target_sequence=None,
    video_track=None,
    audio_track=None,
    ripple=False,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    if (
        not isinstance(refs, list)
        or not 1 <= len(refs) <= MAX_EDITS
        or not all(isinstance(r, dict) for r in refs)
    ):
        raise PremiereOperationError("Give 1 to 500 explicit clip snapshots from inspect_sequence")
    guards = ops._parse_expected_project(expected_project_guid, expected_project_path)
    app = ops._app(app_factory)
    try:
        app.require_method("clip", "edit")
    except CapabilityError as error:
        raise PremiereOperationError(
            "Clip edits require an AdobePy 0.18 or newer Premiere bridge"
        ) from error
    project = ops._guarded_project(app, *guards)
    if not all(isinstance(v, str) and v.strip() for v in (project.guid, project.path)):
        raise PremiereOperationError("A saved project with a GUID and path is required")
    sequence = _sequence(project, refs[0].get("sequence_id"))
    target = sequence if target_sequence is None else _sequence(project, target_sequence)
    timeline = _Timeline(app)
    selected = [timeline.resolve(sequence, ref) for ref in refs]
    if len({clip.id for _, clip, _ in selected}) != len(selected):
        raise PremiereOperationError("Duplicate clip selection")
    if action == "remove":
        for key, clip, state in selected:
            timeline.expected[key].remove(state)
            if clip.id_source == "native":
                timeline.native[key][clip.id] = None
        if ripple:
            timeline.expect_ripple(sequence, selected)
        edits = [{"op": "remove", "clips": [clip for _, clip, _ in selected], "ripple": ripple}]
        return _commit(app, project, sequence, timeline, edits)

    primary, _, original = selected[0]
    for key, _, state in selected[1:]:
        if key[1] == primary[1] or state != original:
            raise PremiereOperationError(
                "Linked clips must match the other media type, item and ranges"
            )
    if action == "moveToTrack":
        edits = []
        for position, (key, clip, state) in enumerate(selected):
            playback = _playback(clip)
            if playback != (1, False) or clip.duration is None:
                raise PremiereOperationError(
                    "Moving between tracks requires a known duration and normal forward playback"
                )
            index = move_tracks[position]
            dest = timeline.track(sequence, key[1], index)
            if dest == key:
                raise PremiereOperationError("Choose a different existing track")
            timeline.expected[key].remove(state)
            if clip.id_source == "native":
                timeline.native[key][clip.id] = None
            timeline.add(dest, state)
            timeline.copies[dest, state] = playback
            edits.append({"op": "moveToTrack", "clip": clip, "toTrack": index})
        return _commit(app, project, sequence, timeline, edits)

    destinations = {"video": video_track, "audio": audio_track}
    for kind, index in destinations.items():
        if index is not None and not any(key[1] == kind for key, _, _ in selected):
            raise PremiereOperationError(f"No selected {kind} clip for that destination")
    frame = ops._frame_ticks(target.timebase)
    if action != "trim":
        position = _snap(start, frame)
    edits = []
    for key, clip, old in selected:
        _, kind, index = key
        dest = key
        if action != "clone":
            timeline.expected[key].remove(old)
        if action == "trim":
            edit, new = _trim(clip, old, frame, ranges)
        else:
            offset = position - old.start
            new = old._replace(start=position, end=old.end + offset)
            if action == "move":
                edit = {"op": "move", "clip": clip, "start": _tick_time(position)}
            else:
                track = destinations[kind]
                dest = timeline.track(target, kind, index if track is None else track)
                timeline.copies[dest, new] = _playback(clip)
                edit = {
                    "op": "clone",
                    "clip": clip,
                    "timeOffset": _tick_time(offset),
                    kind + "TrackOffset": dest[2] - index,
                    "targetSequence": target,
                }
        if dest == key and new == old:
            raise PremiereOperationError("Edit would leave the clip unchanged")
        if action != "clone" and clip.id_source == "native":
            timeline.native[key][clip.id] = new
        timeline.add(dest, new)
        edits.append(edit)
    return _commit(app, project, sequence, timeline, edits)


def _selection(clip, linked_clips):
    if linked_clips is None:
        return [clip]
    if not isinstance(linked_clips, list) or len(linked_clips) >= MAX_EDITS:
        raise PremiereOperationError("Give at most 499 explicit linked clips")
    return [clip, *linked_clips]


def set_clip_range(
    *,
    clip,
    linked_clips=None,
    in_point=None,
    out_point=None,
    start=None,
    end=None,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    values = {"inPoint": in_point, "outPoint": out_point, "start": start, "end": end}
    ranges = {k: ops._number(v, k) for k, v in values.items() if v is not None}
    source = in_point is not None or out_point is not None
    timeline = start is not None or end is not None
    if source == timeline:
        raise PremiereOperationError("Use either source in_point/out_point or sequence start/end")
    return _edit(
        "trim",
        _selection(clip, linked_clips),
        ranges=ranges,
        expected_project_guid=expected_project_guid,
        expected_project_path=expected_project_path,
        app_factory=app_factory,
    )


def move_clip(
    *,
    clip,
    start,
    linked_clips=None,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    return _edit(
        "move",
        _selection(clip, linked_clips),
        start=ops._number(start, "start"),
        expected_project_guid=expected_project_guid,
        expected_project_path=expected_project_path,
        app_factory=app_factory,
    )


def move_clip_to_track(
    *,
    clip,
    to_track,
    linked_clip=None,
    linked_to_track=None,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    if (linked_clip is None) != (linked_to_track is None):
        raise PremiereOperationError("Supply linked_clip and linked_to_track together")
    refs = [clip]
    tracks = [to_track]
    if linked_clip is not None:
        refs.append(linked_clip)
        tracks.append(linked_to_track)
    return _edit(
        "moveToTrack",
        refs,
        move_tracks=tracks,
        expected_project_guid=expected_project_guid,
        expected_project_path=expected_project_path,
        app_factory=app_factory,
    )


def copy_clip(
    *,
    clip,
    start,
    linked_clips=None,
    target_sequence=None,
    video_track=None,
    audio_track=None,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    return _edit(
        "clone",
        _selection(clip, linked_clips),
        start=ops._number(start, "start"),
        target_sequence=target_sequence,
        video_track=video_track,
        audio_track=audio_track,
        expected_project_guid=expected_project_guid,
        expected_project_path=expected_project_path,
        app_factory=app_factory,
    )


def remove_clips(
    *,
    clips,
    ripple=False,
    expected_project_guid=None,
    expected_project_path=None,
    app_factory=Premiere,
):
    if type(ripple) is not bool:
        raise PremiereOperationError("ripple must be a boolean")
    return _edit(
        "remove",
        clips,
        ripple=ripple,
        expected_project_guid=expected_project_guid,
        expected_project_path=expected_project_path,
        app_factory=app_factory,
    )
