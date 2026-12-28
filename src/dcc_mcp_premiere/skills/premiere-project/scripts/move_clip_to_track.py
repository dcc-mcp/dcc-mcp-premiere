"""Move a normal-speed clip and an optional explicit A/V partner to existing same-type tracks in one transaction, keeping timing and rejecting overlaps."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.clip_edits import move_clip_to_track
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere clip edit verified.", move_clip_to_track, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
