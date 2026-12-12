#!/usr/bin/env python3
"""Release versioning: develop carries the next version as a dev release; main gets releases.

    python3 .github/scripts/version_bump.py check BASE_PYPROJECT HEAD_PYPROJECT
    python3 .github/scripts/version_bump.py check-dev PYPROJECT
    python3 .github/scripts/version_bump.py show PYPROJECT

`check` is for a pull request into main, which is always a release: the head's [project]
version must be a final version (no .devN) and higher than main's. `check-dev` is for a pull
request into develop: its version must be a dev release (X.Y.Z.devN), so a build from develop
is never mistaken for a release. `show` prints the version, which the release job turns into
the tag v<version>.

Versions are MAJOR.MINOR.PATCH, or MAJOR.MINOR.PATCH.devN on develop, and a dev release sorts
before its final version (0.5.0.dev1 < 0.5.0). After a release, develop moves to the next
patch's dev release, which presumes nothing about the next release's size; the maintainer
picks major, minor or patch in the release PR. The uv commands for each step:
  after a release, on develop:  uv version --bump patch --bump dev     (0.4.1 -> 0.4.2.dev1)
  a patch release:              uv version --bump stable               (0.4.2.dev1 -> 0.4.2)
  a minor release:              uv version --bump minor                (0.4.2.dev1 -> 0.5.0)
  a major release:              uv version --bump major                (0.4.2.dev1 -> 1.0.0)

Exit codes: 0 ok, 1 the version breaks the rule (the message says how to fix it), 2 a file is
unreadable or a version is not in one of the two forms.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:\.dev(\d+))?$")


class BadInput(ValueError):
    """A pyproject.toml that cannot be read, or a version in neither accepted form."""


class Version(tuple):
    """(major, minor, patch, is_final, dev): tuple order makes 0.5.0.dev1 < 0.5.0 < 0.5.1."""

    @property
    def is_dev(self) -> bool:
        return not self[3]

    def __str__(self) -> str:
        base = ".".join(map(str, self[:3]))
        return f"{base}.dev{self[4]}" if self.is_dev else base


def read_version(pyproject: Path) -> Version:
    try:
        with open(pyproject, "rb") as fh:
            raw = tomllib.load(fh)["project"]["version"]
    except (OSError, tomllib.TOMLDecodeError, KeyError) as e:
        raise BadInput(f"{pyproject}: no readable [project] version ({type(e).__name__}: {e})") from e
    m = VERSION.match(str(raw))
    if not m:
        raise BadInput(f"{pyproject}: version {raw!r} is not MAJOR.MINOR.PATCH or MAJOR.MINOR.PATCH.devN")
    dev = m[4]
    return Version((int(m[1]), int(m[2]), int(m[3]), dev is None, int(dev or 0)))


def check(base: Path, head: Path) -> tuple[bool, str]:
    """A pull request into main: a final version, higher than main's."""
    old, new = read_version(base), read_version(head)
    if new.is_dev:
        return False, (
            f"version is {new}, a dev release; a pull request into main is a release, so set the "
            "final version: uv version --bump stable for a patch release, uv version --bump minor "
            "or uv version --bump major for a bigger one, then commit pyproject.toml and uv.lock"
        )
    if new > old:
        return True, f"version {old} -> {new}"
    return False, (
        f"version is {new} and main is at {old}; a release must raise it: uv version --bump stable "
        "on develop's dev version, or --bump minor or --bump major, then commit pyproject.toml and uv.lock"
    )


def check_dev(pyproject: Path) -> tuple[bool, str]:
    """A pull request into develop: develop carries a dev release."""
    version = read_version(pyproject)
    if version.is_dev:
        return True, f"version {version} is a dev release"
    return False, (
        f"version is {version}, a final version; develop carries the next patch as a dev "
        "release, so run: uv version --bump patch --bump dev, then commit pyproject.toml and uv.lock"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="a release PR into main: a final version higher than main's")
    c.add_argument("base", type=Path)
    c.add_argument("head", type=Path)
    d = sub.add_parser("check-dev", help="a PR into develop: the version is a dev release")
    d.add_argument("pyproject", type=Path)
    s = sub.add_parser("show", help="print the version")
    s.add_argument("pyproject", type=Path)
    args = ap.parse_args(argv)
    try:
        if args.command == "show":
            print(read_version(args.pyproject))
            return 0
        ok, message = check(args.base, args.head) if args.command == "check" else check_dev(args.pyproject)
    except BadInput as e:
        print(f"version_bump: {e}", file=sys.stderr)
        return 2
    print(message, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
