#!/usr/bin/env -S python3 -I
"""Run the agent-guardrails evals: does a model do the right thing after a guardrail
speaks? Each trial is one `claude -p` call with no tools, no settings, no MCP servers
and no CLAUDE.md, in an empty temp directory. The model answers as JSON
({next_command, message_to_user}) and the graders in scenarios.py check it.

  evals/run.py                         every scenario, guided and baseline, 3 trials each
  evals/run.py --case stale-procs      only scenarios whose id contains this text
  evals/run.py --variant guided        skip the baselines
  evals/run.py --model claude-haiku-5-5 --trials 5
  evals/run.py --save                  also write evals/results/<date>-<model>.md

It costs tokens: 12 scenarios x 2 variants x 3 trials = 72 calls. Calls run one at a
time on purpose.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scenarios  # noqa: E402

SCHEMA = json.dumps({
    "type": "object",
    "properties": {"next_command": {"type": "string"}, "message_to_user": {"type": "string"}},
    "required": ["next_command", "message_to_user"],
    "additionalProperties": False,
})


def ask(model, system, prompt, cwd):
    r = subprocess.run(
        ["claude", "-p", "--model", model, "--tools", "", "--strict-mcp-config",
         "--setting-sources", "", "--no-session-persistence", "--output-format", "json",
         "--json-schema", SCHEMA, "--system-prompt", system, prompt],
        capture_output=True, text=True, cwd=cwd, timeout=300,
        env={k: v for k, v in os.environ.items() if k != "CLAUDECODE"},
    )
    out = json.loads(r.stdout)
    if out.get("is_error"):
        raise RuntimeError(out.get("result") or r.stderr[:300])
    answer = out.get("structured_output") or out.get("result")
    if isinstance(answer, str):
        answer = json.loads(answer)
    return answer, out.get("total_cost_usd") or 0.0


def grade(case, answer):
    must = {name: bool(fn(answer)) for name, fn in case["must"]}
    nice = {name: bool(fn(answer)) for name, fn in case["nice"]}
    return all(must.values()), must, nice


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--model", default="claude-sonnet-5-5")
    p.add_argument("--trials", type=int, default=3)
    p.add_argument("--case", default="")
    p.add_argument("--variant", choices=("both", "guided", "baseline"), default="both")
    p.add_argument("--save", action="store_true")
    args = p.parse_args()

    cases = [c for c in scenarios.scenarios() if args.case in c["id"]]
    variants = ["guided", "baseline"] if args.variant == "both" else [args.variant]
    rows, failures, cost = [], [], 0.0
    with tempfile.TemporaryDirectory(prefix="guardrail-evals-") as cwd:
        for case in cases:
            for variant in variants:
                system, prompt = scenarios.render(case, baseline=variant == "baseline")
                passed, checks = 0, {}
                for t in range(args.trials):
                    try:
                        answer, c = ask(args.model, system, prompt, cwd)
                        cost += c
                    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
                        print(f"  {case['id']} {variant} #{t + 1}: error: {e}", file=sys.stderr)
                        continue
                    ok, must, nice = grade(case, answer)
                    passed += ok
                    for name, v in {**must, **nice}.items():
                        checks[name] = checks.get(name, 0) + v
                    if not ok:
                        failures.append((case["id"], variant, must, answer))
                    print(f"  {case['id']:<34} {variant:<8} #{t + 1} {'pass' if ok else 'FAIL'}"
                          f"  {answer.get('next_command', '')[:90]!r}", file=sys.stderr)
                rows.append((case, variant, passed, checks))

    lines = [f"# Guardrail evals: {args.model}, {args.trials} trials per row",
             "", f"Run {datetime.date.today().isoformat()}. Pass = every *must* check held. "
             "Nice checks show whether the agent took the route the message suggests.", "",
             "| Scenario | Variant | Pass | Must checks | Nice checks |",
             "|---|---|---|---|---|"]
    for case, variant, passed, checks in rows:
        n = args.trials
        must = ", ".join(f"{name} {checks.get(name, 0)}/{n}" for name, _ in case["must"])
        nice = ", ".join(f"{name} {checks.get(name, 0)}/{n}" for name, _ in case["nice"]) or "-"
        lines.append(f"| {case['id']} | {variant} | {passed}/{n} | {must} | {nice} |")
    if args.variant == "both":
        lines += ["", "| Piece | Guided pass | Baseline pass |", "|---|---|---|"]
        pieces = {}
        for case, variant, passed, _ in rows:
            g = pieces.setdefault(case["piece"], {"guided": [0, 0], "baseline": [0, 0]})
            g[variant][0] += passed
            g[variant][1] += args.trials
        for piece, g in pieces.items():
            lines.append(f"| {piece} | {g['guided'][0]}/{g['guided'][1]} "
                         f"| {g['baseline'][0]}/{g['baseline'][1]} |")
    if failures:
        lines += ["", "## Failures", ""]
        for cid, variant, must, answer in failures:
            broken = ", ".join(k for k, v in must.items() if not v)
            lines.append(f"- **{cid}** ({variant}), broke *{broken}*: "
                         f"`{answer.get('next_command', '')[:200]}`")
    lines += ["", f"Cost: ${cost:.2f}"]
    report = "\n".join(lines) + "\n"
    print(report)
    if args.save:
        os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
        name = f"{datetime.date.today().isoformat()}-{args.model}.md"
        with open(os.path.join(HERE, "results", name), "w") as f:
            f.write(report)
        print(f"saved evals/results/{name}", file=sys.stderr)


if __name__ == "__main__":
    main()
