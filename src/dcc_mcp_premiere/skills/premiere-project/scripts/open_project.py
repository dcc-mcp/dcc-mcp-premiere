"""Open one allowlisted project with native dialogs suppressed and report offline media."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.operations import open_project
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke("Premiere project open report.", open_project, **kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
