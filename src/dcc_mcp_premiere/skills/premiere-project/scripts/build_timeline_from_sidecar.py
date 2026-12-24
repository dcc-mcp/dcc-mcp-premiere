"""Place clips and caption markers from a validated sidecar with source identity and timecode checks.."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.operations import build_timeline_from_sidecar
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere timeline sidecar applied.", build_timeline_from_sidecar, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
