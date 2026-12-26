# Install DCC Buddy for Premiere Pro

<!-- install-sop-version: 1 -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/dcc-buddy-premiere-icon-dark.svg">
  <img align="right" src="docs/assets/dcc-buddy-premiere-icon.svg" width="32" height="32" alt="">
</picture>

This runbook installs, verifies, upgrades, and removes the Premiere adapter through
the agent-first Install SOP contract. Reports are Install SOP document version 1 and
are validated against the Install SOP schema artifact the resolved `dcc-mcp-core`
packages (revision 2, `adapter-install-sop-v2.schema.json`). The installer plans by
default and does not automate Adobe UXP Developer Tool or the Premiere UI.

## Requirements

- Adobe Premiere Pro 25.6 or newer with UXP support.
- Python 3.9 or newer containing `dcc-mcp-premiere` and
  `dcc-mcp-core>=0.22.2,!=0.22.5,<1.0.0`.
- `ADOBEPY_TOKEN` set in the environment. Reuse the same private local token for
  the broker and UXP plugin; it is never written to reports or receipts.
- Adobe UXP Developer Tool only for the adapter-owned manual loading path; it is
  not required when an approved bridge is linked through the shared CLI.
- Write access to the adapter's [installation root](#installation-root).

## Installation root

The installer reports this directory as `install_root`. The default depends on the platform.

| Platform | Default root |
| --- | --- |
| Windows | `%LOCALAPPDATA%\DCC-MCP\premiere` (fallback `%USERPROFILE%\AppData\Local\DCC-MCP\premiere`) |
| macOS | `~/Library/Application Support/DCC-MCP/premiere` |
| Other platforms | `$XDG_DATA_HOME/DCC-MCP/premiere` (fallback `~/.local/share/DCC-MCP/premiere`) |

Set `DCC_MCP_PREMIERE_INSTALL_ROOT` to override the entire root. Use the same
value for installation, startup, verification and removal. The installer places
the managed plugin in `uxp-plugin/` and its receipt in `receipts/premiere.json`
under this root.

## Shared CLI debug-link path

For Internal workstation profiles with an approved prebuilt UXP bridge, the
shared core CLI can link the bridge without UXP Developer Tool:

```powershell
dccmcp install --dcc-type premiere `
  --plugin-source <uxp-bridge-root> `
  --adobe-debug-root <studio-adobe-debug-root> `
  --execute
```

The source root must be the bridge root and contain its `manifest.json`. The
catalog or approved Internal descriptor supplies the Adobe product, extension
type, plugin ID, and source mapping. The CLI creates an idempotent directory
link, refuses to replace a different existing target, and verifies the
manifest. Set
`DCC_MCP_PLUGIN_SOURCE` and `DCC_MCP_ADOBE_DEBUG_ROOT` in an approved Internal
profile when those values are stable across workstations. The UXP debug mode is
still an Adobe host setting and must be enabled once by the workstation image
or operator.

Restart Premiere after the link is created, then run the normal adapter
verification below. A link on disk does not prove that Premiere loaded the
panel or that the bridge is ready. The existing adapter-owned Install SOP
remains the production path for packaged installs, generated bridge builds,
upgrades, receipts, and uninstall.

Windows x64 is the complete supported path. The installer acquires only the pinned
`adobepy` 0.17.0 runtime archive and verifies SHA-256
`0630b0d458a8273f5d9cc665d39dab2b375e9ddd3b9b843f20bbcb0f989cbedc`.
macOS host discovery is supported, but the installer only auto-acquires the pinned
Windows x64 runtime archive; on macOS, set `DCC_MCP_PREMIERE_ADOBEPY` to an
operator-installed compatible CLI.
Premiere and UXP are unavailable on Linux, so Linux fails preflight without writes.

The Python SDK and installer runtime are paired at adobepy 0.17.0. Compatibility
tests use the published SDK's real Premiere version-RPC path with synthetic
transport responses. The existing readiness probe checks capabilities and a
version RPC; this dependency migration does not add exact host/broker identity
attestation or claim licensed live Premiere validation.

## Supported versions

| Adapter | Core | Premiere Pro / UXP | Python | Platform |
|---|---|---|---|---|
| 0.11.1 <!-- x-release-please-version --> | >=0.22.2,!=0.22.5,<1.0.0 | >=25.6.0 / manifest v5 | >=3.9 | Windows x64 |
| 0.11.1 <!-- x-release-please-version --> | >=0.22.2,!=0.22.5,<1.0.0 | >=25.6.0 / manifest v5 | >=3.9 | macOS, operator-provided adobepy CLI |
| 0.11.1 <!-- x-release-please-version --> | >=0.22.2,!=0.22.5,<1.0.0 | unavailable | >=3.9 | Linux unsupported |

The core floor is the lowest release that ships every symbol the adapter imports
(`capture_bootstrap_errors` since 0.19.90, `deployment.validate_install_sop_report`
since 0.20.28) *and* the `-v2` Install SOP artifact this adapter pins. A core that
satisfies the bound but predates a symbol is reported as a preflight failure naming
the missing symbol rather than as an `ImportError`.

`--dcc-path` selects an exact Premiere executable or macOS `.app`. The installer
reads Windows version resources or `Info.plist`; it never launches the host to
guess its version. Interpreter selection is `--python`, then
`DCC_MCP_INSTALL_PYTHON`, then the interpreter running the installed console script.

## Agent quick path

Install the wheel, configure the token in the process environment, inspect the
non-mutating plan, and execute it:

```bash
python -m pip install "dcc-mcp-premiere>=0.5,<1"
dcc-mcp-premiere install --dcc-path "/absolute/path/to/Premiere" --python "/absolute/path/to/python" --json --dry-run
dcc-mcp-premiere install --dcc-path "/absolute/path/to/Premiere" --python "/absolute/path/to/python" --json --yes
```

The result uses report schema version 1 and stable exits: `0` success/plan, `10`
preflight, `20` pinned-runtime acquisition, `30` transaction, `40`
verify-to-usable, and `50` a proven Windows lock requiring restart. A fresh
unsigned plugin normally returns exit `40` after the filesystem transaction and
one `load-uxp-plugin-and-verify` next step; it does not claim the host is ready.

## Manual path

The installer stages the configured Premiere UXP plugin under the reported
`plugin_path`, moves any receipted previous tree to a transaction backup, commits
the new tree and receipt, and restores both on commit failure. It never
delete-then-copies an existing plugin.

1. Run the JSON dry-run and inspect the host, profile, interpreter, versions,
   install state, receipt path, and planned steps.
2. Execute with `--yes`.
3. In Adobe UXP Developer Tool, choose **Add Plugin**, select the exact reported
   `plugin_path/manifest.json`, and load it into Premiere Pro 25.6 or newer.
4. Start the adapter in an environment containing the same `ADOBEPY_TOKEN`:

   ```bash
   dcc-mcp-premiere serve
   ```

5. In another terminal, run the verify command below.

The GUI step is a physical Adobe development-signing boundary. The installer
does not close dialogs, send input, manipulate UXP Developer Tool, or report a
development plugin as persistently signed/registered.

## Verify

```bash
dcc-mcp-premiere status --dcc-path "/absolute/path/to/Premiere" --python "/absolute/path/to/python" --json
dcc-mcp-premiere verify --dcc-path "/absolute/path/to/Premiere" --python "/absolute/path/to/python" --json
```

Verification checks receipt/path consistency and file digests, imports the exact
adapter version in the selected interpreter, rejects a newer captured bootstrap
error, requires a matching broker/UXP Premiere session, then calls Core
`wait_for_sidecar_ready` with the real read-only typed tool
`premiere_project__get_status`. Broker health alone is not direct usability.

## Upgrade

```bash
python -m pip install --upgrade "dcc-mcp-premiere>=0.5,<1"
dcc-mcp-premiere upgrade --dcc-path "/absolute/path/to/Premiere" --python "/absolute/path/to/python" --json --dry-run
dcc-mcp-premiere upgrade --dcc-path "/absolute/path/to/Premiere" --python "/absolute/path/to/python" --json --yes
```

Upgrade uses the same staged transaction and preserves the prior plugin and
receipt until the new receipt is durable. Use upgrade after rotating
`ADOBEPY_TOKEN` so the staged UXP configuration is regenerated without exposing
the token.

## Uninstall

```bash
dcc-mcp-premiere uninstall --dcc-path "/absolute/path/to/Premiere" --python "/absolute/path/to/python" --json --dry-run
dcc-mcp-premiere uninstall --dcc-path "/absolute/path/to/Premiere" --python "/absolute/path/to/python" --json --yes
python -m pip uninstall dcc-mcp-premiere
```

Uninstall consumes the receipt and removes only an exact receipted plugin tree
and an installer-owned adobepy runtime. It refuses an unreceipted or modified
tree, preserves the user's projects and Adobe profiles, and is idempotent after
successful removal. Remove the development plugin entry from UXP Developer Tool
manually if Adobe retains it in that application's local list.

## Troubleshooting

| Result | Diagnosis | Action |
|---|---|---|
| Exit `10`, `host` | Premiere missing, unreadable, or below 25.6 | Pass the exact executable or `.app` with `--dcc-path`. |
| Exit `10`, `python`/`core` | Wrong sidecar interpreter or incompatible package | Install the reported versions into the interpreter passed with `--python`. |
| Exit `10`, `token` | No operator token | Set `ADOBEPY_TOKEN`; never put it on the command line. |
| Exit `10`, `partial`/`receipt` | Unknown or modified plugin files | Inspect the reported tree; do not delete user-owned content. Repair from a trusted receipt. |
| Exit `20` | Pinned adobepy archive unavailable or wrong SHA-256 | Retry the same pinned release; do not scrape or substitute `latest`. |
| Exit `30` | Stage, commit, receipt, uninstall, or rollback failed | Preserve the JSON report and retry only after resolving its exact path failure. |
| Exit `40`, `import` | Adapter is absent or wrong version in the selected Python | Reinstall the wheel in that exact interpreter. |
| Exit `40`, `bootstrap` | Adapter startup failed before registration | Inspect the bounded bootstrap directory reported by status/verify. |
| Exit `40`, `uxp_session` | Broker has no matching Premiere UXP session | Load the reported manifest in UXP Developer Tool and confirm token/target match. |
| Exit `40`, `readiness` | Session exists but typed Premiere readiness failed | Keep `dcc-mcp-premiere serve` running, then retry verify. |
| Exit `50` | A receipted tree is actually locked on Windows | Save work, close the reported owner, and repeat the same command. |

Check `<install_root>/bootstrap/` under the [installation root](#installation-root)
for bounded `dcc-mcp-premiere.<pid>.host-errors.log` files. A successful start
writes `last-success.json` in the same directory so verification ignores older errors.

Catalog `instructions_url` should point to:

```text
https://raw.githubusercontent.com/dcc-mcp/dcc-mcp-premiere/main/install.md
```
