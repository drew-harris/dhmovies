"""Exercise the compiler queue using two throwaway Git worktrees."""
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest

import dev


class CompilerSlotTest(unittest.TestCase):
    def test_worktrees(self):
        with tempfile.TemporaryDirectory() as root:
            def git(*args):
                subprocess.run(["git", *args], cwd=root, check=True, stdout=subprocess.DEVNULL)

            git("init", "-q")
            git("-c", "user.name=test", "-c", "user.email=test@example.org",
                "commit", "--allow-empty", "-m", "test")
            git("worktree", "add", "-q", "--detach", "linked")

            def worker(folder, parallel="0"):
                proc = subprocess.Popen(
                    [sys.executable, "-B", "-c",
                     "import dev\nwith dev.compiler_slot():\n print('ready', flush=True)\n input()"],
                    cwd=Path(root) / folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True,
                    env=dict(os.environ, PYTHONPATH=str(dev.ROOT / "scripts"),
                             DREWH_PARALLEL_BUILDS=parallel))
                self.addCleanup(proc.communicate, "\n", timeout=5)
                return proc

            def expect(proc, message):
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                self.assertIn(message, proc.stdout.readline())

            first = worker(".")
            expect(first, "ready")
            other = worker("linked", "1")
            expect(other, "ready")
            same = worker("linked")
            expect(same, "Waiting")
            other.terminate()
            expect(same, "Waiting")
            first.terminate()
            expect(same, "ready")


if __name__ == "__main__":
    unittest.main()
