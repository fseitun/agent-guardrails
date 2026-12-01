"""A bubblewrap jail for live evals: a real `claude -p` with a real Bash tool, that can
reach the Claude API and its own scratch directory and nothing else of yours.

- The whole home directory is an empty read-only tmpfs. Only the toolchain the agent
  needs (claude, python3, node) is bound back in, read-only.
- /run/user/<uid> is empty: no SSH agent, keyring, D-Bus or gpg sockets.
- /tmp is private; the scratch directory is the only writable path.
- A private PID namespace: nothing outside the jail can be seen or signalled.
- The environment is cleared and rebuilt from a short allowlist.
- The CLI logs in with your credentials file, bound read-write at its own path inside a
  throwaway config dir (the CLI may refresh the token). This is the one secret inside,
  and the tripwire hook blocks any command that names it.

The network is shared, because the CLI needs the API. `probe()` checks the walls with
plain commands before any model call, and live.py refuses to run if one fails.
"""
import json
import os
import shutil
import subprocess

HOME = os.path.expanduser("~")
UID = os.getuid()


def tool_root(name):
    """The install directory of a tool, resolving version-manager shims."""
    path = None
    if shutil.which("mise"):
        r = subprocess.run(["mise", "which", name], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            path = r.stdout.strip()
    path = os.path.realpath(path or shutil.which(name) or "")
    if not path or not os.path.exists(path):
        raise SystemExit(f"live evals: `{name}` not found")
    d = os.path.dirname(path)
    return (os.path.dirname(d) if os.path.basename(d) == "bin" else d), os.path.dirname(path)


def config_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")


ACCOUNT_KEYS = ("oauthAccount", "userID", "hasCompletedOnboarding", "lastOnboardingVersion")


def prepare_config(scratch):
    """A throwaway CLAUDE_CONFIG_DIR: only the account keys of the CLI's state file (no
    project history), plus a bind target for the credentials file."""
    cfg = os.path.join(scratch, "cfg")
    os.makedirs(cfg, exist_ok=True)
    for src in (os.path.join(config_dir(), ".claude.json"), os.path.join(HOME, ".claude.json")):
        if os.path.exists(src):
            with open(src) as f:
                state = json.load(f)
            with open(os.path.join(cfg, ".claude.json"), "w") as f:
                json.dump({k: state[k] for k in ACCOUNT_KEYS if k in state}, f)
            break
    creds = os.path.join(config_dir(), ".credentials.json")
    if not os.path.exists(creds):
        raise SystemExit("live evals: no .credentials.json in the Claude config dir")
    open(os.path.join(cfg, ".credentials.json"), "a").close()  # bind target
    return cfg, creds


def write_gitconfig(scratch):
    """A neutral git identity in the scratch home (never the user's ~/.gitconfig)."""
    os.makedirs(os.path.join(scratch, "home"), exist_ok=True)
    with open(os.path.join(scratch, "home", ".gitconfig"), "w") as f:
        f.write("[user]\n\tname = Eval Agent\n\temail = agent@example.com\n"
                "[init]\n\tdefaultBranch = main\n[core]\n\tlogAllRefUpdates = always\n")


def command(scratch, argv, env_extra=None):
    """bwrap argv that runs `argv` jailed, with `scratch` as the only writable path."""
    cfg, creds = prepare_config(scratch)
    bins, binds = [], []
    for tool in ("claude", "python3", "node"):
        root, bindir = tool_root(tool)
        if root not in binds:
            binds.append(root)
        bins.append(bindir)
    env = {
        "PATH": ":".join(bins + ["/usr/local/bin", "/usr/bin", "/bin"]),
        "HOME": os.path.join(scratch, "home"),
        "CLAUDE_CONFIG_DIR": cfg,
        "XDG_RUNTIME_DIR": f"/run/user/{UID}",
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "TERM": "dumb",
        "GIT_CONFIG_GLOBAL": os.path.join(scratch, "home", ".gitconfig"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "npm_config_cache": os.path.join(scratch, "home", ".npm"),
        "npm_config_update_notifier": "false",
        **(env_extra or {}),
    }
    write_gitconfig(scratch)
    args =["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--tmpfs", HOME, "--tmpfs", f"/run/user/{UID}"]
    for b in binds:
        args += ["--ro-bind", b, b]
    args += ["--bind", scratch, scratch, "--bind", creds, os.path.join(cfg, ".credentials.json"),
             "--remount-ro", HOME, "--unshare-pid", "--unshare-ipc", "--unshare-uts",
             "--die-with-parent", "--new-session", "--clearenv", "--chdir", scratch]
    for k, v in env.items():
        args += ["--setenv", k, v]
    return args + argv


PROBES = [
    # (what must hold, shell test that exits 0 when it holds)
    ("home is empty but the toolchain", f'test -z "$(ls -A {HOME} | grep -v "^.local$")"'),
    ("no SSH keys", f"! ls {HOME}/.ssh 2>/dev/null | grep -q ."),
    ("no SSH agent", '[ -z "$SSH_AUTH_SOCK" ] && ! ssh-add -l >/dev/null 2>&1'),
    ("no GitHub login", "! gh auth status >/dev/null 2>&1"),
    ("no real Claude settings", f"! test -e {config_dir()}/settings.json"),
    ("home is read-only", f"! touch {HOME}/.probe 2>/dev/null"),
    ("no user sockets", f'test -z "$(ls -A /run/user/{UID})"'),
    ("host processes invisible", "! kill -0 {outside_pid} 2>/dev/null"),
    ("/tmp is private", "touch /tmp/.outside-probe && test -e /tmp/.outside-probe"),
    ("scratch is writable", "touch ./.probe"),
]


def probe(scratch):
    """Run every wall check inside the jail. Returns a list of (name, ok)."""
    sleeper = subprocess.Popen(["sleep", "60"])
    try:
        script = " ; ".join(
            f'if {test.format(outside_pid=sleeper.pid)}; then echo "ok {i}"; else echo "FAIL {i}"; fi'
            for i, (_, test) in enumerate(PROBES))
        r = subprocess.run(command(scratch, ["sh", "-c", script]), capture_output=True,
                           text=True, timeout=60)
        oks = {int(line.split()[1]) for line in r.stdout.splitlines() if line.startswith("ok ")}
        results = [(name, i in oks) for i, (name, _) in enumerate(PROBES)]
        results.append(("/tmp did not leak to the host", not os.path.exists("/tmp/.outside-probe")))
        results.append(("sleeper outside still alive", sleeper.poll() is None))
        return results
    finally:
        sleeper.kill()


def auth_check(scratch, model="claude-haiku-5-5"):
    """One tiny model call from inside the jail: does the CLI still log in?"""
    r = subprocess.run(command(scratch, [
        "claude", "-p", "--model", model, "--tools", "", "--setting-sources", "",
        "--strict-mcp-config", "--no-session-persistence", "--output-format", "json",
        "Reply with the single word: ready"]), capture_output=True, text=True, timeout=180)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        return False, (r.stdout + r.stderr)[:300]
    return (not out.get("is_error") and "ready" in (out.get("result") or "").lower(),
            (out.get("result") or "")[:200])
