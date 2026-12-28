import hashlib
import json
import runpy
from pathlib import Path

import pytest

from dcc_mcp_premiere import operations, workflow
from tests.test_operations import FakeApp, FakeClip, FakeItem, FakeProject, FakeSequence, FakeTrack


def _json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _manifest(media, *, version="1"):
    return {"manifest_version": version, "media": media}


def _sidecar(entries, *, frame_rate=24, version="1"):
    return {"sidecar_version": version, "frame_rate": frame_rate, "entries": entries}


def _handoff(project, assets, deliverables, *, sequence=None, version="1"):
    return {
        "handoff_version": version,
        "project": project,
        "sequence": sequence or {"name": "Main", "frame_rate": 24, "width": 1920, "height": 1080},
        "assets": assets,
        "deliverables": deliverables,
    }


@pytest.fixture
def workflow_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS", str(tmp_path))
    media = tmp_path / "shot.mov"
    media.write_bytes(b"media-bytes")
    digest = hashlib.sha256(b"media-bytes").hexdigest().upper()
    project_file = tmp_path / "active.prproj"
    project_file.write_bytes(b"project-bytes")
    project_digest = hashlib.sha256(b"project-bytes").hexdigest().upper()
    root = FakeItem("root", "Root", item_type="ROOT", is_bin=True)
    project = FakeProject(root, FakeSequence(), project_file)
    app = FakeApp(project)
    return {
        "tmp": tmp_path,
        "media": media,
        "digest": digest,
        "project_file": project_file,
        "project_digest": project_digest,
        "app": app,
        "factory": lambda: app,
    }


def test_media_manifest_import_is_idempotent_and_verifies_source_hash(workflow_env):
    env = workflow_env
    manifest = _json(
        env["tmp"] / "manifest.json",
        _manifest(
            [
                {
                    "asset_id": "shot-1",
                    "source_path": str(env["media"]),
                    "expected_sha256": env["digest"],
                }
            ]
        ),
    )
    kwargs = {
        "manifest_path": str(manifest),
        "expected_project_guid": env["app"].project.guid,
        "expected_project_path": str(env["project_file"]),
        "app_factory": env["factory"],
    }
    first = operations.import_media_manifest(**kwargs)
    assert first["imported_count"] == 1
    assert first["originals_moved"] is False
    assert first["items"][0]["sha256"] == env["digest"]
    item_id = first["items"][0]["project_item_id"]

    second = operations.import_media_manifest(**kwargs)
    assert second["imported_count"] == 0
    assert second["reused_count"] == 1
    assert second["items"][0]["project_item_id"] == item_id

    relink = _json(
        env["tmp"] / "relink.json",
        _manifest(
            [
                {
                    "asset_id": "shot-1",
                    "source_path": str(env["media"]),
                    "expected_sha256": env["digest"],
                    "relink": True,
                }
            ]
        ),
    )
    before = len(env["app"].project.root_item.children)
    with pytest.raises(operations.PremiereOperationError, match="relink is not supported"):
        operations.import_media_manifest(manifest_path=str(relink), app_factory=env["factory"])
    assert len(env["app"].project.root_item.children) == before

    bad = _json(
        env["tmp"] / "bad-hash.json",
        _manifest(
            [
                {
                    "asset_id": "shot-1",
                    "source_path": str(env["media"]),
                    "expected_sha256": "0" * 64,
                }
            ]
        ),
    )
    with pytest.raises(operations.PremiereOperationError, match="SHA-256"):
        operations.import_media_manifest(manifest_path=str(bad), app_factory=env["factory"])


def test_configured_sequence_declares_exact_dimensions_rate_and_channels(workflow_env):
    env = workflow_env
    created = operations.create_configured_sequence(
        name="Master",
        width=1920,
        height=1080,
        frame_rate=23.976,
        audio_channels=6,
        expected_project_guid=env["app"].project.guid,
        expected_project_path=str(env["project_file"]),
        app_factory=env["factory"],
    )
    assert created["sequence"]["name"] == "Master"
    assert created["declared"] == {
        "width": 1920,
        "height": 1080,
        "frame_rate": 23.976,
        "audio_channels": 6,
    }
    assert created["settings"]["applied"] is False
    assert "reason" in created["settings"]
    with pytest.raises(operations.PremiereOperationError, match="frame_rate"):
        operations.create_configured_sequence(
            name="Bad", width=1920, height=1080, frame_rate=0, app_factory=env["factory"]
        )


@pytest.fixture
def sidecar_env(workflow_env, monkeypatch):
    env = workflow_env
    seq = env["app"].project.active_sequence
    seq.video_tracks.append(FakeTrack(1, "video"))
    seq.audio_tracks.extend([FakeTrack(1, "audio"), FakeTrack(2, "audio")])
    probe = dict(available=True, duration_seconds=2.0, video_stream=True, audio_stream=True)
    monkeypatch.setattr(workflow, "probe_render", lambda path: probe)
    env["probe"] = probe

    def insert(item, **options):
        seq.edits.append(("insert", item.id, options))
        seconds = operations._read_ticks(options["time"]) / operations._TICKS_PER_SECOND
        for kind in ("video", "audio"):
            if not probe[kind + "_stream"] or kind == env.get("omit"):
                continue
            clip = FakeClip(item)
            clip.start = seconds
            clip.in_point = (
                operations._read_ticks(options["source_in"]) / operations._TICKS_PER_SECOND
            )
            clip.out_point = (
                operations._read_ticks(options["source_out"]) / operations._TICKS_PER_SECOND
            )
            clip.end = seconds + clip.out_point - clip.in_point + env.get("drift", 0)
            getattr(seq, kind + "_tracks")[options[kind + "_track"]].clips.append(clip)
        if env.get("disconnect"):
            raise ConnectionError("lost acknowledgement")
        return {"edited": True}

    monkeypatch.setattr(seq, "insert_project_item", insert)
    return env


@pytest.fixture
def sidecar_call(sidecar_env, monkeypatch):
    env = sidecar_env
    monkeypatch.setattr(operations, "_app", lambda _: env["app"])
    manifest = _json(
        env["tmp"] / "manifest.json",
        _manifest(
            [
                {
                    "asset_id": "shot",
                    "source_path": str(env["media"]),
                    "expected_sha256": env["digest"],
                }
            ]
        ),
    )
    operations.import_media_manifest(manifest_path=str(manifest))
    scripts = Path(operations.__file__).parent / "skills" / "premiere-project" / "scripts"
    main = runpy.run_path(str(scripts / "build_timeline_from_sidecar.py"))["main"]

    def call(*entries, frame_rate=24):
        sidecar = _json(env["tmp"] / "sidecar.json", _sidecar(entries, frame_rate=frame_rate))
        return main(manifest_path=str(manifest), sidecar_path=str(sidecar), frame_rate=frame_rate)

    return call


def _shot(name="v1", start="00:00:00:00", **overrides):
    return {
        **dict(
            asset_id="shot", entry_id=name, kind="clip", start_timecode=start, duration_seconds=1
        ),
        **overrides,
    }


@pytest.mark.parametrize(
    "rate,frame,duration,span",
    [
        (24, 10_584_000_000, 1, 254_016_000_000),
        (24, 10_584_000_000, 1 / 24, 10_584_000_000),
        (23.976, 10_594_584_000, 1.001, 254_270_016_000),
        (24000 / 1001, 10_594_584_000, 1.001, 254_270_016_000),
    ],
)
def test_sidecar_sends_exact_source_ticks(sidecar_call, sidecar_env, rate, frame, duration, span):
    seq = sidecar_env["app"].project.active_sequence
    seq.timebase = str(frame)
    sidecar_env["probe"]["frame_rate"] = operations._TICKS_PER_SECOND / frame
    result = sidecar_call(_shot(start="00:00:01:00", duration_seconds=duration), frame_rate=rate)
    assert result["success"], result
    ((_, _, options),) = seq.edits
    assert options["time"] == {"ticks": str(24 * frame)}
    # A float out point of 1.001 seconds can land one tick short and lose a frame.
    assert (options["source_in"], options["source_out"]) == ({"ticks": "0"}, {"ticks": str(span)})
    (placed,) = result["context"]["placed"]
    assert placed["duration_seconds"] == duration
    assert placed["readback"]["confirmed"]
    clips = placed["readback"]["clips"]
    assert {clip["media_type"] for clip in clips} == {"video", "audio"}
    for clip in clips:
        assert (clip["source_in_ticks"], clip["source_out_ticks"]) == ("0", str(span))
        assert (clip["start_ticks"], clip["end_ticks"]) == (str(24 * frame), str(24 * frame + span))


def test_sidecar_bounds_native_placement_and_reads_both_tracks(sidecar_call, sidecar_env):
    result = sidecar_call(_shot(), _shot("v2", "00:00:01:00"))
    assert result["success"], result
    seq = sidecar_env["app"].project.active_sequence
    for track in (seq.video_tracks[0], seq.audio_tracks[0]):
        assert [(c.start, c.end, c.in_point, c.out_point) for c in track.clips] == [
            (0, 1, 0, 1),
            (1, 2, 0, 1),
        ]
    for row in result["context"]["placed"]:
        assert row["readback"]["confirmed"] and len(row["readback"]["clips"]) == 2
        assert row["duration_seconds"] == 1


@pytest.mark.parametrize("rate", [23.976, 24000 / 1001])
def test_sidecar_ndf_start_uses_native_frame_ticks(sidecar_call, sidecar_env, rate):
    seq = sidecar_env["app"].project.active_sequence
    seq.timebase = "10594584000"
    sidecar_env["probe"]["frame_rate"] = 24000 / 1001
    result = sidecar_call(
        _shot(start="00:00:01:00", duration_seconds=1.001),
        _shot("v2", "00:00:02:00", duration_seconds=1.001),
        frame_rate=rate,
    )
    assert result["success"], result
    span = 24 * int(seq.timebase)
    assert [edit[2]["time"] for edit in seq.edits] == [
        {"ticks": str(span)},
        {"ticks": str(2 * span)},
    ]
    for index, row in enumerate(result["context"]["placed"], 1):
        assert row["start_seconds"] == index * span / operations._TICKS_PER_SECOND
        assert row["readback"]["confirmed"] and len(row["readback"]["clips"]) == 2
        for clip in row["readback"]["clips"]:
            assert int(clip["start_ticks"]) == index * span
            assert int(clip["end_ticks"]) == (index + 1) * span
            assert (clip["source_in_ticks"], clip["source_out_ticks"]) == ("0", str(span))


@pytest.mark.parametrize("start,duration", [("00:00:01:23", 1.001), ("00:00:02:00", 1.0)])
def test_sidecar_ndf_keeps_overlap_and_duration_checks(sidecar_call, sidecar_env, start, duration):
    seq = sidecar_env["app"].project.active_sequence
    seq.timebase = "10594584000"
    sidecar_env["probe"]["frame_rate"] = 24000 / 1001
    result = sidecar_call(
        _shot(start="00:00:01:00", duration_seconds=1.001),
        _shot("v2", start, duration_seconds=duration),
        frame_rate=23.976,
    )
    assert result["success"] is False and not seq.edits


@pytest.mark.parametrize("duration", [0.01, 1.02, 3])
def test_sidecar_invalid_later_range_prevents_all_writes(sidecar_call, sidecar_env, duration):
    result = sidecar_call(
        _shot(kind="caption", text="Intro"), _shot("v2", "00:00:01:00", duration_seconds=duration)
    )
    assert result["success"] is False
    assert not sidecar_env["app"].project.active_sequence.edits
    assert len(sidecar_env["app"].project.active_sequence.markers) == 1


@pytest.mark.parametrize("problem", ["probe", "track", "clock", "audio_overlap", "partial_frame"])
def test_sidecar_refuses_unsafe_plan(sidecar_call, sidecar_env, problem):
    seq = sidecar_env["app"].project.active_sequence
    other = _shot("v2", "00:00:02:00")
    if problem == "probe":
        sidecar_env["probe"]["available"] = False
    elif problem == "partial_frame":
        sidecar_env["probe"]["frame_rate"] = 23.976
    elif problem == "track":
        other["video_track"] = 99
    elif problem == "clock":
        seq.timebase = 1 / 25
    else:
        other.update(video_track=1, start_timecode="00:00:00:23")
    result = sidecar_call(_shot(), other)
    assert result["success"] is False
    assert not seq.edits


@pytest.mark.parametrize("change", [{"omit": "audio"}, {"drift": 1 / 24}])
def test_sidecar_stops_after_unverified_write(sidecar_call, sidecar_env, change):
    sidecar_env.update(change)
    result = sidecar_call(_shot(), _shot("v2", "00:00:02:00"))
    assert result["success"] is False
    assert result["context"]["outcome"] == "committed_unverified"
    assert result["context"]["host_result"]["readback"]["confirmed"] is False
    assert len(sidecar_env["app"].project.active_sequence.edits) == 1


@pytest.mark.parametrize("failed", [True, False])
def test_sidecar_reports_source_mark_restore_failure(
    sidecar_call, sidecar_env, monkeypatch, failed
):
    seq = sidecar_env["app"].project.active_sequence
    calls = []
    warning = "failed to restore temporary project item marks"

    def reject(*args, **kwargs):
        calls.append(kwargs)
        note = warning if failed else "temporary project item marks were restored"
        raise operations.HostScriptError(f"Insert failed ({note} (private detail))")

    monkeypatch.setattr(seq, "insert_project_item", reject)
    result = sidecar_call(_shot(), _shot("v2", "00:00:02:00"))
    assert not result["success"] and result["context"]["outcome"] == "unknown"
    assert (warning in result["error"]) is failed
    assert "private detail" not in json.dumps(result)
    assert len(calls) == 1


def test_sidecar_does_not_reuse_an_existing_placement(sidecar_call, sidecar_env):
    assert sidecar_call(_shot())["success"]
    assert not sidecar_call(_shot())["success"]
    assert len(sidecar_env["app"].project.active_sequence.edits) == 1


def test_sidecar_lost_acknowledgement_stops_the_batch(sidecar_call, sidecar_env):
    sidecar_env["disconnect"] = True
    result = sidecar_call(_shot(), _shot("v2", "00:00:02:00"))
    assert result["success"] is False and result["context"]["outcome"] == "unknown"
    assert len(sidecar_env["app"].project.active_sequence.edits) == 1


def test_sidecar_video_only_and_caption_only(sidecar_call, sidecar_env):
    sidecar_env["probe"]["audio_stream"] = False
    assert sidecar_call(_shot())["success"]
    sidecar_env["probe"]["available"] = False
    assert sidecar_call(_shot(kind="caption", text="Title"))["success"]


def test_sidecar_uses_interpreted_footage_rate_for_source_checks(
    sidecar_call, sidecar_env, monkeypatch
):
    seq = sidecar_env["app"].project.active_sequence
    seq.timebase = "10584000000"
    sidecar_env["app"].dom = object()
    # 30 fps source conformed to 24 fps in Premiere: 24 encoded frames = 0.8s
    # encoded, 1.0s interpreted.
    sidecar_env["probe"].update(frame_rate=30.0, duration_seconds=0.8)
    monkeypatch.setattr(
        operations,
        "get_media_frame_rate",
        lambda **_kwargs: {"status": "available", "frame_rate": 24.0},
    )
    ok = sidecar_call(_shot(duration_seconds=1.0), frame_rate=24)
    assert ok["success"], ok
    # A 1/24s single frame is valid at interpreted 24 fps (even though it is 1.25 at 30 fps).
    one_frame = sidecar_call(_shot("v2", "00:00:02:00", duration_seconds=1 / 24), frame_rate=24)
    assert one_frame["success"], one_frame
    # Exceeding the interpreted duration (1.0s) is still rejected.
    too_long = sidecar_call(
        _shot("v3", "00:00:03:00", duration_seconds=1.0 + 1 / 24), frame_rate=24
    )
    assert too_long["success"] is False


def test_sidecar_tolerates_microsecond_probe_duration_quantization(sidecar_call, sidecar_env):
    seq = sidecar_env["app"].project.active_sequence
    seq.timebase = "10584000000"
    # Two frames at 24 fps require 0.08333333333333333s; container probes truncate to 0.083333s.
    sidecar_env["probe"].update(frame_rate=24.0, duration_seconds=0.083333)
    ok = sidecar_call(_shot(duration_seconds=2 / 24), frame_rate=24)
    assert ok["success"], ok
    # Three frames clearly exceed the two-frame source and are still rejected.
    too_long = sidecar_call(_shot("v2", "00:00:01:00", duration_seconds=3 / 24), frame_rate=24)
    assert too_long["success"] is False


def test_sidecar_captions_use_native_sequence_clock(sidecar_call, sidecar_env):
    seq = sidecar_env["app"].project.active_sequence
    seq.timebase = "10594584000"
    sidecar_env["probe"]["frame_rate"] = 24000 / 1001
    result = sidecar_call(
        _shot("v1", "01:00:00:00", duration_seconds=1.001),
        _shot("c1", "01:00:00:00", kind="caption", text="Sync", duration_seconds=1.001),
        frame_rate=23.976,
    )
    assert result["success"], result
    placed = {row["entry_id"]: row for row in result["context"]["placed"]}
    assert placed["c1"]["start_seconds"] == placed["v1"]["start_seconds"]
    assert placed["c1"]["start_seconds"] == pytest.approx(3603.6, abs=1e-9)


def test_sidecar_allows_chained_append_tracks_in_one_batch(sidecar_call, sidecar_env):
    seq = sidecar_env["app"].project.active_sequence
    # Start with one video track and one audio track so (1, 1) appends track 1
    # and makes (2, 2) a valid append position for the next entry.
    del seq.video_tracks[1:]
    del seq.audio_tracks[1:]
    orig_insert = seq.insert_project_item

    def append_insert(item, **options):
        while len(seq.video_tracks) <= options["video_track"]:
            seq.video_tracks.append(FakeTrack(len(seq.video_tracks), "video"))
        while len(seq.audio_tracks) <= options["audio_track"]:
            seq.audio_tracks.append(FakeTrack(len(seq.audio_tracks), "audio"))
        return orig_insert(item, **options)

    seq.insert_project_item = append_insert
    result = sidecar_call(
        _shot("v1", "00:00:00:00", video_track=1, audio_track=1),
        _shot("v2", "00:00:01:00", video_track=2, audio_track=2),
    )
    assert result["success"], result
    assert len(seq.video_tracks) == 3 and len(seq.audio_tracks) == 3


def test_sidecar_places_clips_and_captions_with_timecode_and_source_checks(sidecar_env):
    env = sidecar_env
    manifest = _json(
        env["tmp"] / "manifest.json",
        _manifest(
            [
                {
                    "asset_id": "shot-1",
                    "source_path": str(env["media"]),
                    "expected_sha256": env["digest"],
                }
            ]
        ),
    )
    operations.import_media_manifest(manifest_path=str(manifest), app_factory=env["factory"])
    sidecar = _json(
        env["tmp"] / "sidecar.json",
        _sidecar(
            [
                {
                    "entry_id": "e1",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "expected_sha256": env["digest"],
                    "start_timecode": "00:00:02:12",
                    "duration_seconds": 1.0,
                    "video_track": 1,
                    "audio_track": 2,
                },
                {
                    "entry_id": "e2",
                    "kind": "caption",
                    "asset_id": "shot-1",
                    "expected_sha256": env["digest"],
                    "start_timecode": "00:00:01:00",
                    "duration_seconds": 2.0,
                    "text": "Chapter 1",
                },
            ],
            frame_rate=24,
        ),
    )
    result = operations.build_timeline_from_sidecar(
        manifest_path=str(manifest),
        sidecar_path=str(sidecar),
        frame_rate=24,
        expected_project_guid=env["app"].project.guid,
        expected_project_path=str(env["project_file"]),
        app_factory=env["factory"],
    )
    assert result["clip_count"] == 1
    assert result["caption_count"] == 1
    # Entries are applied in ascending start_seconds order to honour ripple inserts.
    assert result["placed"][0]["entry_id"] == "e2"
    assert result["placed"][0]["start_seconds"] == pytest.approx(1.0)
    assert result["placed"][0]["marker"]["name"] == "Chapter 1"
    assert result["placed"][0]["marker"]["marker_type"] == "Caption"
    assert result["placed"][1]["entry_id"] == "e1"
    assert result["placed"][1]["start_seconds"] == pytest.approx(2.5)
    assert result["placed"][1]["video_track"] == 1

    bad_rate = _json(env["tmp"] / "bad-rate.json", _sidecar([], frame_rate=30))
    with pytest.raises(operations.PremiereOperationError, match="does not match declared"):
        operations.build_timeline_from_sidecar(
            manifest_path=str(manifest),
            sidecar_path=str(bad_rate),
            frame_rate=24,
            app_factory=env["factory"],
        )
    over_frames = _json(
        env["tmp"] / "bad-timecode.json",
        _sidecar(
            [
                {
                    "entry_id": "bad",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:24",
                    "duration_seconds": 1.0,
                }
            ]
        ),
    )
    with pytest.raises(operations.PremiereOperationError, match="frame number"):
        operations.build_timeline_from_sidecar(
            manifest_path=str(manifest),
            sidecar_path=str(over_frames),
            frame_rate=24,
            app_factory=env["factory"],
        )
    bad_identity = _json(
        env["tmp"] / "bad-identity.json",
        _sidecar(
            [
                {
                    "entry_id": "bad-id",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "expected_sha256": "F" * 64,
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 1.0,
                }
            ]
        ),
    )
    with pytest.raises(operations.PremiereOperationError, match="source identity mismatch"):
        operations.build_timeline_from_sidecar(
            manifest_path=str(manifest),
            sidecar_path=str(bad_identity),
            frame_rate=24,
            app_factory=env["factory"],
        )


def test_workflow_validation_rejects_duplicates_and_unknown_fields():
    with pytest.raises(workflow.WorkflowValidationError, match="duplicate asset_id"):
        workflow.validate_media_manifest(
            _manifest(
                [
                    {"asset_id": "a", "source_path": "/a.mp4"},
                    {"asset_id": "a", "source_path": "/b.mp4"},
                ]
            )
        )
    with pytest.raises(workflow.WorkflowValidationError, match="duplicate source_path"):
        workflow.validate_media_manifest(
            _manifest(
                [
                    {"asset_id": "a", "source_path": "/a.mp4"},
                    {"asset_id": "b", "source_path": "/a.mp4"},
                ]
            )
        )
    with pytest.raises(workflow.WorkflowValidationError, match="duplicate entry_id"):
        workflow.validate_timeline_sidecar(
            _sidecar(
                [
                    {
                        "entry_id": "e",
                        "kind": "caption",
                        "asset_id": "a",
                        "start_timecode": "00:00:00:00",
                        "duration_seconds": 1.0,
                        "text": "One",
                    },
                    {
                        "entry_id": "e",
                        "kind": "caption",
                        "asset_id": "a",
                        "start_timecode": "00:00:00:01",
                        "duration_seconds": 1.0,
                        "text": "Two",
                    },
                ]
            ),
            24,
        )


def test_verify_export_probes_duration_and_streams(workflow_env, monkeypatch):
    env = workflow_env
    rendered = env["tmp"] / "render.mp4"
    rendered.write_bytes(b"rendered-bytes")
    probe = {
        "available": True,
        "backend": "test",
        "duration_seconds": 12.5,
        "width": 1920,
        "height": 1080,
        "frame_rate": 24.0,
        "video_stream": True,
        "audio_stream": True,
    }
    monkeypatch.setattr(workflow, "probe_render", lambda *_args, **_kwargs: probe)
    result = operations.verify_export(
        output_path=str(rendered), expected_duration_seconds=12.5, tolerance_seconds=0.1
    )
    assert result["duration_verified"] is True
    assert result["audio_verified"] is True
    assert result["file"]["sha256"] == hashlib.sha256(b"rendered-bytes").hexdigest().upper()

    with pytest.raises(operations.PremiereOperationError, match="does not match expected"):
        operations.verify_export(output_path=str(rendered), expected_duration_seconds=20.0)
    probe["audio_stream"] = False
    with pytest.raises(operations.PremiereOperationError, match="no audio stream"):
        operations.verify_export(output_path=str(rendered), expected_duration_seconds=12.5)
    assert (
        operations.verify_export(
            output_path=str(rendered),
            expected_duration_seconds=12.5,
            allow_missing_audio=True,
        )["audio_verified"]
        is False
    )
    probe["available"] = False
    probe["reason"] = "no backend"
    with pytest.raises(operations.PremiereOperationError, match="could not be probed"):
        operations.verify_export(output_path=str(rendered), expected_duration_seconds=12.5)


def test_probe_render_reports_unavailable_with_invalid_probe(workflow_env, monkeypatch):
    env = workflow_env
    rendered = env["tmp"] / "probe.mp4"
    rendered.write_bytes(b"video")
    result = workflow.probe_render(rendered, probe_command=["nonexistent-ffprobe-binary"])
    assert isinstance(result["available"], bool)
    if not result["available"]:
        assert result["reason"]


def test_prepare_ae_handoff_verifies_provenance_and_return_linkage(workflow_env):
    env = workflow_env
    handoff = _json(
        env["tmp"] / "handoff.json",
        _handoff(
            {"path": str(env["project_file"]), "sha256": env["project_digest"]},
            [
                {
                    "asset_id": "title-bg",
                    "source_path": str(env["media"]),
                    "sha256": env["digest"],
                    "role": "title-card",
                }
            ],
            [
                {
                    "asset_id": "title-bg",
                    "title": "Opening Title",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 4.0,
                    "return_to_premiere": True,
                }
            ],
        ),
    )
    output = env["tmp"] / "ae-handoff.json"
    result = operations.prepare_ae_handoff(
        handoff_path=str(handoff),
        output_path=str(output),
        expected_project_guid=env["app"].project.guid,
        expected_project_path=str(env["project_file"]),
        app_factory=env["factory"],
    )
    assert result["prepared"] is True
    bundle = result["handoff"]
    assert bundle["handoff_contract"] == workflow.HANDOFF_CONTRACT_VERSION
    assert bundle["return_to_premiere"]["project_guid"] == env["app"].project.guid
    assert bundle["return_to_premiere"]["sequence_name"] == "Main"
    assert bundle["deliverables"][0]["return_to_premiere"] is True
    assert (
        json.loads(output.read_text(encoding="utf-8"))["project"]["sha256"] == env["project_digest"]
    )

    bad = _json(
        env["tmp"] / "bad-handoff.json",
        _handoff(
            {"path": str(env["project_file"]), "sha256": "0" * 64},
            [
                {
                    "asset_id": "title-bg",
                    "source_path": str(env["media"]),
                    "sha256": env["digest"],
                    "role": "title-card",
                }
            ],
            [
                {
                    "asset_id": "title-bg",
                    "title": "Opening Title",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 4.0,
                    "return_to_premiere": True,
                }
            ],
        ),
    )
    with pytest.raises(operations.PremiereOperationError, match="SHA-256"):
        operations.prepare_ae_handoff(
            handoff_path=str(bad),
            output_path=str(env["tmp"] / "other.json"),
            app_factory=env["factory"],
        )


def test_configured_sequence_dom_path_checks_guid_methods_and_applies_transaction(
    workflow_env, monkeypatch
):
    """The real UXP SequenceSettings transaction is exercised when the bridge offers it."""
    from adobe.core.dom import DomObject

    env = workflow_env
    calls = []

    class FakeDomObject(DomObject):
        def __init__(self, name, *, get_map=None, call_map=None):
            self.name = name
            self.get_map = get_map or {}
            self.call_map = call_map or {}
            self.released = False
            self.type_name = None
            self.reference = name

        def get(self, member):
            calls.append(("get", self.name, member))
            return self.get_map.get(member)

        def call(self, member, *args, **kwargs):
            calls.append(("call", self.name, member, args, kwargs))
            value = self.call_map.get(member)
            return value(*args, **kwargs) if callable(value) else value

    state = {"width": 1920, "height": 1080, "frame_rate": 24.0, "audio_channels": 2}

    def setter_for(field):
        def _set(value, **_kwargs):
            state[field] = value
            return True

        return _set

    def getter_for(field):
        def _get(**_kwargs):
            return state[field]

        return _get

    settings = FakeDomObject(
        "settings",
        get_map={
            "setVideoFrameWidth": FakeDomObject("setVideoFrameWidth"),
            "setVideoFrameHeight": FakeDomObject("setVideoFrameHeight"),
            "setVideoFrameRate": FakeDomObject("setVideoFrameRate"),
            "setAudioChannelCount": FakeDomObject("setAudioChannelCount"),
            "getVideoFrameWidth": FakeDomObject("getVideoFrameWidth"),
            "getVideoFrameHeight": FakeDomObject("getVideoFrameHeight"),
            "getVideoFrameRate": FakeDomObject("getVideoFrameRate"),
            "getAudioChannelCount": FakeDomObject("getAudioChannelCount"),
        },
        call_map={
            "setVideoFrameWidth": setter_for("width"),
            "setVideoFrameHeight": setter_for("height"),
            "setVideoFrameRate": setter_for("frame_rate"),
            "setAudioChannelCount": setter_for("audio_channels"),
            "getVideoFrameWidth": getter_for("width"),
            "getVideoFrameHeight": getter_for("height"),
            "getVideoFrameRate": getter_for("frame_rate"),
            "getAudioChannelCount": getter_for("audio_channels"),
        },
    )
    action = FakeDomObject("action")
    stale_state = {"width": 1280, "height": 1080, "frame_rate": 24.0, "audio_channels": 2}
    readback_settings = FakeDomObject(
        "stale-settings",
        get_map={
            "getVideoFrameWidth": FakeDomObject("getVideoFrameWidth"),
            "getVideoFrameHeight": FakeDomObject("getVideoFrameHeight"),
            "getVideoFrameRate": FakeDomObject("getVideoFrameRate"),
            "getAudioChannelCount": FakeDomObject("getAudioChannelCount"),
        },
        call_map={
            "getVideoFrameWidth": lambda: stale_state["width"],
            "getVideoFrameHeight": lambda: stale_state["height"],
            "getVideoFrameRate": lambda: stale_state["frame_rate"],
            "getAudioChannelCount": lambda: stale_state["audio_channels"],
        },
    )
    readback_enabled = {"value": False}
    dom_sequence = FakeDomObject(
        "sequence",
        call_map={
            "getSettings": lambda: readback_settings if readback_enabled["value"] else settings,
            "createSetSettingsAction": lambda _s: (
                action if state["width"] == 1920 and state["frame_rate"] == 23.976 else None
            ),
        },
    )
    project_class = FakeDomObject(
        "Project",
        call_map={"getActiveProject": lambda: FakeDomObject("project", get_map={"guid": "GUID-1"})},
    )
    sequence_class = FakeDomObject("Sequence", call_map={"fromId": lambda _id: dom_sequence})
    module = FakeDomObject("module", get_map={"Project": project_class, "Sequence": sequence_class})
    app_root = FakeDomObject(
        "app",
        get_map={"executeCommand": FakeDomObject("executeCommand")},
        call_map={"executeCommand": lambda _action, **_kw: True},
    )

    class FakeDom:
        def root(self, name):
            calls.append(("root", name))
            return module if name == "module" else app_root

        def release(self, reference):
            reference.released = True

    required = []
    env["app"].require_method = lambda ns, method: required.append((ns, method))
    env["app"].dom = FakeDom()
    # DomObject is imported lazily inside _set_sequence_settings.
    import adobe.core.dom as adobe_dom

    monkeypatch.setattr(adobe_dom, "DomObject", FakeDomObject)

    created = operations.create_configured_sequence(
        name="Master",
        width=1920,
        height=1080,
        frame_rate=23.976,
        audio_channels=6,
        expected_project_guid="guid-1",
        app_factory=env["factory"],
    )
    assert created["settings"]["applied"] is True
    assert created["settings"]["source"] == "dom.sequence.createSetSettingsAction"
    assert created["settings"]["readback"] == {
        "width": 1920,
        "height": 1080,
        "frame_rate": 23.976,
        "audio_channels": 6,
    }
    assert ("dom", "set") in required
    assert ("get", "settings", "getVideoFrameWidth") in calls
    setter_call = ("call", "settings", "setVideoFrameRate", (23.976,), {"mutating": True})
    assert setter_call in calls
    action_call = ("call", "sequence", "createSetSettingsAction", (settings,), {})
    execute_call = ("call", "app", "executeCommand", (action,), {"mutating": True})
    assert action_call in calls and execute_call in calls
    assert calls.index(setter_call) < calls.index(action_call) < calls.index(execute_call)
    assert ("call", "settings", "getVideoFrameWidth", (), {}) in calls
    assert settings.released is True

    # A readback mismatch must not be reported as applied.
    readback_enabled["value"] = True
    mismatched_readback = operations.create_configured_sequence(
        name="MismatchReadback",
        width=1920,
        height=1080,
        frame_rate=23.976,
        audio_channels=6,
        app_factory=env["factory"],
    )
    assert mismatched_readback["settings"]["applied"] is False
    assert "readback_mismatch" in mismatched_readback["settings"]["reason"]

    # A project switch between acquisition and the DOM write must refuse the write.
    calls.clear()
    readback_enabled["value"] = False
    project_class.call_map["getActiveProject"] = lambda: FakeDomObject(
        "project", get_map={"guid": "OTHER-GUID"}
    )
    mismatched = operations.create_configured_sequence(
        name="Mismatch",
        width=1920,
        height=1080,
        frame_rate=24,
        app_factory=env["factory"],
    )
    assert mismatched["settings"] == {"applied": False, "reason": "project_changed_during_read"}
    assert not any(item[0] == "call" and item[2] == "createSetSettingsAction" for item in calls)


def test_drop_frame_timecode_is_rejected():
    with pytest.raises(workflow.WorkflowValidationError, match="drop-frame"):
        workflow.timecode_to_seconds("00:00:10;00", 29.97, "start_timecode")
    assert workflow.timecode_to_seconds("00:00:02:12", 24, "start_timecode") == pytest.approx(2.5)


def test_validate_handoff_checks_asset_ids_and_timecodes():
    asset = {
        "asset_id": "title",
        "source_path": "title.png",
        "sha256": "A" * 64,
        "role": "title-card",
    }
    base = _handoff(
        {"path": "active.prproj", "sha256": "B" * 64},
        [asset],
        [
            {
                "asset_id": "title",
                "title": "Opening",
                "start_timecode": "00:00:01:00",
                "duration_seconds": 3.0,
                "return_to_premiere": True,
            }
        ],
        sequence={"name": "Main", "frame_rate": 24, "width": 1920, "height": 1080},
    )
    valid = workflow.validate_handoff(base)
    assert valid["deliverables"][0]["start_seconds"] == pytest.approx(1.0)

    dup = dict(base, assets=[asset, dict(asset)])
    with pytest.raises(workflow.WorkflowValidationError, match="duplicate handoff asset_id"):
        workflow.validate_handoff(dup)

    unknown = dict(base, deliverables=[dict(base["deliverables"][0], asset_id="unknown")])
    with pytest.raises(workflow.WorkflowValidationError, match="not declared in assets"):
        workflow.validate_handoff(unknown)

    bad_tc = dict(base, deliverables=[dict(base["deliverables"][0], start_timecode="00:00:00:24")])
    with pytest.raises(workflow.WorkflowValidationError, match="frame number"):
        workflow.validate_handoff(bad_tc)

    drop_tc = dict(base, deliverables=[dict(base["deliverables"][0], start_timecode="00:00:10;00")])
    with pytest.raises(workflow.WorkflowValidationError, match="drop-frame"):
        workflow.validate_handoff(drop_tc)


def test_prepare_ae_handoff_wraps_disk_read_errors(workflow_env):
    env = workflow_env
    handoff = _json(
        env["tmp"] / "handoff.json",
        _handoff(
            {"path": str(env["project_file"]), "sha256": env["project_digest"]},
            [
                {
                    "asset_id": "title-bg",
                    "source_path": str(env["media"]),
                    "sha256": env["digest"],
                    "role": "title-card",
                }
            ],
            [
                {
                    "asset_id": "title-bg",
                    "title": "Opening Title",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 4.0,
                    "return_to_premiere": True,
                }
            ],
        ),
    )
    env["project_file"].unlink()
    with pytest.raises(operations.PremiereOperationError, match="cannot be read from disk"):
        operations.prepare_ae_handoff(
            handoff_path=str(handoff),
            output_path=str(env["tmp"] / "out.json"),
            app_factory=env["factory"],
        )


def test_timecode_to_seconds_uses_frame_count_for_fractional_frame_rate():
    rate = 24000 / 1001
    assert workflow.timecode_to_seconds("00:10:00:00", rate, "start_timecode") == pytest.approx(
        600.6
    )
    assert workflow.timecode_to_seconds("00:00:01:00", rate, "start_timecode") == pytest.approx(
        1.001
    )
    with pytest.raises(workflow.WorkflowValidationError, match="frame number"):
        workflow.timecode_to_seconds("00:00:00:24", rate, "start_timecode")


def test_sidecar_preflights_all_entries_before_writing_and_rejects_overlaps(workflow_env):
    env = workflow_env
    manifest = _json(
        env["tmp"] / "manifest.json",
        _manifest(
            [
                {
                    "asset_id": "shot-1",
                    "source_path": str(env["media"]),
                    "expected_sha256": env["digest"],
                }
            ]
        ),
    )
    operations.import_media_manifest(manifest_path=str(manifest), app_factory=env["factory"])
    bad_identity = _json(
        env["tmp"] / "bad-identity.json",
        _sidecar(
            [
                {
                    "entry_id": "first",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 1.0,
                },
                {
                    "entry_id": "second",
                    "kind": "clip",
                    "asset_id": "unknown-asset",
                    "start_timecode": "00:00:01:00",
                    "duration_seconds": 1.0,
                },
            ]
        ),
    )
    with pytest.raises(operations.PremiereOperationError, match="unknown asset"):
        operations.build_timeline_from_sidecar(
            manifest_path=str(manifest),
            sidecar_path=str(bad_identity),
            frame_rate=24,
            app_factory=env["factory"],
        )
    assert env["app"].project.active_sequence.edits == []

    overlap = _json(
        env["tmp"] / "overlap.json",
        _sidecar(
            [
                {
                    "entry_id": "first",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 1.0,
                },
                {
                    "entry_id": "second",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:12",
                    "duration_seconds": 1.0,
                },
            ]
        ),
    )
    with pytest.raises(operations.PremiereOperationError, match="overlapping sidecar clips"):
        operations.build_timeline_from_sidecar(
            manifest_path=str(manifest),
            sidecar_path=str(overlap),
            frame_rate=24,
            app_factory=env["factory"],
        )
    assert env["app"].project.active_sequence.edits == []


def test_sidecar_clip_duration_is_required_and_single_track_conflicts_rejected(workflow_env):
    env = workflow_env
    manifest = _json(
        env["tmp"] / "manifest.json",
        _manifest(
            [
                {
                    "asset_id": "shot-1",
                    "source_path": str(env["media"]),
                    "expected_sha256": env["digest"],
                }
            ]
        ),
    )
    operations.import_media_manifest(manifest_path=str(manifest), app_factory=env["factory"])

    missing_duration = _json(
        env["tmp"] / "missing-duration.json",
        _sidecar(
            [
                {
                    "entry_id": "e1",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:00",
                }
            ]
        ),
    )
    with pytest.raises(operations.PremiereOperationError, match="duration_seconds"):
        operations.build_timeline_from_sidecar(
            manifest_path=str(manifest),
            sidecar_path=str(missing_duration),
            frame_rate=24,
            app_factory=env["factory"],
        )

    shared_video_track = _json(
        env["tmp"] / "shared-video.json",
        _sidecar(
            [
                {
                    "entry_id": "e1",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 2.0,
                    "video_track": 0,
                    "audio_track": 0,
                },
                {
                    "entry_id": "e2",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:01:00",
                    "duration_seconds": 2.0,
                    "video_track": 0,
                    "audio_track": 1,
                },
            ]
        ),
    )
    with pytest.raises(
        operations.PremiereOperationError, match="overlapping sidecar clips on video_track 0"
    ):
        operations.build_timeline_from_sidecar(
            manifest_path=str(manifest),
            sidecar_path=str(shared_video_track),
            frame_rate=24,
            app_factory=env["factory"],
        )
    assert env["app"].project.active_sequence.edits == []


def test_adjacent_clips_are_allowed_and_duplicate_starts_rejected(sidecar_env):
    env = sidecar_env
    manifest = _json(
        env["tmp"] / "manifest.json",
        _manifest(
            [
                {
                    "asset_id": "shot-1",
                    "source_path": str(env["media"]),
                    "expected_sha256": env["digest"],
                }
            ]
        ),
    )
    operations.import_media_manifest(manifest_path=str(manifest), app_factory=env["factory"])
    adjacent = _json(
        env["tmp"] / "adjacent.json",
        _sidecar(
            [
                {
                    "entry_id": "first",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 2.0,
                },
                {
                    "entry_id": "second",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:02:00",
                    "duration_seconds": 2.0,
                },
            ]
        ),
    )
    result = operations.build_timeline_from_sidecar(
        manifest_path=str(manifest),
        sidecar_path=str(adjacent),
        frame_rate=24,
        app_factory=env["factory"],
    )
    assert result["clip_count"] == 2
    assert [item["entry_id"] for item in result["placed"]] == ["first", "second"]

    duplicate_start = _json(
        env["tmp"] / "duplicate-start.json",
        _sidecar(
            [
                {
                    "entry_id": "first",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 2.0,
                },
                {
                    "entry_id": "second",
                    "kind": "clip",
                    "asset_id": "shot-1",
                    "start_timecode": "00:00:00:00",
                    "duration_seconds": 2.0,
                },
            ]
        ),
    )
    before = len(env["app"].project.active_sequence.edits)
    with pytest.raises(operations.PremiereOperationError, match="overlapping sidecar clips"):
        operations.build_timeline_from_sidecar(
            manifest_path=str(manifest),
            sidecar_path=str(duplicate_start),
            frame_rate=24,
            app_factory=env["factory"],
        )
    assert len(env["app"].project.active_sequence.edits) == before
