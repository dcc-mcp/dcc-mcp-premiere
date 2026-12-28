"""Remove only the supplied clip snapshots in one edit, with optional ripple."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.clip_edits import remove_clips
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere clip edit verified.", remove_clips, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
