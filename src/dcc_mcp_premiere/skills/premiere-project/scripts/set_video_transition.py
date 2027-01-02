"""Add or replace a native video transition at one clip edge in a single transaction. Only track totals can be read back. Verify the cut visually."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.skill_support import invoke
from dcc_mcp_premiere.video_transitions import set_video_transition


@skill_entry
def main(**kwargs):
    return invoke(
        "Premiere video transition transaction committed. Verify the cut visually.",
        set_video_transition,
        **kwargs,
    )


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
