# Packaging photocull

Six routes, and this file is honest about how tested each one is.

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

`makepkg` was run against the real published tarball (`v0.1.2` on GitHub)
with its real sha256, and produced `photocull-0.1.2-1-any.pkg.tar.zst`
containing both face models, the bundled UI font and its licence, the icon,
the desktop entry, both launchers and the docs.

`--nodeps` was used because the Qt, OpenCV and AUR dependencies are not
installed on the development machine. The library *versions* Arch ships were
checked separately: see "Checked against Arch's versions" below.

**Still unverified:** the package installed with its real Arch
dependencies. Do that once before the first submission.

## venv (any distro, Mac)

See the README. `libraw` is not needed as a system package — the `rawpy`
wheel bundles it.

## Arch: AUR package

`PKGBUILD` here uses the distro's Qt and OpenCV rather than the PyPI
wheels, which is what an AUR package is expected to do. Three dependencies
are not in the official repos and come from the AUR:

| Package | Note |
|---|---|
| `python-rawpy` | Uses the system `libraw`, unlike the PyPI wheel which bundles its own |
| `python-imagehash` | Pulls `python-pywavelets` and `python-scipy` |
| `python-mediapipe` | Compiles MediaPipe with bazel and pulls in `python-tensorflow`, over 1GB installed |

**`python-mediapipe-bin` is the one to install.** It repackages the PyPI
wheel, provides `python-mediapipe`, and needs neither the compile nor
TensorFlow. `depends` names `python-mediapipe` so that either satisfies it.
An AUR helper picks the slow one unless the other is already there.

`mediapipe` is a hard dependency rather than an optional one: eye detection
is off by default and switched on in settings, but "install another package
first" is not a setting. The code still runs without it and gives no eye
score.

Both face models ship inside the package, so nothing is downloaded at run
time. `FaceDetectorYN` is in OpenCV's DNN module, which the distro's
`python-opencv` carries.

Everything else — `pyside6`, `python-numpy`, `python-opencv`,
`python-pillow`, `python-psutil`, `perl-image-exiftool` — is in `extra`.

### Checked against Arch's versions

On 2026-12-25 the suite from the `v0.1.2` tarball passed, all 257 tests, in
a clean virtualenv on Python 3.14 holding the versions Arch and the AUR
carried that day: PySide6 6.12.1, OpenCV 5.1.0, numpy 2.5.5, Pillow 13.0.0,
rawpy 0.28.0, ImageHash 5.0.3 and mediapipe 1.5.0, the version in
`python-mediapipe-bin`. Both face models load and run there. What that does
not show is eye scores on real faces, or Arch's own builds of the libraries.

### Build and install it

```bash
yay -S --needed --asdeps python-mediapipe-bin python-rawpy python-imagehash
cd packaging
makepkg -si
```

`check()` runs the test suite and a failure stops the build, on purpose.

Then open a folder with the installed `photocull`, turn eye detection on,
and run `namcap PKGBUILD photocull-*.pkg.tar.zst`.

### Submitting it the first time

The AUR is one git repository per package, and pushing to a name nobody has
used creates it. It needs an account on <https://aur.archlinux.org> with an
SSH public key in *My Account*.

```bash
git -c init.defaultBranch=master clone ssh://aur@aur.archlinux.org/photocull.git aur-photocull
cp packaging/PKGBUILD packaging/.SRCINFO aur-photocull/
cd aur-photocull
git add PKGBUILD .SRCINFO
git commit -m "Initial import: photocull 0.1.2"
git push origin master
```

Only those two files go in. The AUR accepts pushes to `master` only, and
rejects a commit whose `.SRCINFO` is missing.

### Every release after that

1. Set `pkgver`, and put `pkgrel` back to 1. Change `pkgrel` alone when only
   the packaging changed.
2. `updpkgsums`, once the tag is on GitHub.
3. `makepkg --printsrcinfo > .SRCINFO`. Forgetting this is the usual mistake:
   the AUR page goes on showing the old version.
4. `makepkg -f`, then copy both files across, commit and push.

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
git commit -m "photocull 0.1.2"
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
