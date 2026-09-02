# Packaging photocull

Five routes, and this file is honest about how tested each one is.

| Route | Status |
|---|---|
| venv + PyPI wheels | **Works.** This is how it is developed and run. |
| Wheel (`python -m build --wheel`) | **Works.** Builds, installs, and the face models land inside it. |
| AUR package (`PKGBUILD`) | **Builds.** `makepkg` produces a correct package; see the caveat below. |
| AppImage (`build-appimage.sh`) | **Builds and runs.** 423MB, self-contained, models included. |
| macOS (`build-macos.sh`) | Recipe written, **never run at all** — there is no Mac here. |

### What "builds and runs" means for the AppImage

`./packaging/build-appimage.sh` was run here to completion and produced a
423MB `photocull-x86_64.AppImage`. Extracted and exercised, it:

- carries both face models inside it and resolves them with no network,
- opens the start screen with its folder chooser,
- pairs, decodes, measures and scores frames, and builds the face detector.

It is large because PySide6 and mediapipe are large; that is the price of a
single file that needs nothing installed.

**Still unverified:** running it on a machine other than this one, which is
the entire point of an AppImage. Older glibc, Wayland versus X11 and
missing system libxcb are the usual first failures. If it starts but shows
no window, run it with `QT_DEBUG_PLUGINS=1`.

Three bugs were fixed getting it to build, all recorded in the script:
`python-appimage` no longer takes `--destination`; `usr/bin/python3` is a
shell wrapper rather than the interpreter, so `-m pip` must use the one
under `opt/`; and `appimagetool` refuses to pack unless the desktop entry
names an icon that exists.

### What "builds" means for the AUR package

`makepkg` was run here against a tarball made from the repository with
`git archive`, using `--nodeps` because the AUR dependencies
(`python-rawpy`, `python-imagehash`, `python-mediapipe`) are not installed
on the development machine. It produced a correct `photocull-0.1.0-1-any.pkg.tar.zst`
containing both face models, the licence, the desktop entry, both launcher
scripts and the docs.

**What is still unverified:** that those three AUR dependencies resolve and
build, and that the package runs once installed. `python-mediapipe` in
particular has never been checked to exist. Do that before publishing.

Once a release tarball exists on the forge, restore the real `source=()`
line — the local test replaced it.

## What ships inside the package

Both face models are bundled — `face_landmarker.task` (3.6MB) and
`face_detection_yunet.onnx` (228KB), under `src/photocull/models/`. They
are declared as package data in `pyproject.toml`, so they land in the wheel
and in anything built from it.

This is deliberate: **photocull makes no network requests at all.** Eye
detection works on a machine that has never been online.

Their licences travel with them:

| Model | Source | Licence |
|---|---|---|
| `face_detection_yunet.onnx` | [OpenCV Zoo](https://github.com/opencv/opencv_zoo) | MIT |
| `face_landmarker.task` | Google MediaPipe | Google's model terms; not restated on the docs page |

The YuNet licence is unambiguous and permits redistribution with the
licence notice. **The MediaPipe model's redistribution terms could not be
confirmed** from Google's published documentation — it is bundled on the
maintainer's decision, and anyone redistributing photocull commercially or
in a distro package should satisfy themselves about it independently. The
code still has a download fallback, so removing the file from
`src/photocull/models/` degrades to fetching it on first use rather than
breaking.

`exiftool` is never bundled by any route. The app runs without it and the
metadata panel shows an install prompt, which is deliberate.

## venv (any distro, Mac)

See the README. `libraw` is not needed as a system package — the `rawpy`
wheel bundles it.

## Arch: AUR package

`PKGBUILD` here uses the distro's Qt and OpenCV rather than the PyPI
wheels, which is what an AUR package is expected to do. Three dependencies
are not in the official repos and come from the AUR:

| Package | Where | Note |
|---|---|---|
| `python-rawpy` | AUR | Depends on the system `libraw`, unlike the PyPI wheel which bundles its own |
| `python-imagehash` | AUR | Pulls `python-pywavelets` and `python-scipy` |
| `python-mediapipe` | AUR | **Unchecked.** Named in `depends` but never resolved here — confirm it exists and builds before publishing, and drop it to `optdepends` if it does not |

`mediapipe` is a hard dependency of the project rather than an extra: eye
detection is off by default and switched on in settings, but "install
another package first" is not a setting. On the PyPI route it comes with
`pip install`. On Arch it is the one dependency in the list that has not
been resolved here, which is why it is flagged above.

Two consequences worth knowing before building:

* It pulls `opencv-contrib-python` on the PyPI route, so a venv ends up
  with two OpenCV distributions. They coexist — that is the developed and
  run configuration. The PKGBUILD uses the distro's `python-opencv`
  instead, which is a different arrangement and has not been exercised.
* It is large. The AppImage grows by roughly the size of mediapipe plus a
  second OpenCV, so expect a bundle in the hundreds of megabytes rather
  than tens.

The **two** face models are **not** bundled by any route. Eye detection
needs both: a ~3.7MB MediaPipe landmarker from Google's CDN scores the
eyes, and a 228KB YuNet detector from the OpenCV model zoo finds the faces
in the first place. Both download the first time eye detection is used and
live in the config directory; the app works without either and says so.
Bundling them together is ~3.9MB and would remove the only network requests
the app makes — the obvious next step if that matters.

Note the YuNet URL points at `main` of the `opencv_zoo` repository rather
than a release tag, because that repository does not publish the models as
release assets. If it moves, eye detection degrades to no eye score rather
than failing, but it is worth a check before publishing.

`FaceDetectorYN` lives in OpenCV's DNN module, which the *headless* wheel
still ships — headless drops the GUI, not the networks — so
`opencv-python-headless` is enough. It has been there since OpenCV 4.5.4,
comfortably below the `>=4.9` floor in `pyproject.toml`.

Everything else — `pyside6`, `python-numpy`, `python-opencv`,
`python-pillow`, `python-psutil`, `perl-image-exiftool` — is in `extra`.

To build:

```bash
cd packaging
makepkg -si          # an AUR helper resolves the three AUR dependencies
```

`makepkg` alone will stop on the AUR dependencies; build those first or
use `paru`/`yay`.

The `source=` line points at a release tarball that does not exist yet.
For a local build, either publish a tag or replace `source=()` with a
local path and re-run `updpkgsums`.

## Other Linux: AppImage

```bash
./packaging/build-appimage.sh
```

Read the header first — it lists exactly what the script downloads. The
Qt-plugins step is the part most likely to need adjusting on a first run;
`QT_DEBUG_PLUGINS=1` is the tool for that.

`exiftool` is deliberately **not** bundled. The app browses fine without
it and the metadata panel shows an install prompt instead, and bundling a
perl runtime to avoid that prompt is not a good trade.

## macOS

```bash
./packaging/build-macos.sh          # must be run on macOS
```

`build-macos.sh` uses PyInstaller to produce `photocull.app` and a `.dmg`.
**It has never been run** — there is no Mac here — so treat it as a
starting point. Nothing in the stack is Linux-specific and
`config.default_config_dir()` already branches for Darwin, so the honest
description is "same code path, never exercised there".

Three things are likely to need attention on first run:

- **The bundle is unsigned and unnotarised.** macOS refuses to open it
  until you right-click → Open, or clear the quarantine flag with
  `xattr -dr com.apple.quarantine photocull.app`. Signing needs an Apple
  Developer account.
- **Architecture.** It builds for whichever it runs on. A universal binary
  needs universal2 wheels for `rawpy` and `mediapipe`, which are not
  always published.
- **The face models must land inside the bundle.** The script copies them
  explicitly with `--add-data`; if eye detection finds nothing, check
  `photocull.app/Contents/Resources/photocull/models` first.

`brew install exiftool` for the metadata panel.
