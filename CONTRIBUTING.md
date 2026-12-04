# Contributing to voice

## Before you start

For anything bigger than a small fix, open an issue first and agree on the change before you build it.

## Setting up

You need an Apple Silicon Mac, Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/thefilesareinthecomputer/voice.git && cd voice
uv sync
uv run python -m unittest discover -s tests
uv run ruff check
```

## Running your changes

Install `voice` editable from the clone once, pinned to the lock as in the README. The `voice` command on your PATH then runs the code in this folder:

```bash
uv export --frozen --no-dev --no-emit-project --output-file requirements.txt
uv tool install --editable --constraints requirements.txt .
voice setup
```

Don't run `./install.sh` in a development clone. It installs a copy over the editable install, and your edits stop reaching `voice` until you run the editable install again. To see which one you have, run `grep editable "$(uv tool dir)/voice/uv-receipt.toml"`; it prints a line only for an editable install.

**After you change code.** The next `voice` command you start runs the new code. A running `voice chat` and the background speaker keep the old code, so quit `voice chat` and start it again (`voice chat --continue` resumes the conversation), and run `voice speak --release`.

**After you pull.** Run:

```bash
git pull
uv export --frozen --no-dev --no-emit-project --output-file requirements.txt
uv tool install --editable --constraints requirements.txt .
```

Code changes reach `voice` without the last two commands. They pick up new package versions from `uv.lock` and the version `voice --version` prints. They are safe to run when nothing changed. `uv run` updates the clone's own environment for the tests by itself.

If the pull changed `REVISIONS` in `src/voice/models.py`, run `voice setup` to download the new models. Then restart `voice chat` and the speaker as above.

## What every change needs

- A test that fails without the change. The tests fake the models, microphone and speaker, so they run without a download or an audio device; keep it that way.
- The tests and `uv run ruff check` passing.
- An entry in `CHANGELOG.md` under Unreleased.
- The README updated wherever behavior changes.

## Branches and releases

Work happens on `develop`, and pull requests from other branches target `develop`.

Dependabot updates are tested and staged on `develop`:

- Version updates open against `develop`, and each goes in once its CI passes.
- Merged updates ride up to `main` with the next release.
  Only tested ones go: an update that isn't tested yet waits for a later release.
- A blocking update goes first, without waiting for other work.
  That means a security fix, or a fix for broken CI or a broken build.
  Merge it on `develop` and open a release pull request right away.
- Dependabot opens every update, security fixes included, against `develop`, the default branch.
  Each waits at least 7 days after its release before Dependabot proposes it, except a security fix.
- With updates waiting on `develop`, release at least once a month.
  Give each update that ships a line in that release's CHANGELOG section.

"Tested" means the code that uses the dependency ran:

- For GitHub Actions and the build tools (`setup-uv`, `uv_build`, `ruff`), passing CI is the test.
- The tests fake the speech models, the microphone and the speaker. So for
  `mlx`, `mlx-audio`, `misaki`, `sounddevice`, spaCy and their pinned support libraries,
  passing CI is not enough. Before the release, run `voice speak`, `voice listen` and
  `voice chat` for real, and say so in the release pull request.

`main` holds releases only. GitHub enforces this for everyone, admins included:

- `main` changes only through a pull request.
- The `test` and `audit` CI checks must pass first, and CodeQL must report no high or critical
  security alert and no error-level alert.
- `main` can't be force-pushed or deleted. Neither can `develop`.

To release version `X.Y.Z`:

1. On `develop`, set `version = "X.Y.Z"` in `pyproject.toml` and run `uv lock`.
2. In `CHANGELOG.md`, rename `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`, and add an empty `[Unreleased]` above it.
3. Commit as `Release vX.Y.Z`, push `develop`, and open a pull request from `develop` to `main` with the same title.
4. Once CI passes, the maintainer merges it with a merge commit.
5. Tag the merge commit on `main` and push the tag:

```bash
git fetch origin
git tag -a vX.Y.Z -m "voice vX.Y.Z" origin/main
git push origin vX.Y.Z
```

6. Fast-forward `develop` to `main`, so `develop` holds the merge commit and the tag:

```bash
git switch develop
git merge --ff-only origin/main
git push origin develop
```

Versions follow [Semantic Versioning](https://semver.org/).

## Design rules

- One process per call: a command loads its model, does one job and releases it before it exits. A model stays resident only in a mode the user turned on and can turn off: the background speaker (`voice speak --warm` and `--release`) and the `voice chat` loop.
- Check free memory before every model load with `models.check_pressure(force, repo)`, and never load a real model in a test. A test that fakes the pressure level fakes the free memory too (`VOICE_MEMORY_AVAILABLE_MB`, or `available_bytes` patched), so this Mac's real memory never decides it.
- No network at run time. Only `voice setup` downloads, and every other command loads models from the local cache.
- No model weights, audio or other large files in the repository.
- The `voice chat` loop is the same for every agent. What differs per agent, such as how it is started and how its hooks report, lives in `src/voice/harness.py`. A custom agent speaks `docs/harness-contract.md` and needs no code here.
