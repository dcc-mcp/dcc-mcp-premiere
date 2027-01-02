"""Typed Premiere native clip keyframe entry point."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.keyframes import set_keyframes
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere keyframe request confirmed.", set_keyframes, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
