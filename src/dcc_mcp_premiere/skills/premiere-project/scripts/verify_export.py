"""Probe a rendered file and verify its duration, video, and audio streams.."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.operations import verify_export
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere export verified.", verify_export, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
