# Contributing

Issues and pull requests are welcome: bug reports, ideas, questions, and fixes.

- For anything bigger than a small fix, open an issue first so we can agree on the approach before you spend time on it.
- Keep pull requests focused on one change, and match the existing style.
- Security problems go through [SECURITY.md](SECURITY.md), not public issues.

## Checks

No build step. Before opening a PR, run what you changed on Linux and say in the PR what you ran. For Python and shell files:

```bash
python3 -m py_compile path/to/file.py
bash -n path/to/script.sh
```

## License

By contributing, you agree that your contributions are licensed under the project's [MIT License](LICENSE).
