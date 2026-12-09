#!/usr/bin/env python3
import sys
import tomllib
import importlib.metadata
from pathlib import Path


def main() -> int:
  if sys.prefix == sys.base_prefix:
    print("Dependency checks require a virtual environment. Run tools/op.sh setup first.")
    return 1

  project = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())["project"]
  direct = len(project["dependencies"]) + sum(len(deps) for deps in project["optional-dependencies"].values())
  # Count each installed package once, including transitive dependencies and all extras.
  packages = {dist.metadata["Name"].lower().replace("_", "-") for dist in importlib.metadata.distributions()}
  # Logical file sizes avoid filesystem block-size differences. Don't follow links to the interpreter or source tree.
  size = sum(path.stat().st_size for path in Path(sys.prefix).rglob("*") if not path.is_symlink() and path.is_file())

  """
    This test prevents our depency footprint from growing.
    These values are *not* intended to be increased, and we
    expect to strictly drive these down over time.

    Fork exception: pitstop (the local web UI) needs aiohttp, which is one
    direct dependency plus its 7 transitive ones and ~6 MiB of venv. The
    limits below are raised by exactly that amount and should not be raised
    further.

    Fork exception 2: the FrogPilot speed limit sign reader needs mnn, which is
    one direct dependency and no new transitive ones (numpy is already there).
    Its two shared libraries unpack to ~56 MiB of venv. Raised by exactly that.
  """
  failed = False
  for name, value, limit in (
    ("Direct dependencies (all extras)", direct, 41),
    ("Total dependencies", len(packages), 93),
    ("Venv size (MiB)", size / 1024**2, 640),
  ):
    print(f"{name}: {value:g} (limit: {limit})")
    failed |= value > limit
  return int(failed)


if __name__ == "__main__":
  raise SystemExit(main())
