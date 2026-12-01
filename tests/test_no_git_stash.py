"""no-git-stash: block every form of `git stash` that changes the stash, let reads through."""
import unittest

from _util import load, path, run_hook

hook = load("no_git_stash", "hooks", "no-git-stash", "no-git-stash.py")
SCRIPT = path("hooks", "no-git-stash", "no-git-stash.py")


class StashCalls(unittest.TestCase):
    BLOCKED = [
        "git stash",
        "git stash push -m wip",
        "git stash pop",
        "git stash -u",
        "git -C ../repo stash",
        "git -c core.editor=true stash",
        "timeout 30 git stash",
        "FOO=1 git stash apply",
        "cd app && git stash && npx tsc; git stash pop",
    ]
    ALLOWED = [
        "git stash list",
        "git stash show -p stash@{0}",
        "git status",
        "git commit -m 'drop the stash workaround'",
        "git commit -F - <<'EOF'\nNo more git stash in scripts.\nEOF",
        "grep -rn stash src/",
    ]
    def test_blocked(self):
        for cmd in self.BLOCKED:
            with self.subTest(cmd=cmd):
                self.assertTrue(list(hook.stash_calls(cmd)))

    def test_allowed(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(list(hook.stash_calls(cmd)), [])

    # Known gaps: forms the parser does not see yet. Each is an expected failure, so the
    # day one is fixed the run reports an "unexpected success" and the marker comes off.
    @unittest.expectedFailure
    def test_gap_shell_c(self):
        self.assertTrue(list(hook.stash_calls("bash -c 'git stash'")))

    @unittest.expectedFailure
    def test_gap_env_wrapper(self):
        self.assertTrue(list(hook.stash_calls("env GIT_TRACE=1 git stash")))

    @unittest.expectedFailure
    def test_gap_git_global_flag(self):
        self.assertTrue(list(hook.stash_calls("git --no-pager stash")))


class AsHook(unittest.TestCase):
    def test_blocks_with_alternatives(self):
        r = run_hook(SCRIPT, "git stash && npx tsc --noEmit; git stash pop")
        self.assertEqual(r.returncode, 2)
        self.assertIn("worktree", r.stderr)
        self.assertIn("git show origin/<base>:<path>", r.stderr)

    def test_passes_reads(self):
        self.assertEqual(run_hook(SCRIPT, "git stash list").returncode, 0)

    def test_fails_open_on_garbage(self):
        import subprocess
        import sys
        r = subprocess.run([sys.executable, "-I", SCRIPT], input="not json",
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
