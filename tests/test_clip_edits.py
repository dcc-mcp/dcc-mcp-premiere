"""Exercise the bundled tools through AdobePy, replacing only the broker transport."""

import runpy
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest
from adobe.core.errors import TimeoutError as BrokerTimeout
from adobe.premiere import Premiere

from dcc_mcp_premiere import operations

SCRIPTS = Path(operations.__file__).parent / "skills" / "premiere-project" / "scripts"
PROJECT = {"guid": "project-1", "path": "/projects/demo.prproj"}
VIDEO = ("seq1", "video", 0)
AUDIO = ("seq1", "audio", 1)
TARGET = ("seq2", "video", 1)


def ticks(seconds):
    return {"ticks": str(seconds * 254_016_000_000)}


def clip_on(lane, start=1, end=5):
    seq, kind, track = lane
    return {
        "id": f"{seq}/{kind}/{track}/0",
        "idSource": "derived",
        "sequenceId": seq,
        "projectItemId": "item-1",
        "speed": 1.0,
        "speedReversed": False,
        "start": ticks(start),
        "end": ticks(end),
        "inPoint": ticks(0),
        "outPoint": ticks(end - start),
        "duration": ticks(end - start),
    }


class Broker:
    locked = None
    unknown_lock = None

    def capabilities(self):
        return [
            {
                "capabilities": {
                    "host": "premiere",
                    "namespaces": ["clip"],
                    "methods": {"clip": ["edit"]},
                }
            }
        ]

    def __init__(self):
        # A1 looks identical to A2 but is not explicitly selected.
        self.before = {lane: [clip_on(lane)] for lane in (VIDEO, ("seq1", "audio", 0), AUDIO)}
        self.after = {}
        self.edits = []
        self.reads = Counter()
        self.reply = {
            "committed": True,
            "editCommitted": True,
            "operations": 1,
            "actionCount": 1,
            "project": PROJECT,
            "sequence": {"id": "seq1"},
        }

    def tool(self, name, **kwargs):
        main = runpy.run_path(str(SCRIPTS / f"{name}.py"))["main"]
        return main(app_factory=lambda: Premiere(client=self), **kwargs)

    def call(self, host, namespace, method, *, args, **kwargs):
        assert host == "premiere"
        if method == "getActive":
            return PROJECT
        if method == "getSequences":
            return [{"id": seq, "timebase": 10_584_000_000} for seq in ("seq1", "seq2")]
        if method in ("getVideoTracks", "getAudioTracks"):
            kind = "video" if method == "getVideoTracks" else "audio"
            tracks = [{"index": i, "isLocked": (args[0], kind, i) == self.locked} for i in range(2)]
            if self.unknown_lock == "missing":
                for track in tracks:
                    del track["isLocked"]
            elif self.unknown_lock == "null":
                for track in tracks:
                    track["isLocked"] = None
            return tracks
        if method == "getMarkers":
            return []
        if method == "getClips":
            if self.edits:
                self.reads[args] += 1
                if args in self.after:
                    value = self.after[args]
                    if isinstance(value, Exception):
                        raise value
                    return deepcopy(value)
            return deepcopy(self.before.get(args, []))
        if (namespace, method) == ("clip", "edit"):
            self.edits.append(deepcopy(args))
            if isinstance(self.reply, Exception):
                raise self.reply
            return deepcopy(self.reply)
        raise AssertionError((namespace, method, args))


@pytest.fixture
def broker():
    client = Broker()
    inspected = client.tool("inspect_sequence", sequence="seq1")["context"]
    client.video = inspected["video_tracks"][0]["clips"][0]
    client.audio = inspected["audio_tracks"][1]["clips"][0]
    return client


def verified(client, tool, **kwargs):
    result = client.tool(
        tool, expected_project_guid=PROJECT["guid"], expected_project_path=PROJECT["path"], **kwargs
    )
    assert result["success"], result
    assert result["context"]["outcome"] == "verified"
    assert result["context"]["host_result"] == client.reply
    (batch,) = client.edits
    seq, ops, guards = batch
    assert seq == "seq1"
    assert guards == {
        "expectedProjectGuid": PROJECT["guid"],
        "expectedProjectPath": PROJECT["path"],
    }
    assert all(client.reads[lane] == 1 for lane in client.after)
    assert max(client.reads.values()) == 1
    return ops


def test_move_only_explicit_audio_partner(broker):
    broker.after = {lane: [clip_on(lane, 3, 7)] for lane in (VIDEO, AUDIO)}
    broker.reply.update(operations=2, actionCount=2)
    ops = verified(broker, "move_clip", clip=broker.video, start=3, linked_clips=[broker.audio])
    assert len(ops) == 2
    assert {op["clip"]["id"] for op in ops} == {broker.video["id"], broker.audio["id"]}
    for op in ops:
        assert op["op"] == "move" and op["start"] == ticks(3)
        assert op["clip"]["projectItemId"] == "item-1"
        assert op["clip"]["inPoint"] == ticks(0) and op["clip"]["outPoint"] == ticks(4)


V2 = ("seq1", "video", 1)
A1 = ("seq1", "audio", 0)


def vertical(broker, pair=False):
    args = {"clip": broker.video, "to_track": 1}
    broker.after = {VIDEO: [], V2: [clip_on(V2)]}
    if pair:
        broker.before[A1] = []
        broker.after.update({AUDIO: [], A1: [clip_on(A1)]})
        args.update(linked_clip=broker.audio, linked_to_track=0)
    broker.reply.update(
        operations=2 if pair else 1, actionCount=4 if pair else 2, readbackConfirmed=True
    )
    return args


@pytest.mark.parametrize("pair", [False, True])
def test_move_to_track_uses_one_dedicated_vertical_batch(broker, pair):
    args = vertical(broker, pair)
    broker.unknown_lock = "null"
    ops = verified(broker, "move_clip_to_track", **args)
    assert [(op["clip"]["id"], op["toTrack"]) for op in ops] == (
        [(broker.video["id"], 1), (broker.audio["id"], 0)] if pair else [(broker.video["id"], 1)]
    )
    assert all(op["op"] == "moveToTrack" and set(op) == {"op", "clip", "toTrack"} for op in ops)
    assert set(broker.reads) == set(broker.after)


def test_move_to_track_audio_only_accepts_a_new_native_id(broker):
    broker.before[A1] = []
    broker.before[AUDIO][0].update(id="source-audio", idSource="native")
    ref = broker.tool("inspect_sequence", sequence="seq1")["context"]["audio_tracks"][1]["clips"][0]
    broker.after = {AUDIO: [], A1: [dict(clip_on(A1), id="new-audio", idSource="native")]}
    broker.reply.update(actionCount=2, readbackConfirmed=True)
    (op,) = verified(broker, "move_clip_to_track", clip=ref, to_track=0)
    assert op["clip"]["id"] == "source-audio" and set(broker.reads) == {AUDIO, A1}


def test_move_to_track_rejects_other_project_or_stale_clip(broker):
    args = vertical(broker)
    rejected(broker, "move_clip_to_track", **args, expected_project_guid="different")
    broker.before[VIDEO][0].update(projectItemId="another")
    rejected(broker, "move_clip_to_track", **args)


@pytest.mark.parametrize("to_track", [0, -1, True, 1.0, "1", 2, 128])
def test_move_to_track_rejects_same_invalid_or_absent_track(broker, to_track):
    rejected(broker, "move_clip_to_track", clip=broker.video, to_track=to_track)


@pytest.mark.parametrize("locked", [VIDEO, V2, AUDIO, A1])
def test_move_to_track_honors_each_confirmed_lock(broker, locked):
    args = vertical(broker, True)
    broker.locked = locked
    rejected(broker, "move_clip_to_track", **args)


def test_move_to_track_checks_both_destinations_before_writing(broker):
    args = vertical(broker, True)
    broker.before[A1] = [clip_on(A1)]
    rejected(broker, "move_clip_to_track", **args)
    broker.before[A1] = [clip_on(A1, 4, 6)]
    rejected(broker, "move_clip_to_track", **args)
    broker.before[A1] = None
    rejected(broker, "move_clip_to_track", **args)
    broker.before[A1] = []
    broker.before[V2] = [clip_on(V2, 0, 2)]
    rejected(broker, "move_clip_to_track", **args)


@pytest.mark.parametrize("start, end", [(8, 12), (0, 1), (5, 7)])
def test_move_to_track_preserves_disjoint_and_adjacent_clips(broker, start, end):
    args = vertical(broker, True)
    for lane in (V2, A1):
        resident = dict(clip_on(lane, start, end), id="resident-" + lane[1], idSource="native")
        broker.before[lane] = [resident]
        broker.after[lane].append(resident)
    ops = verified(broker, "move_clip_to_track", **args)
    assert [op["op"] for op in ops] == ["moveToTrack", "moveToTrack"]


def test_move_to_track_unverified_if_a_resident_disappears(broker):
    args = vertical(broker, True)
    broker.before[A1] = [clip_on(A1, 8, 12)]
    result = broker.tool("move_clip_to_track", **args)
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"
    assert "do not retry" in result["prompt"].lower()


def test_move_to_track_partner_must_be_explicit_and_aligned(broker):
    args = vertical(broker)
    rejected(broker, "move_clip_to_track", **args, linked_clip=broker.audio)
    rejected(broker, "move_clip_to_track", **args, linked_to_track=0)
    broker.before[A1] = []
    for partner in (
        broker.video,
        dict(broker.audio, sequence_id="seq2"),
        dict(broker.audio, end=ticks(4)),
    ):
        rejected(broker, "move_clip_to_track", **args, linked_clip=partner, linked_to_track=0)


@pytest.mark.parametrize(
    "change",
    [
        {"duration": None},
        {"speed": 2},
        {"speed": True},
        {"speed": None},
        {"speedReversed": True},
        {"speedReversed": None},
    ],
)
def test_move_to_track_needs_duration_and_known_forward_normal_speed(broker, change):
    args = vertical(broker, True)
    broker.before[AUDIO][0].update(change)
    rejected(broker, "move_clip_to_track", **args)


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"readbackConfirmed": False},
        {"readbackConfirmed": 1},
        {"readbackConfirmed": "true"},
        {"readbackConfirmed": True, "actionCount": 1},
    ],
)
def test_move_to_track_requires_positive_native_readback(broker, change):
    args = vertical(broker)
    broker.reply.pop("readbackConfirmed")
    broker.reply.update(change)
    result = broker.tool("move_clip_to_track", **args)
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"
    assert "do not retry" in result["prompt"].lower()


@pytest.mark.parametrize("fault", ["original", "missing", "timing", "speed", "source", "reversed"])
def test_move_to_track_checks_independent_track_contents(broker, fault):
    args = vertical(broker, True)
    if fault == "original":
        broker.after[AUDIO] = broker.before[AUDIO]
    elif fault == "missing":
        broker.after[V2] = []
    else:
        broker.after[A1][0].update(
            {
                "timing": {"end": ticks(4)},
                "speed": {"speed": 0.5},
                "source": {"projectItemId": "wrong"},
                "reversed": {"speedReversed": True},
            }[fault]
        )
    result = broker.tool("move_clip_to_track", **args)
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"
    assert "do not retry" in result["prompt"].lower()


def test_move_to_track_lost_reply_is_unknown(broker):
    args = vertical(broker)
    broker.reply = BrokerTimeout("lost reply")
    result = broker.tool("move_clip_to_track", **args)
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "unknown"
    assert "do not retry" in result["prompt"].lower()


def test_copy_uses_target_sequence_and_relative_offsets(broker):
    broker.after[TARGET] = [clip_on(TARGET, 6, 10)]
    (op,) = verified(
        broker, "copy_clip", clip=broker.video, start=6, video_track=1, target_sequence="seq2"
    )
    assert op["op"] == "clone" and op["targetSequence"] == "seq2"
    assert op["timeOffset"] == ticks(5) and op["videoTrackOffset"] == 1


def test_trim_sequence_end(broker):
    broker.after[VIDEO] = [clip_on(VIDEO, end=3)]
    (op,) = verified(broker, "set_clip_range", clip=broker.video, end=3)
    assert op["op"] == "trim" and op["end"] == ticks(3)
    assert "outPoint" not in op


def test_remove_explicit_selection_in_one_batch(broker):
    broker.after = {VIDEO: [], AUDIO: []}
    broker.reply["actionCount"] = 2
    (op,) = verified(broker, "remove_clips", clips=[broker.video, broker.audio])
    assert op["op"] == "remove" and not op.get("ripple")
    assert [clip["id"] for clip in op["clips"]] == [broker.video["id"], broker.audio["id"]]


@pytest.mark.parametrize("lock", ["unlocked", "missing", "null", "locked"])
@pytest.mark.parametrize("tool", ["set_clip_range", "move_clip", "copy_clip", "remove_clips"])
def test_clip_edits_with_known_or_unknown_track_lock(broker, lock, tool):
    broker.unknown_lock = lock if lock in ("missing", "null") else None
    broker.locked = VIDEO if lock == "locked" else None
    inspected = broker.tool("inspect_sequence", sequence="seq1")["context"]
    track = inspected["video_tracks"][0]
    assert track["locked"] is (None if broker.unknown_lock else lock == "locked")
    clip = track["clips"][0]
    if tool == "set_clip_range":
        kwargs = {"clip": clip, "end": 3}
        broker.after[VIDEO] = [clip_on(VIDEO, end=3)]
    elif tool == "move_clip":
        kwargs = {"clip": clip, "start": 3}
        broker.after[VIDEO] = [clip_on(VIDEO, 3, 7)]
    elif tool == "copy_clip":
        kwargs = {"clip": clip, "start": 6, "video_track": 1, "target_sequence": "seq2"}
        broker.after[TARGET] = [clip_on(TARGET, 6, 10)]
    else:
        kwargs = {"clips": [clip]}
        broker.after[VIDEO] = []
    if lock == "locked":
        rejected(broker, tool, **kwargs)
    else:
        verified(broker, tool, **kwargs)


def test_copy_rejects_confirmed_locked_destination(broker):
    broker.locked = TARGET
    rejected(broker, "copy_clip", clip=broker.video, start=6, video_track=1, target_sequence="seq2")


@pytest.mark.parametrize("field", ["expected_project_guid", "expected_project_path"])
def test_wrong_project_never_dispatches(broker, field):
    result = broker.tool("move_clip", clip=broker.video, start=3, **{field: "different"})
    assert not result["success"] and not broker.edits


@pytest.mark.parametrize(
    ("fault", "outcome"),
    [
        ("timeout", "unknown"),
        ("no_confirmation", "unknown"),
        ("warning", "committed_unverified"),
        ("missing_audio", "committed_unverified"),
        ("unreadable_audio", "committed_unverified"),
    ],
)
def test_uncertain_edits_are_not_retried_or_reported_as_success(broker, fault, outcome):
    broker.after = {lane: [clip_on(lane, 3, 7)] for lane in (VIDEO, AUDIO)}
    broker.reply.update(operations=2, actionCount=2)
    if fault == "timeout":
        broker.reply = BrokerTimeout("edit timed out")
    elif fault == "no_confirmation":
        del broker.reply["committed"], broker.reply["editCommitted"]
    elif fault == "warning":
        broker.reply["readbackWarnings"] = ["sequence readback failed"]
    elif fault == "missing_audio":
        broker.after[AUDIO] = []
    else:
        broker.after[AUDIO] = BrokerTimeout("track read timed out")
    result = broker.tool("move_clip", clip=broker.video, start=3, linked_clips=[broker.audio])
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == outcome
    assert "do not retry" in result["prompt"].lower()
    if fault != "timeout":
        assert result["context"]["host_result"] == broker.reply
    assert all(count == 1 for count in broker.reads.values())


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "stale"),
        ("sequence_id", "seq2"),
        ("project_item_id", None),
        ("in_point", ticks(1)),
        ("start", ticks(0)),
        ("end", ticks(4)),
        ("out_point", ticks(3)),
        ("media_type", "audio"),
        ("track", True),
        ("media_path", "/different.mov"),
    ],
)
def test_stale_or_malformed_snapshot_rejected_before_dispatch(broker, field, value):
    clip = {**broker.video, field: value}
    result = broker.tool("remove_clips", clips=[clip])
    assert not result["success"] and not broker.edits


def rejected(broker, name, **kwargs):
    result = broker.tool(name, **kwargs)
    assert not result["success"] and not broker.edits
    assert "Traceback" not in str(result)


@pytest.mark.parametrize("count", [0, 2, 501])
def test_empty_duplicate_or_oversize_removal(broker, count):
    rejected(broker, "remove_clips", clips=[broker.video] * count)


@pytest.mark.parametrize(
    "case",
    [
        "ambiguous",
        "locked",
        "no_identity",
        "different_sequence",
        "different_audio",
        "no_capability",
    ],
)
def test_reject_entire_move_if_any_partner_is_unsafe(broker, case):
    if case == "ambiguous":
        broker.before[VIDEO].append(clip_on(VIDEO))
    elif case == "locked":
        broker.locked = AUDIO
    elif case == "no_identity":
        del broker.before[AUDIO][0]["projectItemId"]
    elif case == "different_sequence":
        broker.audio["sequence_id"] = "seq2"
    elif case == "different_audio":
        broker.before[AUDIO][0]["projectItemId"] = broker.audio["project_item_id"] = "other"
    else:
        broker.capabilities = lambda: []
    rejected(broker, "move_clip", clip=broker.video, start=6, linked_clips=[broker.audio])


@pytest.mark.parametrize("lane", [VIDEO, AUDIO])
def test_move_checks_both_destinations(broker, lane):
    broker.before[lane].append(dict(clip_on(lane, 6, 9), id="other", idSource="native"))
    rejected(broker, "move_clip", clip=broker.video, start=6, linked_clips=[broker.audio])


@pytest.mark.parametrize(
    "params", [{}, {"in_point": 1, "end": 4}, {"end": 1}, {"out_point": 6}, {"start": 1}]
)
def test_trim_rejects_mixed_empty_occupied_or_unchanged_ranges(broker, params):
    broker.before[VIDEO].append(dict(clip_on(VIDEO, 6, 9), id="other", idSource="native"))
    rejected(broker, "set_clip_range", clip=broker.video, **params)


def test_reversed_clip_is_not_trimmed(broker):
    broker.before[VIDEO][0]["speedReversed"] = True
    rejected(broker, "set_clip_range", clip=broker.video, end=4)


def test_copy_rejects_occupied_or_unselected_tracks(broker):
    broker.before[TARGET] = [clip_on(TARGET, 7, 9)]
    rejected(broker, "copy_clip", clip=broker.video, target_sequence="seq2", video_track=1, start=6)
    rejected(broker, "copy_clip", clip=broker.video, audio_track=1, start=6)


@pytest.mark.parametrize(
    "field,value",
    [
        ("project", {"guid": "project-1", "path": "/copy.prproj"}),
        ("sequence", {"id": "seq2"}),
        ("actionCount", 0),
        ("operations", True),
    ],
)
def test_inconsistent_receipts_never_verify_an_edit(broker, field, value):
    broker.reply[field] = value
    broker.after[VIDEO] = []
    result = broker.tool("remove_clips", clips=[broker.video])
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"


def test_trim_source_in_does_not_auto_select_identical_audio(broker):
    broker.after[VIDEO] = [dict(clip_on(VIDEO, 2, 5), inPoint=ticks(1), outPoint=ticks(4))]
    (edit,) = verified(broker, "set_clip_range", clip=broker.video, in_point=1)
    assert edit["inPoint"] == ticks(1)
    assert set(broker.reads) == {VIDEO}


def test_snap_move_allows_touching_intervals(broker):
    other = dict(clip_on(VIDEO, 10, 11), id="other", idSource="native")
    broker.before[VIDEO].append(other)
    broker.after[VIDEO] = [clip_on(VIDEO, 6, 10), other]
    (edit,) = verified(broker, "move_clip", clip=broker.video, start=6.01)
    assert edit["start"] == ticks(6)


def test_reused_position_after_removal_is_not_a_failed_delete(broker):
    other = dict(clip_on(VIDEO, 6, 8), id="seq1/video/0/1")
    broker.before[VIDEO].append(other)
    broker.after[VIDEO] = [clip_on(VIDEO, 6, 8)]
    verified(broker, "remove_clips", clips=[broker.video])


def test_wrong_media_range_never_verifies_copy(broker):
    broker.after[VIDEO] = [
        clip_on(VIDEO),
        dict(clip_on(VIDEO, 6, 10), id="seq1/video/0/1", inPoint=ticks(1), outPoint=ticks(5)),
    ]
    result = broker.tool("copy_clip", clip=broker.video, start=6)
    assert not result["success"]
    assert result["context"]["outcome"] == "committed_unverified"
    assert len(broker.edits) == 1


def test_copy_preserves_native_identity_and_supports_negative_offset(broker):
    native = dict(clip_on(VIDEO, 6, 10), id="native-id", idSource="native")
    broker.before[VIDEO] = [native]
    broker.after[VIDEO] = [clip_on(VIDEO), native]
    ref = broker.tool("inspect_sequence", sequence="seq1")["context"]["video_tracks"][0]["clips"][0]
    (edit,) = verified(broker, "copy_clip", clip=ref, start=1)
    assert edit["clip"]["idSource"] == "native" and edit["timeOffset"] == ticks(-5)


@pytest.mark.parametrize(
    "reverse,track,field,value",
    [
        (False, "video", None, None),
        (True, "video", None, None),
        (False, "video", "speed", 1.0),
        (False, "video", "speed", float("nan")),
        (False, "video", "speedReversed", 0),
        (False, "video", "speed", 1.855957),
        (False, "video", "speedReversed", True),
        (True, "video", "speedReversed", False),
        (False, "video", "speed", None),
        (False, "video", "speedReversed", None),
        (False, "audio", "speed", 1.0),
        (False, "audio", "speedReversed", False),
        (False, "video", "shift_both", 1),
    ],
)
def test_copy_checks_playback_for_each_selected_clip(broker, reverse, track, field, value):
    # Four timeline seconds at 1.855956x span [1, 8.423824) in the source.
    audio_target = ("seq2", "audio", 1)
    for src, dst, backwards in ((VIDEO, TARGET, reverse), (AUDIO, audio_target, not reverse)):
        playback = dict(
            inPoint=ticks(1),
            outPoint={"ticks": "2139786077184"},
            speed=1.855956,
            speedReversed=backwards,
        )
        broker.before[src][0].update(playback)
        broker.after[dst] = [dict(clip_on(dst, 6, 10), **playback)]
    broker.reply.update(operations=2, actionCount=2)
    inspected = broker.tool("inspect_sequence", sequence="seq1")["context"]
    args = dict(
        clip=inspected["video_tracks"][0]["clips"][0],
        linked_clips=[inspected["audio_tracks"][1]["clips"][0]],
        start=6,
        target_sequence="seq2",
        video_track=1,
    )
    if field is None:
        verified(broker, "copy_clip", **args)
        return

    lane = TARGET if track == "video" else audio_target
    copy = broker.after[lane][0]
    if field == "shift_both":
        for key in ("inPoint", "outPoint"):
            copy[key] = {"ticks": str(int(copy[key]["ticks"]) + value)}
    elif value is None:
        del copy[field]
    else:
        copy[field] = value
    result = broker.tool("copy_clip", **args)
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"
    assert result["context"]["host_result"] == broker.reply
    assert "do not retry" in result["prompt"].lower()
    assert broker.reads[lane] == 1
    assert all(count == 1 for count in broker.reads.values())


@pytest.mark.parametrize("payload", [None, {}, False, ""])
def test_invalid_destination_is_not_an_empty_track(broker, payload):
    broker.before[TARGET] = payload
    rejected(broker, "copy_clip", clip=broker.video, start=6, target_sequence="seq2", video_track=1)


@pytest.mark.parametrize("payload", [None, {}, False, ""])
def test_invalid_readback_cannot_prove_deletion(broker, payload):
    broker.after[VIDEO] = payload
    result = broker.tool("remove_clips", clips=[broker.video])
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"
    assert result["context"]["host_result"] == broker.reply
    assert broker.reads == {VIDEO: 1}


@pytest.mark.parametrize(
    "wrong",
    [
        {"sequenceId": "seq1"},
        {"id": "seq1/video/1/0"},
        {"id": "seq2/video/0/0"},
        {"id": "seq2/video/1/999"},
        {"idSource": None},
        {"idSource": "other"},
    ],
)
def test_copy_checks_the_returned_target_scope(broker, wrong):
    broker.after[TARGET] = [{**clip_on(TARGET, 6, 10), **wrong}]
    result = broker.tool(
        "copy_clip", clip=broker.video, start=6, target_sequence="seq2", video_track=1
    )
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"
    assert result["context"]["host_result"] == broker.reply
    assert broker.reads[TARGET] == 1


@pytest.mark.parametrize(
    "sequence,copy_id,valid",
    [("seq1", "8", True), ("seq1", "7", False), ("seq1", 7, False), ("seq2", "7", True)],
)
def test_copy_native_ids_must_be_unique_within_the_sequence(broker, sequence, copy_id, valid):
    dest = (sequence, "video", 1)
    broker.before[VIDEO][0].update(id="7", idSource="native")
    broker.after[dest] = [dict(clip_on(dest), id=copy_id, idSource="native")]
    ref = broker.tool("inspect_sequence", sequence="seq1")["context"]["video_tracks"][0]["clips"][0]
    args = dict(clip=ref, start=1, video_track=1, target_sequence=sequence)
    if valid:
        verified(broker, "copy_clip", **args)
        return

    result = broker.tool("copy_clip", **args)
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"
    assert result["context"]["host_result"] == broker.reply
    assert "do not retry" in result["prompt"].lower()
    assert broker.reads == {VIDEO: 1, dest: 1}


def test_wrong_sequence_in_source_response_rejects_before_dispatch(broker):
    broker.before[VIDEO][0]["sequenceId"] = "seq2"
    rejected(broker, "move_clip", clip=broker.video, start=6)


@pytest.mark.parametrize("field", ["speed", "speedReversed"])
def test_copy_does_not_infer_missing_source_playback(broker, field):
    del broker.before[VIDEO][0][field]
    broker.after[TARGET] = [clip_on(TARGET, 6, 10)]
    result = broker.tool(
        "copy_clip", clip=broker.video, start=6, target_sequence="seq2", video_track=1
    )
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"


@pytest.mark.parametrize("ripple", [None, False, True], ids=["omitted", "off", "on"])
def test_remove_opt_in_ripple(broker, ripple):
    broker.unknown_lock = "null"
    for lane in (VIDEO, AUDIO):
        tail = dict(clip_on(lane, 5, 7), id="tail-" + lane[1], idSource="native")
        broker.before[lane].append(tail)
        broker.after[lane] = [dict(tail, start=ticks(1), end=ticks(3)) if ripple else tail]
    broker.reply["actionCount"] = 2
    options = {} if ripple is None else {"ripple": ripple}
    (op,) = verified(broker, "remove_clips", clips=[broker.video, broker.audio], **options)
    assert op["op"] == "remove" and op["ripple"] is bool(ripple)
    assert [clip["id"] for clip in op["clips"]] == [broker.video["id"], broker.audio["id"]]
    if ripple:
        assert set(broker.reads) == {VIDEO, AUDIO, ("seq1", "video", 1), ("seq1", "audio", 0)}
    else:
        assert set(broker.reads) == {VIDEO, AUDIO}


@pytest.mark.parametrize("fault", ["tail_not_shifted", "other_track_changed", "source_changed"])
def test_ripple_unverified_when_readback_disagrees(broker, fault):
    tail = dict(clip_on(VIDEO, 5, 7), id="tail", idSource="native")
    broker.before[VIDEO].append(tail)
    broker.after[VIDEO] = [dict(tail, start=ticks(1), end=ticks(3))]
    if fault == "tail_not_shifted":
        broker.after[VIDEO] = [tail]
    elif fault == "other_track_changed":
        broker.after[("seq1", "audio", 0)] = []
    else:
        broker.after[VIDEO][0]["inPoint"] = ticks(1)
    result = broker.tool("remove_clips", clips=[broker.video], ripple=True)
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"


@pytest.mark.parametrize("ripple", [None, 1, "true"])
def test_ripple_requires_boolean(broker, ripple):
    rejected(broker, "remove_clips", clips=[broker.video], ripple=ripple)


def test_ripple_rejects_unaligned_selection(broker):
    broker.before[AUDIO][0] = clip_on(AUDIO, 2, 5)
    ref = broker.tool("inspect_sequence", sequence="seq1")["context"]["audio_tracks"][1]["clips"][0]
    rejected(broker, "remove_clips", clips=[broker.video, ref], ripple=True)


def test_ripple_respects_selection_and_lock_state(broker):
    broker.locked = VIDEO
    rejected(broker, "remove_clips", clips=[broker.video], ripple=True)
    broker.locked = AUDIO  # Only observed, not a removal target.
    broker.after[VIDEO] = []
    verified(broker, "remove_clips", clips=[broker.video], ripple=True)


def test_ripple_rejects_overlap_on_selected_track(broker):
    broker.before[VIDEO].append(dict(clip_on(VIDEO, 4, 7), id="extra", idSource="native"))
    rejected(broker, "remove_clips", clips=[broker.video], ripple=True)


@pytest.mark.parametrize("after_edit", [False, True])
def test_ripple_requires_complete_track_layout(broker, monkeypatch, after_edit):
    original = broker.call

    def changed(host, namespace, method, *, args, **kwargs):
        result = original(host, namespace, method, args=args, **kwargs)
        if method == "getAudioTracks" and bool(broker.edits) == after_edit:
            return [*result, {"index": 2}] if after_edit else None
        return result

    monkeypatch.setattr(broker, "call", changed)
    broker.after[VIDEO] = []
    if not after_edit:
        rejected(broker, "remove_clips", clips=[broker.video], ripple=True)
        return
    result = broker.tool("remove_clips", clips=[broker.video], ripple=True)
    assert not result["success"] and len(broker.edits) == 1
    assert result["context"]["outcome"] == "committed_unverified"
    assert "do not retry" in result["prompt"].lower()
