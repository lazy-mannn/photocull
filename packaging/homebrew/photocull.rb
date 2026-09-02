# Homebrew formula for photocull.
#
# UNTESTED. There is no Mac and no Homebrew on the development machine, so
# this has never been installed. It is written from Homebrew's documented
# behaviour; please report what it actually does.
#
# This belongs in a personal tap, not homebrew-core. Core rejects formulae
# whose primary output is a GUI app, and photocull would also need a signed
# .app bundle to qualify as a cask.
#
#   brew tap lazy-mannn/photocull
#   brew install --HEAD photocull
class Photocull < Formula
  include Language::Python::Virtualenv

  desc "Fast keyboard-driven photo culling for RAW/JPEG shoots"
  homepage "https://github.com/lazy-mannn/photocull"
  url "https://github.com/lazy-mannn/photocull/archive/v0.1.0.tar.gz"
  sha256 "7bc94f3dde22871cefbbd210728845b7d40c2b63037c069a8326e9bea96ed8c7"
  license "GPL-3.0-or-later"
  head "https://github.com/lazy-mannn/photocull.git", branch: "main"

  depends_on "python@3.12"

  # The only external binary photocull uses. It is a recommendation rather
  # than a hard dependency on purpose: without it the app still runs and
  # browses, and the metadata panel says what is missing.
  depends_on "exiftool" => :recommended

  def install
    # Dependencies are resolved by pip rather than enumerated as `resource`
    # blocks. PySide6 and mediapipe are large, publish wheels only, and
    # would need regenerating on every bump — which is exactly the trade-off
    # Homebrew says belongs in a third-party tap rather than core.
    venv = virtualenv_create(libexec, "python3.12")
    venv.pip_install_and_link buildpath
  end

  def caveats
    <<~EOS
      photocull opens a folder chooser when run with no arguments:

        photocull

      Both face models ship inside the package, so nothing is downloaded
      and eye detection works offline.

      Without exiftool the app still runs; only the metadata panel is
      unavailable, and it says so. Install it with:

        brew install exiftool
    EOS
  end

  test do
    # No display in the test sandbox, so this checks the package imports and
    # the bundled models resolve — the two things most likely to break in a
    # virtualenv install.
    system libexec/"bin/python", "-c", <<~PY
      import pathlib, photocull
      from photocull.scoring.eyes import ensure_model, ensure_finder
      import tempfile
      d = pathlib.Path(tempfile.mkdtemp())
      assert ensure_model(d, download=False) is not None, "eye model missing"
      assert ensure_finder(d, download=False) is not None, "face finder missing"
    PY
    assert_match "photocull", shell_output("#{bin}/photocull --help 2>&1", 2)
  end
end
