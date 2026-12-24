"""Import allowlisted media from an explicit manifest without moving originals.."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.operations import import_media_manifest
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere media manifest imported.", import_media_manifest, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
