"""pull-before-push: parse pushes, then block a feature branch that is behind, on a real
throwaway git remote (a bare repo in a temp dir)."""
import os
import shutil
import subprocess
import tempfile
import unittest

from _util import load, path, run_hook

hook = load("pull_before_push", "hooks", "pull-before-push", "pull-before-push.py")
SCRIPT = path("hooks", "pull-before-push", "pull-before-push.py")


class ParsePush(unittest.TestCase):
    def test_refspecs(self):
        cases = [
            ([], ("HEAD", None)),
            (["origin"], ("HEAD", None)),
            (["origin", "feat/x"], ("feat/x", "feat/x")),
            (["-u", "origin", "feat/x"], ("feat/x", "feat/x")),
            (["origin", "HEAD:feat/x"], ("HEAD", "feat/x")),
            (["origin", "+feat/x"], ("feat/x", "feat/x")),
            (["origin", "HEAD:refs/heads/feat/x"], ("HEAD", "feat/x")),
            (["--delete", "origin", "feat/x"], None),
            (["origin", ":feat/x"], None),
            (["--tags"], None),
            (["--dry-run", "origin", "feat/x"], None),
        ]
        for args, want in cases:
            with self.subTest(args=args):
                self.assertEqual(hook.parse_push(args), want)

    def test_segments_keep_cd(self):
        got = list(hook.push_segments("cd /srv/app && git push origin feat/x"))
        self.assertEqual(got, [("/srv/app", ["origin", "feat/x"])])
        got = list(hook.push_segments("git -C /srv/app push"))
        self.assertEqual(got, [("/srv/app", [])])

    def test_wrapped_pushes(self):
        cases = {
            "bash -c 'git push origin feat/x'": [(None, ["origin", "feat/x"])],
            "bash -c 'cd /srv/app && git push'": [("/srv/app", [])],
            "env GIT_TRACE=1 git push origin feat/x": [(None, ["origin", "feat/x"])],
            "git --no-pager push origin feat/x": [(None, ["origin", "feat/x"])],
            "git -c push.default=current push": [(None, [])],
            "timeout 60 git push -u origin feat/x": [(None, ["-u", "origin", "feat/x"])],
            "sudo -u dev git -C /srv/app push": [("/srv/app", [])],
            "sudo -n git push origin feat/x": [(None, ["origin", "feat/x"])],
            "bash <<'EOF'\ngit push origin feat/x\nEOF": [(None, ["origin", "feat/x"])],
            "eval 'git push origin feat/x'": [(None, ["origin", "feat/x"])],
        }
        for cmd, want in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(list(hook.push_segments(cmd)), want)

    def test_not_a_push(self):
        for cmd in ("echo git push", "git log --grep push", "grep -rn 'git push' docs/",
                    "git commit -F - <<'EOF'\ngit push later\nEOF"):
            with self.subTest(cmd=cmd):
                self.assertEqual(list(hook.push_segments(cmd)), [])


def git(cwd, *args):
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True, text=True)


class AgainstARemote(unittest.TestCase):
    """origin/main moves on after the branch was cut: pushing the branch must block."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pbp-test-")
        cls.env = dict(os.environ, HOME=cls.tmp, GIT_CONFIG_NOSYSTEM="1",
                       GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
        cls.env.pop("PULL_BEFORE_PUSH_REMOTE_MATCH", None)
        old = dict(os.environ)
        os.environ.update(cls.env)
        try:
            cls.origin = os.path.join(cls.tmp, "origin.git")
            cls.repo = os.path.join(cls.tmp, "repo")
            other = os.path.join(cls.tmp, "other")
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", cls.origin], check=True)
            subprocess.run(["git", "clone", "-q", cls.origin, cls.repo], check=True,
                           capture_output=True)
            git(cls.repo, "checkout", "-q", "-b", "main")
            git(cls.repo, "commit", "-q", "--allow-empty", "-m", "base")
            git(cls.repo, "push", "-q", "origin", "main")
            git(cls.repo, "checkout", "-q", "-b", "feat/x")
            git(cls.repo, "commit", "-q", "--allow-empty", "-m", "feature")
            git(cls.repo, "push", "-q", "origin", "feat/x")
            git(cls.repo, "checkout", "-q", "-b", "feat/fresh", "main")
            # Someone else lands a commit on main.
            subprocess.run(["git", "clone", "-q", cls.origin, other], check=True,
                           capture_output=True)
            git(other, "commit", "-q", "--allow-empty", "-m", "landed on main")
            git(other, "push", "-q", "origin", "main")
            git(cls.repo, "fetch", "-q", "origin")
            git(cls.repo, "checkout", "-q", "-b", "feat/fresh2", "origin/main")
            git(cls.repo, "commit", "-q", "--allow-empty", "-m", "fresh work")
        finally:
            os.environ.clear()
            os.environ.update(old)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def push(self, command):
        return run_hook(SCRIPT, command, cwd=self.repo, env=self.env)

    def test_blocks_branch_behind_base(self):
        r = self.push("git push origin feat/x")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("lacks 1 commit(s) from origin/main", r.stderr)
        self.assertIn("merge, never rebase", r.stderr)

    def test_allows_branch_up_to_date(self):
        self.assertEqual(self.push("git push -u origin feat/fresh2").returncode, 0)

    def test_base_branch_passes(self):
        self.assertEqual(self.push("git push origin main").returncode, 0)

    def test_delete_passes(self):
        self.assertEqual(self.push("git push origin --delete feat/x").returncode, 0)

    def test_remote_match_scopes_it(self):
        env = dict(self.env, PULL_BEFORE_PUSH_REMOTE_MATCH="github.com/some-org/")
        r = run_hook(SCRIPT, "git push origin feat/x", cwd=self.repo, env=env)
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
