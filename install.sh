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

if ! git fetch --quiet --tags; then
    echo "install.sh: could not fetch the release tags. Check the network, then run it again." >&2
    exit 1
fi
tag="${1:-$(git tag --list 'v[0-9]*' --sort=-v:refname | head -n 1)}"
if [ -z "$tag" ] || ! git rev-parse --quiet --verify "refs/tags/$tag^{commit}" >/dev/null; then
    echo "install.sh: no release tag ${tag:-found}. 'git tag --list' shows the releases." >&2
    exit 1
fi

# uv tool install ignores uv.lock; the release's constraints.txt holds the lock's pins.
constraints="$(mktemp "${TMPDIR:-/tmp}/voice-constraints.XXXXXX")"
trap 'rm -f "$constraints"' EXIT
if ! git show "$tag:constraints.txt" >"$constraints" 2>/dev/null; then
    echo "install.sh: $tag has no constraints.txt, so its versions cannot be pinned. Releases from v0.4.0 on have one." >&2
    exit 1
fi
echo "Installing voice $tag" >&2
uv tool install --reinstall "git+file://$clone@$tag" -c "$constraints"

bin="$(uv tool dir --bin)"
case ":$PATH:" in
    *":$bin:"*) ;;
    *) echo "Note: $bin is not on your PATH yet. Run 'uv tool update-shell', then open a new terminal." >&2 ;;
esac
"$bin/voice" setup
