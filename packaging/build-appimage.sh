#!/usr/bin/env bash
# Build a self-contained photocull AppImage for x86_64 Linux.
#
# WHAT THIS DOWNLOADS, so you can decide before running it:
#   * python-appimage        from PyPI
#   * appimagetool-x86_64    from the AppImage project's own GitHub releases
#   * every runtime wheel    from PyPI
# Nothing else. If you would rather not fetch appimagetool, install it from
# your distro instead and the script will use that copy.
#
# UNVERIFIED: this recipe has not been run to completion here. Qt apps need
# their platform plugins and X/Wayland libraries inside the bundle, which is
# the part most likely to need adjusting on first run — see the notes at the
# bottom.
set -euo pipefail

APPIMAGETOOL_VERSION="${APPIMAGETOOL_VERSION:-continuous}"
PYTHON_VERSION="${PYTHON_VERSION:-3.12}"
project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="${BUILD_DIR:-$project_root/build/appimage}"
appdir="$work/photocull.AppDir"

rm -rf "$appdir"
mkdir -p "$work"

echo "==> building the wheel"
python -m build --wheel --outdir "$work/dist" "$project_root"

echo "==> creating a python base AppDir (python-appimage)"
python -m pip install --quiet --upgrade python-appimage
# It writes the image into the working directory and takes no destination
# flag — that argument existed in an older release and was removed. Build
# from inside $work so the output lands there.
( cd "$work" && python -m python_appimage build app \
    --python-version "$PYTHON_VERSION" \
    --name photocull \
    "$project_root/packaging/appimage-app" )

# python-appimage's layouts move between releases; extract whichever base
# AppImage it produced rather than guessing at the directory it used.
base_image="$(find "$work" -maxdepth 2 -name '*.AppImage' -print -quit)"
if [[ -z "$base_image" ]]; then
  echo "python-appimage produced no base image — see its own output above" >&2
  exit 1
fi
( cd "$work" && "$base_image" --appimage-extract >/dev/null )
mv "$work/squashfs-root" "$appdir"

echo "==> installing photocull into the AppDir"
# The real interpreter is under opt/. usr/bin/python3 is a shell wrapper
# that re-execs it, so running *that* with -m pip hands the shell script to
# Python and fails with a SyntaxError on its first `if`.
appdir_python="$(echo "$appdir"/opt/python*/bin/python?.*)"
[ -x "$appdir_python" ] || {
  echo "no interpreter found under $appdir/opt" >&2; exit 1; }
"$appdir_python" -m pip install --quiet "$work"/dist/photocull-*.whl

echo "==> adding desktop entry and icon"
install -Dm644 "$project_root/packaging/photocull.desktop" \
  "$appdir/photocull.desktop"
# appimagetool refuses to pack without the icon the desktop file names, so
# it is a committed file rather than something generated at build time.
install -Dm644 "$project_root/packaging/photocull.png" "$appdir/photocull.png"
install -Dm644 "$project_root/packaging/photocull.png" \
  "$appdir/usr/share/icons/hicolor/256x256/apps/photocull.png"
ln -sf photocull.png "$appdir/.DirIcon"

cat > "$appdir/AppRun" <<'APPRUN'
#!/bin/sh
here="$(dirname "$(readlink -f "$0")")"
export PATH="$here/usr/bin:$PATH"
export LD_LIBRARY_PATH="$here/usr/lib:${LD_LIBRARY_PATH:-}"
# Qt inside an AppImage cannot find its platform plugins without this.
export QT_PLUGIN_PATH="$(echo "$here"/opt/python*/lib/python*/site-packages/PySide6/Qt/plugins)"
exec "$here"/opt/python*/bin/python?.* -m photocull.main "$@"
APPRUN
chmod +x "$appdir/AppRun"

echo "==> packing"
if command -v appimagetool >/dev/null; then
  tool=appimagetool
else
  tool="$work/appimagetool"
  if [ ! -x "$tool" ]; then
    curl -L -o "$tool" \
      "https://github.com/AppImage/appimagetool/releases/download/${APPIMAGETOOL_VERSION}/appimagetool-x86_64.AppImage"
    chmod +x "$tool"
  fi
fi
# --appimage-extract-and-run avoids needing FUSE, which plenty of systems
# (containers especially) do not have.
if [ "$tool" != "appimagetool" ]; then
  ARCH=x86_64 "$tool" --appimage-extract-and-run "$appdir" "$work/photocull-x86_64.AppImage"
else
  ARCH=x86_64 "$tool" "$appdir" "$work/photocull-x86_64.AppImage"
fi

echo
echo "built: $work/photocull-x86_64.AppImage"
echo
echo "If it starts but shows no window, the usual causes are:"
echo "  * missing Qt platform plugin — run with QT_DEBUG_PLUGINS=1 to see"
echo "  * missing system libxcb/libwayland — bundle them into usr/lib"
echo "  * exiftool is NOT bundled; the app runs without it and the metadata"
echo "    panel shows an install prompt, which is deliberate"
