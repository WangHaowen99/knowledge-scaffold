import argparse
import asyncio
import logging
import sys

from .client import Client, ClientError
from .compare import Comparison, compare_authz, compare_observed, read_private
from .config import Config, ConfigurationError, fixture_paths
from .reader import Reader
from .reference import Reference
from .runner import configured_runner


def _emit(text: str) -> None:
    out = logging.getLogger(f"{__name__}.stdout")
    if not out.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        out.addHandler(handler)
        out.propagate = False
        out.setLevel(logging.INFO)
    out.info("%s", text)


async def execute(command):
    if command in {"run", "once"}:
        async with configured_runner() as (runner, seconds):
            if command == "run":
                await runner.run(seconds)
            return 0 if await runner.once() else 1
    config = Config.load(compare=True)
    reader = Reader(config.database)
    client = Client(config)
    try:
        fixture, observed = (read_private(path) for path in fixture_paths())
        reference = Reference(await reader.read())
        result = Comparison()
        await compare_authz(reference, client, result)
        compare_observed(reference, fixture, observed, result)
        _emit(f"阶段：{fixture['phase']}\n\n{result.markdown()}")
        return int(any(result.mismatches.values()))
    finally:
        await client.aclose()


def main():
    parser = argparse.ArgumentParser(description="Synchronize or compare WeKnora authorization")
    parser.add_argument("command", choices=("once", "run", "compare"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")  # NOSONAR(S4792) service log format, no secrets
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return asyncio.run(execute(args.command))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        reason = str(exc) if isinstance(exc, (ClientError, ConfigurationError)) else type(exc).__name__
        logging.error("%s failed: %s", args.command, reason)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
