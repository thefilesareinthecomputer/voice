# Contributing to voice

## Before you start

For anything bigger than a small fix, open an issue first and agree on the change before you build it.

## Setting up

You need an Apple Silicon Mac, Python 3.12 and [uv](https://docs.astral.sh/uv/) 0.13. The repo locks and builds with one uv version: CI pins 0.13.13, and `[tool.uv] required-version` in `pyproject.toml` makes any uv outside 0.13 refuse to write the lock. Installing `voice` works with any recent uv.

```bash
git clone https://github.com/thefilesareinthecomputer/voice.git && cd voice
uv sync
uv run python -m unittest discover -s tests
uv run ruff check
```

## Running your changes

Run the working tree with `uv run voice` in the clone. The `voice` command on your PATH stays on its release (see Install in the README), so your edits never reach it:

```bash
uv run voice speak "testing"
uv run voice chat
```

`uv run voice chat` runs this folder's code throughout: the hooks it gives the agent call the clone's own Python. The background speaker is shared, though. One started by the released `voice` keeps serving `uv run voice speak` until you run `uv run voice speak --release`.

**After you change code.** The next `uv run voice` command runs the new code. A running `voice chat` and the background speaker keep the old code, so quit `voice chat` and start it again (`voice chat --continue` resumes the conversation), and run `uv run voice speak --release`.

**If a pull changed `REVISIONS`** in `src/voice/models.py`, run `uv run voice setup` to download the new models.

**A test build** of `develop`, to try it as an installed tool before a release, needs a clean tree, untracked files included:

```bash
test -z "$(git status --porcelain)" && uv tool install --reinstall . -c constraints.txt
```

`voice --version` then shows the `.devN` version. Go back to the release with `./install.sh`.

Don't install with `-e`: an editable install follows every edit and branch switch, so the `voice` your shortcuts and agents run changes under them.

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

Dependabot updates `uv.lock` but not `constraints.txt`. After merging its uv updates, regenerate `constraints.txt` on `develop` and commit it:

```bash
uv export --format requirements-txt --no-hashes --no-dev --no-emit-project --all-extras --no-header --quiet -o constraints.txt
```

`constraints.txt` holds the lock's run-time pins for installs, because `uv tool install` ignores `uv.lock`. `--no-hashes`, because `uv tool install -c` doesn't check hashes in a constraints file. `--no-dev`, so a dev-tool update doesn't make it stale.

`main` holds releases only, and every merge into `main` is a release. GitHub enforces this for everyone, admins included:

- `main` changes only through a pull request, merged with a merge commit.
- The `test`, `audit` and `version` CI checks must pass first, and CodeQL must report no high or critical
  security alert and no error-level alert.
- `main` can't be force-pushed or deleted. Neither can `develop`.

CI also holds the version to these rules:

- **On `develop`, the version is a dev release.** For example `0.4.2.dev1`, the patch after the last release, so a build from `develop` never reports a release's version. The `dev-version` job refuses a pull request into `develop` without `.dev`.
- **A pull request into `main` carries a final version higher than `main`'s, and a current `constraints.txt`.** The `version` job checks both.

To release:

1. The maintainer decides whether the release is a patch, minor or major release. On `develop`, set it: `uv version --bump stable` for a patch (`0.4.2.dev1` -> `0.4.2`), `uv version --bump minor` for a minor (-> `0.5.0`), or `uv version --bump major` for a major (-> `1.0.0`). Don't use `--bump patch` here: on a dev version it skips ahead (-> `0.4.3`).
2. In `CHANGELOG.md`, rename `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`, and add an empty `[Unreleased]` above it.
3. In the README, change the version in the GitHub install command and in "Installing by hand" to the new tag.
4. Commit as `Release vX.Y.Z`, push `develop`, and open a pull request from `develop` to `main` titled `Release: vX.Y.Z <summary>`. Record the manual checks in it (see "Tested" above).
5. Once CI passes, the maintainer merges it. GitHub allows only a merge commit, and its subject is the pull request's title.
6. After the tests pass on `main`, CI tags `vX.Y.Z` and publishes the GitHub release.
7. Fast-forward `develop` to `main`, then move it to the next patch's dev version (`0.4.1` -> `0.4.2.dev1`). This presumes nothing about the next release's size; step 1 sets that.

```bash
git switch develop
git fetch origin
git merge --ff-only origin/main
uv version --bump patch --bump dev
git commit -am "Start vX.Y.Z+1.dev1"
git push origin develop
```

An urgent fix takes the same route. Revert or finish unready work on `develop`, fix it there, and release at once.

Versions follow [Semantic Versioning](https://semver.org/).

## Design rules

- One process per call: a command loads its model, does one job and releases it before it exits. A model stays resident only in a mode the user turned on and can turn off: the background speaker (`voice speak --warm` and `--release`) and the `voice chat` loop.
- Check free memory before every model load with `models.check_pressure(force, repo)`, and never load a real model in a test. A test that fakes the pressure level fakes the free memory too (`VOICE_MEMORY_AVAILABLE_MB`, or `available_bytes` patched), so this Mac's real memory never decides it.
- No network at run time. Only `voice setup` downloads, and every other command loads models from the local cache.
- No model weights, audio or other large files in the repository.
- The `voice chat` loop is the same for every agent. What differs per agent, such as how it is started and how its hooks report, lives in `src/voice/harness.py`. A custom agent speaks `docs/harness-contract.md` and needs no code here.
