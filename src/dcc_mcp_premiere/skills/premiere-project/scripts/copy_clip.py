"""Copy explicit clips to free tracks at a start time in seconds, optionally in another sequence."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.clip_edits import copy_clip
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere clip edit verified.", copy_clip, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
