"""The `hugo` command."""

import argparse
from collections.abc import Sequence
from pathlib import Path

DEFAULT_CONFIG = Path("hugo.toml")


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog="hugo", description="Hugo, a personal life-admin agent.")


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    return 0
