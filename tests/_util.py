"""Shared helpers for the tests: load a hook by path, run a hook as a process."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def path(*parts):
    return os.path.join(ROOT, *parts)


def load(name, *parts):
    """Import a script by path, even one without a .py suffix (agent-load-gate)."""
    loader = importlib.machinery.SourceFileLoader(name, path(*parts))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def run_hook(script, command, cwd=None, env=None):
    """Run a PreToolUse hook the way Claude Code does: JSON payload on stdin."""
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd or ROOT}
    return subprocess.run(
        [sys.executable, "-I", script],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=cwd or ROOT,
        env=env if env is not None else dict(os.environ),
        timeout=60,
    )
