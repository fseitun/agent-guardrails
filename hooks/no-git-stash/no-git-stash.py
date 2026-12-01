#!/usr/bin/env python3
"""PreToolUse(Bash) guard: agents never run `git stash`.

The stash stack belongs to the repository, not to the worktree, so a `git stash` in one
worktree is visible to (and can be popped by) every other session working on that repo.
Parallel subagents ran it 80 times in two days to compare `tsc` output with and without
their edits, although the project's CLAUDE.md forbade it: the written rule alone did not hold.

Read-only forms (`stash list`, `stash show`) pass. Everything else is blocked with what to do
instead. Fails open (exit 0) on anything it cannot parse. Exit 2 blocks the call and hands
stderr to Claude.
"""
import json
import os
import re
import shlex
import sys

READ_ONLY = {"list", "show"}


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


def stash_calls(command):
    """The git stash calls that change the stash (everything but list and show)."""
    for _repo, rest in git_calls(command):
        if rest and rest[0] == "stash":
            sub = next((a for a in rest[1:] if not a.startswith("-")), "push")
            if sub not in READ_ONLY:
                yield " ".join(["git", *rest])


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    if "stash" not in command:
        return 0
    hits = list(stash_calls(command))
    if not hits:
        return 0
    sys.stderr.write(
        "Blocked by the no-git-stash hook: the stash stack is shared by every worktree of the repo, so a stash"
        " here can be popped by another session.\n"
        + "".join(f"- {h[:160]}\n" for h in hits[:3])
        + "Instead: to compare with the base, read it from git (`git diff origin/<base> -- <path>`,"
        " `git show origin/<base>:<path>`) or check the base out in a second worktree"
        " (`git worktree add --detach /tmp/wt-base origin/<base>`) and run the"
        " command there. To set work aside, commit it on the branch (`git commit -m wip`).\n"
    )
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - a broken guard must never block a session
        sys.exit(0)
