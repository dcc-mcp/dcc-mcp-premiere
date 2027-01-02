import importlib.util
import re
from pathlib import Path

from dcc_mcp_core import validate_skill

from dcc_mcp_premiere import clip_edits, keyframes, operations, video_transitions

SKILL = Path(__file__).parents[1] / "src" / "dcc_mcp_premiere" / "skills" / "premiere-project"


def test_skill_is_valid_and_exposes_complete_bounded_contract():
    report = validate_skill(str(SKILL))
    assert report.is_clean, report.issues

    text = (SKILL / "tools.yaml").read_text(encoding="utf-8")
    names = set(re.findall(r"^  - name: ([a-z0-9_]+)$", text, flags=re.MULTILINE))
    assert len(names) == 36
    assert names == {
        "get_status",
        "inspect_project",
        "list_sequences",
        "inspect_sequence",
        "list_project_items",
        "open_project",
        "relink_media",
        "get_media_frame_rate",
        "list_selected_clips",
        "create_bin",
        "import_media",
        "import_media_manifest",
        "create_sequence",
        "create_configured_sequence",
        "insert_project_item",
        "overwrite_project_item",
        "build_timeline_from_sidecar",
        "set_clip_range",
        "move_clip",
        "move_clip_to_track",
        "copy_clip",
        "remove_clips",
        "list_video_transitions",
        "set_video_transition",
        "remove_video_transition",
        "list_keyframes",
        "set_keyframes",
        "remove_keyframes",
        "create_marker",
        "save_project",
        "save_project_as",
        "list_encoder_presets",
        "queue_sequence_export",
        "export_frame",
        "verify_export",
        "prepare_ae_handoff",
    }
    assert len(re.findall(r"^      additionalProperties: false$", text, flags=re.MULTILINE)) == 36
    assert text.count("affinity: any") == 36


def test_every_tool_declares_consistent_mcp_annotations():
    text = (SKILL / "tools.yaml").read_text(encoding="utf-8")
    blocks = re.split(r"(?=^  - name: )", text, flags=re.MULTILINE)[1:]
    assert len(blocks) == 36
    for block in blocks:
        name = re.search(r"^  - name: ([a-z0-9_]+)$", block, flags=re.MULTILINE).group(1)
        flags = re.search(
            r"^    read_only: (true|false)\n"
            r"    destructive: (true|false)\n"
            r"    idempotent: (true|false)$",
            block,
            flags=re.MULTILINE,
        )
        annotations = re.search(
            r"^    annotations:\n"
            r"      read_only_hint: (true|false)\n"
            r"      destructive_hint: (true|false)\n"
            r"      idempotent_hint: (true|false)\n"
            r"      open_world_hint: (true|false)$",
            block,
            flags=re.MULTILINE,
        )
        assert flags is not None, f"{name} is missing top-level boolean flags"
        assert annotations is not None, f"{name} is missing MCP annotations"
        assert annotations.groups()[:3] == flags.groups(), f"{name} annotations mismatch flags"


def test_skill_scripts_are_typed_entry_points_without_raw_execution():
    manifest = (SKILL / "tools.yaml").read_text(encoding="utf-8")
    combined = ""
    sources = re.findall(r"^    source_file: (.+)$", manifest, flags=re.MULTILINE)
    assert len(sources) == 36
    for relative_path in sources:
        source = SKILL / relative_path
        assert source.is_file()
        text = source.read_text(encoding="utf-8")
        assert "@skill_entry" in text
        assert re.search(
            r"from dcc_mcp_premiere\.(operations|clip_edits|video_transitions|keyframes) import ",
            text,
        )
        combined += text
    lowered = combined.casefold()
    assert "evaljs" not in lowered
    assert "subprocess" not in lowered
    assert "exec(" not in lowered


def _tool_blocks():
    text = (SKILL / "tools.yaml").read_text(encoding="utf-8")
    for block in re.split(r"(?=^  - name: )", text, flags=re.MULTILINE)[1:]:
        name = re.search(r"^  - name: ([a-z0-9_]+)$", block, flags=re.MULTILINE).group(1)
        read_only = (
            re.search(r"^    read_only: (true|false)$", block, flags=re.MULTILINE).group(1)
            == "true"
        )
        source_file = re.search(r"^    source_file: (.+)$", block, flags=re.MULTILINE).group(1)
        yield name, read_only, source_file, block


def test_expected_project_guards_declared_for_write_tools_only():
    write_tools = []
    read_tools = []
    guid_schema = r"^        expected_project_guid: \{type: string, minLength: 1, maxLength: 256,"
    path_schema = r"^        expected_project_path: \{type: string, minLength: 1, maxLength: 4096,"
    for name, read_only, _source_file, block in _tool_blocks():
        has_guid = re.search(guid_schema, block, flags=re.MULTILINE) is not None
        has_path = re.search(path_schema, block, flags=re.MULTILINE) is not None
        required_match = re.search(r"^      required: \[([^\]]*)\]$", block, flags=re.MULTILINE)
        required = (
            {item.strip() for item in required_match.group(1).split(",") if item.strip()}
            if required_match
            else set()
        )
        assert "expected_project_guid" not in required
        assert "expected_project_path" not in required
        if read_only:
            read_tools.append(name)
            assert not has_guid and not has_path, f"read-only tool {name} should not declare guards"
        else:
            write_tools.append(name)
            assert has_guid and has_path, f"write tool {name} must declare both expected guards"
    assert len(write_tools) == 25
    assert len(read_tools) == 11


def test_write_tool_scripts_forward_expected_project_guards(monkeypatch):
    for name, read_only, source_file, _block in _tool_blocks():
        if read_only:
            continue
        captured = {}

        def fake_op(_target=captured, **kwargs):
            _target.update(kwargs)
            return {"ok": True}

        module = next(
            m for m in (clip_edits, video_transitions, keyframes, operations) if hasattr(m, name)
        )
        monkeypatch.setattr(module, name, fake_op)
        spec = importlib.util.spec_from_file_location(
            f"premiere_script_{name}", SKILL / source_file
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        module.main(
            expected_project_guid="guid-1",
            expected_project_path=r"\\?\E:\proj\active.prproj",
        )
        assert captured == {
            "expected_project_guid": "guid-1",
            "expected_project_path": r"\\?\E:\proj\active.prproj",
        }, f"{source_file} did not forward expected project guards"
