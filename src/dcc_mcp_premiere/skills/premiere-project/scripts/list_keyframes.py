"""Typed Premiere native clip keyframe entry point."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.keyframes import list_keyframes
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere clip keyframes listed.", list_keyframes, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
