"""agent-load-gate: which commands count as heavy, and what the hook decides.

The machine readers (RAM, /proc) are stubbed and the state directory is a temp dir,
so these tests never touch the live gate that other sessions on this machine use.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from _util import load

gate = None
tmp = None


def setUpModule():
    global gate, tmp
    tmp = tempfile.mkdtemp(prefix="load-gate-test-")
    # STATE and the limits are read at import time.
    with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp}):
        for k in ("AGENT_LOAD_GATE_MIN_FREE_GB", "AGENT_LOAD_GATE_MAX_RUNS"):
            os.environ.pop(k, None)
        gate = load("agent_load_gate", "hooks", "agent-load-gate", "agent-load-gate")
    assert gate.STATE.startswith(tmp)


def tearDownModule():
    shutil.rmtree(tmp, ignore_errors=True)


class Scan(unittest.TestCase):
    """scan(): the labels of every heavy command a shell line starts."""

    HEAVY = {
        "npm test": ["npm test"],
        "npm run test:unit -- --watch=false": ["npm run test:unit"],
        "pnpm run lint": ["pnpm run lint"],
        "yarn build": ["yarn build"],
        "bun test": ["bun test"],
        "npm ci": ["npm ci"],
        "pnpm --filter api test": ["pnpm test"],
        "npx jest src/": ["jest"],
        "npx tsc --noEmit": ["tsc"],
        "FOO=1 eslint .": ["eslint"],
        "timeout 600 npx vitest run": ["vitest"],
        "node node_modules/.bin/jest": ["jest"],
        "./gradlew assembleDebug": ["gradlew"],
        "vite build": ["vite build"],
        "npx next build": ["next build"],
        "npx playwright test": ["playwright"],
        "npx cypress run": ["cypress"],
        "cd app && npm test": ["npm test"],
        "npm run lint && npm test": ["npm run lint", "npm test"],
        "bash -c 'npm test'": ["npm test"],
        "bash <<EOF\nnpm test\nEOF": ["npm test"],
    }

    CHEAP = [
        "jest --version",
        "npx tsc -h",
        "command -v jest",
        "npm run dev",
        "npm start",
        "vite",
        "npx playwright install chromium",
        "npx cypress open",
        "echo jest",
        "grep -rn 'npm test' docs/",
        "git commit -m 'run npm test before pushing'",
        "cat > notes.md <<'EOF'\nnpm test\nnpx jest\nEOF",
        "ls node_modules/.bin",
    ]

    def test_heavy(self):
        for cmd, labels in self.HEAVY.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(gate.scan(cmd), labels)

    def test_cheap(self):
        for cmd in self.CHEAP:
            with self.subTest(cmd=cmd):
                self.assertEqual(gate.scan(cmd), [])


class ClassifyProcess(unittest.TestCase):
    """classify(argv, proc=True): count the tool itself, not its wrappers."""

    def test_running_processes(self):
        cases = [
            (["node", "/app/node_modules/.bin/jest", "--ci"], "jest"),
            (["npm", "test"], None),  # npm spawns jest; the jest is what counts
            (["sh", "-c", "jest"], None),
            (["node", "/app/node_modules/.bin/jest", "--watch"], None),  # idle watcher
            (["tsc", "-w"], None),
            (["java", "-cp", "x.jar", "org.gradle.launcher.GradleMain", "build"], "gradle"),
        ]
        for argv, label in cases:
            with self.subTest(argv=argv):
                self.assertEqual(gate.classify(argv, proc=True), label)


class Hook(unittest.TestCase):
    """hook(): deny with an actionable reason when busy, stay silent otherwise."""

    def run_hook(self, command, free_gb=32.0, procs=()):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command},
                              "session_id": "test-session", "cwd": "/tmp"})
        out = io.StringIO()
        with mock.patch.object(gate, "mem_available_gb", return_value=free_gb), \
                mock.patch.object(gate, "heavy_procs", return_value=list(procs)), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)), \
                mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "argv", ["agent-load-gate"]):
            rc = gate.main()
        self.assertEqual(rc, 0)
        text = out.getvalue().strip()
        return json.loads(text) if text else None

    def setUp(self):
        shutil.rmtree(os.path.join(gate.STATE, "claims"), ignore_errors=True)

    def test_allows_when_clear(self):
        self.assertIsNone(self.run_hook("npm test"))
        claims = os.listdir(os.path.join(gate.STATE, "claims"))
        self.assertEqual(len(claims), 1, "an allowed launch leaves a short-lived claim")

    def test_cheap_command_never_checked(self):
        self.assertIsNone(self.run_hook("git status", free_gb=0.5))

    def test_denies_on_low_ram(self):
        out = self.run_hook("npx jest", free_gb=3.0)
        decision = out["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("Free RAM 3.0 GB", decision["permissionDecisionReason"])

    def test_denies_at_max_runs(self):
        out = self.run_hook("npm run lint", procs=[(101, "jest", 60), (102, "tsc", 30)])
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("heavy runs active: 2 (limit 2)", reason)
        self.assertIn("Do not retry right away", reason)
        self.assertIn("status", reason)

    def test_burst_claims_count(self):
        """Two launches allowed in the same second fill the slots: the third waits."""
        self.assertIsNone(self.run_hook("npm test"))
        self.assertIsNone(self.run_hook("npx tsc --noEmit"))
        self.assertIsNotNone(self.run_hook("npx eslint ."))

    def test_fails_open(self):
        with mock.patch.object(gate, "machine_state", side_effect=OSError("boom")):
            self.assertIsNone(self.run_hook("npm test"))


if __name__ == "__main__":
    unittest.main()
