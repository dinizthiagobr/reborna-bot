import argparse
import asyncio
import json
import logging
from collections import Counter
from dataclasses import asdict

from .farm import DEFAULT_SOCIAL_RADIUS, FarmProfile, farm
from .client_session import connect_client
from .panic import disconnect_until_accepted
from .world import Position


def _positive(value: str) -> int:
    number = int(value)

    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")

    return number


def _nonnegative(value: str) -> int:
    number = int(value)

    if number < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative integer")

    return number


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--character", default="", help="Expected character name when validation is desired.")
    common.add_argument("--backend", type=str.casefold, choices=("c1",), help=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(prog="python -m c1bot", description="Farming bot for C1.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inspect", parents=[common], help="Enter the world and show nearby attackable NPCs.")
    run = commands.add_parser("farm", parents=[common], help="Farm eligible mobs within a bounded area.")
    run.add_argument("--target-id", action="append", type=_positive, required=True,
                     help="NPC display ID from inspect. Repeat to allow multiple IDs.")
    run.add_argument("--center", nargs=3, type=int, metavar=("X", "Y", "Z"), help="Defaults to the starting position.")
    run.add_argument("--radius", type=_positive, default=500, help="Maximum distance from the farming center in game units.")
    run.add_argument("--social-radius", type=_positive, default=DEFAULT_SOCIAL_RADIUS,
                     help="Distance around each prospective target to check for social mobs, in game units.")
    run.add_argument("--social-count", type=_nonnegative, default=0,
                     help="Skip targets with at least this many nearby social mobs in the same name group. Enter 0 to disable.")
    run.add_argument("--duration", type=_positive, default=1800, help="Run limit in seconds.")
    run.add_argument("--kills", type=_positive, help="Optional confirmed kill limit.")
    run.add_argument("--rest-below", type=int, choices=range(1, 90), default=55,
                     metavar="PERCENT", help="Sit at this HP threshold and recover to 90%%.")
    run.add_argument("--rest-mp-below", type=int, choices=range(0, 90), default=0,
                     metavar="PERCENT", help="Sit below this MP percentage and recover to 90%%. Enter 0 to disable.")

    return parser


async def _run(options: argparse.Namespace) -> int:
    async with connect_client(
        character=options.character,
        on_waiting=lambda: logging.info("Enter the world in C1."),
    ) as session:
        await session.observe(1)
        world = session.world
        logging.info("Attached to C1 as %s (level %d) at %s.", world.character.name,
                     world.character.level, world.character.position.coordinates())

        if options.command == "inspect":
            nearby = Counter(npc.display_id for npc in world.npcs.values() if npc.attackable and not npc.dead)
            inventory = Counter()

            for item_id, count in world.inventory.values():
                inventory[item_id] += count

            print(json.dumps({
                "character": asdict(world.character),
                "nearby_attackable_npc_display_ids": nearby,
                "inventory_by_item_id": inventory,
            }, indent=2))

            return 0

        profile = FarmProfile(
            target_ids=frozenset(options.target_id),
            radius=options.radius,
            duration=options.duration,
            kill_limit=options.kills,
            rest_threshold=options.rest_below / 100,
            center=Position(*options.center) if options.center else None,
            mp_rest_threshold=options.rest_mp_below / 100,
            social_radius=options.social_radius,
            social_count=options.social_count,
        )
        report = await farm(session, profile)
        if report.stop_reason in {"human-check detected", "character died"}:
            logging.warning("%s; requesting disconnect until the server accepts it.", report.stop_reason.capitalize())
            await disconnect_until_accepted(session)
            logging.info("Disconnect accepted; returning to character selection.")

        print(json.dumps(report.summary(), indent=2))

        if report.stop_reason == "stopped by operator":
            return 130

        if report.stop_reason == "kill limit" or (report.stop_reason == "time limit" and options.kills is None):
            return 0

        return 1


def main() -> int:
    parser = _parser()
    options = parser.parse_args()

    if len(options.character) > 16 or "\x00" in options.character:
        parser.error("character must contain 1–16 characters")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")

    try:
        return asyncio.run(_run(options))
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError) as error:
        logging.error("Game session failed: %s", str(error) or type(error).__name__)

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
