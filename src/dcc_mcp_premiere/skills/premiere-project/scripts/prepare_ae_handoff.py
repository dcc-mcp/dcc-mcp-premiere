"""Emit a provenance-bound After Effects handoff bundle with return-to-Premiere linkage.."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.operations import prepare_ae_handoff
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere After Effects handoff prepared.", prepare_ae_handoff, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
