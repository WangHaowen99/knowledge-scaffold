"""Compare the three local control-plane images with the qualified enterprise set."""

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from enterprise_cli import executable, run
from pinned_sources import baseline


SERVICES = ("manager", "identity", "manager-web")


def verify(images: dict[str, str]) -> None:
    lock = Path(__file__).resolve().parent / "dependencies/control-plane/images.json"
    expected = json.loads(lock.read_text(encoding="utf-8"))
    if expected["revision"] != baseline("control-plane"):
        raise ValueError("Control-plane image lock does not match the source revision")
    mismatches = [name for name in SERVICES if images.get(name) != expected["images"][name]]
    if mismatches:
        raise ValueError("Control-plane image mismatch: " + ", ".join(mismatches))


def verify_local_images(images: dict[str, str]) -> None:
    docker = str(executable("docker.exe" if os.name == "nt" else "docker"))
    result = run(docker, "image", "inspect", "--format", "{{.Id}}", "--",
                 *(images[name] for name in SERVICES), capture=True)
    verify(dict(zip(SERVICES, result.stdout.decode("ascii").splitlines(), strict=True)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for service in SERVICES:
        parser.add_argument("--" + service, dest=service, required=True)
    verify_local_images(vars(parser.parse_args()))
    output = logging.Logger("enterprise.control_plane", level=logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    output.info("Control-plane images match %s", baseline("control-plane"))


if __name__ == "__main__":
    main()
