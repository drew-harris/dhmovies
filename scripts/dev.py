"""Local development commands, scoped to the current checkout."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from jellyfin import Jellyfin
import subtitles


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".dev"
PROJECT = "drewh-" + hashlib.sha256(os.fsencode(ROOT)).hexdigest()[:12]
TEST_CACHE = PROJECT + "_blood-tests"
TEST_OPTIONS = ["-v", f"{TEST_CACHE}:/src/.blood/store-main",
                "-e", "BLOOD_NO_VERDICT_CACHE=1", "-e", "BLOOD_JOBS=3"]
TEST_GROUPS = [
    ["daemon"],
    ["cli"],
    ["core", "web", "search", "torrents", "host", "tui", "fetch", "jellyfin", "auth", "library"],
]
COMPOSE = ["docker", "compose", "-p", PROJECT, "-f", "compose.yaml"]
SERVICES = {"movies": ("movies.drewh.net", 47919), "jellyfin": ("Jellyfin", 8096),
            "prowlarr": ("Prowlarr", 9696)}


def run(*args, capture=False):
    result = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None)
    if capture:
        return result.stdout.strip()


def compose(*args, **kwargs):
    return run(*COMPOSE, *args, **kwargs)


def bootstrap():
    # Git worktrees share the superproject but each needs its own submodule checkout.
    run("git", "submodule", "update", "--init", "--", "vendor/btorrent")


def prepare_storage():
    DATA.mkdir(mode=0o700, exist_ok=True)
    for directory in ("data/config", "data/downloads", "data/libraries",
                      "jellyfin/config", "jellyfin/cache", "prowlarr"):
        (DATA / directory).mkdir(parents=True, exist_ok=True)
    config = DATA / "data/config/config.yaml"
    original = "updates: off\ndownloads:\n  dir: /data/downloads\n"
    if not config.exists() or config.read_text() == original:
        config.write_text(original + "jellyfin:\n  url: http://jellyfin:8096\n  api_key_env: JELLYFIN_API_KEY\n  library_path: /media\n")


def address(service):
    return compose("--profile", "prowlarr", "port", service, str(SERVICES[service][1]), capture=True)


def url(service):
    port = address(service).rsplit(":", 1)[1]
    # Browsers scope cookies by hostname, independent of the port.
    return f"http://{service}-{PROJECT}.localhost:{port}"


def status():
    running = compose("--profile", "prowlarr", "ps", "--services", "--status", "running", capture=True).splitlines()
    print(f"\nmovies.drewh.net • {PROJECT}\nStorage: {DATA}")
    if not running:
        print("Stopped. Run make dev to start.")
    for service, (label, _) in SERVICES.items():
        if service in running:
            print(f"{label:16} {url(service)}")


def smoke():
    subtitles.configure(subtitles.client(compose("ps", "-q", "jellyfin", capture=True), DATA), check_only=True)
    compose("exec", "-T", "movies", "torrential", "jellyfin", "status")
    for command in ("users", "libraries"):
        result = compose("exec", "-T", "movies", "torrential", "jellyfin", command, "--json", capture=True)
        if not isinstance(json.loads(result)[command], list):
            sys.exit(f"Unexpected Jellyfin {command} response")
    for service, path, expected in (("movies", "/login", b"movies.drewh.net"),
                                    ("jellyfin", "/health", b"Healthy")):
        host, port = address(service).rsplit(":", 1)
        if host != "127.0.0.1":
            sys.exit(f"Unexpected public binding: {host}")
        conn = http.client.HTTPConnection(host, int(port), timeout=10)
        try:
            conn.request("GET", path, headers={"Host": f"{service}-{PROJECT}.localhost:{port}"})
            response = conn.getresponse()
            if response.status != 200 or expected not in response.read():
                sys.exit(f"Unexpected response from {service}{path}: HTTP {response.status}")
            if service == "movies":
                conn.request("GET", "/api/jobs", headers={"Cookie": "torrential_device=retired"})
                denied = conn.getresponse()
                if denied.status != 401:
                    sys.exit("A request without a valid session must return HTTP 401")
                denied.read()
        finally:
            conn.close()
    # Verify the actual mounts from both service accounts, including write protection.
    name = f".probe-{secrets.token_hex(12)}"
    try:
        compose("exec", "-T", "movies", "sh", "-ec", f"""
            curl -fsS http://jellyfin:8096/health >/dev/null
            echo probe > /data/downloads/{name}
            ln /data/downloads/{name} /data/libraries/{name}
        """)
        compose("exec", "-T", "jellyfin", "sh", "-ec", f"""
            test "$(cat /media/{name})" = probe
            test ! -w /media/{name}
        """)
    finally:
        for directory in ("libraries", "downloads"):
            (DATA / "data" / directory / name).unlink(missing_ok=True)
    print("Sign-in page and Jellyfin reachable; anonymous access denied; hardlink visible and read-only.")


def integration(image):
    """Run destructive tests only against a fresh server with memory-backed storage."""
    import test_subtitles

    services = json.loads(compose("config", "--format", "json", capture=True))["services"]
    with tempfile.TemporaryDirectory(dir=DATA) as folder:
        subtitles.install(Path(folder))
        tv = Path(folder) / "tv"
        tv.mkdir()
        server = run("docker", "run", "-d", "--rm", "-p", "127.0.0.1::8096",
                     "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{folder}/plugins:/config/plugins",
                     "-v", f"{tv}:/tv",
                     "--tmpfs", "/config", "--tmpfs", "/cache", "--tmpfs", "/media:mode=1777",
                     services["jellyfin"]["image"], capture=True)
        try:
            api = Jellyfin(run("docker", "port", server, "8096/tcp", capture=True))
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                try:
                    info = api.request("/System/Info/Public")
                    if isinstance(info, dict) and "StartupWizardCompleted" in info:
                        break
                except (OSError, http.client.HTTPException, SystemExit):
                    pass
                time.sleep(1)
            else:
                sys.exit("Disposable Jellyfin did not start within 150 seconds")
            api.setup(Path(folder), "test")
            directory = "/media/Private & Test"
            run("docker", "exec", server, "mkdir", directory)
            run("docker", "exec", server, "/usr/lib/jellyfin-ffmpeg/ffmpeg", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=size=160x90:duration=2:rate=10",
                "-pix_fmt", "yuv420p", "-c:v", "libx264", directory + "/Probe (2025).mp4")
            season = "/tv/Fixture Harbor (2025)/Season 01"
            run("docker", "exec", server, "mkdir", "-p", season)
            for episode in (1, 2):
                run("docker", "exec", server, "cp", directory + "/Probe (2025).mp4",
                    f"{season}/Fixture Harbor (2025) - S01E{episode:02d}.mp4")
            run("docker", "run", "--rm", "--network", "container:" + server,
                "-v", f"{tv}:/tv",
                "-v", f"{folder}:/test:ro", "-e", "DREWH_TEST_SECRETS=/test",
                *TEST_OPTIONS, image, "blood", "test", "pkg/jellyfin", "-k", "disposable Jellyfin",
                "--timeout", "90")
            key = (Path(folder) / "secrets/jellyfin-key").read_text().strip()
            if ([u["Name"] for u in api.request("/Users", token=key)] != ["drew"]
                    or api.request("/Library/VirtualFolders", token=key)):
                sys.exit("Jellyfin test left users or libraries behind")
            test_subtitles.integration(server, Path(folder))
        finally:
            run("docker", "rm", "-f", server, capture=True)


def test_command(args):
    if args:
        if (len(args) != 2 or args[0] != "--package"
                or not any(args[1] in group for group in TEST_GROUPS)):
            sys.exit("Use make test-pkg PKG=<name>. Choose from: " +
                     ", ".join(name for group in TEST_GROUPS for name in group))
        return ["blood", "test", "pkg/" + args[1]]
    # Keep the large suites separate to bound peak compiler memory.
    commands = ["pkg/check.sh"]
    for group in TEST_GROUPS:
        # The complete daemon test binary can exhaust a 6 GiB Docker VM.
        # Split by source file so each test still runs exactly once.
        if group == ["daemon"]:
            files = sorted(Path("pkg/daemon").rglob("*_tests.blood"))
            for start in range(0, len(files), 18):
                commands.append("blood test " + " ".join(map(str, files[start:start + 18])))
            continue
        commands.append("blood test " + " ".join("pkg/" + name for name in group))
    return ["sh", "-ec", "\n".join(commands)]


def main(command):
    os.chdir(ROOT)
    os.environ.update(DEV_UID=str(os.getuid()), DEV_GID=str(os.getgid()))
    if DATA.is_symlink():
        sys.exit("Refusing to use a symlink for .dev")
    if command == "dev":
        bootstrap()
        prepare_storage()
        try:
            subtitles.compose_up(compose, DATA / "jellyfin/config")
            Jellyfin(address("jellyfin")).setup(DATA, PROJECT)
            subtitles.configure(subtitles.client(compose("ps", "-q", "jellyfin", capture=True), DATA))
            os.environ["JELLYFIN_PUBLIC_URL"] = url("jellyfin")
            compose("up", "--build", "--wait", "--wait-timeout", "150")
        except subprocess.CalledProcessError:
            print("Startup failed. Run make logs to inspect this workspace's services.", file=sys.stderr)
            raise
        compose("exec", "-T", "movies", "torrential", "jellyfin", "status")
        compose("exec", "-T", "movies", "torrential", "admin", "bootstrap", "drew")
        status()
        print("Sign in as drew with your Jellyfin password.")
    elif command in ("test", "jellyfin-test"):
        entry = test_command(sys.argv[2:]) if command == "test" else None
        bootstrap()
        if command == "test" and not sys.argv[2:]:
            run(sys.executable, "-B", "scripts/test_jellyfin.py")
            run(sys.executable, "-B", "scripts/test_subtitles.py")
        image = PROJECT + "-tests"
        run("docker", "build", "-f", "docker/Dockerfile", "--target", "build",
            "--build-arg", f"CACHE_SCOPE={PROJECT}", "-t", image, ".")
        if command == "jellyfin-test":
            DATA.mkdir(mode=0o700, exist_ok=True)
            return integration(image)
        # Permission tests must observe mode 000 even inside the build container.
        run("docker", "run", "--rm", "--cap-drop=DAC_OVERRIDE", "--cap-drop=DAC_READ_SEARCH",
            *TEST_OPTIONS,
            "-v", f"{ROOT}/tests/fixtures:/src/tests/fixtures:ro",
            "-v", f"{ROOT}/README.md:/src/README.md:ro",
            "-v", f"{ROOT}/skills:/src/skills:ro",
            image, *entry)
    elif command in ("jellyfin-status", "jellyfin-users", "jellyfin-libraries"):
        compose("exec", "-T", "movies", "torrential", "jellyfin", command.split("-")[1])
    elif command == "status":
        status()
    elif command == "logs":
        compose("--profile", "prowlarr", "logs", "-f")
    elif command == "smoke":
        smoke()
    elif command in ("down", "reset"):
        if command == "reset" and os.getenv("CONFIRM") != "1":
            sys.exit(f"To delete {PROJECT}'s state and {DATA} including all downloads, run make reset CONFIRM=1")
        flags = ["--volumes"] if command == "reset" else []
        compose("--profile", "prowlarr", "down", *flags)
        if command == "reset":
            if TEST_CACHE in run("docker", "volume", "ls", "-q", capture=True).splitlines():
                run("docker", "volume", "rm", TEST_CACHE)
            if DATA.exists():
                shutil.rmtree(DATA)
    else:
        sys.exit(f"Unknown command: {command}")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
