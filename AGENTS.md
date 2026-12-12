# AGENT INSTRUCTIONS

This repo is `voice`: local speech-to-text and text-to-speech on Apple Silicon, with a hands-free spoken loop for Claude Code (`voice chat`). `README.md` says how to use it, `CONTRIBUTING.md` holds the design rules and what every change needs, and `CHANGELOG.md` lists changes under Unreleased. Read those rather than restating them here.

If present, `tasks/todo.md` (where things stand) and `tasks/plan.md` (the active work) come first. Both are local and gitignored.

## Working here

- Run the tests with `uv run python -m unittest discover -s tests` and lint with `uv run ruff check`.
- The `voice` command on PATH is an installed release; it never runs this clone's working tree. Run changes with `uv run voice` in the clone ("Running your changes" in `CONTRIBUTING.md`), and give update steps from "Updating" in `README.md`. An older install may still be editable: `grep editable "$(uv tool dir)/voice/uv-receipt.toml"` prints a line only then.
- Keep every change backward compatible. Before adding a mechanism, check that it neither duplicates nor contradicts one already there, for example the start-sound handling and the noise floor in `listen.record`.
- Work on `develop`. `main` is protected on GitHub: it changes only through a pull request from `develop` that passes CI and that the user merges. Never commit or push to `main` directly. "Releases" in `CONTRIBUTING.md` has the steps.
