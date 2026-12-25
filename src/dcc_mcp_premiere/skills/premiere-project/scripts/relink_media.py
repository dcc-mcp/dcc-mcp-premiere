"""Relink offline clips using exact item-ID paths or unique original filenames under one directory."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.operations import relink_media
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere media relink report.", relink_media, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
