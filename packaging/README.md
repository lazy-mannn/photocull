# Packaging photocull

Five routes, and this file is honest about how tested each one is.

| Route | Status |
|---|---|
| venv + PyPI wheels | **Works.** This is how it is developed and run. |
| Wheel (`python -m build --wheel`) | **Works.** Builds, installs, and the face models land inside it. |
| AUR package (`PKGBUILD`) | **Builds from the published release tarball.** Not yet submitted. |
| AppImage (`build-appimage.sh`) | **Builds and runs.** 423MB, self-contained, models included. |
| macOS app bundle (`build-macos.sh`) | Recipe written, **never run at all** — there is no Mac here. |
| Homebrew tap (`homebrew/photocull.rb`) | Formula written, **never installed** — no Mac and no Homebrew here. |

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

`makepkg` was run against the real published tarball
(`v0.1.1` on GitHub) with its real sha256, and produced
`photocull-0.1.1-1-any.pkg.tar.zst` containing both face models, the
bundled UI font and its licence, the icon, the desktop entry, both
launchers and the docs.

`--nodeps` was used because the three AUR dependencies (`python-rawpy`,
`python-imagehash`, `python-mediapipe`) are not installed on the
development machine. All three **do exist in the AUR** — that was checked,
`python-mediapipe` included, which had previously been an unverified guess.

**Still unverified:** that those three build cleanly on a fresh machine,
and that the installed package runs. Install it with an AUR helper before
submitting.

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

## Homebrew

`packaging/homebrew/photocull.rb` is a formula for a **personal tap**, not
for homebrew-core. Core will not take it: it rejects formulae whose primary
output is a GUI application, and the cask route needs a signed `.app`
bundle, which needs a Mac and an Apple Developer account.

To publish the tap, create a repository named exactly
`homebrew-photocull` and put the formula in it:

```bash
gh repo create lazy-mannn/homebrew-photocull --public --clone
cd homebrew-photocull
mkdir -p Formula
cp ../photocull/packaging/homebrew/photocull.rb Formula/
git add Formula/photocull.rb
git commit -m "photocull 0.1.1"
git push
```

Then anyone can:

```bash
brew tap lazy-mannn/photocull
brew install photocull
```

**Never installed.** The formula resolves dependencies with pip inside a
virtualenv rather than enumerating them as `resource` blocks — PySide6 and
mediapipe are large, ship only wheels, and would need regenerating on every
version bump. That trade-off is precisely what Homebrew says belongs in a
third-party tap. Whether pip is happy inside `virtualenv_install_with_resources`
on a real Mac is the open question.

Remember to update `url` and `sha256` in the formula on every release.
