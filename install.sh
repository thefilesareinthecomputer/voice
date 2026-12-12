#!/bin/sh
# Install a voice release from this clone, pinned to the package versions its tests ran against
# (the release's constraints.txt), then run the guided setup. The checkout and any work in it stay
# as they are: the install is built from the release tag, not from the folder.
#   ./install.sh           install the newest release; run it again to update
#   ./install.sh v0.4.0    install that release; an older tag rolls back
set -eu
CDPATH= cd -- "$(dirname -- "$0")"
clone="$(pwd -P)"

if [ "$(uname -s)-$(uname -m)" != "Darwin-arm64" ]; then
    echo "voice needs a Mac with Apple Silicon (M1 or newer)." >&2
    exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
    echo "voice needs uv. Install it with: brew install uv" >&2
    exit 1
fi
if [ "$#" -gt 1 ]; then
    echo "usage: ./install.sh [vX.Y.Z]" >&2
    exit 2
fi

if ! top="$(git rev-parse --show-toplevel)"; then
    echo "install.sh: git could not read $clone (git's message is above)." >&2
    exit 1
fi
if [ "$(cd "$top" && pwd -P)" != "$clone" ]; then
    echo "install.sh: $clone is not a git clone of voice. Clone it with: git clone https://github.com/thefilesareinthecomputer/voice.git" >&2
    exit 1
fi
# Listed out rather than as ranges, which some locales widen to accented letters.
case "$clone" in
    *[!abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-]*)
        echo "install.sh: the clone's path ($clone) has a space or other character a git URL can't hold. Move it to a plain path, such as ~/voice." >&2
        exit 1 ;;
esac
if ! git fetch --quiet --tags; then
    echo "install.sh: could not fetch the release tags (git's message is above). Fix that, then run it again." >&2
    exit 1
fi
tag="${1:-$(git tag --list 'v[0-9]*' --sort=-v:refname | head -n 1)}"
# The tag's commit, resolved once: a tag that moves later, or a name with URL characters, can't change what installs.
# show-ref takes the exact name only, so revision syntax (v0.3.0~1) can't pick an untagged commit.
if [ -z "$tag" ] || ! git show-ref --verify --quiet "refs/tags/$tag" \
    || ! commit="$(git rev-parse --quiet --verify "refs/tags/$tag^{commit}")"; then
    echo "install.sh: no release tag ${tag:-found}. 'git tag --list' shows the releases." >&2
    exit 1
fi

# uv tool install ignores uv.lock; the release's constraints.txt holds the lock's pins.
if ! git cat-file -e "$commit:constraints.txt" 2>/dev/null; then
    echo "install.sh: $tag has no constraints.txt, so its versions cannot be pinned. Releases before v0.4.0 can't be installed this way." >&2
    exit 1
fi
constraints="$(mktemp "${TMPDIR:-/tmp}/voice-constraints.XXXXXX")"
trap 'rm -f "$constraints"' EXIT
git show "$commit:constraints.txt" >"$constraints"
echo "Installing voice $tag" >&2
uv tool install --reinstall "git+file://$clone@$commit" -c "$constraints"

bin="$(uv tool dir --bin)"
case ":$PATH:" in
    *":$bin:"*) ;;
    *) echo "Note: $bin is not on your PATH yet. Run 'uv tool update-shell', then open a new terminal." >&2 ;;
esac
"$bin/voice" setup
