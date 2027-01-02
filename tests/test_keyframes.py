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
