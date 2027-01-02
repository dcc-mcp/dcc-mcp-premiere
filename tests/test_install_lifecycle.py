import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from dcc_mcp_premiere import install as installer
from dcc_mcp_premiere.runtime import PremiereStatus

ROOT = Path(__file__).resolve().parents[1]

# First dcc-mcp-core release that ships the `-v2` Install SOP schema artifact.
# Earlier releases package `-v1` only, so the v2 integrity anchor below cannot
# be evaluated against them.
V2_ARTIFACT_MIN_CORE = (0, 20, 34)


def _published_schema_const():
    """The ``schema_version`` value the published Install SOP schema pins."""
    from dcc_mcp_premiere.install_contract import load_install_sop_schema

    return load_install_sop_schema()["properties"]["schema_version"]["const"]


def _resolved_core_version() -> tuple[int, ...]:
    """Version of the ``dcc-mcp-core`` distribution the tests resolved to."""
    from importlib import metadata

    return tuple(int(part) for part in re.findall(r"\d+", metadata.version("dcc-mcp-core"))[:3])


def _expected_artifact_revision() -> int:
    """Artifact revision the resolved core is expected to publish.

    Hardcoded per core version band so it stays an independent expectation: core
    publishes 2 from 0.20.34 on and 1 before it.
    """
    return 2 if _resolved_core_version() >= V2_ARTIFACT_MIN_CORE else 1


def _core_artifact_revision():
    """The artifact revision the resolved core publishes, under either name."""
    try:
        from dcc_mcp_core import deployment
    except ImportError:
        # dcc-mcp-core 0.19.45 -- the floor `pyproject.toml` declares -- has no
        # `deployment` module at all. Fall back to the revision the v1 artifact
        # pins, mirroring `install_contract._install_sop_artifact_revision()`.
        return 1

    for name in ("INSTALL_SOP_SCHEMA_REVISION", "INSTALL_SOP_SCHEMA_VERSION"):
        revision = getattr(deployment, name, None)
        if revision is not None:
            return revision
    return 1


def _packaged_artifact_sha256(schema_id: str) -> str:
    """sha256 of the schema artifact core ships for ``schema_id``."""
    from importlib import resources

    filename = schema_id.rsplit("/", 1)[-1]
    return hashlib.sha256(
        (resources.files("dcc_mcp_core") / "schemas" / filename).read_bytes()
    ).hexdigest()


def test_report_schema_version_matches_the_published_schema_const():
    # ``ARTIFACT_SCHEMA_VERSION`` tracks the schema *artifact* revision and moves
    # with the resolved core (2 since dcc-mcp-core 0.20.34; 0.20.33 and earlier
    # ship the v1 artifact only); the report field
    # tracks the value the artifact pins via ``properties.schema_version.const``
    # and independently stays at 1. Assert both sides so a core that drifts the
    # const breaks here instead of shipping invalid reports.
    from dcc_mcp_premiere.install_contract import (
        ARTIFACT_SCHEMA_VERSION,
        SCHEMA_VERSION,
    )

    assert SCHEMA_VERSION == _published_schema_const()
    # Comparing ``ARTIFACT_SCHEMA_VERSION`` against the constant core publishes
    # is tautological -- both sides resolve the same attribute -- so pin both
    # the adapter's resolution and core's published value against the revision
    # this adapter expects for that core version band instead. A core that
    # advances the revision then fails here instead of silently changing it.
    assert ARTIFACT_SCHEMA_VERSION == _expected_artifact_revision()
    assert _core_artifact_revision() == _expected_artifact_revision()


def test_reports_validate_against_the_v2_schema_artifact():
    # Integrity anchor for the Install SOP contract. Core 0.20.30 rewrote the
    # `-v1` artifact in place with the same filename and `$id`, which broke every
    # adapter anchored on those bytes; `-v1` is frozen now and content changes
    # ship as `-v(N+1)`. Anchor on the packaged v2 artifact instead and fail here
    # -- while the adapter can still be migrated deliberately -- if core starts
    # shipping another revision. See `docs/guide/adapter-install-sop-v2-migration.md`
    # in dcc-mcp-core.
    if _resolved_core_version() < V2_ARTIFACT_MIN_CORE:
        pytest.skip(
            "resolved dcc-mcp-core <0.20.34 ships no -v2 Install SOP artifact, "
            "so the v2 integrity anchor does not apply"
        )

    from dcc_mcp_premiere.install_contract import (
        INSTALL_SOP_SCHEMA_ID,
        INSTALL_SOP_SCHEMA_SHA256,
        load_install_sop_schema,
    )

    schema = load_install_sop_schema()

    assert schema["$id"] == INSTALL_SOP_SCHEMA_ID
    assert schema["$id"].endswith("-v2.schema.json")
    assert _packaged_artifact_sha256(schema["$id"]) == INSTALL_SOP_SCHEMA_SHA256


def _metadata_result(adapter_version: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        [],
        0,
        json.dumps(
            {
                "python": "3.12.0",
                "core": installer.MIN_CORE_VERSION,
                "adapter": adapter_version,
            }
        ),
        "",
    )


def _prepare_lifecycle(tmp_path, monkeypatch):
    install_root = tmp_path / "install-root"
    host = tmp_path / "Adobe Premiere Pro.exe"
    host.write_bytes(b"premiere")
    adobepy = tmp_path / "adobepy.exe"
    adobepy.write_bytes(b"runtime")
    monkeypatch.setenv("DCC_MCP_PREMIERE_INSTALL_ROOT", str(install_root))
    monkeypatch.setenv("DCC_MCP_PREMIERE_ADOBEPY", str(adobepy))
    monkeypatch.setenv("ADOBEPY_TOKEN", "test-token-that-must-never-be-reported")
    monkeypatch.setattr(
        installer,
        "resolve_host",
        lambda _value: installer.HostInstall(
            host,
            "25.6.0",
            tmp_path / "profile" / "25.0",
            "flag",
        ),
    )

    def build_bridge(_cli, destination):
        (destination / "dist").mkdir(parents=True)
        (destination / "manifest.json").write_text(
            '{"host":{"app":"PR","minVersion":"25.6.0"}}',
            encoding="utf-8",
        )
        (destination / "dist" / "main.js").write_text("bridge", encoding="utf-8")
        (destination / "adobepy.config.js").write_text(
            "token=test-token-that-must-never-be-reported",
            encoding="utf-8",
        )

    monkeypatch.setattr(installer, "_build_bridge", build_bridge)
    return install_root, host


def test_lifecycle_fixture_preserves_production_target_version_probe(tmp_path, monkeypatch):
    production_probe = installer._target_versions

    _prepare_lifecycle(tmp_path, monkeypatch)

    assert installer._target_versions is production_probe


def test_target_versions_accepts_exact_current_release(monkeypatch):
    monkeypatch.setattr(
        installer.subprocess,
        "run",
        lambda *_args, **_kwargs: _metadata_result(installer.__version__),
    )

    versions = installer._target_versions(Path(sys.executable))

    assert versions["adapter"] == installer.__version__


def test_target_versions_rejects_previous_adapter_release(monkeypatch):
    previous_release = "0.5.0"
    monkeypatch.setattr(
        installer.subprocess,
        "run",
        lambda *_args, **_kwargs: _metadata_result(previous_release),
    )

    with pytest.raises(installer.InstallFailure, match=f"expected {installer.__version__}"):
        installer._target_versions(Path(sys.executable))


def test_module_entrypoint_reports_preflight_as_install_sop_json(tmp_path):
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    missing_host = tmp_path / "Adobe Premiere Pro.exe"

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dcc_mcp_premiere",
            "status",
            "--json",
            "--dcc-path",
            str(missing_host),
            "--python",
            sys.executable,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )

    assert completed.returncode == 10
    result = json.loads(completed.stdout)
    # The report field is not the schema *artifact* revision (that one is 2 and
    # moves with core); it is the value the published schema pins via
    # `properties.schema_version.const`.
    assert result["schema_version"] == _published_schema_const()
    assert result["status"] == "failed"
    assert result["dcc_type"] == "premiere"
    assert result["verify"]["directly_usable"] is False
    expected_stage = "platform" if sys.platform.startswith("linux") else "host"
    assert result["verify"]["failure_stage"] == expected_stage
    assert result["next_steps"][0]["command"][:3] == [
        "dcc-mcp-premiere",
        "status",
        "--dcc-path",
    ]


def test_console_script_exposes_the_standard_lifecycle_surface():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert 'dcc-mcp-premiere = "dcc_mcp_premiere.cli:main"' in pyproject


def test_module_entrypoint_help_lists_the_lifecycle_without_error():
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")

    completed = subprocess.run(
        [sys.executable, "-m", "dcc_mcp_premiere", "--help"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )

    assert completed.returncode == 0
    for verb in ("install", "status", "verify", "uninstall", "upgrade", "serve"):
        assert verb in completed.stdout


def test_install_dry_run_is_non_mutating_and_reports_complete_plan(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)

    report, code, as_json = installer.run(
        [
            "install",
            "--dcc-path",
            str(host),
            "--python",
            sys.executable,
            "--json",
            "--dry-run",
        ]
    )

    assert code == 0
    assert as_json is True
    assert report["schema_version"] == _published_schema_const()
    assert report["status"] == "planned"
    assert report["installation_state"] == "fresh"
    assert report["premiere_version"] == "25.6.0"
    assert report["uxp_manifest_version"] == 5
    assert report["uxp_min_version"] == "25.6.0"
    assert report["adobepy_runtime_version"] == "0.25.0"
    assert report["token_configured"] is True
    assert report["next_steps"][0]["command"][-2:] == ["--json", "--yes"]
    assert not install_root.exists()


def test_reports_satisfy_the_published_schema(tmp_path, monkeypatch):
    from dcc_mcp_core.deployment import validate_install_sop_report

    # The validator runs through the native ABI, which a pure-Python core build
    # does not ship. The const assertion above stays unconditional; only this
    # whole-document check is allowed to stand down.
    native_core = pytest.importorskip("dcc_mcp_core._core")
    if not callable(getattr(native_core, "_validate_install_sop_report_json", None)):
        pytest.skip("resolved dcc-mcp-core has no Install SOP validator ABI")

    # Preflight path: a host that is not on disk is refused before anything
    # mutates, and the refusal is a report too. Run before `_prepare_lifecycle`
    # stubs `resolve_host`, which is what makes this path resolve at all.
    report, code, _as_json = installer.run(
        [
            "status",
            "--dcc-path",
            str(tmp_path / "Adobe Premiere Pro.exe"),
            "--python",
            sys.executable,
            "--json",
        ]
    )
    assert code == 10
    validate_install_sop_report(report)

    # Plan path: a non-mutating install dry run.
    _install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    report, code, _as_json = installer.run(
        [
            "install",
            "--dcc-path",
            str(host),
            "--python",
            sys.executable,
            "--json",
            "--dry-run",
        ]
    )
    assert code == 0
    validate_install_sop_report(report)


def test_install_status_uninstall_receipt_round_trip(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]

    installed, install_code, _ = installer.run(["install", *common, "--yes"])
    status, status_code, _ = installer.run(["status", *common])
    removed, remove_code, _ = installer.run(["uninstall", *common, "--yes"])
    absent, absent_code, _ = installer.run(["uninstall", *common, "--yes"])

    assert install_code == status_code == remove_code == absent_code == 0
    assert installed["verify"]["directly_usable"] is True
    assert status["installation_state"] == "current"
    assert removed["status"] == absent["status"] == "ok"
    assert not installer.plugin_path(install_root).exists()
    assert not installer.receipt_path(install_root).exists()


def test_receipt_failure_restores_previous_plugin_and_receipt(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    _, code, _ = installer.run(["install", *common, "--yes"])
    assert code == 0
    marker = installer.plugin_path(install_root) / "previous.txt"
    marker.write_text("keep me", encoding="utf-8")
    old_receipt = installer.receipt_path(install_root).read_bytes()

    def reject_receipt(*_args):
        raise OSError("receipt write failed")

    monkeypatch.setattr(installer, "_write_json_atomic", reject_receipt)
    report, failed_code, _ = installer.run(["upgrade", *common, "--yes"])

    assert failed_code == 30
    assert report["verify"]["failure_stage"] == "install"
    assert marker.read_text(encoding="utf-8") == "keep me"
    assert installer.receipt_path(install_root).read_bytes() == old_receipt


def test_install_repairs_a_receipted_missing_plugin_tree(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    _, install_code, _ = installer.run(["install", *common, "--yes"])
    assert install_code == 0
    removed = installer.safe_remove_tree(installer.plugin_path(install_root))
    assert removed["success"] is True

    planned, plan_code, _ = installer.run(["install", *common, "--dry-run"])
    repaired, repair_code, _ = installer.run(["install", *common, "--yes"])

    assert plan_code == repair_code == 0
    assert planned["installation_state"] == "repair"
    assert repaired["steps"][-1]["previous_state"] == "repair"
    assert installer.plugin_path(install_root).is_dir()


def test_failed_stage_commit_restores_previous_plugin_and_receipt(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    _, code, _ = installer.run(["install", *common, "--yes"])
    assert code == 0
    marker = installer.plugin_path(install_root) / "previous.txt"
    marker.write_text("keep me", encoding="utf-8")
    old_receipt = installer.receipt_path(install_root).read_bytes()
    real_replace = installer.os.replace

    def reject_stage(source, destination):
        source_path = Path(source)
        if source_path.name == "uxp-plugin" and Path(destination) == installer.plugin_path(
            install_root
        ):
            raise OSError("stage commit failed")
        return real_replace(source, destination)

    monkeypatch.setattr(installer.os, "replace", reject_stage)
    report, failed_code, _ = installer.run(["upgrade", *common, "--yes"])

    assert failed_code == 30
    assert report["verify"]["failure_stage"] == "install"
    assert marker.read_text(encoding="utf-8") == "keep me"
    assert installer.receipt_path(install_root).read_bytes() == old_receipt


def test_install_and_receipt_never_report_environment_token(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    report, code, _ = installer.run(
        ["install", "--dcc-path", str(host), "--python", sys.executable, "--json", "--yes"]
    )

    secret = "test-token-that-must-never-be-reported"
    assert code == 0
    assert secret not in json.dumps(report)
    assert secret not in installer.receipt_path(install_root).read_text(encoding="utf-8")


def test_verify_requires_uxp_session_then_typed_readiness(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    _, code, _ = installer.run(["install", *common, "--yes"])
    assert code == 0
    monkeypatch.undo()
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(installer, "_python_import_check", lambda _python: {"success": True})
    monkeypatch.setattr(installer, "_bootstrap_check", lambda _root: {"success": True})
    monkeypatch.setattr(
        installer,
        "probe_premiere",
        lambda **_kwargs: PremiereStatus(True, version="25.6.0"),
    )
    observed = {}

    def ready(**kwargs):
        observed.update(kwargs)
        return {"success": True, "status": "ready"}

    monkeypatch.setattr(installer, "wait_for_sidecar_ready", ready)
    verified, verify_code, _ = installer.run(["verify", *common])

    assert verify_code == 0
    assert verified["verify"]["directly_usable"] is True
    assert observed["dcc_type"] == "premiere"
    assert observed["probe_tool"] == "premiere_project__get_status"


def _make_verified_report(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    _, code, _ = installer.run(
        ["install", "--dcc-path", str(host), "--python", sys.executable, "--json", "--yes"]
    )
    assert code == 0
    monkeypatch.undo()
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(installer, "_python_import_check", lambda _python: {"success": True})
    monkeypatch.setattr(installer, "_bootstrap_check", lambda _root: {"success": True})
    monkeypatch.setattr(
        installer,
        "probe_premiere",
        lambda **_kwargs: PremiereStatus(True, version="25.6.0"),
    )
    return install_root, host


def test_verify_keeps_runtime_adapter_fail_closed_even_with_host_rpc_uri(tmp_path, monkeypatch):
    _install_root, host = _make_verified_report(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "wait_for_sidecar_ready",
        lambda **_kwargs: {"success": False, "status": "timeout", "last_status": "missing"},
    )
    monkeypatch.setattr(
        installer,
        "query_runtime_state",
        lambda **_kwargs: {
            "success": True,
            "entries": [
                {
                    "dcc_type": "premiere",
                    "instance_id": "premiere-live-1",
                    "role": "runtime",
                    "runtime_alive": True,
                    "dispatch_status": None,
                    "dispatch_ready": False,
                    "dispatch": {"reported": False, "status": "not_reported", "ready": None},
                    "host_rpc_uri": "http://127.0.0.1:47391",
                    "mcp_url": "http://127.0.0.1:9999/mcp",
                }
            ],
        },
    )
    probed = {}

    def fake_probe(mcp_url, tool_name, timeout_secs=3.0):
        probed.update(mcp_url=mcp_url, tool_name=tool_name, timeout_secs=timeout_secs)
        return {"success": True, "status": "ready"}

    monkeypatch.setattr(installer, "probe_sidecar_tool", fake_probe)
    report, code, _ = installer.run(
        ["verify", "--dcc-path", str(host), "--python", sys.executable, "--json"]
    )

    assert code == 40
    assert report["verify"]["directly_usable"] is False
    assert report["verify"]["failure_stage"] == "readiness"
    assert report["verify"]["readiness"]["role"] == "runtime"
    assert report["verify"]["readiness"]["status"] == "missing_host_identity"
    assert report["verify"]["readiness"]["probe_succeeded"] is True
    assert report["verify"]["readiness"]["host_rpc_uri_present"] is True
    assert report["verify"]["readiness"]["host_identity_verified"] is False
    assert probed["mcp_url"] == "http://127.0.0.1:9999/mcp"
    assert probed["tool_name"] == "premiere_project__get_status"


def test_verify_keeps_missing_host_identity_fail_closed_after_read_only_probe(
    tmp_path, monkeypatch
):
    _install_root, host = _make_verified_report(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "wait_for_sidecar_ready",
        lambda **_kwargs: {"success": False, "status": "timeout", "last_status": "missing"},
    )
    monkeypatch.setattr(
        installer,
        "query_runtime_state",
        lambda **_kwargs: {
            "success": True,
            "entries": [
                {
                    "dcc_type": "premiere",
                    "instance_id": "premiere-live-1",
                    "role": "runtime",
                    "runtime_alive": True,
                    "dispatch_status": None,
                    "dispatch_ready": False,
                    "dispatch": {"reported": False, "status": "not_reported", "ready": None},
                    "host_rpc_uri": None,
                    "mcp_url": "http://127.0.0.1:9999/mcp",
                }
            ],
        },
    )
    monkeypatch.setattr(
        installer,
        "probe_sidecar_tool",
        lambda _url, _tool, timeout_secs=3.0: {"success": True, "status": "ready"},
    )
    report, code, _ = installer.run(
        ["verify", "--dcc-path", str(host), "--python", sys.executable, "--json"]
    )

    assert code == 40
    assert report["verify"]["directly_usable"] is False
    assert report["verify"]["failure_stage"] == "readiness"
    assert report["verify"]["readiness"]["status"] == "missing_host_identity"
    assert report["verify"]["readiness"]["probe_succeeded"] is True
    assert report["verify"]["readiness"]["host_identity_verified"] is False


def test_verify_fails_closed_on_dead_ambiguous_and_missing_host_identity(tmp_path, monkeypatch):
    _install_root, host = _make_verified_report(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "wait_for_sidecar_ready",
        lambda **_kwargs: {"success": False, "status": "missing"},
    )

    # Dead/stale row
    monkeypatch.setattr(
        installer,
        "query_runtime_state",
        lambda **_kwargs: {
            "success": True,
            "entries": [{"dcc_type": "premiere", "role": "runtime", "runtime_alive": False}],
        },
    )
    report, code, _ = installer.run(
        ["verify", "--dcc-path", str(host), "--python", sys.executable, "--json"]
    )
    assert code == 40
    assert report["verify"]["readiness"]["status"] == "dead"

    # Ambiguous live rows
    monkeypatch.setattr(
        installer,
        "query_runtime_state",
        lambda **_kwargs: {
            "success": True,
            "entries": [
                {
                    "dcc_type": "premiere",
                    "role": "runtime",
                    "runtime_alive": True,
                    "mcp_url": "http://127.0.0.1:1/mcp",
                },
                {
                    "dcc_type": "premiere",
                    "role": "runtime",
                    "runtime_alive": True,
                    "mcp_url": "http://127.0.0.1:2/mcp",
                },
            ],
        },
    )
    report, code, _ = installer.run(
        ["verify", "--dcc-path", str(host), "--python", sys.executable, "--json"]
    )
    assert code == 40
    assert report["verify"]["readiness"]["status"] == "ambiguous"

    # Missing host identity (no instance_id)
    monkeypatch.setattr(
        installer,
        "query_runtime_state",
        lambda **_kwargs: {
            "success": True,
            "entries": [
                {
                    "dcc_type": "premiere",
                    "instance_id": "",
                    "role": "runtime",
                    "runtime_alive": True,
                    "dispatch_status": None,
                    "dispatch_ready": False,
                    "mcp_url": "http://127.0.0.1:9999/mcp",
                }
            ],
        },
    )
    report, code, _ = installer.run(
        ["verify", "--dcc-path", str(host), "--python", sys.executable, "--json"]
    )
    assert code == 40
    assert report["verify"]["readiness"]["status"] == "missing_host_identity"
    assert report["verify"]["failure_stage"] == "readiness"

    # Explicit non-ready dispatch_status
    monkeypatch.setattr(
        installer,
        "query_runtime_state",
        lambda **_kwargs: {
            "success": True,
            "entries": [
                {
                    "dcc_type": "premiere",
                    "instance_id": "premiere-live-1",
                    "role": "runtime",
                    "runtime_alive": True,
                    "dispatch_status": "unavailable",
                    "dispatch_ready": False,
                    "mcp_url": "http://127.0.0.1:9999/mcp",
                }
            ],
        },
    )
    report, code, _ = installer.run(
        ["verify", "--dcc-path", str(host), "--python", sys.executable, "--json"]
    )
    assert code == 40
    assert report["verify"]["readiness"]["status"] == "unavailable"
    assert report["verify"]["failure_stage"] == "readiness"


def test_verify_does_not_fallback_on_non_missing_sidecar_failure(tmp_path, monkeypatch):
    _install_root, host = _make_verified_report(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "wait_for_sidecar_ready",
        lambda **_kwargs: {"success": False, "status": "ambiguous", "message": "multiple sidecars"},
    )
    called = False

    def should_not_call(**_kwargs):
        nonlocal called
        called = True
        return {"success": True, "entries": []}

    monkeypatch.setattr(installer, "query_runtime_state", should_not_call)
    report, code, _ = installer.run(
        ["verify", "--dcc-path", str(host), "--python", sys.executable, "--json"]
    )

    assert code == 40
    assert report["verify"]["readiness"]["status"] == "ambiguous"
    assert called is False


def test_missing_uxp_session_fails_closed_without_restart_claim(tmp_path, monkeypatch):
    _install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": False,
            "failure_stage": "uxp_session",
            "failure_reason": "Premiere bridge session is not connected",
        },
    )
    report, code, _ = installer.run(
        ["verify", "--dcc-path", str(host), "--python", sys.executable, "--json"]
    )

    assert code == 40
    assert report["status"] == "failed"
    assert report["verify"]["failure_stage"] == "uxp_session"
    assert len(report["next_steps"]) == 1
    assert report["next_steps"][0]["id"] == "load-uxp-plugin-and-verify"
    assert report["status"] != "requires_restart"


def test_uninstall_refuses_unknown_unreceipted_plugin(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    target = installer.plugin_path(install_root)
    target.mkdir(parents=True)
    (target / "user-file.txt").write_text("preserve", encoding="utf-8")

    report, code, _ = installer.run(
        [
            "uninstall",
            "--dcc-path",
            str(host),
            "--python",
            sys.executable,
            "--json",
            "--yes",
        ]
    )

    assert code == 10
    assert report["verify"]["failure_stage"] in {"partial", "receipt"}
    assert (target / "user-file.txt").read_text(encoding="utf-8") == "preserve"


def test_uninstall_uses_receipted_host_identity_when_host_is_gone(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    _, install_code, _ = installer.run(
        [
            "install",
            "--dcc-path",
            str(host),
            "--python",
            sys.executable,
            "--json",
            "--yes",
        ]
    )
    assert install_code == 0

    def reject_host_discovery(_value):
        raise AssertionError("receipt-only uninstall must not rediscover a removed host")

    monkeypatch.setattr(installer, "resolve_host", reject_host_discovery)
    removed, remove_code, _ = installer.run(
        ["uninstall", "--python", sys.executable, "--json", "--yes"]
    )

    assert remove_code == 0
    assert removed["host_source"] == "receipt"
    assert not installer.plugin_path(install_root).exists()


def _mark_runtime_as_receipted(install_root: Path, monkeypatch) -> Path:
    runtime = installer.runtime_path(install_root)
    cli = runtime / "bin" / "adobepy.exe"
    cli.parent.mkdir(parents=True)
    cli.write_bytes(b"owned runtime")
    runtime_files = installer._file_manifest(runtime)
    receipt_file = installer.receipt_path(install_root)
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    receipt.update(
        {
            "runtime_owned": True,
            "runtime_path": str(runtime),
            "runtime_files": runtime_files,
            "runtime_digest": installer._manifest_digest(runtime_files),
            "adobepy_cli": str(cli),
        }
    )
    installer._write_json_atomic(receipt_file, receipt)
    monkeypatch.setenv("DCC_MCP_PREMIERE_ADOBEPY", str(cli))
    return cli


def test_status_detects_tampering_in_receipted_runtime(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    _, install_code, _ = installer.run(["install", *common, "--yes"])
    assert install_code == 0
    cli = _mark_runtime_as_receipted(install_root, monkeypatch)
    assert installer._installation_state(install_root) == "current"

    cli.write_bytes(b"tampered runtime")

    assert installer._installation_state(install_root) == "repair"


def test_upgrade_preserves_receipted_runtime_ownership(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    _, install_code, _ = installer.run(["install", *common, "--yes"])
    assert install_code == 0
    cli = _mark_runtime_as_receipted(install_root, monkeypatch)

    _, upgrade_code, _ = installer.run(["upgrade", *common, "--yes"])

    receipt = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))
    assert upgrade_code == 0
    assert receipt["runtime_owned"] is True
    assert Path(receipt["adobepy_cli"]) == cli


def test_uninstall_preserves_modified_receipted_runtime(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    _, install_code, _ = installer.run(["install", *common, "--yes"])
    assert install_code == 0
    cli = _mark_runtime_as_receipted(install_root, monkeypatch)
    cli.write_bytes(b"operator-modified runtime")

    report, uninstall_code, _ = installer.run(["uninstall", *common, "--yes"])

    assert uninstall_code == 10
    assert report["verify"]["failure_stage"] == "receipt"
    assert cli.is_file()
    assert installer.receipt_path(install_root).is_file()


LEGACY_RUNTIME_DIR = "adobepy-0.12.0-windows-x64"


def _prepared_installation(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    _, install_code, _ = installer.run(["install", *common, "--yes"])
    assert install_code == 0
    return install_root, host, common


def _mark_legacy_runtime_as_receipted(install_root, monkeypatch, version="0.12.0"):
    """Create a receipt for an installed adapter that still owns a previous runtime."""
    runtime = install_root / "runtime" / f"adobepy-{version}-windows-x64"
    cli = runtime / "bin" / "adobepy.exe"
    cli.parent.mkdir(parents=True)
    cli.write_bytes(f"legacy {version} runtime".encode())
    (runtime / "package-manifest.json").write_text(
        json.dumps({"name": "adobepy", "version": version, "runtime": "windows-x64"}),
        encoding="utf-8",
    )
    runtime_files = installer._file_manifest(runtime)
    receipt_file = installer.receipt_path(install_root)
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert receipt["adapter_version"] == installer.__version__
    receipt.update(
        {
            "runtime_owned": True,
            "runtime_path": str(runtime),
            "runtime_files": runtime_files,
            "runtime_digest": installer._manifest_digest(runtime_files),
            "adobepy_cli": str(cli),
        }
    )
    installer._write_json_atomic(receipt_file, receipt)
    monkeypatch.setenv("DCC_MCP_PREMIERE_ADOBEPY", str(cli))
    return runtime, cli


def _stub_new_runtime_download(monkeypatch):
    def download(archive):
        archive.write_bytes(b"new runtime archive")

    def extract(_archive, destination):
        runtime = destination / "staged-runtime"
        cli = runtime / "bin" / "adobepy.exe"
        cli.parent.mkdir(parents=True)
        cli.write_bytes(b"new 0.25.0 runtime")
        return runtime, cli

    monkeypatch.setattr(installer, "_download_runtime", download)
    monkeypatch.setattr(installer, "_extract_runtime", extract)


@pytest.mark.parametrize("version", ["0.12.0", "0.17.0", "0.18.0", "0.19.0"])
def test_legacy_runtime_receipt_upgrades_to_current(tmp_path, monkeypatch, version):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch, version)
    old_receipt = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))

    assert old_receipt["runtime_path"] == str(legacy)
    assert old_receipt["adapter_version"] == installer.__version__
    assert installer._installation_state(install_root) == "upgrade"

    _stub_new_runtime_download(monkeypatch)
    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 0
    receipt = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))
    assert receipt["runtime_owned"] is True
    assert Path(receipt["runtime_path"]) == installer.runtime_path(install_root)
    assert (
        Path(receipt["adobepy_cli"]) == installer.runtime_path(install_root) / "bin" / "adobepy.exe"
    )
    assert installer._installation_state(install_root) == "current"
    assert not legacy.exists()
    assert not legacy_cli.exists()
    assert (installer.runtime_path(install_root) / "bin" / "adobepy.exe").is_file()
    assert report["steps"][-1]["previous_state"] == "upgrade"


def test_upgrade_retires_receipted_legacy_runtime_with_a_missing_file(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    missing = legacy / "package-manifest.json"
    missing.unlink()
    assert legacy_cli.is_file()
    assert installer._installation_state(install_root) == "repair"
    _stub_new_runtime_download(monkeypatch)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 0
    assert report["steps"][-1]["previous_state"] == "repair"
    assert not legacy.exists()
    assert not missing.exists()
    target = installer.runtime_path(install_root)
    assert (target / "bin" / "adobepy.exe").read_bytes() == b"new 0.25.0 runtime"
    receipt = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))
    assert receipt["runtime_owned"] is True
    assert Path(receipt["runtime_path"]) == target
    assert installer._installation_state(install_root) == "current"


def test_modified_legacy_012_runtime_keeps_protection(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    legacy_cli.write_bytes(b"tampered legacy runtime")

    assert installer._installation_state(install_root) == "repair"

    report, code, _ = installer.run(["uninstall", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "receipt"
    assert legacy_cli.read_bytes() == b"tampered legacy runtime"
    assert legacy.is_dir()
    assert installer.receipt_path(install_root).is_file()


def test_legacy_upgrade_refuses_existing_unknown_new_runtime_directory(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    new_runtime = installer.runtime_path(install_root)
    new_runtime.mkdir(parents=True)
    sentinel = new_runtime / "unknown-operator-file.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    old_receipt = installer.receipt_path(install_root).read_bytes()

    assert installer._installation_state(install_root) == "partial"

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert legacy.is_dir()
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert not (new_runtime / "bin").exists()


@pytest.mark.parametrize("version", ["0.12.0", "0.17.0", "0.18.0", "0.19.0"])
def test_failed_legacy_upgrade_restores_the_install(tmp_path, monkeypatch, version):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch, version)
    old_receipt = installer.receipt_path(install_root).read_bytes()
    old_plugin_manifest = (installer.plugin_path(install_root) / "manifest.json").read_bytes()
    _stub_new_runtime_download(monkeypatch)
    real_replace = installer.os.replace

    def reject_new_runtime(source, destination):
        if Path(destination).resolve() == installer.runtime_path(install_root).resolve():
            raise OSError("stage runtime commit failed")
        return real_replace(source, destination)

    monkeypatch.setattr(installer.os, "replace", reject_new_runtime)
    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 30
    assert report["verify"]["failure_stage"] == "install"
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert legacy_cli.read_bytes() == f"legacy {version} runtime".encode()
    assert (
        installer.plugin_path(install_root) / "manifest.json"
    ).read_bytes() == old_plugin_manifest
    assert not installer.runtime_path(install_root).exists()
    assert installer._installation_state(install_root) == "upgrade"


def test_uninstall_removes_a_valid_legacy_012_runtime(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)

    report, code, _ = installer.run(["uninstall", *common, "--yes"])

    assert code == 0
    assert report["status"] == "ok"
    assert not legacy.exists()
    assert not installer.plugin_path(install_root).exists()
    assert not installer.receipt_path(install_root).exists()


def test_receipt_runtime_path_outside_runtime_root_is_rejected(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    receipt_file = installer.receipt_path(install_root)
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    receipt["runtime_path"] = str(tmp_path / "outside-runtime")
    installer._write_json_atomic(receipt_file, receipt)

    assert installer._installation_state(install_root) == "partial"

    report, code, _ = installer.run(["uninstall", *common, "--yes"])
    assert code == 10
    assert report["verify"]["failure_stage"] == "receipt"
    assert legacy.is_dir()


@pytest.mark.parametrize(
    "repair_cause", ["old_runtime_modified", "plugin_modified", "plugin_missing"]
)
def test_repair_state_cannot_bypass_unknown_runtime_target_guard(
    tmp_path, monkeypatch, repair_cause
):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    plugin = installer.plugin_path(install_root)
    if repair_cause == "old_runtime_modified":
        legacy_cli.write_bytes(b"tampered legacy runtime")
    elif repair_cause == "plugin_modified":
        (plugin / "manifest.json").write_bytes(b"tampered plugin manifest")
    else:
        removed = installer.safe_remove_tree(plugin)
        assert removed["success"] is True
    assert installer._installation_state(install_root) == "repair"
    plugin_snapshot = (
        (plugin / "manifest.json").read_bytes() if (plugin / "manifest.json").is_file() else None
    )
    new_runtime = installer.runtime_path(install_root)
    new_runtime.mkdir(parents=True)
    sentinel = new_runtime / "unknown-user-file.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    old_receipt = installer.receipt_path(install_root).read_bytes()

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert installer._installation_state(install_root) == "repair"
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert legacy.is_dir() and legacy_cli.is_file()
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    after_plugin = (
        (plugin / "manifest.json").read_bytes() if (plugin / "manifest.json").is_file() else None
    )
    assert after_plugin == plugin_snapshot


def test_upgrade_refuses_current_runtime_with_added_user_file(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    cli = _mark_runtime_as_receipted(install_root, monkeypatch)
    extra = cli.parent.parent / "user-additions.txt"
    extra.write_text("keep me", encoding="utf-8")
    assert installer._installation_state(install_root) == "repair"
    old_receipt = installer.receipt_path(install_root).read_bytes()
    old_plugin = (installer.plugin_path(install_root) / "manifest.json").read_bytes()
    before = installer._file_manifest(installer.runtime_path(install_root))

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert extra.read_text(encoding="utf-8") == "keep me"
    assert installer._file_manifest(installer.runtime_path(install_root)) == before
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert (installer.plugin_path(install_root) / "manifest.json").read_bytes() == old_plugin


def test_upgrade_repairs_receipted_runtime_with_a_missing_file(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    cli = _mark_runtime_as_receipted(install_root, monkeypatch)
    cli.unlink()
    assert installer._installation_state(install_root) == "repair"
    _stub_new_runtime_download(monkeypatch)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 0
    assert installer._installation_state(install_root) == "current"
    receipt = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))
    assert Path(receipt["runtime_path"]) == installer.runtime_path(install_root)
    assert (installer.runtime_path(install_root) / "bin" / "adobepy.exe").is_file()
    assert report["steps"][-1]["previous_state"] == "repair"


def test_runtime_target_added_during_staging_is_refused(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    _stub_new_runtime_download(monkeypatch)
    old_receipt = installer.receipt_path(install_root).read_bytes()
    old_plugin = (installer.plugin_path(install_root) / "manifest.json").read_bytes()
    original_build = installer._build_bridge
    target = installer.runtime_path(install_root)

    def build_then_add_target(cli, destination):
        original_build(cli, destination)
        target.mkdir(parents=True, exist_ok=True)
        (target / "added-during-staging.txt").write_text("keep me", encoding="utf-8")

    monkeypatch.setattr(installer, "_build_bridge", build_then_add_target)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert (target / "added-during-staging.txt").read_text(encoding="utf-8") == "keep me"
    assert not (target / "bin").exists()
    assert legacy.is_dir()
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert (installer.plugin_path(install_root) / "manifest.json").read_bytes() == old_plugin


def test_legacy_runtime_added_during_staging_is_refused(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    _stub_new_runtime_download(monkeypatch)
    old_receipt = installer.receipt_path(install_root).read_bytes()
    old_plugin = (installer.plugin_path(install_root) / "manifest.json").read_bytes()
    original_build = installer._build_bridge
    target = installer.runtime_path(install_root)

    def build_then_add_legacy_file(cli, destination):
        original_build(cli, destination)
        (legacy / "added-during-staging.txt").write_text("keep me", encoding="utf-8")

    monkeypatch.setattr(installer, "_build_bridge", build_then_add_legacy_file)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert (legacy / "added-during-staging.txt").read_text(encoding="utf-8") == "keep me"
    assert legacy.is_dir() and legacy_cli.is_file()
    assert not target.exists()
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert (installer.plugin_path(install_root) / "manifest.json").read_bytes() == old_plugin


def test_runtime_digest_mismatch_is_not_silently_replaced(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    cli = _mark_runtime_as_receipted(install_root, monkeypatch)
    receipt_file = installer.receipt_path(install_root)
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    receipt["runtime_digest"] = "0" * 64
    installer._write_json_atomic(receipt_file, receipt)
    old_receipt = receipt_file.read_bytes()
    assert installer._installation_state(install_root) == "repair"

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert cli.is_file()
    assert receipt_file.read_bytes() == old_receipt


def test_fresh_install_refuses_an_unknown_existing_runtime_directory(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]
    target = installer.runtime_path(install_root)
    target.mkdir(parents=True)
    sentinel = target / "unknown-user-file.txt"
    sentinel.write_text("keep me", encoding="utf-8")

    report, code, _ = installer.run(["install", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert not installer.plugin_path(install_root).exists()
    assert not installer.receipt_path(install_root).exists()


@pytest.mark.parametrize("layout", ["current", "legacy"])
def test_runtime_target_regular_file_is_rejected_without_changes(tmp_path, monkeypatch, layout):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    if layout == "current":
        _mark_runtime_as_receipted(install_root, monkeypatch)
        legacy = None
    else:
        legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    target = installer.runtime_path(install_root)
    if target.exists():
        removed = installer.safe_remove_tree(target)
        assert removed["success"] is True
    target.write_bytes(b"user-owned regular file")
    old_receipt = installer.receipt_path(install_root).read_bytes()
    old_plugin = (installer.plugin_path(install_root) / "manifest.json").read_bytes()
    state_before = installer._installation_state(install_root)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert target.is_file()
    assert target.read_bytes() == b"user-owned regular file"
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert (installer.plugin_path(install_root) / "manifest.json").read_bytes() == old_plugin
    assert installer._installation_state(install_root) == state_before
    if legacy is not None:
        assert legacy.is_dir()


def test_target_file_before_first_snapshot_is_refused(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    _stub_new_runtime_download(monkeypatch)
    target = installer.runtime_path(install_root)
    added = target / "appeared-before-first-snapshot.txt"
    original_snapshot = installer._runtime_directory_snapshot
    calls = {"target": 0}

    def snapshot_with_target_file(runtime):
        if runtime == target and calls["target"] == 0:
            calls["target"] += 1
            target.mkdir(parents=True, exist_ok=True)
            added.write_text("keep me", encoding="utf-8")
        return original_snapshot(runtime)

    monkeypatch.setattr(installer, "_runtime_directory_snapshot", snapshot_with_target_file)
    old_receipt = installer.receipt_path(install_root).read_bytes()
    old_plugin = (installer.plugin_path(install_root) / "manifest.json").read_bytes()

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert calls["target"] == 1
    assert added.read_text(encoding="utf-8") == "keep me"
    assert not (target / "bin").exists()
    assert legacy.is_dir()
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert (installer.plugin_path(install_root) / "manifest.json").read_bytes() == old_plugin


def test_legacy_runtime_file_before_first_snapshot_is_refused(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    _stub_new_runtime_download(monkeypatch)
    added = legacy / "appeared-before-first-snapshot.txt"
    original_snapshot = installer._runtime_directory_snapshot
    calls = {"legacy": 0}

    def snapshot_with_legacy_file(runtime):
        if runtime == legacy and calls["legacy"] == 0:
            calls["legacy"] += 1
            added.write_text("keep me", encoding="utf-8")
        return original_snapshot(runtime)

    monkeypatch.setattr(installer, "_runtime_directory_snapshot", snapshot_with_legacy_file)
    old_receipt = installer.receipt_path(install_root).read_bytes()
    old_plugin = (installer.plugin_path(install_root) / "manifest.json").read_bytes()
    target = installer.runtime_path(install_root)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert calls["legacy"] == 1
    assert added.read_text(encoding="utf-8") == "keep me"
    assert legacy.is_dir() and legacy_cli.is_file()
    assert not target.exists()
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert (installer.plugin_path(install_root) / "manifest.json").read_bytes() == old_plugin


def test_target_file_after_final_snapshot_before_swap_rolls_back(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    _stub_new_runtime_download(monkeypatch)
    target = installer.runtime_path(install_root)
    added = target / "appeared-after-final-snapshot.txt"
    old_receipt = installer.receipt_path(install_root).read_bytes()
    old_plugin = (installer.plugin_path(install_root) / "manifest.json").read_bytes()
    original_replace = installer.os.replace
    injected = {"done": False}

    def add_target_file_before_first_replace(source, destination):
        if not injected["done"] and Path(source) == legacy:
            injected["done"] = True
            target.mkdir(parents=True, exist_ok=True)
            added.write_text("keep me", encoding="utf-8")
        return original_replace(source, destination)

    monkeypatch.setattr(installer.os, "replace", add_target_file_before_first_replace)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert injected["done"] is True
    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert added.read_text(encoding="utf-8") == "keep me"
    assert not (target / "bin").exists()
    assert legacy.is_dir() and legacy_cli.is_file()
    assert installer.receipt_path(install_root).read_bytes() == old_receipt
    assert (installer.plugin_path(install_root) / "manifest.json").read_bytes() == old_plugin


def test_reused_runtime_receipt_does_not_claim_file_added_during_plugin_switch(
    tmp_path, monkeypatch
):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    _mark_runtime_as_receipted(install_root, monkeypatch)
    before = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))
    user_note = installer.runtime_path(install_root) / "user-note.txt"
    original_replace = installer.os.replace
    injected = {"done": False}

    def replace_and_add_runtime_file(source, destination):
        result = original_replace(source, destination)
        if not injected["done"] and Path(destination) == installer.plugin_path(install_root):
            injected["done"] = True
            user_note.write_text("keep me", encoding="utf-8")
        return result

    monkeypatch.setattr(installer.os, "replace", replace_and_add_runtime_file)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 0
    assert injected["done"] is True
    assert user_note.read_text(encoding="utf-8") == "keep me"
    receipt = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))
    assert receipt["runtime_files"] == before["runtime_files"]
    assert receipt["runtime_digest"] == before["runtime_digest"]
    assert "user-note.txt" not in {entry["path"] for entry in receipt["runtime_files"]}
    assert installer._installation_state(install_root) == "repair"

    uninstall_report, uninstall_code, _ = installer.run(["uninstall", *common, "--yes"])
    assert uninstall_code == 10
    assert uninstall_report["verify"]["failure_stage"] == "receipt"
    assert user_note.is_file()
    assert installer.runtime_path(install_root).is_dir()
    assert installer.receipt_path(install_root).is_file()


def test_staged_runtime_receipt_does_not_claim_file_added_after_swap(tmp_path, monkeypatch):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    _legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    _stub_new_runtime_download(monkeypatch)
    target = installer.runtime_path(install_root)
    user_note = target / "user-note.txt"
    original_replace = installer.os.replace
    injected = {"done": False}
    staged_files = []

    def replace_and_add_target_file(source, destination):
        nonlocal staged_files
        result = original_replace(source, destination)
        if not injected["done"] and Path(destination) == target:
            staged_files = installer._file_manifest(target)
            injected["done"] = True
            user_note.write_text("keep me", encoding="utf-8")
        return result

    monkeypatch.setattr(installer.os, "replace", replace_and_add_target_file)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 0
    assert injected["done"] is True
    assert user_note.read_text(encoding="utf-8") == "keep me"
    receipt = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))
    assert staged_files
    assert receipt["runtime_files"] == staged_files
    assert "user-note.txt" not in {entry["path"] for entry in receipt["runtime_files"]}
    assert receipt["runtime_digest"] == installer._manifest_digest(staged_files)
    assert installer._installation_state(install_root) == "repair"

    uninstall_report, uninstall_code, _ = installer.run(["uninstall", *common, "--yes"])
    assert uninstall_code == 10
    assert uninstall_report["verify"]["failure_stage"] == "receipt"
    assert user_note.is_file()
    assert target.is_dir()
    assert installer.receipt_path(install_root).is_file()


def _stage_bridge_manifest(destination: Path, manifest: dict) -> None:
    (destination / "dist").mkdir(parents=True)
    (destination / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (destination / "dist" / "main.js").write_text("bridge", encoding="utf-8")
    (destination / "adobepy.config.js").write_text("config", encoding="utf-8")


@pytest.mark.parametrize("host_app", ["PR", "premierepro"])
def test_bridge_stage_accepts_premiere_uxp_manifest_host_ids(tmp_path, monkeypatch, host_app):
    monkeypatch.setenv("ADOBEPY_TOKEN", "test-token")
    destination = tmp_path / "bridge"
    _stage_bridge_manifest(
        destination,
        {"manifestVersion": 5, "host": {"app": host_app, "minVersion": "25.6.0"}},
    )
    monkeypatch.setattr(
        installer.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "", ""),
    )

    installer._build_bridge(tmp_path / "adobepy.exe", destination)


@pytest.mark.parametrize("broker_url", [None, "http://127.0.0.1:47391"])
def test_bridge_stage_uses_premiere_cli_default_or_configured_url(
    tmp_path, monkeypatch, broker_url
):
    from importlib.resources import files

    monkeypatch.setenv("ADOBEPY_TOKEN", "test-token")
    if broker_url is None:
        monkeypatch.delenv("ADOBEPY_BROKER_URL", raising=False)
    else:
        monkeypatch.setenv("ADOBEPY_BROKER_URL", broker_url)
    destination = tmp_path / "bridge"
    source = files("adobe").joinpath("_bridges", "uxp", "premiere")
    manifest = json.loads(source.joinpath("manifest.json").read_text(encoding="utf-8"))
    assert manifest["host"]["app"] == "premierepro"
    _stage_bridge_manifest(destination, manifest)

    def run(cmd, **kwargs):
        if broker_url is None:
            assert "--broker-url" not in cmd
        else:
            assert cmd[cmd.index("--broker-url") + 1] == broker_url
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(installer.subprocess, "run", run)

    installer._build_bridge(tmp_path / "adobepy.exe", destination)


def test_bridge_stage_pins_subprocess_cwd_to_cli_parent_ignoring_caller_checkout(
    tmp_path, monkeypatch
):
    from importlib.resources import files

    monkeypatch.setenv("ADOBEPY_TOKEN", "test-token")

    old_checkout = tmp_path / "old-checkout"
    old_bridge = old_checkout / "bridges" / "uxp" / "premiere"
    (old_bridge / "dist").mkdir(parents=True)
    (old_checkout / "python").mkdir(parents=True)
    (old_bridge / "manifest.json").write_text(
        json.dumps({"manifestVersion": 5, "host": {"app": "PR", "minVersion": "25.6.0"}}),
        encoding="utf-8",
    )
    old_main_js = b"legacy 0.12 bridge sentinel"
    (old_bridge / "dist" / "main.js").write_bytes(old_main_js)

    runtime_root = tmp_path / "adobepy-0.25.0-windows-x64"
    cli = runtime_root / "bin" / "adobepy.exe"
    cli.parent.mkdir(parents=True)
    cli.write_bytes(b"managed cli")
    (runtime_root / "python").mkdir(parents=True)
    new_bridge = runtime_root / "bridges" / "uxp" / "premiere"
    (new_bridge / "dist").mkdir(parents=True)
    source = files("adobe").joinpath("_bridges", "uxp", "premiere")
    expected_manifest = source.joinpath("manifest.json").read_bytes()
    expected_main_js = source.joinpath("dist", "main.js").read_bytes()
    (new_bridge / "manifest.json").write_bytes(expected_manifest)
    (new_bridge / "dist" / "main.js").write_bytes(expected_main_js)

    captured: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        captured["cwd"] = kwargs.get("cwd")
        cwd = Path(kwargs["cwd"]) if kwargs.get("cwd") is not None else Path.cwd()
        dest = Path(cmd[cmd.index("--dest") + 1])
        # Mirror adobepy-cli's find_repo_root(): prefer cwd ancestors before cli.parent ancestors.
        selected = None
        for start in (cwd.resolve(), Path(cmd[0]).resolve().parent):
            for candidate in (start, *start.parents):
                if (candidate / "bridges").is_dir() and (candidate / "python").is_dir():
                    selected = candidate / "bridges" / "uxp" / "premiere"
                    break
            if selected is not None:
                break
        assert selected is not None
        (dest / "dist").mkdir(parents=True, exist_ok=True)
        (dest / "manifest.json").write_bytes((selected / "manifest.json").read_bytes())
        (dest / "dist" / "main.js").write_bytes((selected / "dist" / "main.js").read_bytes())
        (dest / "adobepy.config.js").write_text("config", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.chdir(old_checkout)
    monkeypatch.setattr(installer.subprocess, "run", fake_run)

    destination = tmp_path / "staged-bridge"
    installer._build_bridge(cli, destination)

    assert captured["cwd"] == cli.parent
    staged_main_js = (destination / "dist" / "main.js").read_bytes()
    assert staged_main_js == expected_main_js
    assert staged_main_js != old_main_js


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        (
            {"manifestVersion": 4, "host": {"app": "PR", "minVersion": "25.6.0"}},
            "manifest v5",
        ),
        (
            {"manifestVersion": 5, "host": {"app": "PS", "minVersion": "25.6.0"}},
            "does not target Premiere",
        ),
        (
            {"manifestVersion": 5, "host": {"app": "premierepro", "minVersion": "25.5.0"}},
            "host version floor",
        ),
        (
            {"manifestVersion": 5, "host": {"app": ["premierepro"], "minVersion": "25.6.0"}},
            "does not target Premiere",
        ),
        ({"manifestVersion": 5, "host": []}, "does not target Premiere"),
        ([], "manifest is invalid"),
        ("not-an-object", "manifest is invalid"),
        (None, "manifest is invalid"),
    ],
)
def test_bridge_stage_rejects_an_incompatible_uxp_manifest(
    tmp_path, monkeypatch, manifest, message
):
    monkeypatch.setenv("ADOBEPY_TOKEN", "test-token")
    destination = tmp_path / "bridge"
    _stage_bridge_manifest(destination, manifest)
    monkeypatch.setattr(
        installer.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "", ""),
    )

    with pytest.raises(installer.InstallFailure, match=message) as raised:
        installer._build_bridge(tmp_path / "adobepy.exe", destination)

    assert raised.value.exit_code == 30
    assert raised.value.stage == "bridge"


def test_linux_host_preflight_is_explicit(monkeypatch):
    monkeypatch.setattr(installer.sys, "platform", "linux")

    with pytest.raises(installer.InstallFailure, match="not available on Linux") as raised:
        installer.resolve_host(None)

    assert raised.value.exit_code == 10
    assert raised.value.stage == "platform"


def test_linux_lifecycle_preflight_fails_closed_without_writes(tmp_path, monkeypatch):
    install_root = tmp_path / "install-root"
    monkeypatch.setenv("DCC_MCP_PREMIERE_INSTALL_ROOT", str(install_root))
    monkeypatch.setattr(installer.sys, "platform", "linux")

    report, code, _ = installer.run(
        [
            "status",
            "--json",
            "--dcc-path",
            str(tmp_path / "Adobe Premiere Pro"),
            "--python",
            sys.executable,
        ]
    )

    assert code == 10
    assert report["verify"]["failure_stage"] == "platform"
    assert report["verify"]["directly_usable"] is False
    assert not install_root.exists()


def test_download_runtime_refuses_non_windows_platform(tmp_path, monkeypatch):
    archive = tmp_path / "adobepy-runtime.zip"

    def fail_urlopen(*_args, **_kwargs):
        raise AssertionError("network download must not be attempted on non-Windows platforms")

    monkeypatch.setattr(installer.urllib.request, "urlopen", fail_urlopen)
    with monkeypatch.context() as patched:
        patched.setattr(installer.os, "name", "posix")
        with pytest.raises(installer.InstallFailure, match="Windows x64") as raised:
            installer._download_runtime(archive)

    assert raised.value.exit_code == 10
    assert raised.value.stage == "runtime"
    assert not archive.exists()


def test_windows_version_resource_words_are_decoded_in_file_version_order():
    assert installer._format_windows_version(25 << 16 | 6, 3 << 16 | 17) == "25.6.3.17"


def test_install_runbook_declares_the_sop_version_marker():
    header = (ROOT / "install.md").read_text(encoding="utf-8")[:4096]
    assert header.count("<!-- install-sop-version: 1 -->") == 1


def test_second_identical_install_converges_without_changing_receipt(tmp_path, monkeypatch):
    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        installer,
        "verify_install",
        lambda *_args: {
            "directly_usable": True,
            "failure_stage": None,
            "failure_reason": None,
        },
    )
    common = ["--dcc-path", str(host), "--python", sys.executable, "--json"]

    first, first_code, _ = installer.run(["install", *common, "--yes"])
    first_receipt = installer.receipt_path(install_root).read_bytes()
    first_files = sorted(
        path.relative_to(installer.plugin_path(install_root)).as_posix()
        for path in installer.plugin_path(install_root).rglob("*")
    )
    second, second_code, _ = installer.run(["install", *common, "--yes"])

    assert first_code == second_code == 0
    assert first["steps"][-1]["previous_state"] == "fresh"
    assert second["status"] == "ok"
    assert second["verify"]["directly_usable"] is True
    assert installer.receipt_path(install_root).read_bytes() == first_receipt
    assert (
        sorted(
            path.relative_to(installer.plugin_path(install_root)).as_posix()
            for path in installer.plugin_path(install_root).rglob("*")
        )
        == first_files
    )


def test_cli_normalizes_verb_case_before_parsing_flags(tmp_path, monkeypatch):
    from dcc_mcp_premiere import cli

    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)

    report, code, as_json = cli.run(
        ["INSTALL", "--dcc-path", str(host), "--python", sys.executable, "--json", "--dry-run"]
    )

    assert code == 0
    assert as_json is True
    assert report["status"] == "planned"
    assert report["verb"] == "install"
    assert not install_root.exists()


def test_cli_main_normalizes_verb_case_and_prints_json(tmp_path, monkeypatch, capsys):
    from dcc_mcp_premiere import cli

    install_root, host = _prepare_lifecycle(tmp_path, monkeypatch)

    code = cli.main(
        ["INSTALL", "--dcc-path", str(host), "--python", sys.executable, "--json", "--dry-run"]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "planned"
    assert report["verb"] == "install"
    assert not install_root.exists()


def test_receipt_runtime_path_rejects_linked_runtime_root_and_dir(tmp_path, monkeypatch):
    import stat as stat_mod
    from types import SimpleNamespace

    install_root = tmp_path / "install-root"
    runtime_root = install_root / "runtime"
    runtime_dir = runtime_root / LEGACY_RUNTIME_DIR
    runtime_dir.mkdir(parents=True)
    receipt = {"runtime_path": str(runtime_dir)}

    assert installer._receipt_runtime_path(install_root, receipt) == runtime_dir.resolve()

    real_lstat = installer.os.lstat

    def symlink_lstat(target):
        def fake_lstat(path):
            if Path(path) == target:
                return SimpleNamespace(st_mode=stat_mod.S_IFLNK | 0o777, st_file_attributes=0)
            return real_lstat(path)

        return fake_lstat

    monkeypatch.setattr(installer.os, "lstat", symlink_lstat(runtime_root))
    assert installer._receipt_runtime_path(install_root, receipt) is None

    monkeypatch.setattr(installer.os, "lstat", symlink_lstat(runtime_dir))
    assert installer._receipt_runtime_path(install_root, receipt) is None

    with monkeypatch.context() as patched:
        runtime_root_str = os.fspath(runtime_root)
        patched.setattr(installer.os, "name", "nt")
        patched.setattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400, raising=False)

        def junction_lstat(path):
            if os.fspath(path) == runtime_root_str:
                return SimpleNamespace(st_mode=stat_mod.S_IFDIR | 0o755, st_file_attributes=0x0400)
            return real_lstat(path)

        patched.setattr(installer.os, "lstat", junction_lstat)
        assert installer._is_link_or_junction(runtime_root) is True


def test_upgrade_refuses_to_retire_runtime_under_linked_runtime_root(tmp_path, monkeypatch):
    import stat as stat_mod
    from types import SimpleNamespace

    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    _stub_new_runtime_download(monkeypatch)
    runtime_root = install_root / "runtime"
    real_lstat = installer.os.lstat

    def linked_runtime_lstat(path):
        if Path(path) == runtime_root:
            return SimpleNamespace(st_mode=stat_mod.S_IFLNK | 0o777, st_file_attributes=0)
        return real_lstat(path)

    monkeypatch.setattr(installer.os, "lstat", linked_runtime_lstat)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == 10
    assert report["verify"]["failure_stage"] == "partial"
    assert legacy.is_dir()


@pytest.mark.parametrize(
    ("requires_restart", "expected_code", "expected_status", "expected_step_status"),
    [
        (False, 0, "ok", "warning"),
        (True, 50, "requires_restart", "requires_restart"),
    ],
)
def test_post_commit_retired_backup_cleanup_failure_reports_warning(
    tmp_path,
    monkeypatch,
    requires_restart,
    expected_code,
    expected_status,
    expected_step_status,
):
    install_root, _host, common = _prepared_installation(tmp_path, monkeypatch)
    _legacy, _legacy_cli = _mark_legacy_runtime_as_receipted(install_root, monkeypatch)
    _stub_new_runtime_download(monkeypatch)
    real_remove = installer.safe_remove_tree
    leftover_paths = []

    def fail_backup_remove(path):
        candidate = Path(path)
        if candidate.name.startswith(f".{LEGACY_RUNTIME_DIR}.") and candidate.name.endswith(
            ".backup"
        ):
            leftover_paths.append(candidate)
            return {
                "success": False,
                "requires_restart": requires_restart,
                "message": "Premiere holds a lock" if requires_restart else "Backup cleanup failed",
            }
        return real_remove(path)

    monkeypatch.setattr(installer, "safe_remove_tree", fail_backup_remove)

    report, code, _ = installer.run(["upgrade", *common, "--yes"])

    assert code == expected_code
    assert report["status"] == expected_status
    assert len(leftover_paths) == 1
    assert leftover_paths[0].is_dir()
    receipt = json.loads(installer.receipt_path(install_root).read_text(encoding="utf-8"))
    assert Path(receipt["runtime_path"]).resolve() == installer.runtime_path(install_root).resolve()
    assert report["warnings"] == [
        {
            "stage": "cleanup",
            "path": str(leftover_paths[0]),
            "message": "Premiere holds a lock" if requires_restart else "Backup cleanup failed",
            "requires_restart": requires_restart,
        }
    ]
    cleanup_steps = [step for step in report["steps"] if step["id"] == "cleanup"]
    assert len(cleanup_steps) == 1
    assert cleanup_steps[0]["status"] == expected_step_status
    assert str(leftover_paths[0]) in cleanup_steps[0]["message"]
