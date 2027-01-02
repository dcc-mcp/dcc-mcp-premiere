---
name: premiere-project
description: >-
  Host skill - inspect and author bounded Premiere projects, bins, media,
  sequences, edits, markers, saves, frames, and AME export jobs through the
  official UXP-backed typed facade. Not for raw JavaScript execution.
license: MIT
compatibility: "Premiere Pro 25.6+ UXP; adobepy 0.25.0; dcc-mcp-core >=0.22.2,!=0.22.5,<1.0.0"
allowed-tools: Python
metadata:
  dcc-mcp:
    dcc: premiere
    version: "0.13.0"  # x-release-please-version
    layer: domain
    stage: scene
    search-hint: "premiere project media sequence timeline marker export"
    tags: "adobe, premiere, video, sequence, timeline, ux p"
    tools: tools.yaml
---

# Premiere Project

Use this skill for bounded project and timeline work in a connected Premiere
Pro host. Inspect before editing, identify sequences and project items by the
IDs returned by the read tools, and save to a new project path before making
destructive overwrite edits in valuable projects.

## Installation and readiness

When the adapter is not connected, use the adapter-owned install SOP for
packaged installs and generated bridge builds. For an Internal deployment that
already has an approved prebuilt UXP bridge, the shared CLI can provide the
debug-link path:

1. Run `dccmcp doctor` to inspect the local CLI and gateway.
2. Run `dccmcp install --dcc-type premiere` with the approved bridge root
   in `--plugin-source` and the Adobe debug root in `--adobe-debug-root`.
   Internal deployments may supply them through `DCC_MCP_PLUGIN_SOURCE` and
   `DCC_MCP_ADOBE_DEBUG_ROOT`. The bridge root must contain `manifest.json`;
   this adapter repository does not claim to package that generated bridge.
3. Restart Premiere after the UXP debug link is created.
4. Run `dccmcp list` and
   `dccmcp wait-ready --dcc-type premiere` before loading this skill.

The CLI owns debug-link policy. This skill does not create links, copy plugin
files, or invoke UXP Developer Tool. A link on disk is not proof that Premiere
loaded the panel; readiness and a connected session must be observed through
the CLI and adapter status. The adapter-owned installer remains the canonical
path for acquiring and generating a bridge.

## Editing timeline clips

Use a saved project and pass both project guards from `inspect_project`.
Read `inspect_sequence` immediately before editing. Pass a complete object
from `video_tracks[i].clips[j]` or `audio_tracks[i].clips[j]` as `clip`.
An ID alone may describe a position that has since changed.

- `set_clip_range` trims normal-speed clips. Give source `in_point` and/or
  `out_point`, or sequence `start` and/or `end`, in seconds. Do not mix them.
- `move_clip` takes an absolute `start` in seconds on the same track.
- `copy_clip` takes `start` and optional `target_sequence` ID, `video_track`
  and `audio_track` (existing zero-based tracks). Defaults to the original
  sequence and tracks. Sequence times snap to the destination frame grid.
- `remove_clips` takes `clips`, an explicit array of up to 500 snapshots from
  one sequence. Removal leaves gaps by default. Set `ripple: true` only to
  close one gap. Select one clip per affected track with the same start and
  end times. Verification checks that later clips on those tracks moved
  earlier by the removed duration, kept their source ranges, and left clip
  positions and ranges on all other audio and video tracks unchanged.

The first three tools affect only `clip` unless you supply `linked_clips`.
Choose each matching audio or video partner explicitly. Matching item and
timing cannot distinguish linked from unlinked clips. The tools reject stale
snapshots and overlapping destinations, and reject confirmed locked tracks.
On older Premiere UXP hosts such as 25.6, `inspect_sequence` reports
`locked: null` when lock state is unavailable. Automatic lock protection
is unavailable in that case: native edits can modify a locked track.
Manually confirm that all source and destination tracks are unlocked before
editing. Avoid concurrent edits because destination checks happen before the
bridge transaction.

Use `move_clip_to_track` with AdobePy 0.20 or newer to move a normal-speed
clip without changing its timing. Pass `clip` and `to_track` (a different,
existing track of the same type, zero-based). The destination must be free
for the clip's interval. Other clips may touch either endpoint or occupy
other times on that track. For a matching A/V pair,
include both `linked_clip` and `linked_to_track`. For example, pass the V1 and
A1 snapshots with both destinations set to 1 to move them together to V2/A2.
The bridge receives one dedicated `moveToTrack` batch in the source sequence.
Check locks as above. Use `move_clip` for a same-track time change.

Each call submits one batch. `verified` means the affected tracks matched
the plan. For `committed_unverified` the bridge committed but verification
failed. For `unknown` a commit cannot be established. In either case, do
not retry automatically. Check `host_result` and inspect the timeline again.

## Native video transitions

These optional tools need transition support in both AdobePy and the UXP
bridge. The matching AdobePy 0.25.0 bridge provides these methods. Use a saved project, both
project guards and a fresh video clip snapshot as above. Manually check the
track when lock state is unknown. Audio transitions are unsupported.

- `list_video_transitions` pages through available types. Use an exact
  `match_name` from `match_names`.
- `set_video_transition` adds or replaces at the clip's `start` or `end`
  in one transaction. For a new transition, supply `duration_frames` as whole
  sequence frames and optionally an `alignment` in [0, 1]. For replacement,
  omit both; Premiere handles existing duration and alignment. Both clips
  must touch unless `force_single_sided=true` for an isolated edge. Omitted
  options are not set. Check the exact edge in Premiere.
- `remove_video_transition` takes the same `clip` and `position`.

`committed` acknowledges the transaction with plausible track totals and
unchanged clip ranges. Replacement can leave the count unchanged. The
bridge cannot confirm which edge changed, the type, duration or alignment.
Verify the cut visually or export sample frames. On `unknown` or
`committed_unverified`, inspect the timeline before taking any action.
Never retry automatically.

## Recommended flow

1. Call `get_status`, then `inspect_project`. To switch projects, pass an existing
   allowlisted `.prproj` to `open_project`. It refuses hosts without native
   dialog suppression, verifies the opened and active identity, and reports
   offline media without relinking or saving. Its optional guards refer to the
   project active **before** the switch.
2. Use `list_project_items` and `list_sequences` to resolve stable IDs.
   For a media clip, `get_media_frame_rate` reads Premiere's native footage
   interpretation frame rate by exact project item ID, preserving fractional
   values; it reports `unavailable` / `not_applicable` instead of substituting
   sequence timebase, clip duration, or file-probed frame rates.
3. Use `create_bin`, `import_media`, or `create_sequence` as needed.
4. Use `insert_project_item` for a ripple edit or
   `overwrite_project_item` only when replacing timeline content is intended.
   For a source subrange, pass `source_in` and/or `source_out` in **source
   media seconds**; either endpoint can be omitted. `scale_to_frame_size=true`
   sets the source item's Scale to Frame Size. With any of these options, the
   timeline placement (`time`, in seconds) snaps to the nearest **sequence**
   frame. Source marks are forwarded unchanged, but Premiere may quantize the
   endpoints at mixed frame rates.
   The SDK uses two transactions: one undo reverts placement; the next restores
   preparation, including scaling. Inspect `host_result` for actual commit and
   mark-restoration details. `readback` compares observed target-track placement
   and source marks before and after the edit, not the scale effect. An unchanged
   target clip alone cannot confirm placement. If unconfirmed or the host reports a
   partial failure, inspect the actual source range and timeline; do not retry blindly.
5. Validate with `inspect_sequence` and `list_selected_clips`.
6. Save with `save_project_as` for a new verified `.prproj`, or
   `save_project` when updating the active project is intentional.
7. Use `export_frame` for a verified still. `queue_sequence_export` reports a
   queued AME job; it does not claim the encoded media is complete.

Write and export tools accept optional `expected_project_guid` and
`expected_project_path` pre-flight guards (values from `inspect_project`) and
refuse before mutating when the active project no longer matches. Because copied
projects can share the same GUID, prefer passing both the GUID and the project
path together; when an older bridge cannot return a valid GUID, pass
`expected_project_path` alone. Because the pinned `adobepy` RPC does not carry
project identity into host write calls, these checks guard against stale state
at call entry rather than concurrent manual project switches mid-call.

## Offline media

Use `relink_media` on a saved active project. Pass exactly one of
`paths_by_id: {"<project item ID>": "<absolute replacement file>"}` or
`search_dir: "<absolute directory>"`. Both modes use the input roots. The
directory search matches the original filename, not the editable display name;
missing and ambiguous matches are skipped. If multiple offline assets with the
same filename have different original paths, directory search skips all of them;
use explicit item-ID mappings instead. Linked directories and symlinks are
not followed. An incomplete search (including the 50,000-entry limit) makes
no writes. At most 100 offline items can be relinked per call.

A successful tool call returns a report in `context`. Check `status` for
`complete` or `incomplete` before assuming that all requested items changed.
`verified_items` lists each confirmed `project_item_id` and `media_path`. It can
be empty, even for a complete search with no offline items. A partial report
retains confirmed items, `skipped` items with reasons, `not_attempted` IDs, and
`offline_state_unknown_count` when the scan found unknown states.

Before each write the tool checks that the item is still offline at its
original path. A failed check, host error, or ambiguous readback stops the
batch. Inspect `stopped.project_item_id` and `stopped.reason`. If
`stopped.attempted` is true, the item may already have changed. Inspect it
before retrying. This tool neither saves the project nor changes the
original media files.

## Path policy

Projects opened and media imported must be inside `DCC_MCP_PREMIERE_ALLOWED_INPUT_ROOTS`. Project,
frame, and media exports must be inside
`DCC_MCP_PREMIERE_ALLOWED_OUTPUT_ROOTS`. Sequence and AME presets must be
inside `DCC_MCP_PREMIERE_ALLOWED_PRESET_ROOTS`. Each variable uses the platform
path separator and defaults to the current user's home directory.

Existing outputs require `overwrite=true`; missing output parents require
`create_parents=true`. The public tools never expose raw JavaScript, `evalJs`,
shell commands, or arbitrary UXP calls.

## Native clip keyframes

Use a fresh exact clip snapshot from `inspect_sequence`. Component and parameter
indices are zero-based, and `list_keyframes` returns the actual native component
`matchName`, parameter `displayName` (possibly empty or localized), keyframes,
and interpolation visibility. Use those exact names for writes. For a saved
project, supply both project guards from `inspect_project`. Do not infer an
unknown track lock state as unlocked; manually inspect the track before writing.

`set_keyframes` expects rows with `time_ticks` and a finite scalar or two-number
`value` and/or `interpolation` (linear, hold, bezier). All times are exact
non-negative decimal tick strings, not floats; Premiere uses 254016000000
ticks/second. Specify `time_space`: source (native), sequence, or clip_offset.
The latter two translate through a fresh normal-speed, non-reversed clip
snapshot with exact, named native tick strings for all four clip boundaries;
missing, seconds-only, or contradictory boundaries reject translated writes
before dispatch. After a translated edit, both the SDK receipt and the final
track readback must confirm the same four exact boundaries; otherwise treat
it as unverified and inspect before any further edit.
The source list reports null for unconfirmed exact boundaries and
`coordinate_conversion_available=false` when conversion cannot be verified.
Use source time for speed changes, reverse playback, unknown speed, imprecise
boundaries, or concurrently edited clips. `clear_range` and `remove_keyframes.time_range`
are half-open [start, end); exact removal uses `time_ticks` instead. No automatic
retry, hidden second transaction or undo is performed.

The bridge rejects unsupported combinations, including new HOLD keys in a
multi-key batch and value-only changes where the old interpolation is unknown.
PointF interpolation readback is not supported on Premiere 25.6.3; never treat
an unverified change as confirmed. `verified` means the SDK confirmed its
keyframe readback and the adapter verified the requested data and unchanged
clip ranges; `no_change` means the SDK reported no transaction with confirmed
readback. For `unknown` / `committed_unverified`, inspect before editing.
