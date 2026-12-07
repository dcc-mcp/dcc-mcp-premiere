"""Read one project item's native footage interpretation frame rate."""

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_premiere.operations import get_media_frame_rate
from dcc_mcp_premiere.skill_support import invoke


@skill_entry
def main(**kwargs):
    return invoke(
        "Premiere footage interpretation frame rate read.", get_media_frame_rate, **kwargs
    )


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
