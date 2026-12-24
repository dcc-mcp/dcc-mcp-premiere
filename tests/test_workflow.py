import hashlib
import json

import pytest

from dcc_mcp_premiere import operations, workflow
from tests.test_operations import FakeApp, FakeItem, FakeProject, FakeSequence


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
    result = operations.import_media_manifest(manifest_path=str(relink), app_factory=env["factory"])
    assert result["relinked_count"] == 1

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


def test_sidecar_places_clips_and_captions_with_timecode_and_source_checks(workflow_env):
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
    assert result["placed"][0]["start_seconds"] == pytest.approx(2.5)
    assert result["placed"][0]["video_track"] == 1
    assert result["placed"][1]["start_seconds"] == pytest.approx(1.0)
    assert result["placed"][1]["marker"]["name"] == "Chapter 1"
    assert result["placed"][1]["marker"]["marker_type"] == "Caption"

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
