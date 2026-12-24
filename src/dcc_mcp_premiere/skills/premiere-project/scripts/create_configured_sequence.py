"""Create a Premiere sequence from declared dimensions, frame rate, and audio settings.."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.operations import create_configured_sequence
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere configured sequence created.", create_configured_sequence, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
