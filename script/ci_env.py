#!/usr/bin/env python3
"""Pin and prove the Home Assistant version a test run uses.

    ci_env.py resolve <target>            print the exact release for a target
                                          ("stable" or a version like 2026.12.0)
    ci_env.py constraints                 print the path of the installed Home
                                          Assistant's own dependency pins
    ci_env.py verify <version> <harness>  fail unless exactly that Home Assistant
                                          and only that test harness are installed
                                          (harness: official or legacy)

`verify` prints the versions as JSON; with --out it also writes them to a file.
"""
from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import platform
import re
import sys
from urllib.request import Request, urlopen

STABLE_FEED = "https://version.home-assistant.io/stable.json"
HARNESSES = {
    "official": "pytest-homeassistant",
    "legacy": "pytest-homeassistant-custom-component",
}
MIN_PYTHON = (3, 14, 2)


def resolve(target: str) -> str:
    if target == "stable":
        # The feed answers 403 to urllib's default User-Agent.
        request = Request(STABLE_FEED, headers={"User-Agent": "ci-version-check"})
        with urlopen(request, timeout=30) as response:
            target = json.load(response)["homeassistant"]["default"]
    if not re.fullmatch(r"\d{4}\.\d{1,2}\.\d+", target):
        raise SystemExit(f"Unexpected Home Assistant version: {target!r}")
    return target


def constraints() -> Path:
    """Home Assistant ships the exact dependency versions it was released with.

    Installing the test harness against them keeps a later release of a
    dependency (habluetooth 10 removed what the harness patches) out of the
    environment.
    """
    import homeassistant

    path = Path(homeassistant.__file__).parent / "package_constraints.txt"
    if not path.is_file():
        raise SystemExit(f"Home Assistant's constraints file is missing: {path}")
    return path


def installed(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def verify(expected: str, harness: str) -> dict[str, str | None]:
    if sys.version_info < MIN_PYTHON:
        raise SystemExit(f"Python {'.'.join(map(str, MIN_PYTHON))}+ is required; found {platform.python_version()}")
    found = {"homeassistant": installed("homeassistant")}
    found.update({package: installed(package) for package in HARNESSES.values()})
    evidence = {"python": platform.python_version(), "requested": expected, "harness": harness, **found}

    problems = []
    if found["homeassistant"] != expected:
        problems.append(f"homeassistant is {found['homeassistant']}, expected {expected}")
    wanted = HARNESSES[harness]
    if found[wanted] is None:
        problems.append(f"{wanted} is not installed")
    elif harness == "official" and found[wanted] != expected:
        problems.append(f"{wanted} is {found[wanted]}, expected {expected}")
    for other in HARNESSES.values():
        if other != wanted and found[other] is not None:
            problems.append(f"{other} must not be installed next to {wanted}")
    if problems:
        raise SystemExit("Wrong test environment: " + "; ".join(problems) + f"\n{json.dumps(evidence, indent=2)}")
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("resolve").add_argument("target")
    commands.add_parser("constraints")
    check = commands.add_parser("verify")
    check.add_argument("version")
    check.add_argument("harness", choices=sorted(HARNESSES))
    check.add_argument("--out", type=Path)
    args = parser.parse_args()

    if args.command == "resolve":
        print(resolve(args.target))
        return
    if args.command == "constraints":
        print(constraints())
        return
    text = json.dumps(verify(args.version, args.harness), indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
