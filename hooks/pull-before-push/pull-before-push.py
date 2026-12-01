#!/usr/bin/env python3
"""PreToolUse(Bash) guard: pull right before a push, and only then.

Blocks a `git push` of a feature branch when the commit being pushed does not
contain origin/<base> (develop, or main where develop does not exist) or
origin/<branch> itself, checked right after a fetch. Merge, never rebase.

Set PULL_BEFORE_PUSH_REMOTE_MATCH (e.g. "github.com/my-org/") to limit it to
repos whose origin URL contains that text; unset, it checks every repo.

Fails open (exit 0) on anything it cannot parse or reach, so a network blip
never wedges a session. Exit 2 blocks the call and hands stderr to Claude.
"""
import json
import os
import re
import shlex
import subprocess
import sys

BASE_BRANCHES = {"develop", "main", "master"}


def git(repo, *args, timeout=30):
    return subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# --- git_calls: shared by no-git-stash and pull-before-push (keep both copies in sync) ---
SHELLS = {"bash", "sh", "zsh", "dash"}
WRAPPERS = {"command", "exec", "time", "timeout", "nice", "ionice", "nohup", "env", "sudo",
            "stdbuf", "xargs"}
WRAPPER_ARG_FLAGS = {"-u", "-g", "-s", "-k", "-n", "-C", "--chdir", "--signal", "--kill-after",
                     "--user", "--group", "--unset", "--adjustment"}
GIT_ARG_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path",
                "--super-prefix", "--config-env"}
COMMAND_WORDS = SHELLS | WRAPPERS | {"git"}
SEPARATORS = {"then", "do", "else", "elif", "if", "while", "until", "{", "}", "!"}
HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)(?:\n[ \t]*\2[ \t]*(?=\n|$)|$)",
                     re.S)
SHELL_TAIL = re.compile(r"(^|[\s;&|(])(bash|sh|zsh|dash)(\s+-\S+)*\s*$")


def heredocs(command):
    """Heredoc bodies are data (a commit message), unless the heredoc feeds a shell."""
    def repl(m):
        before = command[command.rfind("\n", 0, m.start()) + 1:m.start()]
        if SHELL_TAIL.search(before) or re.search(r"\|\s*(bash|sh|zsh|dash)\b", m.group(3)):
            return f"{m.group(3)} ; {m.group(4)} ; "
        return f" {m.group(3)}\n"
    return HEREDOC.sub(repl, command)


def segments(command):
    """Simple commands of a shell line, as token lists, honouring quotes."""
    command = heredocs(command)
    try:
        lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        tokens = list(lex)
    except ValueError:  # unbalanced quotes: fall back to a plain split
        tokens = [t for t in re.split(r"\s+|([;&|()])", command) if t]
    seg = []
    for t in tokens + [";"]:
        if t in SEPARATORS or set(t) <= set(";&|()"):
            if seg:
                yield seg
            seg = []
        else:
            seg.append(t)


def git_calls(command, depth=0):
    """(repo, args) for every git invocation in a shell line: repo from `git -C` or an
    earlier `cd`, args after git's global options. Looks through `bash -c '...'`, env
    assignments and wrappers such as env, sudo, timeout and nohup."""
    cd = None
    for tokens in segments(command):
        i = 0
        while i < len(tokens):
            t = tokens[i]
            if re.match(r"^[A-Za-z_]\w*=", t):
                i += 1
            elif os.path.basename(t) in WRAPPERS:
                i += 1
                while i < len(tokens) and (tokens[i].startswith("-") or re.match(
                        r"^(\d+(\.\d+)?[smhd]?|[A-Za-z_]\w*=.*)$", tokens[i])):
                    # A flag may take a value (`sudo -u dev`, `timeout -s KILL`), but never
                    # swallow the command itself (`sudo -n git stash`).
                    takes = (tokens[i] in WRAPPER_ARG_FLAGS and i + 1 < len(tokens)
                             and os.path.basename(tokens[i + 1]) not in COMMAND_WORDS)
                    i += 2 if takes else 1
            else:
                break
        tokens = tokens[i:]
        if not tokens:
            continue
        head = os.path.basename(tokens[0])
        if head == "cd" and len(tokens) >= 2:
            cd = tokens[1]
        elif head == "eval" and depth < 3:
            yield from git_calls(" ".join(tokens[1:]), depth + 1)
        elif head in SHELLS and depth < 3:
            for j in range(1, len(tokens) - 1):
                if re.match(r"^-[a-z]*c$", tokens[j]):
                    yield from git_calls(tokens[j + 1], depth + 1)
                    break
        elif head == "git":
            rest, repo = tokens[1:], None
            while rest and rest[0].startswith("-"):
                if rest[0] == "-C" and len(rest) >= 2:
                    repo = rest[1] if repo is None or os.path.isabs(rest[1]) \
                        else os.path.join(repo, rest[1])
                    rest = rest[2:]
                elif rest[0] in GIT_ARG_OPTS and len(rest) >= 2:
                    rest = rest[2:]
                else:
                    rest = rest[1:]
            yield (repo or cd), rest
# --- end git_calls ---


def push_segments(command):
    """(repo, push args) for every `git push` in the line; repo from -C or an earlier cd."""
    for repo, rest in git_calls(command):
        if rest and rest[0] == "push":
            yield repo, rest[1:]


def parse_push(args):
    if any(a in ("--delete", "-d", "--tags", "--dry-run", "-n", "--mirror") for a in args):
        return None
    positional = [a for a in args if not a.startswith("-") and not re.match(r"^\d*[<>]", a)]
    refspecs = positional[1:]
    if not refspecs:
        return "HEAD", None
    spec = refspecs[-1].lstrip("+")
    if spec.startswith(":"):
        return None
    if ":" in spec:
        src, dst = spec.split(":", 1)
    else:
        src = dst = spec
    return src or "HEAD", dst.replace("refs/heads/", "")


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    if not re.search(r"\bgit\b.*\bpush\b", command, re.S):
        return 0
    cwd = payload.get("cwd") or os.getcwd()

    problems = []
    for repo_arg, args in push_segments(command):
        parsed = parse_push(args)
        if not parsed:
            continue
        src, dst = parsed
        repo = os.path.expanduser(repo_arg) if repo_arg else cwd
        if not os.path.isabs(repo):
            repo = os.path.join(cwd, repo)
        try:
            url = git(repo, "remote", "get-url", "origin").stdout.strip()
            match = os.environ.get("PULL_BEFORE_PUSH_REMOTE_MATCH", "")
            if not url or (match and match not in url):
                continue
            if dst is None:
                dst = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            if not dst or dst == "HEAD" or dst in BASE_BRANCHES or dst.startswith("release/"):
                continue
            if git(repo, "fetch", "-q", "origin", timeout=45).returncode != 0:
                continue
            base = "develop" if git(repo, "rev-parse", "-q", "--verify", "origin/develop").returncode == 0 else "main"
            sha = git(repo, "rev-parse", "-q", "--verify", f"{src}^{{commit}}").stdout.strip()
            if not sha:
                continue
            missing = []
            for ref in (f"origin/{dst}", f"origin/{base}"):
                if git(repo, "rev-parse", "-q", "--verify", ref).returncode != 0:
                    continue
                if git(repo, "merge-base", "--is-ancestor", ref, sha).returncode != 0:
                    n = git(repo, "rev-list", "--count", f"{sha}..{ref}").stdout.strip()
                    missing.append(f"{n} commit(s) from {ref}")
            if missing:
                refs = " ".join(f"origin/{r}" for r in (dst, base))
                problems.append(
                    f"- {repo}: pushing {src} -> {dst} lacks " + " and ".join(missing) + ".\n"
                    f"  Fix: git -C {repo} fetch origin && git -C {repo} merge {refs}"
                    " (merge, never rebase), resolve, re-run your checks, then push."
                )
        except (subprocess.TimeoutExpired, OSError):
            continue

    if problems:
        sys.stderr.write(
            "Blocked by the pull-before-push hook: pull right before a push, and only then.\n"
            + "\n".join(problems)
            + "\nThe check runs before the whole command: if this same command commits a merge first,"
            " commit in one call and push in the next.\n"
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
