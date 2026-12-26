"""Subtitle provisioning checks, including a real Jellyfin cache test for make jellyfin-test."""

from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import subtitles


class SubtitleSetup(unittest.TestCase):
    def test_bad_archive_is_not_installed(self):
        with tempfile.TemporaryDirectory() as folder, patch("subtitles.urlopen") as fetch:
            fetch.return_value.__enter__.return_value.read.return_value = b"invalid"
            with self.assertRaisesRegex(SystemExit, "checksum"):
                subtitles.install(Path(folder))
            self.assertEqual(list((Path(folder) / "plugins").iterdir()), [])

    def test_unexpected_plugin_is_left_untouched(self):
        with tempfile.TemporaryDirectory() as folder, patch("subtitles.urlopen") as fetch:
            target = Path(folder) / "plugins" / f"Subtitle Extract_{subtitles.VERSION}"
            target.mkdir(parents=True)
            dll = target / subtitles.DLL
            dll.write_bytes(b"other build")
            with self.assertRaisesRegex(SystemExit, "Unexpected"):
                subtitles.install(Path(folder))
            fetch.assert_not_called()
            self.assertEqual(dll.read_bytes(), b"other build")

    def test_preserve_settings_and_only_retry_incomplete_work(self):
        settings = {"ExtractionDuringLibraryScan": False, "SelectedCodecs": ["subrip"]}
        task = {"Key": "ExtractSubtitles", "Id": "1", "State": "Idle"}
        updates = []

        def request(path, payload=None):
            if payload is not None:
                updates.append(path)
                if path.endswith("/Configuration"):
                    settings.update(payload)
            elif path == "/Plugins":
                return [{"Id": subtitles.PLUGIN, "Status": "Active", "Version": subtitles.VERSION}]
            elif path == "/ScheduledTasks":
                return [task]
            else:
                return settings.copy()

        with self.assertRaisesRegex(SystemExit, "disabled"):
            subtitles.configure(request, check_only=True)
        self.assertFalse(updates)
        subtitles.configure(request)
        self.assertEqual(updates, [f"/Plugins/{subtitles.PLUGIN}/Configuration", "/ScheduledTasks/Running/1"])
        self.assertEqual(settings, {"ExtractionDuringLibraryScan": True, "SelectedCodecs": ["subrip"]})
        updates.clear()
        task["State"] = "Running"
        subtitles.configure(request)
        task.update(State="Idle", LastExecutionResult={"Status": "Completed"})
        subtitles.configure(request)
        self.assertFalse(updates)
        task["LastExecutionResult"]["Status"] = "Failed"
        subtitles.configure(request)
        self.assertEqual(updates, ["/ScheduledTasks/Running/1"])


def integration(server, root):
    """Never request subtitle playback. Only background work may populate this cache."""
    request = subtitles.client(server, root)

    def execute(*args, data=None):
        return subprocess.check_output(["docker", "exec", "-i", server, *args], text=True, input=data)

    def movie(name):
        execute("/usr/lib/jellyfin-ffmpeg/ffmpeg", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=size=160x90:duration=2:rate=10",
                "-f", "srt", "-i", "pipe:0", "-c:v", "libx264", "-c:s", "srt",
                f"/media/Captions/{name}.mkv", data=f"1\n00:00:00,100 --> 00:00:01,000\n{name}\n")

    def wait_for(check, message):
        for _ in range(90):
            if check():
                return
            time.sleep(1)
        raise AssertionError(message)

    def cached(name):
        return name in execute("sh", "-c", "cat /config/data/subtitles/*/*/*.srt 2>/dev/null || true")

    execute("mkdir", "/media/Captions")
    movie("Existing")
    request("/Library/VirtualFolders?name=Captions&collectionType=movies&paths=%2Fmedia%2FCaptions&refreshLibrary=true", {})
    wait_for(lambda: any(s["Type"] == "Subtitle"
                         for m in request("/Items?recursive=true&includeItemTypes=Movie&fields=MediaStreams")["Items"]
                         for s in m.get("MediaStreams", [])), "Jellyfin did not index the embedded subtitle")
    assert not cached("Existing")
    subtitles.configure(request)
    wait_for(lambda: cached("Existing"), "Existing captions were not prepared")
    wait_for(lambda: any(t.get("Key") == "ExtractSubtitles" and
                         (t.get("LastExecutionResult") or {}).get("Status") == "Completed"
                         for t in request("/ScheduledTasks")), "Initial extraction did not finish")
    movie("Incoming")
    request("/Library/Refresh", {})
    wait_for(lambda: cached("Incoming"), "New captions were not prepared during the library scan")
    print("Passed: embedded captions prepared before playback for existing and incoming movies")


if __name__ == "__main__":
    unittest.main()
