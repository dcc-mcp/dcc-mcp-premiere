import os
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
from adobe.core.errors import (
    BrokerConnectionError,
    CapabilityError,
    HostScriptError,
    MethodNotFoundError,
)

from dcc_mcp_premiere import operations


class FakeItem:
    def __init__(
        self,
        identifier,
        name,
        *,
        item_type="CLIP",
        is_bin=False,
        media_path=None,
        children=None,
        parent_id=None,
    ):
        self.id = identifier
        self.name = name
        self.item_type = item_type
        self.path = None
        self.media_path = media_path
        self.tree_path = f"/Root/{name}"
        self.parent_id = parent_id
        self.children = list(children or [])
        self.is_bin = is_bin
        self.is_clip = not is_bin
        self.is_sequence = False
        self.can_proxy = True
        self.has_proxy = False
        self.is_offline = False
        self.duration = 1.0
        self.typename = "ProjectItem"

    @property
    def child_count(self):
        return len(self.children)

    def create_bin(self, name, **_kwargs):
        created = FakeItem(
            f"bin-{len(self.children) + 1}",
            name,
            item_type="BIN",
            is_bin=True,
            parent_id=self.id,
        )
        self.children.append(created)
        return created


class FakeClip:
    def __init__(self, item):
        self.id = "clip-1"
        self.name = item.name
        self.project_item_id = item.id
        self.media_path = item.media_path
        self.start = 0.0
        self.end = 1.0
        self.in_point = 0.0
        self.out_point = 1.0
        self.duration = 1.0
        self.is_enabled = True
        self.is_selected = True
        self.typename = "TrackItem"


class FakeTrack:
    def __init__(self, index, media_type, clips=None):
        self.id = f"{media_type}-{index}"
        self.name = f"{media_type.title()} {index + 1}"
        self.index = index
        self.media_type = media_type
        self.is_locked = False
        self.is_muted = False
        self.is_targeted = True
        self.clips = list(clips or [])
        self.typename = "Track"


def fake_marker(identifier="marker-1", name="Review"):
    return SimpleNamespace(
        id=identifier,
        name=name,
        comments="",
        start=0.0,
        end=1.0,
        duration=1.0,
        marker_type="Comment",
        typename="Marker",
    )


def fake_job(path, *, status="queued"):
    return SimpleNamespace(
        id="job-1",
        job_id="job-1",
        status=status,
        output_path=str(path),
        preset_path=None,
        source_id="seq-1",
        source_name="Main",
        export_type="QUEUE_TO_AME",
        remove_on_completion=True,
        started=True,
        typename="ExportJob",
    )


class FakeSequence:
    def __init__(self, identifier="seq-1", name="Main"):
        self.id = identifier
        self.sequence_id = identifier
        self.name = name
        self.duration = 10.0
        self.timebase = 1 / 24
        self.typename = "Sequence"
        self.video_tracks = [FakeTrack(0, "video")]
        self.audio_tracks = [FakeTrack(0, "audio")]
        self.markers = [fake_marker()]
        self.selected_clips = []
        self.edits = []

    def insert_project_item(self, item, **kwargs):
        clip = FakeClip(item)
        self.video_tracks[0].clips.append(clip)
        self.selected_clips = [clip]
        self.edits.append(("insert", item.id, kwargs))
        return {"inserted": True}

    def overwrite_project_item(self, item, **kwargs):
        self.edits.append(("overwrite", item.id, kwargs))
        return {"overwritten": True}

    def create_marker(self, name, *, start, comments, duration, marker_type, **_kwargs):
        marker = fake_marker(f"marker-{len(self.markers) + 1}", name)
        marker.start = start
        marker.comments = comments
        marker.duration = duration
        marker.marker_type = marker_type
        self.markers.append(marker)
        return marker

    def export(self, path, **_kwargs):
        return fake_job(path)

    def export_frame(self, path, **_kwargs):
        Path(path).write_bytes(b"fake-png")
        return fake_job(path, status="completed")


class FakeProject:
    def __init__(self, root, sequence, path=None):
        self.id = "project-1"
        self.guid = "guid-1"
        self.name = "Demo"
        self.path = str(path) if path else None
        self.root_item = root
        self.sequences = [sequence]
        self.active_sequence = sequence
        self.selected_items = list(root.children[:1])

    @property
    def item_count(self):
        return len(self.root_item.children)

    def save(self, **_kwargs):
        if self.path:
            Path(self.path).write_bytes(b"fake-project")
        return self

    def save_as(self, path, **_kwargs):
        Path(path).write_bytes(b"fake-project-copy")
        self.path = path
        return self

    def create_sequence(self, name, **_kwargs):
        created = FakeSequence(f"seq-{len(self.sequences) + 1}", name)
        self.sequences.append(created)
        self.active_sequence = created
        return created

    def import_files(self, paths, *, target_bin, **_kwargs):
        imported = []
        for path in paths:
            item = FakeItem(
                f"item-{len(target_bin.children) + 1}", Path(path).name, media_path=path
            )
            target_bin.children.append(item)
            imported.append(item)
        return imported


class FakeApp:
    def __init__(self, project):
        self.version = "25.6.0"
        self.project = project
        self.encoder = SimpleNamespace(
            is_ame_installed=True,
            presets=[
                SimpleNamespace(
                    name="H.264",
                    path="/presets/h264.epr",
                    format="H.264",
                    extension="mp4",
                    typename="EncoderPreset",
                )
            ],
            get_export_file_extension=lambda _sequence, _preset: "mp4",
        )

    @property
    def active_sequence(self):
        return self.project.active_sequence


@pytest.fixture
def facade(tmp_path):
    item = FakeItem("item-1", "shot.mp4", media_path=str(tmp_path / "shot.mp4"))
    root = FakeItem("root", "Root", item_type="ROOT", is_bin=True, children=[item])
    sequence = FakeSequence()
    project = FakeProject(root, sequence, tmp_path / "active.prproj")
    app = FakeApp(project)
    return app, lambda: app


@pytest.mark.parametrize(
    ("mode", "timebase", "per_frame", "options"),
    [
        ("insert", "10584000000", 10584000000, {"source_in": 0, "source_out": 1.25}),
        ("overwrite", "30000/1001", 8475667200, {"source_in": 0.5, "scale_to_frame_size": True}),
        ("insert", 1 / 24, 10584000000, {"scale_to_frame_size": True}),
        ("overwrite", 25, 10160640000, {"source_out": 1.25}),
    ],
)
def test_edit_options_forward_to_sdk_and_verify_placement(
    facade, monkeypatch, mode, timebase, per_frame, options
):
    app, factory = facade
    seq = app.project.active_sequence
    seq.timebase = timebase
    calls = []
    ticks_per_second = 254016000000
    requested = 0.049

    # 0.049 s is one frame at every tested rate, but at different exact ticks.
    def edit(item, **kwargs):
        calls.append(kwargs)
        clip = FakeClip(item)
        clip.start = {"ticks": str(per_frame)}
        clip.in_point, clip.out_point = (
            options.get("source_in", 0.0),
            options.get("source_out", 1.5),
        )
        clip.end = {
            "ticks": str(per_frame + round((clip.out_point - clip.in_point) * ticks_per_second))
        }
        seq.audio_tracks[0].clips.append(clip)
        return {
            "edited": True,
            "transactionsCommitted": 2,
            "marksRestored": "source_in" in options or "source_out" in options,
        }

    monkeypatch.setattr(seq, mode + "_project_item", edit)
    result = getattr(operations, mode + "_project_item")(
        project_item="item-1", time=requested, app_factory=factory, **options
    )
    assert len(calls) == 1 and calls[0]["time"] == {"ticks": str(per_frame)}
    assert ("limit_shift" in calls[0]) == (mode == "insert")
    assert all(calls[0][key] == value for key, value in options.items())
    assert result["host_result"]["transactionsCommitted"] == 2
    assert result["placement_ticks"] == str(per_frame)
    assert result["readback"]["confirmed"] is True
    assert result["readback"]["clips"][0]["media_type"] == "audio"


@pytest.mark.parametrize(
    "change", ["wrong_range", "missing", "duplicate", "wrong_item", "no_end", "different_span"]
)
def test_edit_does_not_confirm_an_unverified_range(facade, monkeypatch, change):
    app, factory = facade
    seq = app.project.active_sequence

    def edit(item, **_):
        clip = FakeClip(item)
        clip.in_point, clip.out_point = (2, 3) if change == "wrong_range" else (1, 2)
        if change == "no_end":
            clip.end = None
        if change == "different_span":
            clip.end = 2
        if change == "wrong_item":
            clip.project_item_id = "other-item"
        seq.video_tracks[0].clips = (
            [] if change == "missing" else [clip] * (2 if change == "duplicate" else 1)
        )
        return {
            "edited": True,
            "transactionsCommitted": 2,
            "marksRestored": True,
            "sourceIn": 1,
            "sourceOut": 2,
        }

    monkeypatch.setattr(seq, "overwrite_project_item", edit)
    result = operations.overwrite_project_item(
        project_item="item-1", source_in=1, source_out=2, app_factory=factory
    )
    assert result["host_result"]["edited"] is True
    assert result["readback"]["confirmed"] is False
    assert "Inspect" in result["readback"]["warning"]


@pytest.mark.parametrize(
    "options",
    [
        {"source_in": -1},
        {"source_out": float("nan")},
        {"source_in": True},
        {"source_in": 2, "source_out": 1},
        {"source_in": 2, "source_out": 2},
        {"scale_to_frame_size": 1},
        {"source_out": 1, "expected_project_guid": "wrong"},
    ],
)
def test_invalid_placement_options_never_write(facade, options):
    app, factory = facade
    with pytest.raises(operations.PremiereOperationError):
        operations.insert_project_item(project_item="item-1", app_factory=factory, **options)
    assert not app.project.active_sequence.edits


@pytest.mark.parametrize("mode", ["insert", "overwrite"])
@pytest.mark.parametrize(("field", "next_index"), [("video_track", 2), ("audio_track", 1)])
@pytest.mark.parametrize("options", [{}, {"source_out": 1}])
def test_placement_scripts_accept_only_existing_or_next_track(
    facade, monkeypatch, mode, field, next_index, options
):
    app, _ = facade
    seq = app.project.active_sequence
    seq.video_tracks.append(FakeTrack(1, "video"))
    monkeypatch.setattr(operations, "_app", lambda _: app)
    scripts = Path(operations.__file__).parent / "skills" / "premiere-project" / "scripts"
    main = runpy.run_path(str(scripts / f"{mode}_project_item.py"))["main"]

    rejected = main(project_item="item-1", **{field: next_index + 1}, **options)
    assert rejected["success"] is False and field in rejected["error"]
    assert seq.edits == []

    for index in (next_index - 1, next_index):
        accepted = main(project_item="item-1", **{field: index}, **options)
        assert accepted["success"] is True
    assert [kwargs[field] for _, _, kwargs in seq.edits] == [next_index - 1, next_index]


def test_plain_edit_stays_compatible_without_sequence_timebase(facade):
    app, factory = facade
    seq = app.project.active_sequence
    seq.timebase = None
    with pytest.raises(operations.PremiereOperationError, match="timebase"):
        operations.insert_project_item(project_item="item-1", source_in=0, app_factory=factory)
    result = operations.insert_project_item(project_item="item-1", time=0.049, app_factory=factory)
    assert len(seq.edits) == 1
    assert seq.edits[0][2]["time"] == 0.049 and "source_in" not in seq.edits[0][2]
    assert "readback" not in result


@pytest.mark.parametrize(
    ("case", "confirmed"),
    [
        ("unchanged_audio_only", False),
        ("conflicting_new_av", False),
        ("new_audio_only", True),
        ("new_video_only", True),
        ("matching_new_av", True),
    ],
)
def test_only_changed_target_slots_can_confirm_a_range(facade, monkeypatch, case, confirmed):
    app, factory = facade
    seq = app.project.active_sequence
    source = app.project.root_item.children[0]
    if case == "unchanged_audio_only":
        seq.audio_tracks[0].clips = [FakeClip(source)]

    def edit(item, **_):
        if case in ("matching_new_av", "conflicting_new_av", "new_video_only"):
            seq.video_tracks[0].clips = [FakeClip(item)]
        if case in ("matching_new_av", "conflicting_new_av", "new_audio_only"):
            audio = FakeClip(item)
            if case == "conflicting_new_av":
                audio.out_point = audio.end = 3
            seq.audio_tracks[0].clips = [audio]
        return {"edited": True, "transactionsCommitted": 2}

    monkeypatch.setattr(seq, "insert_project_item", edit)
    result = operations.insert_project_item(project_item="item-1", source_in=0, app_factory=factory)
    assert result["host_result"]["edited"] is True
    assert result["readback"]["confirmed"] is confirmed


@pytest.mark.parametrize("failure", ["before", "after", "no_ack"])
def test_readback_failure_preserves_host_response(facade, monkeypatch, failure):
    app, factory = facade
    seq = app.project.active_sequence

    class OfflineTrack:
        index = 0

        @property
        def clips(self):
            raise ConnectionError("readback disconnected")

    if failure == "before":
        seq.video_tracks = [OfflineTrack()]
    host_result = {} if failure == "no_ack" else {"edited": True, "transactionsCommitted": 2}

    def edit(_item, **_kwargs):
        if failure == "after":
            seq.video_tracks = [OfflineTrack()]
        return host_result

    monkeypatch.setattr(seq, "insert_project_item", edit)
    result = operations.insert_project_item(project_item="item-1", source_in=0, app_factory=factory)
    assert result["host_result"] == host_result
    assert result["readback"]["confirmed"] is False
    assert ("acknowledge" if failure == "no_ack" else "disconnected") in result["readback"][
        "warning"
    ]


def test_partial_prep_failure_is_not_retried_or_relabelled(facade, monkeypatch):
    app, factory = facade
    calls = []

    def failed(_item, **_kwargs):
        calls.append(1)
        raise HostScriptError("scaleToFrameSize was already committed in the first transaction")

    monkeypatch.setattr(app.project.active_sequence, "insert_project_item", failed)
    with pytest.raises(HostScriptError, match="already committed"):
        operations.insert_project_item(
            project_item="item-1", scale_to_frame_size=True, app_factory=factory
        )
    assert calls == [1]


def test_read_operations_return_bounded_typed_data(facade):
    app, factory = facade

    assert operations.get_status(app_factory=factory)["version"] == "25.6.0"
    assert operations.inspect_project(app_factory=factory)["selected_count"] == 1
    assert operations.list_sequences(limit=1, app_factory=factory)["total"] == 1
    inspected = operations.inspect_sequence(clip_limit=5, app_factory=factory)
    assert inspected["sequence"]["id"] == "seq-1"
    assert len(inspected["video_tracks"]) == 1
    listed = operations.list_project_items(query="shot", app_factory=factory)
    assert listed["items"][0]["id"] == "item-1"

    app.project.active_sequence.insert_project_item(app.project.root_item.children[0])
    selected = operations.list_selected_clips(app_factory=factory)
    assert selected["clips"][0]["project_item_id"] == "item-1"


def test_project_and_timeline_authoring_use_typed_facade(tmp_path, monkeypatch, facade):
    app, factory = facade
    media = tmp_path / "new-shot.mov"
    media.write_bytes(b"media")
    preset = tmp_path / "sequence.sqpreset"
    preset.write_text("preset", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS", str(tmp_path))

    created_bin = operations.create_bin(name="DCC-MCP", app_factory=factory)["bin"]
    imported = operations.import_media(
        paths=[str(media)], target_bin=created_bin["id"], app_factory=factory
    )
    created_sequence = operations.create_sequence(
        name="DCC-MCP Sequence", preset_path=str(preset), app_factory=factory
    )["sequence"]
    edited = operations.insert_project_item(
        project_item=imported["items"][0]["id"],
        sequence=created_sequence["id"],
        time=1.25,
        video_track=0,
        audio_track=0,
        app_factory=factory,
    )
    overwritten = operations.overwrite_project_item(
        project_item=imported["items"][0]["id"],
        sequence=created_sequence["id"],
        time=2,
        app_factory=factory,
    )
    marker = operations.create_marker(
        name="Review",
        start=3,
        sequence=created_sequence["id"],
        comments="Check grade",
        duration=1,
        marker_type="Comment",
        app_factory=factory,
    )

    assert edited["mode"] == "insert"
    assert overwritten["mode"] == "overwrite"
    assert marker["marker"]["name"] == "Review"
    assert app.project.active_sequence.edits[0][2]["time"] == 1.25


def test_verified_save_frame_and_queued_export(tmp_path, monkeypatch, facade):
    _app, factory = facade
    preset = tmp_path / "h264.epr"
    preset.write_text("preset", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS", str(tmp_path))

    project = operations.save_project_as(path=str(tmp_path / "copy.prproj"), app_factory=factory)
    frame = operations.export_frame(
        output_path=str(tmp_path / "frame.png"), time=0, app_factory=factory
    )
    queued = operations.queue_sequence_export(
        output_path=str(tmp_path / "edit.mp4"),
        preset_path=str(preset),
        app_factory=factory,
    )

    assert project["file"]["bytes"] == len(b"fake-project-copy")
    assert len(project["file"]["sha256"]) == 64
    assert frame["file"]["bytes"] == len(b"fake-png")
    assert queued["queued"] is True
    assert queued["output_exists_after_queue"] is False
    assert queued["output_preexisted"] is False


def test_paths_overwrite_and_dimensions_are_rejected(tmp_path, monkeypatch, facade):
    _app, factory = facade
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.mov"
    outside.write_bytes(b"outside")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(allowed))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS", str(allowed))

    with pytest.raises(operations.PremiereOperationError, match="outside"):
        operations.import_media(paths=[str(outside)], app_factory=factory)
    with pytest.raises(operations.PremiereOperationError, match="provided together"):
        operations.export_frame(
            output_path=str(allowed / "frame.png"), width=1920, time=0, app_factory=factory
        )
    existing = allowed / "copy.prproj"
    existing.write_bytes(b"do-not-replace")
    with pytest.raises(operations.PremiereOperationError, match="already exists"):
        operations.save_project_as(path=str(existing), app_factory=factory)
    assert existing.read_bytes() == b"do-not-replace"

    facade[0].project.save_as = lambda _path, **_kwargs: facade[0].project
    with pytest.raises(RuntimeError, match="did not change"):
        operations.save_project_as(path=str(existing), overwrite=True, app_factory=factory)


def test_encoder_must_report_a_safe_output_extension(tmp_path, monkeypatch, facade):
    app, factory = facade
    preset = tmp_path / "unsafe.epr"
    preset.write_text("preset", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS", str(tmp_path))
    app.encoder.get_export_file_extension = lambda _sequence, _preset: None

    with pytest.raises(operations.PremiereOperationError, match="safe output extension"):
        operations.queue_sequence_export(
            output_path=str(tmp_path / "arbitrary.output"),
            preset_path=str(preset),
            app_factory=factory,
        )


def test_list_validation_and_missing_identity_are_stable(facade):
    _app, factory = facade
    with pytest.raises(operations.PremiereOperationError, match="limit"):
        operations.list_sequences(limit=0, app_factory=factory)
    with pytest.raises(operations.PremiereOperationError, match="Sequence not found"):
        operations.inspect_sequence(sequence="missing", app_factory=factory)
    with pytest.raises(operations.PremiereOperationError, match="Project item not found"):
        operations.insert_project_item(project_item="missing", app_factory=factory)


def _fake_mapped_drive(monkeypatch, mapped, network):
    """Make resolve() behave like Windows on a mapped drive: paths under ``mapped`` resolve to ``network``."""
    original = Path.resolve

    def resolve(self, strict=False):
        text = os.path.normpath(os.path.abspath(self))
        prefix = os.path.normpath(str(mapped))
        if os.path.normcase(text).startswith(os.path.normcase(prefix)):
            return Path(str(network) + text[len(prefix) :])
        return original(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)


def test_allowed_path_keeps_mapped_drive_spelling(tmp_path, monkeypatch):
    mapped = tmp_path / "S"
    network = tmp_path / "fileserver" / "share"
    mapped.mkdir()
    network.mkdir(parents=True)
    media = mapped / "E_mov" / "shot.mov"
    media.parent.mkdir()
    media.write_bytes(b"media")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(mapped))
    _fake_mapped_drive(monkeypatch, mapped, network)
    assert Path(media).resolve().parts[-4:-2] == ("fileserver", "share")

    checked = operations._allowed_path(
        str(mapped / "E_mov" / ".." / "E_mov" / "shot.mov"),
        variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
        field="input path",
        must_exist=True,
    )

    assert checked == media, (
        "the path handed to Premiere keeps the drive letter, not the UNC target"
    )


def test_allowed_path_rejects_normalisation_changing_the_target(tmp_path, monkeypatch):
    """Lexical ``..`` collapse must not silently switch to a different existing file."""
    allowed = tmp_path / "allowed"
    sub = allowed / "sub"
    link = allowed / "link"
    sub.mkdir(parents=True)
    (allowed / "shot.mov").write_bytes(b"wrong file")
    (sub / "shot.mov").write_bytes(b"correct file")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(allowed))

    # Simulate POSIX symlink resolution: ``link`` points into ``sub``, so
    # ``link/..`` resolves to ``allowed``'s parent-of-target (``sub``), not ``allowed``.
    original_resolve = Path.resolve
    prefix = f"{link}{os.sep}.."

    def resolve_with_link(self, strict=False):
        text = os.fspath(self)
        if text.startswith(prefix):
            return original_resolve(Path(str(sub) + text[len(prefix) :]), strict=strict)
        return original_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve_with_link)

    with pytest.raises(operations.PremiereOperationError, match="normalisation changes"):
        operations._allowed_path(
            str(link / ".." / "shot.mov"),
            variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
            field="input path",
            must_exist=True,
        )


def test_allowed_path_still_checks_the_resolved_target(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (outside / "shot.mov").write_bytes(b"media")
    (allowed / "shot.mov").write_bytes(b"media")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(allowed))
    _fake_mapped_drive(monkeypatch, allowed / "shot.mov", outside / "shot.mov")

    with pytest.raises(operations.PremiereOperationError, match="outside"):
        operations._allowed_path(
            str(allowed / "shot.mov"),
            variable="DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS",
            field="input path",
            must_exist=True,
        )


@pytest.mark.parametrize(
    ("exc_cls", "message"),
    [
        (CapabilityError, "Premiere collection read is unavailable in this host runtime"),
        (HostScriptError, "Premiere collection read failed"),
        (MethodNotFoundError, "project.selectedItems not found"),
    ],
)
def test_inspect_project_survives_unreadable_selection(facade, exc_cls, message):
    app, factory = facade

    class Unreadable:
        def __iter__(self):
            raise exc_cls(message)

    app.project.selected_items = Unreadable()
    result = operations.inspect_project(app_factory=factory)
    assert result["project"]["guid"] == app.project.guid
    assert result["active_sequence"]["name"] == app.project.active_sequence.name
    assert result["selected_items"] is None
    assert result["selected_count"] is None
    assert result["selected_truncated"] is False
    assert message in result["selected_items_error"]


def test_inspect_project_does_not_swallow_transport_errors(facade):
    app, factory = facade

    class Disconnected:
        def __iter__(self):
            raise BrokerConnectionError("broker disconnected")

    app.project.selected_items = Disconnected()
    with pytest.raises(BrokerConnectionError, match="broker disconnected"):
        operations.inspect_project(app_factory=factory)


def _write_tool_calls(tmp_path, monkeypatch, *, create_parents=False):
    media = tmp_path / "guard-shot.mov"
    media.write_bytes(b"media")
    seq_preset = tmp_path / "guard.sqpreset"
    seq_preset.write_text("preset", encoding="utf-8")
    enc_preset = tmp_path / "guard.epr"
    enc_preset.write_text("preset", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS", str(tmp_path))
    import hashlib
    import json

    digest = hashlib.sha256(b"media").hexdigest()
    manifest_file = tmp_path / "guard-manifest.json"
    manifest_file.write_text(
        json.dumps(
            {
                "manifest_version": "1",
                "media": [
                    {
                        "asset_id": "guard-asset",
                        "source_path": str(media),
                        "expected_sha256": digest,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    sidecar_file = tmp_path / "guard-sidecar.json"
    sidecar_file.write_text(
        json.dumps(
            {
                "sidecar_version": "1",
                "frame_rate": 24,
                "entries": [
                    {
                        "entry_id": "guard-entry",
                        "kind": "caption",
                        "asset_id": "guard-asset",
                        "start_timecode": "00:00:01:00",
                        "duration_seconds": 2.0,
                        "text": "Guard caption",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    handoff_file = tmp_path / "guard-handoff.json"
    handoff_file.write_text(
        json.dumps(
            {
                "handoff_version": "1",
                "project": {"path": "C:/elsewhere/other.prproj", "sha256": "0" * 64},
                "sequence": {
                    "name": "Main",
                    "frame_rate": 24,
                    "width": 1920,
                    "height": 1080,
                },
                "assets": [
                    {
                        "asset_id": "title",
                        "source_path": str(media),
                        "sha256": digest,
                        "role": "title-card",
                    }
                ],
                "deliverables": [
                    {
                        "asset_id": "title",
                        "title": "Title Card",
                        "start_timecode": "00:00:00:00",
                        "duration_seconds": 3.0,
                        "return_to_premiere": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    nested = tmp_path / "missing-parent"
    return {
        "create_bin": {"name": "guard-bin"},
        "import_media": {"paths": [str(media)]},
        "create_sequence": {"name": "guard-seq", "preset_path": str(seq_preset)},
        "insert_project_item": {"project_item": "item-1"},
        "overwrite_project_item": {"project_item": "item-1"},
        "create_marker": {"name": "guard-marker", "start": 1.0},
        "save_project": {},
        "save_project_as": {
            "path": str(nested / "copy.prproj")
            if create_parents
            else str(tmp_path / "copy.prproj"),
            "create_parents": create_parents,
        },
        "queue_sequence_export": {
            "output_path": str(nested / "out.mp4") if create_parents else str(tmp_path / "out.mp4"),
            "preset_path": str(enc_preset),
            "create_parents": create_parents,
        },
        "export_frame": {
            "output_path": str(nested / "frame.png")
            if create_parents
            else str(tmp_path / "frame.png"),
            "time": 0.0,
            "create_parents": create_parents,
        },
        "import_media_manifest": {"manifest_path": str(manifest_file)},
        "create_configured_sequence": {
            "name": "guard-configured",
            "width": 1920,
            "height": 1080,
            "frame_rate": 24,
        },
        "build_timeline_from_sidecar": {
            "manifest_path": str(manifest_file),
            "sidecar_path": str(sidecar_file),
            "frame_rate": 24,
        },
        "prepare_ae_handoff": {
            "handoff_path": str(handoff_file),
            "output_path": str(tmp_path / "handoff-out.json"),
        },
    }


def test_every_write_tool_rejects_mismatched_expected_project(tmp_path, monkeypatch, facade):
    app, factory = facade
    calls = _write_tool_calls(tmp_path, monkeypatch, create_parents=True)
    initial_children = len(app.project.root_item.children)
    initial_sequences = len(app.project.sequences)
    initial_markers = len(app.project.active_sequence.markers)
    initial_edits = len(app.project.active_sequence.edits)
    project_file = Path(app.project.path)
    extension_calls = []
    side_effect_calls = []
    app.encoder.get_export_file_extension = lambda _seq, _preset: (
        extension_calls.append(True) or "mp4"
    )
    app.project.save_as = lambda *_args, **_kwargs: side_effect_calls.append("save_as")
    app.project.active_sequence.export = lambda *_args, **_kwargs: side_effect_calls.append(
        "export"
    )
    app.project.active_sequence.export_frame = lambda *_args, **_kwargs: side_effect_calls.append(
        "export_frame"
    )

    for name, kwargs in calls.items():
        with pytest.raises(
            operations.PremiereOperationError, match="not the expected project; nothing was changed"
        ):
            getattr(operations, name)(
                expected_project_guid="other-guid",
                app_factory=factory,
                **kwargs,
            )
        with pytest.raises(
            operations.PremiereOperationError, match="not the expected project; nothing was changed"
        ):
            getattr(operations, name)(
                expected_project_path="C:/elsewhere/other.prproj",
                app_factory=factory,
                **kwargs,
            )

    assert len(app.project.root_item.children) == initial_children
    assert len(app.project.sequences) == initial_sequences
    assert len(app.project.active_sequence.markers) == initial_markers
    assert len(app.project.active_sequence.edits) == initial_edits
    assert not project_file.exists()
    assert not (tmp_path / "missing-parent").exists()
    assert extension_calls == []
    assert side_effect_calls == []


def test_expected_project_guards_allow_matching_and_require_both_when_given(facade):
    app, factory = facade
    expected_path = app.project.path

    assert (
        operations.create_marker(
            name="guid-only",
            start=1.0,
            expected_project_guid=app.project.guid,
            app_factory=factory,
        )["created"]
        is True
    )
    assert (
        operations.create_marker(
            name="path-only",
            start=2.0,
            expected_project_path=expected_path,
            app_factory=factory,
        )["created"]
        is True
    )
    assert (
        operations.create_marker(
            name="both-match",
            start=3.0,
            expected_project_guid=app.project.guid,
            expected_project_path=expected_path,
            app_factory=factory,
        )["created"]
        is True
    )

    marker_count = len(app.project.active_sequence.markers)
    with pytest.raises(
        operations.PremiereOperationError, match="not the expected project; nothing was changed"
    ):
        operations.create_marker(
            name="path-mismatch",
            start=4.0,
            expected_project_guid=app.project.guid,
            expected_project_path="C:/elsewhere/other.prproj",
            app_factory=factory,
        )
    with pytest.raises(
        operations.PremiereOperationError, match="not the expected project; nothing was changed"
    ):
        operations.create_marker(
            name="guid-mismatch",
            start=4.0,
            expected_project_guid="other-guid",
            expected_project_path=expected_path,
            app_factory=factory,
        )
    assert len(app.project.active_sequence.markers) == marker_count


def test_expected_project_path_matches_windows_long_prefix_on_all_platforms(facade):
    app, factory = facade
    app.project.path = r"\\?\E:\proj\active.prproj"

    assert (
        operations.create_marker(
            name="long-prefix-match",
            start=1.0,
            expected_project_path="E:/proj/active.prproj",
            app_factory=factory,
        )["created"]
        is True
    )


def test_matching_output_tools_create_parents_and_invalid_time_does_not(
    tmp_path, monkeypatch, facade
):
    app, factory = facade
    enc_preset = tmp_path / "guard.epr"
    enc_preset.write_text("preset", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS", str(tmp_path))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS", str(tmp_path))

    bad_parent = tmp_path / "bad-time-parent"
    with pytest.raises(operations.PremiereOperationError, match="time"):
        operations.export_frame(
            output_path=str(bad_parent / "frame.png"),
            time=-1.0,
            create_parents=True,
            expected_project_guid=app.project.guid,
            app_factory=factory,
        )
    assert not bad_parent.exists()

    save_parent = tmp_path / "save-parent"
    assert (
        operations.save_project_as(
            path=str(save_parent / "copy.prproj"),
            create_parents=True,
            expected_project_guid=app.project.guid,
            expected_project_path=app.project.path,
            app_factory=factory,
        )["saved"]
        is True
    )
    assert save_parent.is_dir()

    queue_parent = tmp_path / "queue-parent"
    assert (
        operations.queue_sequence_export(
            output_path=str(queue_parent / "out.mp4"),
            preset_path=str(enc_preset),
            create_parents=True,
            expected_project_guid=app.project.guid,
            expected_project_path=app.project.path,
            app_factory=factory,
        )["queued"]
        is True
    )
    assert queue_parent.is_dir()

    frame_parent = tmp_path / "frame-parent"
    assert (
        operations.export_frame(
            output_path=str(frame_parent / "frame.png"),
            time=0.0,
            create_parents=True,
            expected_project_guid=app.project.guid,
            expected_project_path=app.project.path,
            app_factory=factory,
        )["exported"]
        is True
    )
    assert frame_parent.is_dir()


def test_comparable_path_normalizes_windows_and_posix_paths():
    assert (
        operations._comparable_path(r"\\?\E:\proj\a.prproj")
        == operations._comparable_path("E:/proj/a.prproj")
        == operations._comparable_path(r"e:\proj\.\a.prproj")
    )
    assert (
        operations._comparable_path(r"\\?\UNC\srv\share\a.prproj")
        == operations._comparable_path(r"\\?\UNC/srv/share/a.prproj")
        == operations._comparable_path(r"\\?\unc\SRV\share\a.prproj")
        == operations._comparable_path(r"\\srv\share\a.prproj")
        == operations._comparable_path("//srv/share/a.prproj")
    )
    assert operations._comparable_path("//?/C:/proj/a.prproj") == operations._comparable_path(
        r"C:\proj\a.prproj"
    )
    assert operations._comparable_path(r"C:\Straße\a.prproj") != operations._comparable_path(
        r"C:\Strasse\a.prproj"
    )
    assert operations._comparable_path("/Users/editor/a.prproj") == operations._comparable_path(
        "/Users/editor/./a.prproj"
    )
    assert operations._comparable_path("/mnt/link/../a.prproj") != operations._comparable_path(
        "/mnt/a.prproj"
    )
    assert operations._comparable_path(r"E:\proj\sub\..\a.prproj") != operations._comparable_path(
        r"E:\proj\a.prproj"
    )
    assert operations._comparable_path("/Users/editor/A.prproj") != operations._comparable_path(
        "/Users/editor/a.prproj"
    )


@pytest.mark.parametrize("missing_path", [None, "", "   ", 123, False, {}])
def test_missing_or_invalid_project_path_does_not_match_expected_path(facade, missing_path):
    app, factory = facade
    app.project.path = missing_path

    for expected in (".", "123", "False", "{}", "E:/proj/active.prproj"):
        with pytest.raises(
            operations.PremiereOperationError, match="not the expected project; nothing was changed"
        ):
            operations.create_bin(
                name="blocked",
                expected_project_path=expected,
                app_factory=factory,
            )


@pytest.mark.parametrize("missing_guid", [None, "", "   ", 123, False, {}])
def test_missing_or_invalid_project_guid_does_not_match_expected_guid(facade, missing_guid):
    app, factory = facade
    app.project.guid = missing_guid

    for expected in ("None", "123", "False", "{}", "guid-1"):
        with pytest.raises(
            operations.PremiereOperationError, match="not the expected project; nothing was changed"
        ):
            operations.create_bin(
                name="blocked",
                expected_project_guid=expected,
                app_factory=factory,
            )


@pytest.mark.parametrize(
    "guard_kwargs",
    [
        {"expected_project_guid": ""},
        {"expected_project_guid": "   "},
        {"expected_project_guid": 123},
        {"expected_project_guid": "g" * 257},
        {"expected_project_path": ""},
        {"expected_project_path": "   "},
        {"expected_project_path": 123},
        {"expected_project_path": "p" * 4097},
    ],
)
def test_invalid_expected_project_guards_fail_before_connecting(guard_kwargs):
    def fail_if_called():
        raise AssertionError("invalid expected project guards must not connect to Premiere")

    with pytest.raises(operations.PremiereOperationError):
        operations.create_bin(name="b", app_factory=fail_if_called, **guard_kwargs)


class _OpenOptions:
    def __init__(self, missing=None):
        self.missing = missing
        self.setters = []
        self.released = False

    def construct(self, name):
        assert name == "OpenProjectOptions"
        if self.missing == name:
            raise HostScriptError("unavailable")
        return self

    def call(self, name, value):
        if self.missing == name:
            raise HostScriptError("unavailable")
        self.setters.append((name, value))

    def release(self):
        self.released = True


@pytest.fixture
def project_open(tmp_path, monkeypatch, facade):
    app, factory = facade
    path = tmp_path / "fixture.prproj"
    path.touch()
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(tmp_path))
    opened = FakeProject(app.project.root_item, FakeSequence(), path)
    opened.guid = "new-guid"
    item = opened.root_item.children[0]
    item.is_offline = True
    options = _OpenOptions()
    app.dom = SimpleNamespace(root=lambda name: options if name == "module" else None)
    calls = []

    def do_open(value, **flags):
        calls.append((value, flags))
        app.project = opened
        return opened

    app.app = SimpleNamespace(open_project=do_open)
    return app, factory, path, opened, options, calls


def test_open_project_quietly_reports_actual_offline_items(project_open):
    app, factory, path, opened, options, calls = project_open
    app.project = None  # Opening without an expected current project is valid.
    result = operations.open_project(path=str(path), app_factory=factory)
    assert result["status"] == "opened" and result["project"]["guid"] == opened.guid
    assert [e["project_item_id"] for e in result["offline_items"]] == ["item-1"]
    assert not result["offline_items_truncated"]
    assert calls == [
        (
            str(path),
            {
                "show_locate_file_dialog": False,
                "show_warning_dialog": False,
                "show_convert_project_dialog": False,
                "add_to_mru_list": False,
            },
        )
    ]
    assert options.setters == [
        (n, False)
        for n in ("setShowLocateFileDialog", "setShowWarningDialog", "setShowConvertProjectDialog")
    ]
    assert options.released


@pytest.mark.parametrize(
    "missing",
    [
        "OpenProjectOptions",
        "setShowLocateFileDialog",
        "setShowWarningDialog",
        "setShowConvertProjectDialog",
    ],
)
def test_open_project_never_uses_dialog_fallback(project_open, missing):
    _, factory, path, _, options, calls = project_open
    options.missing = missing
    with pytest.raises(operations.PremiereOperationError, match="not opened"):
        operations.open_project(path=str(path), app_factory=factory)
    assert not calls and options.released


def test_open_project_refuses_invalid_path_and_stale_guard(project_open, monkeypatch):
    _, factory, path, _, _, calls = project_open
    for bad in (path.with_suffix(".mov"), path.with_name("missing.prproj")):
        with pytest.raises(operations.PremiereOperationError):
            operations.open_project(path=str(bad), app_factory=factory)
    with pytest.raises(operations.PremiereOperationError, match="not the expected"):
        operations.open_project(path=str(path), expected_project_guid="wrong", app_factory=factory)
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(path.parent / "unrelated"))
    with pytest.raises(operations.PremiereOperationError, match="outside"):
        operations.open_project(path=str(path), app_factory=factory)
    assert not calls


def test_open_project_never_enumerates_wrong_active_project(project_open):
    app, factory, path, opened, _, _ = project_open
    app.app.open_project = lambda *a, **kw: opened  # Host did not activate the requested project.
    app.project.root_item = None
    literal = operations.open_project(path=str(path), app_factory=factory)
    assert literal["status"] == "unverified" and "offline_items" not in literal


@pytest.fixture
def relink_setup(facade, tmp_path, monkeypatch):
    app, factory = facade
    monkeypatch.setenv("DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS", str(tmp_path))
    folder = tmp_path / "replacement"
    folder.mkdir()
    items = [
        FakeItem(key, "renamed display title", media_path=f"/unmounted/{key}.mov")
        for key in ("a", "b", "c")
    ]
    for item in items:
        item.is_offline = True
    app.project.root_item.children = items
    calls = []

    def change(key, target, *, override_compatibility_check):
        assert override_compatibility_check is False
        calls.append((key, target))
        return {
            "item": {"id": key},
            "offlineBefore": True,
            "offlineAfter": False,
            "mediaPath": target,
        }

    app.project.change_media_path = change
    return app, factory, folder, calls


def test_explicit_relinks_preflight_then_confirm_each(relink_setup):
    _, factory, folder, calls = relink_setup
    target = folder / "new_name.mov"
    target.touch()
    for invalid in (
        {"nonexistent": str(target)},
        {"b": str(folder / "missing.mov")},
        {"c": "relative.mov"},
    ):
        with pytest.raises(operations.PremiereOperationError):
            operations.relink_media(paths_by_id={"a": str(target), **invalid}, app_factory=factory)
    assert not calls
    result = operations.relink_media(paths_by_id={"a": str(target)}, app_factory=factory)
    assert calls == [("a", str(target))]
    assert result == {
        "status": "complete",
        "verified": [{"project_item_id": "a", "media_path": str(target)}],
        "skipped": [],
        "not_attempted": [],
    }


def test_search_relinks_only_unique_original_filename(relink_setup):
    _, factory, folder, calls = relink_setup
    sub = folder / "sub"
    sub.mkdir()
    for p in (folder / "a.mov", sub / "b.mov", folder / "b.mov"):
        p.touch()
    result = operations.relink_media(search_dir=str(folder), app_factory=factory)
    assert calls == [("a", str(folder / "a.mov"))]
    assert result["status"] == "incomplete"
    assert result["skipped"] == [
        {"project_item_id": "b", "reason": "ambiguous"},
        {"project_item_id": "c", "reason": "not_found"},
    ]


def test_incomplete_search_never_uses_partial_index(relink_setup, monkeypatch):
    _, factory, folder, calls = relink_setup
    (folder / "a.mov").touch()
    sub = folder / "sub"
    sub.mkdir()
    (sub / "a.mov").touch()
    monkeypatch.setattr(operations, "MAX_RELINK_SEARCH_ENTRIES", 2)
    with pytest.raises(operations.PremiereOperationError, match="limit"):
        operations.relink_media(search_dir=str(folder), app_factory=factory)
    assert calls == []
    monkeypatch.setattr(operations, "MAX_RELINK_SEARCH_ENTRIES", 50000)
    original = os.scandir

    def deny(path):
        if Path(path) == sub:
            raise PermissionError("unreadable")
        return original(path)

    monkeypatch.setattr(os, "scandir", deny)
    with pytest.raises(operations.PremiereOperationError, match="fully scanned"):
        operations.relink_media(search_dir=str(folder), app_factory=factory)
    assert not calls


@pytest.mark.parametrize(
    "failure", ["path", "item", "offline", "online_before", "no_receipt", "rpc", "switch"]
)
def test_mid_batch_failure_preserves_verified_and_does_not_retry(relink_setup, failure):
    app, factory, folder, calls = relink_setup
    target = folder / "found.mov"
    target.touch()
    change = app.project.change_media_path

    def change_with_failure(key, path, **kwargs):
        receipt = change(key, path, **kwargs)
        if key == "b":
            if failure == "path":
                receipt["mediaPath"] = str(folder / "different.mov")
            if failure == "item":
                receipt["item"]["id"] = "wrong"
            if failure == "offline":
                receipt["offlineAfter"] = None
            if failure == "online_before":
                receipt["offlineBefore"] = False
            if failure == "no_receipt":
                return None
            if failure == "rpc":
                raise HostScriptError("lost reply")
            if failure == "switch":
                app.project = SimpleNamespace(guid="different", path=path)
        return receipt

    app.project.change_media_path = change_with_failure
    result = operations.relink_media(
        paths_by_id={key: str(target) for key in "abc"}, app_factory=factory
    )
    assert [key for key, _ in calls] == ["a", "b"]
    assert result["status"] == "incomplete" and result["not_attempted"] == ["c"]
    assert result["verified"] == [{"project_item_id": "a", "media_path": str(target)}]
    assert result["stopped"]["project_item_id"] == "b" and result["stopped"]["attempted"] is True


def test_relink_refuses_bad_guard_both_modes_and_incomplete_project(relink_setup, monkeypatch):
    _, factory, folder, calls = relink_setup
    for kw in (
        {"expected_project_path": "elsewhere", "search_dir": str(folder)},
        {},
        {"paths_by_id": {}, "search_dir": str(folder)},
    ):
        with pytest.raises(operations.PremiereOperationError):
            operations.relink_media(app_factory=factory, **kw)
    monkeypatch.setattr(operations, "MAX_SCAN_ITEMS", 1)
    with pytest.raises(operations.PremiereOperationError, match="scan incomplete"):
        operations.relink_media(search_dir=str(folder), app_factory=factory)
    assert not calls


def test_search_does_not_claim_unknown_offline_items_were_verified(relink_setup):
    app, factory, folder, calls = relink_setup
    for item in app.project.root_item.children:
        item.is_offline = None
    result = operations.relink_media(search_dir=str(folder), app_factory=factory)
    assert result["status"] == "incomplete"
    assert result["offline_state_unknown_count"] == 3
    assert not calls


@pytest.mark.parametrize("shared_original", [False, True])
def test_relink_search_resolves_original_source_name_collision(relink_setup, shared_original):
    app, factory, folder, calls = relink_setup
    a, b, _ = app.project.root_item.children
    app.project.root_item.children = [a, b]
    a.media_path = "D:/Camera_A/day1/take001.mov"
    b.media_path = a.media_path if shared_original else "D:/Camera_B/day1/take001.mov"
    target = folder / "take001.mov"
    target.touch()

    result = operations.relink_media(search_dir=str(folder), app_factory=factory)
    if shared_original:
        assert result["status"] == "complete"
        assert calls == [("a", str(target)), ("b", str(target))]
    else:
        assert result["status"] == "incomplete"
        assert result["skipped"] == [
            {"project_item_id": "a", "reason": "ambiguous"},
            {"project_item_id": "b", "reason": "ambiguous"},
        ]
        assert not calls

        # Explicit IDs, not basename guessing, may deliberately choose the same file.
        result = operations.relink_media(
            paths_by_id={"a": str(target), "b": str(target)}, app_factory=factory
        )
        assert result["status"] == "complete"
        assert calls == [("a", str(target)), ("b", str(target))]


def test_open_reports_all_unidentified_offline_media(project_open):
    _, factory, path, opened, _, _ = project_open
    items = [
        FakeItem(None, "take001.mov", media_path=f"D:/{camera}/take001.mov")
        for camera in ("Camera_A", "Camera_B")
    ]
    for item in items:
        item.is_offline = True
    opened.root_item.children = items
    report = operations.open_project(path=str(path), app_factory=factory)
    assert report["status"] == "opened"
    assert not report["offline_items_truncated"]
    assert [entry["media_path"] for entry in report["offline_items"]] == [
        item.media_path for item in items
    ]


def test_relink_search_does_not_hide_unidentified_offline_items(relink_setup):
    app, factory, folder, calls = relink_setup
    a, b, c = app.project.root_item.children
    a.media_path = "D:/Camera_A/take001.mov"
    b.media_path = "D:/Camera_B/take001.mov"
    c.media_path = "D:/Camera_C/take001.mov"
    a.id = b.id = None
    (folder / "take001.mov").touch()
    report = operations.relink_media(search_dir=str(folder), app_factory=factory)
    assert report["status"] == "incomplete"
    assert len(report["skipped"]) == 3
    assert report["skipped"][-1] == {"project_item_id": "c", "reason": "ambiguous"}
    assert not calls


@pytest.mark.parametrize("changed", ["online", "path", "id"])
def test_relink_rechecks_current_item_before_each_write(relink_setup, changed):
    app, factory, folder, calls = relink_setup
    target = folder / "found.mov"
    target.touch()
    change = app.project.change_media_path

    def change_previous(key, path, **kwargs):
        result = change(key, path, **kwargs)
        if key == "a":
            later = app.project.root_item.children[1]
            if changed == "online":
                later.is_offline = False
            elif changed == "path":
                later.media_path = "D:/changed/b.mov"
            else:
                later.id = "new-id"
        return result

    app.project.change_media_path = change_previous
    report = operations.relink_media(
        paths_by_id={key: str(target) for key in "abc"}, app_factory=factory
    )
    assert calls == [("a", str(target))]
    assert report["status"] == "incomplete"
    assert report["stopped"]["project_item_id"] == "b"
    assert report["stopped"]["attempted"] is False
    assert report["verified"] == [{"project_item_id": "a", "media_path": str(target)}]
    assert report["not_attempted"] == ["b", "c"]


@pytest.fixture
def relink_skill(relink_setup, monkeypatch):
    app, _, _, _ = relink_setup
    monkeypatch.setattr(operations, "_app", lambda _: app)
    scripts = Path(operations.__file__).parent / "skills" / "premiere-project" / "scripts"
    return runpy.run_path(str(scripts / "relink_media.py"))["main"]


def test_relink_skill_reports_verified_items_without_claiming_a_postcondition(
    relink_setup, relink_skill
):
    _, _, folder, calls = relink_setup
    target = folder / "new.mov"
    target.touch()
    result = relink_skill(paths_by_id={"a": str(target)})
    assert calls == [("a", str(target))]
    assert result["success"] is True
    assert not result.get("postcondition")
    assert result["context"] == {
        "status": "complete",
        "verified_items": [{"project_item_id": "a", "media_path": str(target)}],
        "skipped": [],
        "not_attempted": [],
    }


def test_relink_skill_preserves_partial_search_details(relink_setup, relink_skill):
    app, _, folder, calls = relink_setup
    target = folder / "a.mov"
    target.touch()
    app.project.root_item.children[2].is_offline = None
    result = relink_skill(search_dir=str(folder))
    assert calls == [("a", str(target))]
    assert result["success"] is True
    assert result["context"] == {
        "status": "incomplete",
        "verified_items": [{"project_item_id": "a", "media_path": str(target)}],
        "skipped": [{"project_item_id": "b", "reason": "not_found"}],
        "offline_state_unknown_count": 1,
        "not_attempted": [],
    }


@pytest.mark.parametrize(("offline", "status"), [(False, "complete"), (True, "incomplete")])
def test_relink_skill_keeps_empty_verification_list(relink_setup, relink_skill, offline, status):
    app, _, folder, calls = relink_setup
    for item in app.project.root_item.children:
        item.is_offline = offline
    result = relink_skill(search_dir=str(folder))
    assert not calls
    assert result["success"] is True
    assert result["context"]["status"] == status
    assert result["context"]["verified_items"] == []
    assert len(result["context"]["skipped"]) == (3 if offline else 0)


def test_relink_skill_keeps_stopped_item_and_never_retries(relink_setup, relink_skill):
    app, _, folder, calls = relink_setup
    target = folder / "found.mov"
    target.touch()
    change = app.project.change_media_path

    def lose_second_reply(key, path, **kwargs):
        receipt = change(key, path, **kwargs)
        if key == "b":
            raise HostScriptError("lost reply")
        return receipt

    app.project.change_media_path = lose_second_reply
    result = relink_skill(paths_by_id={key: str(target) for key in "abc"})
    assert [key for key, _ in calls] == ["a", "b"]
    assert result["success"] is True
    report = result["context"]
    assert report["status"] == "incomplete"
    assert report["verified_items"] == [{"project_item_id": "a", "media_path": str(target)}]
    assert report["stopped"]["project_item_id"] == "b"
    assert report["stopped"]["attempted"] is True
    assert "lost reply" in report["stopped"]["reason"]
    assert report["not_attempted"] == ["c"]


def test_relink_skill_preflight_rejection_is_still_an_error(relink_setup, relink_skill):
    _, _, folder, calls = relink_setup
    result = relink_skill(search_dir=str(folder), expected_project_guid="wrong")
    assert not calls
    assert result["success"] is False
    assert "not the expected" in result["error"]
    assert "verified_items" not in result["context"]
