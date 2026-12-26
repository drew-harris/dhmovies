"""Bridge actions/cache and the runner's disposable Blood compiler stores."""
import argparse
import os
from pathlib import Path
import secrets
import subprocess

import dev


def build_store(folder, profile, restore):
    # Use the same builder, mount ID and sharing mode as docker/Dockerfile.
    # A unique ARG forces the copy. --no-cache would also empty the mount.
    mount = f"--mount=type=cache,id={dev.PROJECT}-{profile}-${{TARGETARCH}},target=/store,sharing=locked"
    dockerfile = f"FROM ubuntu:24.04 AS transfer\nARG TARGETARCH\nARG COPY_ID={secrets.token_hex(8)}\n"
    if restore:
        dockerfile += f"RUN {mount} --mount=type=bind,target=/in tar -xf /in/store.tar -C /store\n"
        output = "type=cacheonly"
    else:
        dockerfile += (f"RUN {mount} tar -cf /store.tar -C /store .\n"
                       "FROM scratch\nCOPY --from=transfer /store.tar /store.tar\n")
        output = f"type=local,dest={folder}"
    subprocess.run(["docker", "build", "--network=none", "-f", "-",
                    "--output", output, str(folder)], input=dockerfile, text=True, check=True)


def test_store(folder, restore):
    # Tests compile at runtime in a named volume, with verdict caching disabled.
    command = ["docker", "run", "--rm", "--network=none", "-v", f"{dev.TEST_CACHE}:/store"]
    archive = folder / "store.tar"
    if restore:
        with archive.open("rb") as src:
            subprocess.run([*command, "-i", "ubuntu:24.04", "tar", "-xf", "-", "-C", "/store"],
                           stdin=src, check=True)
    else:
        with archive.open("wb") as dest:
            subprocess.run([*command, "ubuntu:24.04", "tar", "--exclude=./k2-verdicts", "-cf", "-", "-C", "/store", "."],
                           stdout=dest, check=True)


def transfer(root, suite, restore):
    native = {"packages": "tests", "playback": "blood", "release": "release"}[suite]
    for profile in ("blood-wasm", native):
        folder = root / profile
        if restore and not (folder / "store.tar").is_file():
            continue
        folder.mkdir(parents=True, exist_ok=True)
        if profile == "tests":
            test_store(folder, restore)
        else:
            build_store(folder, profile, restore)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["restore", "save"])
    parser.add_argument("suite", choices=["packages", "playback", "release"])
    args = parser.parse_args()
    transfer(Path(os.environ["RUNNER_TEMP"]) / "blood-cache", args.suite, args.action == "restore")
