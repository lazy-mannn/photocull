#!/usr/bin/env bash
# Build a photocull.app bundle and a .dmg for macOS.
#
# UNVERIFIED. This recipe has never been run — photocull is developed on
# Linux and there is no Mac here to test it on. It is written from the
# documented behaviour of the tools involved, so treat every step as a
# starting point rather than a known-good build, and please report what it
# actually did.
#
# WHAT THIS DOWNLOADS, so you can decide before running it:
#   * pyinstaller   from PyPI
#   * every runtime wheel  from PyPI
# Nothing else. exiftool is NOT bundled: install it with `brew install
# exiftool`. The app runs without it and says so in the metadata panel.
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="${BUILD_DIR:-$project_root/build/macos}"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "This script builds a macOS bundle and must be run on macOS." >&2
  exit 1
fi

rm -rf "$work"
mkdir -p "$work"
cd "$project_root"

echo "==> creating a build virtualenv"
python3 -m venv "$work/venv"
# shellcheck disable=SC1091
source "$work/venv/bin/activate"
pip install --quiet --upgrade pip
pip install --quiet . pyinstaller

echo "==> locating the bundled face models"
# They live inside the installed package and must be copied into the
# bundle, or eye detection silently finds nothing.
models="$(python -c 'import photocull, pathlib; print(pathlib.Path(photocull.__file__).parent / "models")')"
echo "    $models"

echo "==> building photocull.app"
pyinstaller \
  --name photocull \
  --windowed \
  --noconfirm \
  --distpath "$work/dist" \
  --workpath "$work/build" \
  --specpath "$work" \
  --add-data "$models:photocull/models" \
  --osx-bundle-identifier org.photocull.photocull \
  --hidden-import rawpy \
  --hidden-import mediapipe \
  --collect-all PySide6 \
  --collect-all mediapipe \
  "$project_root/packaging/macos-entry.py"

app="$work/dist/photocull.app"
[[ -d "$app" ]] || { echo "PyInstaller produced no .app — see its output above" >&2; exit 1; }

echo "==> packing a disk image"
hdiutil create -volname photocull -srcfolder "$app" -ov -format UDZO \
  "$work/photocull.dmg"

echo
echo "built: $work/photocull.dmg"
cat <<'NOTES'

Known rough edges, in the order they are likely to bite:

  * The bundle is unsigned and unnotarised. macOS will refuse to open it on
    first run: right-click the app and choose Open, or clear the quarantine
    flag with `xattr -dr com.apple.quarantine photocull.app`. Signing needs
    an Apple Developer account and is a decision for whoever distributes it.
  * Apple silicon vs Intel: this builds only for the architecture it runs
    on. A universal build needs universal2 wheels for rawpy and mediapipe,
    which are not always published.
  * If eye detection finds nothing, check the models actually landed:
    `ls photocull.app/Contents/Resources/photocull/models`
  * exiftool is not bundled. `brew install exiftool` for the metadata panel.
NOTES
