"""Exercise the original transition skill entries through the published AdobePy facade."""

from copy import deepcopy

import pytest
from adobe.core.errors import CapabilityError
from adobe.core.errors import TimeoutError as BrokerTimeout
from test_clip_edits import PROJECT, VIDEO, Broker, clip_on

LIST = "list_video_transitions"
SET = "set_video_transition"
REMOVE = "remove_video_transition"
NAME = "AE.ADBE Cross Dissolve New"


class TransitionBroker(Broker):
    enabled = True

    def capabilities(self):
        capabilities = super().capabilities()
        if self.enabled:
            capabilities[0]["capabilities"]["namespaces"].append("transition")
            capabilities[0]["capabilities"]["methods"]["transition"] = [
                "listVideoMatchNames",
                "addVideo",
                "removeVideo",
            ]
        return capabilities

    def call(self, host, namespace, method, *, args, **kwargs):
        if namespace == "transition":
            if method == "listVideoMatchNames":
                return self.names
            assert method in ("addVideo", "removeVideo")
            self.edits.append((method, deepcopy(args)))
            if isinstance(self.reply, Exception):
                raise self.reply
            return deepcopy(self.reply)
        return super().call(host, namespace, method, args=args, **kwargs)


@pytest.fixture
def client():
    broker = TransitionBroker()
    seq = broker.tool("inspect_sequence", sequence="seq1")["context"]
    broker.video = seq["video_tracks"][0]["clips"][0]
    broker.audio = seq["audio_tracks"][1]["clips"][0]
    broker.params = dict(
        clip=broker.video,
        position="end",
        match_name=NAME,
        duration_frames=12,
        expected_project_guid=PROJECT["guid"],
        expected_project_path=PROJECT["path"],
    )
    broker.names = [NAME, "AE.ADBE Dip To Black"]
    broker.reply = {
        "committed": True,
        "editCommitted": True,
        "trackIndex": 0,
        "trackTransitionCountBefore": 0,
        "trackTransitionCountAfter": 1,
        "readbackConfirmed": False,
        "readbackDetailAvailable": False,
        "readbackWarnings": ["Only track-wide transition counts are observable."],
    }
    return broker


def test_discovery_pages_exact_names_without_truncating_at_100(client):
    client.names += [f"Name {i}" for i in range(110)]
    assert client.tool(LIST)["context"]["match_names"] == client.names
    page = client.tool(LIST, offset=1, limit=1)["context"]
    assert page == dict(match_names=client.names[1:2], total=112, offset=1, limit=1, truncated=True)
    assert not client.tool(LIST, limit=1001)["success"]
    client.names = [None]
    assert not client.tool(LIST)["success"]
    assert not client.tool(SET, **client.params)["success"]
    assert not client.edits


@pytest.mark.parametrize("tool,before,after", [(SET, 0, 1), (SET, 1, 1), (REMOVE, 2, 1)])
def test_one_transaction_only_reports_track_counts(client, tool, before, after):
    client.unknown_lock = "null"
    client.reply.update(trackTransitionCountBefore=before, trackTransitionCountAfter=after)
    options = {}
    if tool == SET:
        options = dict(match_name=NAME, duration_frames=36, alignment=0.5, force_single_sided=True)
    result = client.tool(tool, clip=client.video, position="start", **options)
    assert result["success"], result
    data = result["context"]
    assert data["outcome"] == "committed" and data["host_result"] == client.reply
    assert data["readback_detail_available"] is data["readback_confirmed"] is False
    assert data["track_transition_count_before"] == before
    assert data["track_transition_count_after"] == after
    assert not {"match_name", "duration_frames", "alignment", "position"}.intersection(data)
    ((method, (seq, ref, payload, scope)),) = client.edits
    assert method == ("addVideo" if tool == SET else "removeVideo")
    assert seq == "seq1" and ref["id"] == client.video["id"]
    assert scope == PROJECT
    assert payload == (
        dict(
            position="start",
            matchName=NAME,
            durationFrames=36,
            alignment=0.5,
            forceSingleSided=True,
        )
        if tool == SET
        else dict(position="start")
    )
    assert client.reads[VIDEO] == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"expected_project_guid": "other"},
        {"expected_project_path": "other.prproj"},
        {"position": "middle"},
        {"match_name": " "},
        {"match_name": NAME + " "},
        {"match_name": None},
        {"duration_frames": False},
        {"duration_frames": 0},
        {"duration_frames": 0.5},
        {"duration_frames": 97},
        {"force_single_sided": 1},
        {"alignment": True},
        {"alignment": -1},
        {"alignment": 1.1},
        {"alignment": float("nan")},
        {"extra": True},
    ],
)
def test_invalid_parameters_send_no_edits(client, patch):
    assert not client.tool(SET, **{**client.params, **patch})["success"]
    assert not client.edits


@pytest.mark.parametrize("tool", [SET, REMOVE])
def test_reject_audio_stale_missing_ambiguous_and_locked_clips(client, tool):
    options = dict(match_name=NAME, duration_frames=12) if tool == SET else {}
    for ref in [
        client.audio,
        {"media_type": "video"},
        dict(client.video, end=99),
        dict(client.video, sequence_id="other"),
        dict(client.video, project_item_id="other"),
    ]:
        assert not client.tool(tool, clip=ref, position="end", **options)["success"]
    client.locked = VIDEO
    assert not client.tool(tool, clip=client.video, position="end", **options)["success"]
    client.locked = None
    client.before[VIDEO].append(clip_on(VIDEO))
    assert not client.tool(tool, clip=client.video, position="end", **options)["success"]
    assert not client.edits


def test_missing_bridge_does_not_fall_back_to_clip_edits(client):
    client.enabled = False
    assert not client.tool(LIST)["success"]
    assert not client.tool(SET, **client.params)["success"]
    assert not client.tool(REMOVE, clip=client.video, position="end")["success"]
    assert not client.edits


def test_replacement_omits_native_options(client):
    client.reply.update(trackTransitionCountBefore=1, trackTransitionCountAfter=1)
    args = {k: v for k, v in client.params.items() if k != "duration_frames"}
    assert client.tool(SET, **args)["success"]
    ((method, (_, _, payload, _)),) = client.edits
    assert method == "addVideo"
    assert payload == {"position": "end", "matchName": NAME}


@pytest.mark.parametrize(
    "fault",
    [
        {"committed": False},
        {"editCommitted": None},
        {"trackTransitionCountAfter": None},
        {"trackTransitionCountBefore": False},
        {"trackTransitionCountAfter": 0},
        {"trackTransitionCountAfter": 2},
        {"readbackConfirmed": True},
        {"readbackDetailAvailable": True},
        {"trackIndex": 1},
        "timeout",
        "changed_ranges",
        "unreadable",
    ],
)
def test_uncertain_edits_preserve_evidence_and_never_retry(client, fault):
    if fault == "timeout":
        client.reply = BrokerTimeout("Lost reply")
    elif fault == "changed_ranges":
        client.after[VIDEO] = [clip_on(VIDEO, end=4)]
    elif fault == "unreadable":
        client.after[VIDEO] = CapabilityError("Read failed")
    else:
        client.reply.update(fault)
    result = client.tool(SET, **client.params)
    assert not result["success"] and "do not retry" in result["prompt"].lower()
    unknown = fault in ("timeout", {"committed": False}, {"editCommitted": None})
    assert result["context"]["outcome"] == ("unknown" if unknown else "committed_unverified")
    assert result["context"]["host_result"] == (None if fault == "timeout" else client.reply)
    assert len(client.edits) == 1


def test_unchanged_count_does_not_confirm_removal(client):
    client.reply.update(trackTransitionCountBefore=1)
    result = client.tool(REMOVE, clip=client.video, position="end")
    assert not result["success"]
    assert result["context"]["outcome"] == "committed_unverified"
    assert len(client.edits) == 1


def test_dispatched_capability_error_cannot_prove_zero_writes(client):
    client.reply = CapabilityError("Native action outcome unknown")
    result = client.tool(SET, **client.params)
    assert not result["success"] and "do not retry" in result["prompt"].lower()
    assert result["context"]["outcome"] == "unknown"
    assert len(client.edits) == 1
