"""List native video transition match names available in Premiere. This does not enumerate applied transitions."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.skill_support import invoke
from dcc_mcp_premiere.video_transitions import list_video_transitions


@skill_entry
def main(**kwargs):
    return invoke("Premiere video transition types listed.", list_video_transitions, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
