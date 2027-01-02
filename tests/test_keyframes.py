"""Run native keyframe tool entry points with the real AdobePy facade and fake transport."""

from copy import deepcopy

import pytest
from adobe.core.errors import TimeoutError as BrokerTimeout
from test_clip_edits import AUDIO, PROJECT, VIDEO, Broker, ticks

T = 254_016_000_000
MATCH = "AE.ADBE Opacity"


def point(tick, value=42.5, mode="linear"):
    return {"sourceTicks": str(tick), "value": value, "interpolation": mode}


class KeyframeBroker(Broker):
    enabled = True

    def capabilities(self):
        capabilities = super().capabilities()
        if self.enabled:
            capabilities[0]["capabilities"]["namespaces"].append("keyframe")
            capabilities[0]["capabilities"]["methods"]["keyframe"] = ["list", "set", "remove"]
        return capabilities

    def call(self, host, namespace, method, *, args, **kwargs):
        if namespace == "keyframe":
            self.calls.append((method, deepcopy(args)))
            if method != "list":
                self.edits.append((method, deepcopy(args)))
            if isinstance(self.reply, Exception):
                raise self.reply
            return deepcopy(self.reply)
        return super().call(host, namespace, method, args=args, **kwargs)

    def result(self, frames, *, lane=VIDEO, value_type="number", varying=True, **extra):
        self.reply = {
            "clip": deepcopy(self.before[lane][0]),
            "component": {
                "index": 0,
                "matchName": MATCH,
                "displayName": "Opacity",
                "paramCount": 3,
            },
            "parameter": {
                "index": 1,
                "displayName": "",
                "areKeyframesSupported": True,
                "isTimeVarying": varying,
                "valueType": value_type,
                "value": 100,
            },
            "isTimeVarying": varying,
            "keyframes": frames,
            "timeSpace": "source",
            "interpolationVerified": value_type == "number"
            and all(f["interpolation"] is not None for f in frames),
            "trackLocked": False,
            **extra,
        }
        return self.reply


@pytest.fixture
def client():
    broker = KeyframeBroker()
    broker.calls = []
    broker.before[VIDEO][0].update(inPoint=ticks(2), outPoint=ticks(6))
    seq = broker.tool("inspect_sequence", sequence="seq1")["context"]
    broker.video = seq["video_tracks"][0]["clips"][0]
    broker.audio = seq["audio_tracks"][1]["clips"][0]
    broker.locator = dict(clip=broker.video, component_index=0, param_index=1)
    broker.guards = dict(
        expected_project_guid=PROJECT["guid"], expected_project_path=PROJECT["path"]
    )
    broker.write = dict(
        **broker.locator,
        **broker.guards,
        expected_match_name=MATCH,
        expected_param_display_name="",
        time_space="source",
    )
    return broker


def test_read_source_keys_and_locked_track(client):
    client.locked = VIDEO
    client.result([point(3 * T)], trackLocked=True)
    response = client.tool("list_keyframes", **client.locator)
    assert response["success"], response
    data = response["context"]
    assert data["keyframes"] == [point(3 * T)]
    assert data["sequence_start_ticks"] == str(T) and data["source_in_ticks"] == str(2 * T)
    assert data["trackLocked"] is True
    ((method, (seq, ref, locator, scope)),) = client.calls
    assert not client.edits and method == "list"
    assert seq == "seq1" and ref["id"] == client.video["id"]
    assert locator == {"componentIndex": 0, "paramIndex": 1} and scope == PROJECT


@pytest.mark.parametrize(
    "time_space,tick", [("source", 3 * T), ("sequence", 2 * T), ("clip_offset", T)]
)
def test_set_exact_conversion_and_actual_sdk_wire(client, time_space, tick):
    client.result(
        [point(3 * T, mode="hold")], committed=True, editCommitted=True, readbackConfirmed=True
    )
    response = client.tool(
        "set_keyframes",
        **{**client.write, "time_space": time_space},
        keyframes=[{"time_ticks": str(tick), "value": 42.5, "interpolation": "hold"}],
        enable_time_varying=True,
    )
    assert response["success"], response
    assert response["context"]["outcome"] == "verified"
    assert response["context"]["host_result"] == client.reply
    ((method, (seq, ref, spec, scope)),) = client.edits
    assert (
        method == "set" and seq == "seq1" and ref["id"] == client.video["id"] and scope == PROJECT
    )
    assert spec == dict(
        componentIndex=0,
        paramIndex=1,
        expectedMatchName=MATCH,
        expectedParamDisplayName="",
        enableTimeVarying=True,
        keyframes=[{"sourceTicks": str(3 * T), "value": 42.5, "interpolation": "hold"}],
    )
    assert client.reads[VIDEO] == 1


def test_no_change_receipt_is_not_a_transaction(client):
    client.result([point(3 * T)], committed=False, editCommitted=False, readbackConfirmed=True)
    response = client.tool(
        "set_keyframes", **client.write, keyframes=[{"time_ticks": str(3 * T), "value": 42.5}]
    )
    assert response["success"], response
    assert response["context"]["outcome"] == "no_change"
    assert len(client.edits) == 1


@pytest.mark.parametrize("space", ["sequence", "clip_offset"])
@pytest.mark.parametrize("playback", [{"speed": 2}, {"speedReversed": True}, {"speed": None}])
def test_non_normal_playback_rejects_translated_times(client, space, playback):
    client.before[VIDEO][0].update(playback)
    response = client.tool(
        "set_keyframes",
        **{**client.write, "time_space": space},
        keyframes=[{"time_ticks": str(T), "value": 1}],
    )
    assert not response["success"] and not client.edits


def test_source_ticks_keep_precision_above_js_integer_limit_and_reversed_clip(client):
    client.before[VIDEO][0].update(speedReversed=True)
    huge = 2**53 + 13
    client.result([point(huge)], committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool(
        "set_keyframes", **client.write, keyframes=[{"time_ticks": str(huge), "value": 42.5}]
    )
    assert response["success"], response
    assert client.edits[0][1][2]["keyframes"][0]["sourceTicks"] == str(huge)


@pytest.mark.parametrize(
    "options",
    [
        {"expected_project_guid": "wrong"},
        {"expected_project_path": "wrong.prproj"},
        {"component_index": True},
        {"param_index": -1},
        {"expected_match_name": ""},
        {"expected_param_display_name": None},
        {"time_space": "seconds"},
    ],
)
def test_guarded_write_rejections(client, options):
    response = client.tool(
        "set_keyframes",
        **{**client.write, **options},
        keyframes=[{"time_ticks": str(T), "value": 1}],
    )
    assert not response["success"] and not client.edits


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{}],
        [{"time_ticks": "01", "value": 1}],
        [{"time_ticks": 1, "value": 1}],
        [{"time_ticks": str(2**63), "value": 1}],
        [{"time_ticks": "0", "value": True}],
        [{"time_ticks": "0", "value": float("nan")}],
        [{"time_ticks": "0", "value": 2**53}],
        [{"time_ticks": "0", "value": [1]}],
        [{"time_ticks": "0", "interpolation": "TIME"}],
        [{"time_ticks": "0", "value": 1, "extra": False}],
        [{"time_ticks": "0", "value": 1}, {"time_ticks": "0", "value": 2}],
        [{"time_ticks": "0", "value": 1}] * 10001,
    ],
)
def test_invalid_keyframe_rows_never_write(client, rows):
    assert not client.tool("set_keyframes", **client.write, keyframes=rows)["success"]
    assert not client.edits


def test_locked_or_stale_clip_never_writes(client):
    client.locked = VIDEO
    args = dict(keyframes=[{"time_ticks": "0", "value": 1}])
    assert not client.tool("set_keyframes", **client.write, **args)["success"]
    client.locked = None
    client.before[VIDEO][0]["projectItemId"] = "changed"
    assert not client.tool("set_keyframes", **client.write, **args)["success"]
    assert not client.edits


@pytest.mark.parametrize(
    "selection", [{"time_ticks": [str(2 * T)]}, {"time_range": [str(2 * T), str(3 * T)]}]
)
def test_remove_half_open_or_exact_times(client, selection):
    client.result([point(3 * T)], committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool("remove_keyframes", **client.write, **selection)
    assert response["success"], response
    ((method, (_, _, spec, _)),) = client.edits
    assert method == "remove"
    if "time_ticks" in selection:
        assert spec["sourceTicks"] == [str(2 * T)] and "sourceRange" not in spec
    else:
        assert spec["sourceRange"] == [str(2 * T), str(3 * T)] and "sourceTicks" not in spec


def test_clear_range_converts_and_preserves_upserts(client):
    client.result([point(3 * T)], committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool(
        "set_keyframes",
        **{**client.write, "time_space": "sequence"},
        keyframes=[{"time_ticks": str(2 * T), "value": 42.5}],
        clear_range=[str(T), str(3 * T)],
    )
    assert response["success"], response
    assert client.edits[0][1][2]["clearRange"] == [str(2 * T), str(4 * T)]


@pytest.mark.parametrize(
    "selection",
    [
        {},
        {"time_ticks": []},
        {"time_range": ["1", "1"]},
        {"time_ticks": ["1", "1"]},
        {"time_ticks": ["1"], "time_range": ["1", "2"]},
    ],
)
def test_invalid_remove_selector(client, selection):
    assert not client.tool("remove_keyframes", **client.write, **selection)["success"]
    assert not client.edits


def test_confirmed_disable_requires_empty_readback(client):
    client.result([], varying=False, committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool(
        "remove_keyframes", **client.write, time_ticks=["1"], disable_time_varying=True
    )
    assert response["success"], response


def test_point_value_readback_does_not_claim_interpolation_verified(client):
    client.result(
        [point(T, [1, 2], None)],
        value_type="point",
        committed=True,
        editCommitted=True,
        readbackConfirmed=True,
    )
    response = client.tool(
        "set_keyframes", **client.write, keyframes=[{"time_ticks": str(T), "value": [1, 2]}]
    )
    assert response["success"], response
    assert response["context"]["interpolation_verified"] is False
    client.edits.clear()
    response = client.tool(
        "set_keyframes",
        **client.write,
        keyframes=[{"time_ticks": str(T), "value": [1, 2], "interpolation": "hold"}],
    )
    assert not response["success"] and response["context"]["outcome"] == "committed_unverified"
    assert len(client.edits) == 1


@pytest.mark.parametrize(
    "fault",
    [
        "timeout",
        "changed_clip",
        "unreadable",
        "bad_identity",
        "wrong_parameter",
        "duplicate_keys",
        "wrong_value",
        "wrong_mode",
        "readback_failed",
        "bad_acknowledgement",
    ],
)
def test_uncertain_edits_no_retry_preserve_raw_evidence(client, fault):
    client.result(
        [point(T, mode="hold")], committed=True, editCommitted=True, readbackConfirmed=True
    )
    if fault == "timeout":
        client.reply = BrokerTimeout("lost reply")
    elif fault == "changed_clip":
        client.after[VIDEO] = [dict(client.before[VIDEO][0], end=ticks(4))]
    elif fault == "unreadable":
        client.after[VIDEO] = None
    elif fault == "bad_identity":
        client.reply["clip"]["id"] = "other"
    elif fault == "wrong_parameter":
        client.reply["parameter"]["index"] = 2
    elif fault == "duplicate_keys":
        client.reply["keyframes"] *= 2
    elif fault == "wrong_value":
        client.reply["keyframes"][0]["value"] = 11
    elif fault == "wrong_mode":
        client.reply["keyframes"][0]["interpolation"] = "linear"
    elif fault == "readback_failed":
        client.reply["readbackConfirmed"] = False
    elif fault == "bad_acknowledgement":
        client.reply["editCommitted"] = None
    response = client.tool(
        "set_keyframes",
        **client.write,
        keyframes=[{"time_ticks": str(T), "value": 42.5, "interpolation": "hold"}],
    )
    assert not response["success"] and "do not retry" in response["prompt"].lower(), response
    assert response["context"]["outcome"] == (
        "unknown" if fault in ("timeout", "bad_acknowledgement") else "committed_unverified"
    )
    assert response["context"]["host_result"] == (None if fault == "timeout" else client.reply)
    assert len(client.edits) == 1


def test_missing_bridge_capability_has_zero_dispatched_edits(client):
    client.enabled = False
    assert not client.tool("list_keyframes", **client.locator)["success"]
    assert not client.tool(
        "set_keyframes", **client.write, keyframes=[{"time_ticks": "1", "value": 1}]
    )["success"]
    assert not client.edits


def test_audio_parameter_uses_same_native_keyframe_path(client):
    client.result(
        [point(T)], lane=AUDIO, committed=True, editCommitted=True, readbackConfirmed=True
    )
    args = {**client.write, "clip": client.audio}
    response = client.tool(
        "set_keyframes", **args, keyframes=[{"time_ticks": str(T), "value": 42.5}]
    )
    assert response["success"], response
    assert client.edits[0][1][1]["id"] == client.audio["id"]


# Regression for the official serializeTime seconds-only fallback: near 36,000 s,
# the true integer tick is not round-trippable through a binary float.
HIGH_IN = 9_144_576_000_000_001
ROUNDED_IN = 9_144_576_000_000_003


def timing_snapshot(client, **timing):
    client.before[VIDEO][0].update(timing)
    seq = client.tool("inspect_sequence", sequence="seq1")["context"]
    clip = seq["video_tracks"][0]["clips"][0]
    client.locator["clip"] = client.write["clip"] = clip


@pytest.mark.parametrize("space,at", [("clip_offset", "0"), ("sequence", str(T))])
@pytest.mark.parametrize("tool", ["set_keyframes", "remove_keyframes"])
def test_seconds_only_boundary_cannot_authorize_converted_write(client, space, at, tool):
    timing_snapshot(client, inPoint=HIGH_IN / T, outPoint=(HIGH_IN + 4 * T) / T)
    args = dict(**{**client.write, "time_space": space})
    if tool == "set_keyframes":
        args["keyframes"] = [{"time_ticks": at, "value": 42.5}]
        frames = [point(ROUNDED_IN)]
    else:
        args["time_ticks"] = [at]
        frames = []
    client.result(frames, committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool(tool, **args)
    assert not response["success"] and not client.edits, response


def test_seconds_only_boundary_list_is_source_readable_but_not_convertible(client):
    timing_snapshot(client, inPoint=HIGH_IN / T, outPoint=(HIGH_IN + 4 * T) / T)
    client.result([point(HIGH_IN)])
    response = client.tool("list_keyframes", **client.locator)
    assert response["success"], response
    data = response["context"]
    assert data["keyframes"] == [point(HIGH_IN)]
    assert data["sequence_start_ticks"] == str(T)
    assert data["source_in_ticks"] is None
    assert data["coordinate_conversion_available"] is False
    assert not client.edits


@pytest.mark.parametrize("tool", ["set_keyframes", "remove_keyframes"])
def test_seconds_only_boundary_preserves_explicit_source_write(client, tool):
    timing_snapshot(client, inPoint=HIGH_IN / T, outPoint=(HIGH_IN + 4 * T) / T)
    args = dict(client.write)
    if tool == "set_keyframes":
        args["keyframes"] = [{"time_ticks": str(HIGH_IN), "value": 42.5}]
        frames = [point(HIGH_IN)]
    else:
        args["time_ticks"] = [str(HIGH_IN)]
        frames = []
    client.result(frames, committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool(tool, **args)
    assert response["success"], response
    spec = client.edits[0][1][2]
    sent_ticks = (
        spec["keyframes"][0]["sourceTicks"] if tool == "set_keyframes" else spec["sourceTicks"][0]
    )
    assert sent_ticks == str(HIGH_IN)


@pytest.mark.parametrize("space,at", [("clip_offset", "0"), ("sequence", "0")])
@pytest.mark.parametrize("tool", ["set_keyframes", "remove_keyframes"])
def test_exact_high_precision_normal_playback_zero_boundary(client, space, at, tool):
    timing_snapshot(
        client,
        start={"ticks": "0", "seconds": 0, "ticksPerSecond": str(T)},
        end={"ticks": str(4 * T)},
        inPoint={"ticks": str(HIGH_IN), "seconds": HIGH_IN / T, "ticksPerSecond": str(T)},
        outPoint={"ticks": str(HIGH_IN + 4 * T)},
    )
    args = dict(**{**client.write, "time_space": space})
    if tool == "set_keyframes":
        args["keyframes"] = [{"time_ticks": at, "value": 42.5}]
        frames = [point(HIGH_IN)]
    else:
        args["time_ticks"] = [at]
        frames = []
    client.result(frames, committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool(tool, **args)
    assert response["success"], response
    spec = client.edits[0][1][2]
    sent_ticks = (
        spec["keyframes"][0]["sourceTicks"] if tool == "set_keyframes" else spec["sourceTicks"][0]
    )
    assert sent_ticks == str(HIGH_IN)
    assert len(client.edits) == 1 and client.reads[VIDEO] == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"seconds": 2},
        {"ticks": str(2 * T), "seconds": 3},
        {"ticks": str(2 * T), "ticksPerSecond": "1000"},
        {"ticks": 2 * T},
        {"ticks": "0" + str(2 * T)},
        str(2 * T),
    ],
)
def test_untrusted_native_boundary_refuses_exact_offset(client, bad):
    timing_snapshot(client, inPoint=bad)
    client.result([point(2 * T)], committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool(
        "set_keyframes",
        **{**client.write, "time_space": "clip_offset"},
        keyframes=[{"time_ticks": "0", "value": 42.5}],
    )
    assert not response["success"] and not client.edits, response


@pytest.mark.parametrize(
    "field,seconds",
    [
        ("start", 1),
        ("end", 5),
        ("inPoint", 2),
        ("outPoint", 6),
    ],
)
@pytest.mark.parametrize("tool", ["set_keyframes", "remove_keyframes"])
def test_each_boundary_must_carry_explicit_ticks(client, field, seconds, tool):
    timing_snapshot(client, **{field: seconds})
    args = {**client.write, "time_space": "clip_offset"}
    if tool == "set_keyframes":
        args["keyframes"] = [{"time_ticks": "0", "value": 42.5}]
        frames = [point(2 * T)]
    else:
        args["time_ticks"] = ["0"]
        frames = []
    client.result(frames, committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool(tool, **args)
    assert not response["success"] and not client.edits, response


def test_lossy_requested_snapshot_is_not_authority_even_when_live_ticks_are_exact(client):
    args = {**client.write, "time_space": "clip_offset", "clip": {**client.video, "in_point": 2}}
    client.result([point(2 * T)], committed=True, editCommitted=True, readbackConfirmed=True)
    response = client.tool("set_keyframes", **args, keyframes=[{"time_ticks": "0", "value": 42.5}])
    assert not response["success"] and not client.edits, response


def test_list_reports_boundary_unknown_if_result_loses_ticks(client):
    client.result([point(2 * T)])
    client.reply["clip"]["inPoint"] = 2
    response = client.tool("list_keyframes", **client.locator)
    assert response["success"], response
    assert response["context"]["source_in_ticks"] is None
    assert response["context"]["coordinate_conversion_available"] is False
    assert not client.edits


def test_exact_source_list_reports_conversion_available_including_zero(client):
    timing_snapshot(
        client,
        start={"ticks": "0"},
        end={"ticks": str(4 * T)},
        inPoint={"ticks": "0"},
        outPoint={"ticks": str(4 * T)},
    )
    client.result([point(0)])
    response = client.tool("list_keyframes", **client.locator)
    assert response["success"], response
    assert response["context"]["sequence_start_ticks"] == "0"
    assert response["context"]["source_in_ticks"] == "0"
    assert response["context"]["coordinate_conversion_available"] is True


PRECISE_POST_CHECK_IN = 9_144_576_000_000_004


@pytest.mark.parametrize("space,at", [("clip_offset", "0"), ("sequence", str(T))])
@pytest.mark.parametrize("tool", ["set_keyframes", "remove_keyframes"])
@pytest.mark.parametrize(
    "fault", ["receipt_missing", "final_missing", "same_rounding", "one_tick", "receipt_one_tick"]
)
def test_translated_write_must_confirm_exact_boundaries_in_both_post_snapshots(
    client, space, at, tool, fault
):
    before = PRECISE_POST_CHECK_IN
    timing_snapshot(client, inPoint={"ticks": str(before)}, outPoint={"ticks": str(before + 4 * T)})
    args = {**client.write, "time_space": space}
    if tool == "set_keyframes":
        args["keyframes"] = [{"time_ticks": at, "value": 42.5}]
        frames = [point(before)]
    else:
        args["time_ticks"] = [at]
        frames = []
    client.result(frames, committed=True, editCommitted=True, readbackConfirmed=True)
    # Official serializeTime can emit numeric seconds instead of native ticks.
    # Both actual 9144576000000003 and pre 9144576000000004 can round to pre.
    fallback = {"inPoint": float((before - 1) / T), "outPoint": float((before - 1 + 4 * T) / T)}
    final = deepcopy(client.before[VIDEO][0])
    if fault in ("receipt_missing", "same_rounding"):
        client.reply["clip"].update(fallback)
    if fault in ("final_missing", "same_rounding"):
        final.update(fallback)
    if fault == "one_tick":
        final.update(
            inPoint={"ticks": str(before - 1)}, outPoint={"ticks": str(before - 1 + 4 * T)}
        )
    if fault == "receipt_one_tick":
        client.reply["clip"].update(
            inPoint={"ticks": str(before - 1)}, outPoint={"ticks": str(before - 1 + 4 * T)}
        )
    client.after[VIDEO] = [final]
    response = client.tool(tool, **args)
    assert not response["success"] and response["context"]["outcome"] == "committed_unverified", (
        response
    )
    assert "do not retry" in response["prompt"].lower()
    assert response["context"]["host_result"] == client.reply
    assert len(client.edits) == 1
    assert client.reads[VIDEO] == (1 if fault in ("final_missing", "one_tick") else 0)


@pytest.mark.parametrize("tool", ["set_keyframes", "remove_keyframes"])
def test_explicit_source_keeps_existing_seconds_readback_compatibility(client, tool):
    before = PRECISE_POST_CHECK_IN
    timing_snapshot(client, inPoint={"ticks": str(before)}, outPoint={"ticks": str(before + 4 * T)})
    args = dict(client.write)
    if tool == "set_keyframes":
        args["keyframes"] = [{"time_ticks": str(before), "value": 42.5}]
        frames = [point(before)]
    else:
        args["time_ticks"] = [str(before)]
        frames = []
    client.result(frames, committed=True, editCommitted=True, readbackConfirmed=True)
    fallback = {"inPoint": float(before / T), "outPoint": float((before + 4 * T) / T)}
    client.reply["clip"].update(fallback)
    final = deepcopy(client.before[VIDEO][0])
    final.update(fallback)
    client.after[VIDEO] = [final]
    response = client.tool(tool, **args)
    assert response["success"], response
    assert response["context"]["outcome"] == "verified"
    assert len(client.edits) == 1 and client.reads[VIDEO] == 1
