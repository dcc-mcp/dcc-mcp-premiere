# DCC Buddy for Premiere Pro

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/dcc-mcp-premiere-dark.svg">
    <img src="docs/assets/dcc-mcp-premiere.svg" alt="DCC Buddy for Premiere Pro" width="600">
  </picture>
</p>

Typed DCC Buddy control for Adobe Premiere Pro through the shared `adobepy`
broker and Adobe's UXP runtime. The adapter exposes bounded project, media,
timeline, marker, save, frame-export, and AME queue operations. It deliberately
does not expose raw JavaScript, `evalJs`, shell commands, or arbitrary UXP calls.

![Premiere Pro typed project and timeline workflow](docs/images/premiere-showcase.webp)

_Illustrative workflow generated with OpenAI ImageGen from the retained source in `docs/images/sources`; it is not a Premiere Pro screenshot or host-validation artifact._

<!-- dcc-mcp-coverage-pointer:start -->
<!-- Generated from dcc-mcp-catalog.yml by scripts/generate_adapter_pointer.py in dcc-mcp/dcc-mcp-core. Do not edit by hand. -->
## Part of the DCC Buddy host matrix

**dcc-mcp-premiere** — Adobe Premiere Pro adapter for DCC Buddy.

It is one of **51 host adapters** in the DCC Buddy catalog. Every adapter speaks the
same MCP protocol and builds on the same core runtime contract; each one exposes the
tools its own host needs on top of that.

- [All host adapters and install metadata](https://dcc-mcp.github.io/ecosystem)
- [Host matrix on the core README](https://github.com/dcc-mcp/dcc-mcp-core#readme)
- [Showcase](https://dcc-mcp.github.io/showcase)

This block is generated from the catalog entry in
[`dcc-mcp-catalog.yml`](https://github.com/dcc-mcp/dcc-mcp-core/blob/main/dcc-mcp-catalog.yml).
Re-run the generator after changing the catalog.
<!-- dcc-mcp-coverage-pointer:end -->

## Agent workflow

Shell-capable agents should use the shared gateway through `dccmcp`;
IDE users may continue to use the MCP endpoint. Prefer typed skills and tools
over raw scripts.

If the CLI is missing, ask the user before downloading or installing it. Follow
the [official CLI bootstrap and installation guide](https://github.com/dcc-mcp/dcc-mcp-cli#install),
using the official installer after reviewing it. Do not pipe remote
scripts into a shell or bypass the machine's script execution policy.

Keep an official CLI installation current through the release manifest:

```bash
dccmcp update check
dccmcp update
```

`update` checks, downloads, and stages the CLI for a subsequent operational
invocation; it does not update or restart a running `dcc-mcp-server`. Update
that server in its own environment. The current CLI also provides
`dcc-mcp-cli` as a compatibility command; older installations can use the
official installer to obtain `dccmcp`.

Replace `TASK_DESCRIPTION`, `TOOL_SLUG`, `TASK_ID`, and the example JSON with
the task, discovered tool, stable task session identifier, and arguments from
that tool's schema before running these examples:

```bash
dccmcp dcc-types
dccmcp list
dccmcp search --query "TASK_DESCRIPTION" --dcc-type premiere
dccmcp describe TOOL_SLUG
dccmcp call TOOL_SLUG --json '{"key":"value"}' --require-gateway --agent-session-id TASK_ID
```

`dcc-types` reports release-catalog support; `list` reports live sessions. If a
tool belongs to the inactive `premiere-project` skill, load it with
`dccmcp load-skill premiere-project --dcc-type premiere`, then search again.

For post-task review, query only the bounded statistics for that task session:

```bash
dccmcp stats --range 24h --dcc-type premiere --session-id TASK_ID
```

Use this evidence to review Skill improvements, not as proof of native Premiere
acceptance. The real-host acceptance boundary below remains unchanged.

## Install

Follow the [installation and lifecycle guide](https://github.com/dcc-mcp/dcc-mcp-premiere/blob/main/install.md) for the packaged
adapter and generated UXP bridge. Configure the same private `ADOBEPY_TOKEN`
in the environment for the adapter and bridge; do not put it on a command line.

This source tree declares `adobepy==0.25.0` and `dcc-mcp-core>=0.22.2,!=0.22.5,<1.0.0`.
These match the compatibility declaration in the bundled `premiere-project` Skill.

For development or an Internal deployment with an approved prebuilt UXP bridge,
the shared CLI can link that bridge into the Adobe debug-plugin directory:

```powershell
dccmcp install --dcc-type premiere `
  --plugin-source F:\studio\artifacts\premiere-uxp-bridge `
  --adobe-debug-root F:\studio\adobe-debug `
  --execute
```

`DCC_MCP_PLUGIN_SOURCE` and `DCC_MCP_ADOBE_DEBUG_ROOT` can be used in a studio
profile. The source directory must be the bridge root and contain its
`manifest.json`; the command does not assume that the adapter repository itself
contains UXP assets. It creates an idempotent directory link, does not copy the
bridge, and does not require UXP Developer Tool. Enable Premiere's UXP debug
mode once, then restart Premiere after the link is created. Premiere Pro 25.6
or later is required. Set
`ADOBEPY_TOKEN` to the bridge token, start the adapter, then verify the
connected host through DCC Buddy discovery:

The adapter runs outside Premiere. Typed Premiere tools remain available when
Premiere is offline, but `ui-control` requires an explicit binding to the real
Premiere process. Set `DCC_MCP_PREMIERE_DCC_PID` to the Premiere PID, or pass
`--dcc-pid` to `dcc-mcp-premiere serve`; without it, `ui-control` is refused so
it cannot target the adapter's Python process by accident. Optional
`DCC_MCP_PREMIERE_DCC_WINDOW_TITLE`, `DCC_MCP_PREMIERE_DCC_WINDOW_HANDLE`,
`--dcc-window-title`, and `--dcc-window-handle` provide additional window
attestation when available.

```bash
dccmcp wait-ready --dcc-type premiere --timeout-secs 60
dccmcp load-skill premiere-project --dcc-type premiere
```

UXP Developer Tool remains a fallback for investigating a host-specific load
problem.

Each adapter instance uses an OS-assigned port and registers with DCC Buddy
discovery. Agents should connect through the stable local gateway at
`http://127.0.0.1:9765/mcp`. Set `DCC_MCP_PREMIERE_PORT` only for a deliberately
fixed direct endpoint.

## Typed tools

Inspection:

- `get_status`
- `inspect_project`
- `list_sequences`
- `inspect_sequence`
- `list_project_items`
- `get_media_frame_rate`
- `list_selected_clips`
- `list_video_transitions`
- `list_encoder_presets`

Project and timeline authoring:

- `create_bin`
- `open_project`
- `relink_media`
- `import_media`
- `import_media_manifest`
- `create_sequence`
- `create_configured_sequence`
- `insert_project_item`
- `overwrite_project_item`
- `set_clip_range`
- `move_clip`
- `move_clip_to_track` (same timing, existing same-type track with no overlap)
- `copy_clip`
- `remove_clips`
- `set_video_transition`
- `remove_video_transition`
- `build_timeline_from_sidecar`
- `create_marker`

Persistence, export, and handoff:

- `save_project`
- `save_project_as`
- `queue_sequence_export`
- `export_frame`
- `verify_export`
- `prepare_ae_handoff`

List and scan operations are paginated and bounded. Imports accept at most 100
files, with per-file and aggregate byte limits. Track indices, marker text,
frame dimensions, and output extensions are validated before invoking the host.
AME export reports `queued=true`; completion must be verified separately.

For a partial insert/overwrite, pass `source_in` / `source_out` in source
seconds, optionally with `scale_to_frame_size`. These options snap placement
to the sequence's frame grid and require **two undo steps** in Premiere.
Check `host_result` and the independent placement `readback` before retrying.

To edit existing clips, pass complete clip snapshots from `inspect_sequence`.
Select audio explicitly. Each edit uses one transaction and checks the affected
tracks. If the outcome is `unknown` or `committed_unverified`, inspect the
timeline before taking further action.

Native video transitions require a transition-capable AdobePy SDK and UXP
bridge. The matching AdobePy 0.25.0 bridge provides these methods.
List exact match names, then set (add or replace) or remove at the `start`
or `end` of a video clip. Each write requests one transaction. A `committed`
result reports only track counts and unchanged clip ranges. Check the actual
cut visually before retrying, especially when replacement leaves totals unchanged.

Native clip keyframes support scalar and PointF values using exact source tick
strings; use the fresh clip and the component/parameter identity from
`list_keyframes`. `set_keyframes` and `remove_keyframes` submit one native
transaction and report confirmed, no-change, or uncertain outcomes. Source,
sequence and clip-offset time spaces are explicit; conversion from sequence
or clip offset requires normal playback and four exact native tick boundaries.
Seconds-only boundaries are not precise enough for conversion. PointF interpolation cannot be
verified on Premiere 25.6.3. Inspect any uncertain result before editing.

### Timeline workflow and After Effects handoff

`import_media_manifest`, `create_configured_sequence`, and
`build_timeline_from_sidecar` accept allowlisted JSON manifests and sidecars.
Media originals are never moved; each asset is identified by `asset_id`,
`source_path`, and an optional SHA-256 digest. The manifest import does not relink
existing clips and refuses `relink: true`; use the separate `relink_media` tool
for offline clips in the active project. The sidecar declares
`sidecar_version: "1"`, `frame_rate`, and `entries` with `entry_id`,
`asset_id`, `start_timecode` (`HH:MM:SS:FF` or `MM:SS:FF`), and either
`kind: "clip"` with declared `duration_seconds` and track indices or
`kind: "caption"` with duration and text. Each clip uses the source range from zero
to the declared duration. Install PyAV or make ffprobe available to the adapter
so it can check the source streams and duration before editing. Use whole
frames at the sequence rate and a duration within the source. The adapter
rejects overlapping sidecar entries on either track and duplicate placements
before editing. It checks each inserted stream's timeline and source marks.
On an unverified edit it stops the batch. Inspect the timeline before retrying,
as earlier entries may already be present. Captions are written as `Caption` markers on the target sequence.

`create_configured_sequence` applies width, height, frame rate, and audio
channel settings through the typed DOM settings API and reports
`settings.applied`; unsupported hosts return `applied: false` with a reason
instead of silently accepting a mismatched sequence.

`verify_export` probes a rendered file (PyAV or `ffprobe`) for duration,
video, and audio streams and rejects mismatches against
`expected_duration_seconds` within `tolerance_seconds`. If no probe backend is
installed it fails closed rather than claiming a verified duration.

`prepare_ae_handoff` emits a `premiere-ae-handoff/v1` JSON bundle containing
project and asset SHA-256 provenance, title-card/chapter deliverables, and
explicit return-to-Premiere linkage. After Effects execution is delegated to
an After Effects adapter; this tool does not claim to run AE.

## Safe local paths

The adapter resolves paths before calling Premiere and confines them to:

- `DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS` for opened projects and imported media
- `DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS` for `.prproj` and exported media
- `DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS` for `.sqpreset` and `.epr` files

Each variable uses the platform path separator and defaults to the current
user's home directory. Existing outputs require `overwrite=true`; missing
parent directories require `create_parents=true`. Verified synchronous outputs
include byte count and SHA-256.

## Real-host acceptance

Automated tests use contract-compatible facade fakes; they are not represented
as live Premiere proof. With a disposable project open and the UXP bridge
connected, configure the three allowlists and run:

```bash
set DCC_MCP_PREMIERE_SMOKE_MEDIA=C:\path\to\media.mp4
set DCC_MCP_PREMIERE_SMOKE_ROOT=C:\path\to\writable-evidence
python tools/live_premiere_smoke.py
```

The smoke script uses `dccmcp` for readiness, skill loading, and every
typed call. It imports media, authors and inspects a sequence, adds a marker,
saves a verified project copy, exports a verified frame, and prints hashes.
Set `DCC_MCP_PREMIERE_SMOKE_EPR` to an allowlisted `.epr` file to include an AME
queue test. For the manifest-driven workflow, provide
`DCC_MCP_PREMIERE_SMOKE_MANIFEST` and `DCC_MCP_PREMIERE_SMOKE_SIDECAR` to
exercise `import_media_manifest`, `create_configured_sequence`,
`build_timeline_from_sidecar`, `verify_export` (set
`DCC_MCP_PREMIERE_SMOKE_RENDER` and `DCC_MCP_PREMIERE_SMOKE_RENDER_DURATION`
together), and `prepare_ae_handoff` in the same disposable project (the handoff
request is generated dynamically from the active project and sequence).

## Development

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python -m ruff check src tests tools
python -m ruff format --check src tests tools
python tools/lint_skills.py
python -m build
python -m twine check dist/*
```

See `docs/architecture.md` for ownership, readiness, and security boundaries.
