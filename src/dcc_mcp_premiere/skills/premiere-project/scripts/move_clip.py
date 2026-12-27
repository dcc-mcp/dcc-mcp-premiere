"""Move explicit clips to a free start time in seconds on their existing tracks."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.clip_edits import move_clip
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere clip edit verified.", move_clip, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
