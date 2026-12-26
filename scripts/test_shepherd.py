"""Exercise the Shepherd timer against a fake Docker CLI and a real SQLite WAL."""
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/shepherd.sh"
IMAGE = "ghcr.io/drew-harris/dhmovies:main@sha256:"
OLD, NEW = "a" * 64, "b" * 64

DOCKER = """#!/bin/bash
set -eu
case "$*" in
    "service ls "*Name*) echo "${TARGET:-dhmovies_movies}" ;;
    "service ls "*Replicas*) echo 1/1 ;;
    "service inspect "*UpdateStatus*) echo "${STATUS:-completed}" ;;
    "service inspect "*) cat image ;;
    "manifest inspect "*) echo '{"Descriptor":{"digest":"sha256:'"$DIGEST"'"}}' ;;
    "pull "*|"image inspect "*) ;;
    "ps "*) echo movies ;;
    "run "*)
        [[ $* == *'FILTER_SERVICES=label=net.drewh.shepherd=movies'* ]]
        [[ $* == *'RUN_ONCE_AND_EXIT=true'* ]]
        test -s "$(cat pending)/state.db"
        echo run >> runs
        if [[ ${ROLLBACK:-} != yes ]]; then echo "${TAG}$DIGEST" > image; fi ;;
    "exec "*imports) echo '{"failed":0}' ;;
    "exec "*) ;;
    *) echo "Unexpected Docker call: $*" >&2; exit 2 ;;
esac
"""


class Shepherd(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        docker = self.root / "docker"
        docker.write_text(DOCKER)
        docker.chmod(0o700)
        (self.root / "image").write_text(IMAGE + OLD)
        (self.root / "backups").mkdir()
        state = self.root / "data/state"
        state.mkdir(parents=True)
        (state / "listen.port").write_text("11692\n")
        db = sqlite3.connect(state / "state.db")
        self.addCleanup(db.close)
        db.execute("pragma journal_mode=wal")
        db.execute("create table example as select 42 as value")
        db.commit()

    def tick(self, ok=True, **options):
        env = dict(os.environ, SITE=str(self.root), TAG=IMAGE, DIGEST=NEW,
                   PATH=str(self.root) + os.pathsep + os.environ["PATH"])
        result = subprocess.run(["bash", str(SCRIPT)], cwd=self.root, env={**env, **options},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)

    def test_update_once_and_verify_snapshot(self):
        self.tick()
        self.tick()
        self.assertEqual((self.root / "runs").read_text(), "run\n")
        snapshot, = (self.root / "backups").iterdir()
        self.assertEqual((snapshot / "image").read_text().strip(), IMAGE + OLD)
        db = sqlite3.connect(snapshot / "state.db")
        self.addCleanup(db.close)
        self.assertEqual(db.execute("select value from example").fetchone(), (42,))

    def test_rollback_blocks_retry_even_if_shepherd_exits_successfully(self):
        self.tick(ok=False, ROLLBACK="yes")
        self.tick(ok=False)
        self.assertEqual((self.root / "runs").read_text(), "run\n")
        self.assertTrue((self.root / "pending").is_file())

    def test_skip_or_refuse_before_backup(self):
        self.tick(DIGEST=OLD)
        self.tick(ok=False, TARGET="dhmovies_movies\ndhmovies_jellyfin")
        self.tick(ok=False, STATUS="rollback_completed")
        self.tick(ok=False, DIGEST="invalid")
        self.assertFalse((self.root / "runs").exists())
        self.assertFalse(list((self.root / "backups").iterdir()))


if __name__ == "__main__":
    unittest.main()
