"""Trim explicit clips using source in/out or sequence start/end in seconds."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.clip_edits import set_clip_range
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere clip edit verified.", set_clip_range, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
