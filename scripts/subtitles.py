"""Provision Jellyfin's Subtitle Extract plugin on the single Docker host."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

VERSION = "7.0.0.0"
PLUGIN = "cd893c24b59e406087b2184070e1bf68"
URL = f"https://repo.jellyfin.org/files/plugin/subtitle-extract/subtitle-extract_{VERSION}.zip"
ARCHIVE_SHA256 = "1e7c5f0d97b22cbf6a9a71274321202abc28a1f901a9e1bfad11388b3f1373d2"
DLL = "Jellyfin.Plugin.SubtitleExtract.dll"
DLL_SHA256 = "2d51d7bec0663e0332d783c688db5d825d2791cc622428d4fbbf44bb1a2e890b"


def install(config):
    """Stage beside the plugin directory so Jellyfin never loads a partial install."""
    plugins = config / "plugins"
    target = plugins / f"Subtitle Extract_{VERSION}"
    plugins.mkdir(mode=0o700, exist_ok=True)
    for path in plugins.glob(f"*/{DLL}"):
        if path.parent != target:
            raise SystemExit(f"Conflicting Subtitle Extract installation in {path.parent}")
    if target.exists():
        # Jellyfin rewrites meta.json on startup. Verify the binary independently.
        if not (target / DLL).is_file() or hashlib.sha256((target / DLL).read_bytes()).hexdigest() != DLL_SHA256:
            raise SystemExit("Unexpected Subtitle Extract DLL. Check the installed plugin before continuing.")
        return False

    with urlopen(URL, timeout=30) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256:
        raise SystemExit("Subtitle Extract archive checksum mismatch")
    with tempfile.TemporaryDirectory(dir=config) as tmp, ZipFile(io.BytesIO(data)) as archive:
        stage = Path(tmp) / "plugin"
        stage.mkdir()
        (stage / DLL).write_bytes(archive.read(DLL))
        metadata = json.loads(archive.read("meta.json"))
        metadata["autoUpdate"] = False
        (stage / "meta.json").write_text(json.dumps(metadata))
        stage.rename(target)
    return True


def client(container, root):
    # Both release topologies keep Jellyfin's HTTP port private. Pass the key on
    # stdin, never in docker exec arguments, the request URL or a new mount.
    key = (root / "secrets/jellyfin-key").read_text().strip()

    def request(path, payload=None):
        args = ["docker", "exec", "-i", container, "curl", "-fsS", "--max-time", "15",
                "-H", "@-", "-H", "Content-Type: application/json"]
        if payload is not None:
            args.extend(["--data", json.dumps(payload)])
        body = subprocess.check_output([*args, "http://127.0.0.1:8096" + path],
                                       input=f"X-Emby-Token: {key}\n", text=True)
        return json.loads(body) if body else None

    return request


def configure(request, *, check_only=False):
    plugins = request("/Plugins")
    if not any(p["Id"] == PLUGIN and p["Version"] == VERSION and p["Status"] == "Active" for p in plugins):
        raise SystemExit(f"Subtitle Extract {VERSION} is not active. Check the Jellyfin plugin logs.")
    path = f"/Plugins/{PLUGIN}/Configuration"
    settings = request(path)
    if not settings["ExtractionDuringLibraryScan"] and not check_only:
        settings["ExtractionDuringLibraryScan"] = True
        request(path, settings)
        settings = request(path)
    if not settings["ExtractionDuringLibraryScan"]:
        raise SystemExit("Subtitle extraction during library scans is disabled")
    task = next((t for t in request("/ScheduledTasks") if t.get("Key") == "ExtractSubtitles"), None)
    if not task:
        raise SystemExit("Jellyfin's Extract Subtitles task is missing")
    # This task has no default triggers. Let Jellyfin persist completion across
    # restarts and retry interrupted or failed backfills on the next deployment.
    last = task.get("LastExecutionResult") or {}
    if not check_only and task["State"] == "Idle" and last.get("Status") != "Completed":
        request("/ScheduledTasks/Running/" + task["Id"], {})
        print("Started background subtitle extraction for existing media.")
    print(f"Subtitle Extract {VERSION} active. Library scan extraction enabled.")


def compose_up(compose, config):
    recreate = ["--force-recreate"] if install(config) else []
    compose("up", "--wait", "--wait-timeout", "150", *recreate, "jellyfin")


def swarm(site, service="dhmovies_jellyfin"):
    """Run on the Appbox manager after the stack has converged."""
    config = site / "jellyfin"

    def container():
        ids = subprocess.check_output(["docker", "ps", "-q", "--filter", f"label=com.docker.swarm.service.name={service}",
                                       "--filter", "health=healthy"], text=True).split()
        if len(ids) != 1:
            raise SystemExit(f"Expected one healthy local {service} task")
        mounts = json.loads(subprocess.check_output(["docker", "inspect", "-f", "{{json .Mounts}}", ids[0]]))
        if not any(m["Destination"] == "/config" and m["Type"] == "bind"
                   and Path(m["Source"]).samefile(config) for m in mounts):
            raise SystemExit("Jellyfin does not use this site's configuration")
        return ids[0]

    request = client(container(), site)
    plugins = request("/Plugins")
    if install(config) or not any(p["Id"] == PLUGIN for p in plugins):
        subprocess.run(["docker", "service", "update", "--no-resolve-image", "--force", "--detach=false", service], check=True)
        request = client(container(), site)
    configure(request)


if __name__ == "__main__":
    if os.getuid() == 0:
        raise SystemExit("Use the non-root site owner.")
    swarm(Path(os.environ["SITE"]))
