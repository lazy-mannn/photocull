# photocull

**Fast, keyboard-driven photo culling for Linux and macOS.** Go through a
card of photographs quickly, decide what to keep, and hand the survivors to
darktable, RawTherapee or digiKam with your ratings already applied.

Culling is the boring half of photography: several hundred frames, most of
them nearly identical, and the job is to find the good ones without
spending an evening on it. photocull does that one job. It is not an
editor and does not try to be — it writes standard XMP sidecars, so your
editor picks up exactly where this leaves off.

## It never deletes your photographs

Rating, picking and rejecting only ever write small `.xmp` sidecar files
next to your originals. Your files are not touched.

Exactly two actions change an original, both ask for confirmation first,
and both are reversible:

| Action | What it does | Undo |
|---|---|---|
| `Ctrl+Shift+X` | **Moves** rejected frames into a `_rejected/` subfolder | `Ctrl+Shift+Z` |
| `Ctrl+Shift+R` | Writes your chosen rotation into the file's EXIF tag | `Ctrl+Shift+U` |

There is no "delete" anywhere in the program.

## Install

### Linux — the easy way

Download **photocull-x86_64.AppImage** from the
[latest release](https://github.com/lazy-mannn/photocull/releases/latest),
make it executable, and run it. Nothing else to install:

```bash
chmod +x photocull-x86_64.AppImage
./photocull-x86_64.AppImage
```

It is large (~420MB) because it carries Python, Qt and both face models
inside it. For the metadata panel you also want `exiftool` from your
package manager; without it the app still runs and says what is missing.

### Arch Linux

photocull is not on the AUR yet, because the AUR is not taking new accounts
at the moment. The recipe is ready, so you can build the same package
yourself.

First install the three dependencies that are only in the AUR, with a
helper such as `yay`:

```bash
yay -S --needed --asdeps python-mediapipe-bin python-rawpy python-imagehash
```

Then build and install photocull. `makepkg` fetches everything else with
`pacman`:

```bash
git clone https://github.com/lazy-mannn/photocull.git
cd photocull/packaging
makepkg -si
```

It lands in your application menu like any other program, and
`sudo pacman -R photocull` removes it. To update, run `git pull` and
`makepkg -si` again. Take `python-mediapipe-bin` rather than
`python-mediapipe`: the plain one is a long compile and pulls in over 1GB
of TensorFlow.

### From source — any Linux, or macOS

You need Python 3.11+ and `exiftool`.

| System | System packages |
|---|---|
| Arch | `sudo pacman -S python qt6-base perl-image-exiftool` |
| Debian / Ubuntu / Mint | `sudo apt install python3 python3-venv libimage-exiftool-perl` |
| Fedora | `sudo dnf install python3 qt6-qtbase perl-Image-ExifTool` |
| macOS | `brew install python exiftool` |

Then:

```bash
git clone https://github.com/lazy-mannn/photocull.git
cd photocull
python -m venv env && source env/bin/activate
pip install -e .
photocull
```

Or, without cloning:

```bash
pipx install git+https://github.com/lazy-mannn/photocull.git
```

`libraw` is **not** needed separately — the `rawpy` wheel bundles it.

Packaging recipes for the AUR, the AppImage, a macOS bundle and a Homebrew
tap are in [packaging/](packaging/), which is honest about how tested each
one is.

## Quick start

Run `photocull` with no arguments and you get a start screen: choose a
folder, drag one onto the window, or pick one you opened recently. You can
also pass a folder directly — `photocull ~/Pictures/shoot` — which is what
the desktop launcher does when you open a folder with it.

Then:

1. **Arrow keys** move through the shoot. That is the whole interface.
2. **`1`–`5`** rate, **`P`** picks a keeper, **`X`** rejects.
3. **`Z`** zooms to 100% so you can check focus.
4. **`J`** shows blown highlights and crushed shadows.
5. **`F1`** lists every key. **`,`** opens settings.

Two habits worth forming early:

- **Hover any number.** Everything the app shows explains what it means and
  how it was measured. Nothing is left as decoration.
- **`R`** shows only the frames photocull thinks have a problem, each
  with a stated reason. It is the fastest way through a large shoot.

To change shoots without closing the app, press **`Ctrl+O`** or click
**Open…** at the top of the side panel.


## Opening a shoot

```bash
photocull                     # the start screen: recents, a folder chooser, or drop one on it
photocull /path/to/a/shoot    # straight in
photocull --help              # every option, with what it does
```

**To change shoots without closing the app**, press `Ctrl+O` or click
**Open…** at the top of the side panel, next to the name of the folder you
are in. The window you were in stays open behind the chooser, so cancelling
leaves you exactly where you were, and nothing is lost either way — every
rating, pick and reject is written to its XMP sidecar as you make it, so
there is no unsaved state to abandon.

The panel names the open shoot for the same reason: once you can move
between folders, two cards from the same event are not distinguishable
frame by frame. The folders
you open collect in a recent list, with the frame count of each, and one
that has been unplugged or moved says so rather than opening empty.

`F11` swaps between **full screen** — how it opens, so nothing sits beside
the photograph — and a **normal window** with its title bar, minimise and
close. Both that choice and the side panel's width are remembered, and they
are written on their own: a threshold you were only trying out live does
not get saved with them.

### From a terminal

It behaves like any other command-line program, because a photo tool that
does not is a photo tool you cannot put in a script or a keyboard launcher.

| | |
|---|---|
| `-h`, `--help` | The options, and what they do |
| `-V`, `--version` | The version, and nothing else |
| `--fullscreen`, `--windowed` | How to open this once, leaving the saved setting alone |
| `FOLDER` | The shoot to open; omit it for the start screen |

**`Ctrl+C` quits**, the way it does in everything else started from a
shell. A second one is handed back to the kernel, so a wedged shutdown is
still interruptible. `SIGTERM` does the same thing, which is what a session
manager sends on log-out. Either way the exit code is the shell's usual
`128 + signal`, so `130` for `Ctrl+C`.

Bad arguments go to stderr and exit `2`; a clean quit exits `0`. Qt's own
options are not accepted on the command line — a mistyped one would be
swallowed rather than reported — so reach them through the environment
instead: `QT_QPA_PLATFORM` to force a display backend, `QT_SCALE_FACTOR` to
scale the interface.

### Scanning a shoot without opening it

`--scan` runs every measurement over a folder and prints what it found,
with no window at all. It is the same pipeline the interface uses — the
same decode, the same sharpness and clipping measures, the same
review-queue rules — so a verdict here and a verdict in the window cannot
disagree.

```bash
photocull ~/shoots/wedding --scan
```

```
FRAME              SHARP      FOCUS    BLOWN  CRUSHED   EYES  VERDICT
DSC_4471            1240       3102     0.3%     2.1%      —  ok
DSC_4472              88        140     0.1%     1.4%   0.55  soft, eyes closed
DSC_4473            2010       5540     6.2%     0.9%   0.91  blown highlights
```

Results go to stdout and progress to stderr, so it pipes. `--json` gives
one JSON object per frame per line, with the composite score, the raw
measurements, and the reason behind every verdict:

```bash
photocull ~/shoots/wedding --scan --json | jq -r 'select(.flagged) | .frame'
photocull ~/shoots/wedding --scan --json | jq -s 'sort_by(-.composite)[:10]'
```

Useful options:

| | |
|---|---|
| `--from-raw` | Develop the sensor data instead of reading the camera's preview — the stricter test, at roughly six times the cost |
| `--eyes` | Also find faces and score whether the eyes are open |
| `--calibrate` | Take the softness threshold from this shoot rather than from settings |
| `--blur-threshold N` | Flag frames whose sharpest area scores below `N` |
| `-j N`, `--jobs N` | Frames to measure at once |
| `-q`, `--quiet` | No progress or summary |

**It writes nothing unless you ask.** `--write-scores` puts each composite
score in the frame's XMP sidecar, which is what `Ctrl+S` does in the
window. `--reject-below SCORE` flags frames under that score as rejected —
the same flag the `X` key writes, in the same sidecar. Neither moves or
deletes anything; `Ctrl+Shift+X` in the window is still the only thing that
relocates a file, and it asks first.

```bash
# See what a threshold would catch before committing to it
photocull ~/shoots/wedding --scan --json | jq -r 'select(.composite < 40) | .frame'
photocull ~/shoots/wedding --scan --reject-below 40
```

`Ctrl+C` stops a scan cleanly, with the frames measured so far already
printed.

### What it reads

Everything directly inside the folder you open, paired by basename
(`IMG_1234.NEF` + `IMG_1234.JPG` is one frame). Three deliberate limits:

* **It does not recurse.** A shoot is a folder, and the `_rejected/`
  subfolder this app creates is inside it — walking down would pull rejects
  back into the cull they were moved out of. Open a subfolder directly if
  the shoot is in one; the start screen and the empty-folder message both
  say so.
* **Anything that is not a photograph is skipped, not an error.** Video,
  sidecars, notes, `.DS_Store`. Dotfiles are ignored entirely, which is how
  a macOS `._IMG_0001.JPG` resource fork stops appearing as a frame.
* **A folder with nothing readable says why** — empty, or *n* files in
  formats it does not read, or *n* subfolders it did not look in.

RAW formats are whatever libraw will attempt, not just the bodies this was
built against: Nikon (`.nef` `.nrw`), Canon (`.cr2` `.cr3` `.crw`), Sony
(`.arw` `.srf` `.sr2`), Fujifilm (`.raf`), Olympus (`.orf`), Panasonic
(`.rw2`), Pentax (`.pef` `.ptx`), Samsung (`.srw`), Leica (`.rwl`), Sigma
(`.x3f`), Minolta (`.mrw`), Epson (`.erf`), Kodak, Mamiya, Leaf,
Hasselblad, Phase One, Arri, and `.dng`. A listed extension libraw cannot
actually read costs that one frame an error message; a *missing* extension
would make the files invisible and the folder read as empty, which is
indistinguishable from the app being broken — so the list is deliberately
generous.

Only decoding is that broad. **AF-point extraction is verified on Nikon
only** and the Canon field names are still an unchecked guess; everything
else — sharpness, clipping, bursts, eyes — works on decoded pixels and does
not care what wrote the file.

## Hotkeys

| Key | Action |
|---|---|
| `1`–`5` | Star rating |
| `0` | Clear rating |
| `P` | Pick (press again to clear) |
| `X` | Reject (press again to clear) |
| `←` / `→` | Previous / next frame |
| `Home` / `End` | First / last frame |
| `[` / `]` | Previous / next burst group |
| `B` | Jump to the recommended frame in this burst |
| `R` | Review queue — worst frames first |
| scroll wheel | Zoom in and out, centred where you point |
| `+` / `-` | Zoom in and out a step |
| `Z` | Straight to 100% (again for fit) |
| double click | Toggle 100% where you clicked |
| drag / `Shift`+arrows | Pan while zoomed |
| `C` | Re-centre the zoom |
| `J` | Clipping overlay — red blown, blue crushed |
| `Ctrl+[` / `Ctrl+]` | Rotate this frame (display only, remembered) |
| `Ctrl+T` | Set the softness threshold from this shoot |
| `Ctrl+S` | Write composite scores to sidecars |
| hover anything | Every control, row and status chip explains itself |
| `Ctrl+Shift+X` | Move rejected frames to `_rejected/` |
| `Ctrl+Shift+Z` | Move them back again |
| `Ctrl+Shift+R` | Write rotations into the files' EXIF Orientation |
| `Ctrl+Shift+U` | Put the original orientation back |
| `Ctrl+Shift+A` | Screen the whole folder against the RAWs (again to stop) |
| `Ctrl+O` | Open a different folder |
| `F11` | Full screen, or a normal window with its title bar |
| `,` | Settings — applies as you change it |
| `F1` / `?` | Show this list in the app |
| `Esc` | Leave zoom, then the review queue, then quit |

`F1` renders from `ui/shortcuts.py`. What a key actually does is the
`KEY_BINDINGS` table in `ui/main_window.py`, so a new key goes in both, and
in the table above.

Rating and flagging write a sidecar next to *both* halves of a RAW+JPEG
pair, and go through `xmp.update_sidecar()` so setting one field never
resets another. `Esc` peels back one layer at a time rather than quitting
out of a zoomed-in review queue.

## The side panel

A fixed column, not a negotiation. Drag the splitter to set its width and
it stays there — including across restarts, since the width is remembered
in `settings.json` on its own, without persisting any setting you were only
trying out live.

**Nothing in the panel is allowed to widen it.** That took saying out loud:
a `QLabel` answers a size request with the width of its whole text and a
`QSplitter` obeys, so a row growing a clause — or a long lens name — used
to widen the panel and shift the photograph sideways under the cursor.
Values with no length limit are elided with the whole value in the hover;
sentences wrap downwards instead. See `ui/panel_widgets.py`.

It reads as three blocks with one shared, measured label column:

| | |
|---|---|
| **Exposure** | the histogram and the clipping readout |
| **What photocull measured** | six one-line rows, then the review verdict and — when the numbers and the `J` overlay are different pixels — a line saying which is which |
| **From the camera** | the tags of the file on screen, headline rows first, the full list behind a toggle with a filter |

## Zoom

Scroll to zoom to **any** level, centred on wherever you are pointing. `Z`
goes straight to 100%, double click toggles it where you clicked, and `Esc`
returns to fit. The level *and* the position are **kept across frames** on
purpose: park on an eye and arrow through a burst to see which frame
actually held focus. Re-centring every frame would make that impossible.

A full demosaic is ~700ms and ~72MB on a 24MP body — the decoded array is 3
bytes a pixel, so it scales with the sensor rather than the file, and a 24MB
NEF becomes 72MB in memory. It never happens on keypress. The
decode starts in the background 350ms after the cursor settles on a frame —
long enough that holding an arrow key doesn't queue one per frame, early
enough that zoom is usually ready by the time it's pressed. Until it lands,
the preview stands in at the same magnification, so nothing jumps when the
real pixels arrive, and below the preview's own resolution the preview is
what gets shown — a 72MB array never enters the paint path for a
magnification the preview already covers.

### What is on screen, and what says so

Three places name the pixels, and they are kept in step deliberately:

| | fit | zoomed past the preview |
|---|---|---|
| **Showing** row | `RAW preview` / `JPEG` / `RAW, developed` | `… — developing 1:1…` then `RAW, developed 1:1` |
| status chip | `NEF+JPG → NEF` | `NEF+JPG → NEF…` then `NEF+JPG → NEF 1:1` |
| metadata panel | tags of that same file | unchanged — the tags describe the frame |

The metadata panel reads **whichever file is on screen**, not whichever
file describes the shot best. Asking to browse the sibling JPEG and being
told `FileType: NEF` is the panel describing a file you are not looking at.
The heading above the tags names it, so `IMG_0031.JPG` and `IMG_0031.NEF`
are never confusable.

Browsing the sibling JPEG, the waiting state names the file being decoded
because it is a different one — `NEF+JPG → JPG · NEF…`. A frame with no RAW
stays on its JPEG at every zoom level, because there is nothing else to
switch to.

One thing does *not* follow the preview source: the size zoom sizes itself
for. That is always the RAW's, because the RAW is what a full decode
produces — a Nikon JPEG is 6000×4000 where its NEF develops to 6016×4016,
and sizing the stand-in from the wrong one makes the picture jump the
moment the decode lands. Both come out of one exiftool call.

### Why the 1:1 view looks different from the browser

Browsing shows the camera's own preview: its picture control, tone curve
and noise reduction are baked in. Zooming past what that preview holds
shows a real decode of the raw data, which has none of them. Expect it to
be a little darker (a fixed ~1.6x on the bodies measured here — that is the
Picture Control curve, which lives in the JPEG and not in the raw) and to
show the sensor noise the camera's JPEG engine was hiding.

libraw's automatic brightness is **off**, and should stay off. It stretches
each frame until its top 1% clips, which on a 15-second ISO-1600 frame
measured a 20x brightening — and a 20x brightening of a dark frame is also
a 16x increase in visible colour speckle. The denoise control in the side
panel handles what remains; it is off by default because with the
brightness fix there is very little left to remove.

## Clipping overlay

`J` paints blown pixels red and crushed pixels blue. The two ends get
different colours because they need different fixes, and the overlay is
useless if it can't tell you which you're looking at.

Both ends require **all three** channels. These fractions are measured on
the camera's 8-bit preview, where a saturated colour reaches the threshold
in one channel without anything being clipped: on a real daylight frame the
any-channel rule called 29.1% of the picture blown where the actual white
area was 5.4% — the extra pixels averaged `(184, 212, 249)`, which is sky.
The same mistake at the other end made `(180, 3, 90)` read as crushed
black. Both rules and both thresholds stay configurable, and "any channel"
is still the right answer if you want per-channel saturation warnings
rather than a cull.

### What the overlay is measuring

It follows the pixels, like every other status. Browsing, it is the buffer
the worker painted onto whatever you are looking at — the camera's own
rendering, unless the preview source is *Develop the RAW*. **Zoom past the
resolution the preview holds and it switches to the developed RAW**,
measured on the crop you are looking at. The status chip says which:
`CLIP camera` or `CLIP RAW`.

That switch is the point. A highlight the camera's JPEG rendering threw
away may still be sitting in the raw file; one that is blown in the raw
data is gone. The 1:1 overlay is the test that tells them apart.

It also means the overlay and the **Clipping** figure beside the picture
can be two different measurements — at 1:1 on an unscreened frame, or on a
screened frame you are browsing as a JPEG. When they disagree the panel
says so, `· J shows the RAW` or `· J shows the camera's`, rather than
leaving a red picture next to a figure of 0.0%. Browsing on *Develop the
RAW* makes everything agree.

Until recently this did not happen at all: the overlay **blocked** the full
decode, because the only overlay that existed was the one painted onto the
preview. So `J` silently capped the 1:1 view at preview resolution and
showed you the camera's clipping while the review queue quoted the RAW's.
The overlay is now measured on the viewport-sized crop instead — the same
rule rotation follows, and about 6ms a repaint.

## Review queue

`R` reorders the shoot to just the frames worth a second look, worst
first, using the sharpness and clipping measurements taken during prefetch.

A frame is flagged when **its sharpest region** is below the softness
threshold, or more than 2% of its pixels are blown, or more than 15% are
crushed. Highlights and shadows have separate budgets: a blown highlight is
a fault at any exposure, while crushed shadows are what a night shoot is
supposed to look like.

**Sharpest region, not the whole frame.** A portrait at f/1.8 is mostly
out-of-focus background by area, so whole-frame sharpness condemns a frame
whose subject is tack sharp. The frame is split into a 6×8 grid and judged
on the best tile.

**The threshold adapts to the shoot by default.** Sharpness has no absolute
scale — on one real folder, sharp frames measured anywhere from 180 to
3,143 while a correctly exposed star field measured 20, and a fixed
threshold of 100 flagged 34 of 41 frames. Left at `auto` the threshold is
0.35 × the shoot's own median, i.e. "much softer than everything else
here". `Ctrl+T` pins it to a number so it stops moving.

You can always see **why**: the Review row in the side panel gives the
frame's own numbers and the threshold each one failed, and the status bar
counts the whole queue by fault — `blown highlights 8, crushed shadows 2,
soft 6`. A queue that just lists frames with no stated fault is
indistinguishable from a broken threshold.

The queue refreshes as frames finish scoring, with the cursor pinned to the
frame you're looking at.

### Screening against the RAWs

Those measurements are taken on the camera's own preview, because that is
what makes browsing instant. It is also the camera's *interpretation*: a
picture control and a tone curve are baked into it, so a highlight that
reads as blown there may still be sitting in the raw file, and the frame is
fine.

`Ctrl+Shift+A` re-measures the whole folder from the raw sensor data
instead — the honest test for what is recoverable and what is gone — and
feeds the results to the review queue. It is deliberately something you
start and walk away from: a full decode is about six times the work of
reading the camera's preview, so a few hundred frames is minutes rather
than seconds. Press it again to stop; press it once more to carry on from
where it stopped, since frames already screened are skipped.

It runs in the background, nothing freezes, and **nothing is written**: the
results live in the session and feed the queue until you press `Ctrl+S`.
The status bar counts frames
while it runs and afterwards says how much of the folder it covered,
because that is what the queue is now judging. Any frame it reached says
`· from the RAW` on the Review row beside the picture.

It is the same measurement on different pixels — literally the same code
path browsing uses, with the preview source forced to a full decode — so a
screened frame's numbers are interchangeable with a browsed frame's. It is
also skipped entirely for frames browsing has already developed, which is
every frame you have visited if the preview source is set to *Develop the
RAW*.

**Afterwards, the verdicts are the RAW's but you are still browsing
whatever the preview source says.** So the queue and the picture can be
different pixels, and `J` will disagree with the Review row. The screening
page has a *Browse from the RAW too* button that closes that, and it is
instant for as much of the pass as is still in memory: the preview cache is
keyed by source, so the frames the pass developed are exactly the entries
that mode wants, and they were left there rather than thrown away.

That key is also why switching preview source no longer costs a re-decode
of the shoot. Three sources are three different pictures of one file; they
used to share a key, so changing mode had to invalidate everything.

## Bursts

Frames shot close together are grouped by timestamp and perceptual hash.
The timestamp comes from `SubSecDateTimeOriginal` — `DateTimeOriginal` is
one-second resolution and bursts fire faster than that. Grouping works from
the folder scan onward and refines as previews decode.

Both conditions are required — within the burst gap (2s by default) **and**
alike to a perceptual hash (distance ≤ 8 of 64) — so a pause in the
shooting or a change of subject starts a new group. Grouping is sequential,
in capture order.

`[` and `]` move between groups, `B` jumps to the recommended frame, and
the badge in the corner shows where you are in the group. A recommendation
only appears once every frame in the group has been measured — naming a
best frame before its rivals are measured is a recommendation made without
having seen the competition. It is never applied for you.

The recommendation ranks on the subject where there is one: with eye
detection on, a detected face narrows the sharpness measure onto it, which
turns "which frame is sharpest" into "which frame nailed the eye".

## Eye-open detection (optional)

Off by default because it costs time on every frame, not because anything
is missing: both model files ship inside the package. Turn it on in
settings.

It scores whether the subject blinked — following the *more closed* eye,
since one shut eye spoils a portrait — and gives burst ranking a subject
region to measure focus in. It runs in the background worker like
everything else; what it costs depends on **search depth**, below.

### Two models, and which does what

Faces are found by **YuNet** (228KB, from the OpenCV model zoo) and their
eyes are scored by **MediaPipe Face Landmarker** (3.7MB). Both ship inside
the package, so nothing is fetched and nothing is left to go missing.

The split matters. MediaPipe's own face finder is built for selfie
distance: it squashes the frame to 128x128, so what decides whether a face
is found is the *fraction of the frame it fills*, not its pixel size. A
photograph of a room puts a foreground face at about a twelfth of the
width, which is under its line — one folder of party frames scored **0
faces in 20** with it. Feeding it a bigger image does not help; the same
frame at 512, 1024, 2560, 4096 and 6036px all found zero.

YuNet has a feature pyramid inside it and covers close-up to across-the-
room in one pass. MediaPipe still scores the eyes, because its blendshapes
were always the good half.

### The two settings that matter

**Face confidence** is how generously YuNet scoops. It is *not* what
decides whether something is a face — the eye model is the filter, and
throws out any box it cannot place eyes in. So this is deliberately low
(0.6). Lower it further to catch faces that are turned, small or softly
focused; raise it if you ever see a box on something that is not a face.

Getting this wrong is easy and the failure is counter-intuitive: an early
version set it to 0.9 and got *worse on large close-up faces than on
groups*, because real faces on a party shoot score down to 0.81 and one
big sharp face measured exactly 0.90. **If faces are being missed, lower
this — do not raise it.**

**Search depth** is how much of the frame the finder is shown, which sets
how small a face it can reach:

| Search depth | Frames with a face | Faces scored | Per frame |
|---|---|---|---|
| close-up faces only | 15/20 | 30 | ~26ms |
| **most faces** (default) | **20/20** | **75** | **~77ms** |
| small and distant faces | 19/20 | ~76 | ~142ms |

The last row is rarely worth it: it finds more *boxes* but barely more
*scores*, because the extra faces are too small for the eye model to judge.
Below about 20px it declines, and the bottleneck is the eye scorer rather
than the finder.

If the Eyes row says **no face found** on a frame with people plainly in
it, the row names the search depth it used, so you know which setting to
change.

### What it will not score, on purpose

A face too blurred for the eye model to place eyes on gets no score and is
not counted. That is mostly background faces at shallow depth of field —
and it is the right answer, because a blink cannot be told from a squint on
a face that is out of focus. Lower **Face confidence** if you would rather
see them anyway.

### Seeing what it found

*Eyes: show faces* draws a box round every detected face with its eye-open
score, amber when the score is below the closed-eyes threshold — the same
comparison the review queue makes, so an amber box is precisely what flags
a frame.

Turn it on for a few frames whenever you change the search depth. It is the
only way to tell "nobody was found" apart from "the wrong thing was found",
and on a group shot it is the only way to see *which* face caused a flag.
Leave it off the rest of the time; culling means looking at the photograph.

With more than one person in frame, the score is the **largest face's** by
default: the person the photograph is of. Turn on *Eyes: judge every face*
to score the frame on whoever in it has their eyes most closed, which is
what a group shot needs — the panel then lists every face so you can see who
caused a flag. It is off by default because the cost of it being on is
flagging a keeper for a stranger in the background. *Eyes: faces per frame*
caps how many are looked at (10); anyone past the cap is not checked.

A face lying on its side is retried at ±90°, because a body that writes no
orientation tag hands the detector portraits still in sensor orientation.
A face found *upside down* is a known sharp edge — it can score as
blinking. See [TESTING.md](TESTING.md).

`mediapipe` and `opencv` both ship with the app, and so do both model
files — 3.7MB for the landmarker, 228KB for the detector — so there is
nothing to install and **photocull makes no network requests at all**.
Detection is off until you switch it on because it costs time on every
frame, not because anything needs fetching. Both models are needed: one
finds the faces, the other scores their eyes. A frame where no face is
found simply gets no eye score and is judged on everything else.

## Rotating a frame

`Ctrl+[` and `Ctrl+]` turn the frame on screen, and remember it in the
sidecar so it survives a restart. **No pixels are rewritten** — it is a
note that this frame's camera tagged it wrongly.

That happens. A Nikon Z 50 tags its portrait frames correctly in both the
raw and the embedded preview. A D5600 in the same folder recorded
`Orientation: Horizontal` and no rotation flag at all on every frame,
including ones shot vertically, most likely because an orientation sensor
cannot resolve rotation on a camera pointed at the sky. When a file records
nothing, no viewer can know which way is up without being told.

Where the file *does* say — including bodies that write sensor-orientation
pixels into an untagged preview, which is the case that used to show
portrait frames on their side while zoom showed them upright — it is
handled automatically.

### Making the correction stick everywhere

`photocull:Rotation` is this app's own field, so a frame you have turned is
still sideways in darktable and in your file manager's thumbnails.
`Ctrl+Shift+R` fixes that: it writes the real EXIF **Orientation** tag into
the originals — RAW and JPEG both — which every program reads.

That is the second operation here that touches an original file, and it
behaves like the first one. It asks before doing anything and names the
files. It changes one tag: no pixels are touched and the file's
modification date is preserved. The previous value is recorded in each
sidecar first, so `Ctrl+Shift+U` puts back exactly what was there.

It also checks its own work. After tagging a file it reopens it with libraw
and confirms the decoder now reads the new orientation; if it cannot
confirm that, the sidecar rotation is kept and the app tells you which
frames. So a file format that ignores the write degrades to the previous
behaviour rather than to a frame turned twice.

## Rejects

`X` only ever writes `photocull:Pick="reject"` to a sidecar. Acting on
those rejects is a separate, confirmed step: `Ctrl+Shift+X` moves them into
a `_rejected/` subfolder of the shoot, sidecars included. Nothing is
deleted, a name already taken at the destination is skipped rather than
overwritten, and `Ctrl+Shift+Z` moves everything back.

## RAW+JPEG mixed folders

`file_pairing.py` groups files by basename (`IMG_1234.NEF` + `IMG_1234.JPG`
→ one `ImagePair`). JPEG drives the preview by default (fastest load); rating
/pick/reject apply to the whole pair. Verified in tests.

## XMP schema (the darktable handoff contract)

```xml
xmp:Rating="0-5"                        <!-- star rating -->
xmp:Label="Green|Red|..."               <!-- color label, standard field -->
photocull:Pick="pick|reject|unflagged"  <!-- this app's flag state -->
photocull:CompositeScore="123.4567"     <!-- for photocull's own sorting/review-queue use -->
photocull:Rotation="0-3"                <!-- display-only rotation for a wrongly-tagged frame -->
photocull:OriginalOrientation="1-8"     <!-- EXIF Orientation before photocull wrote one; the undo -->
```

`xmp:Rating` and `xmp:Label` are the fields darktable/RawTherapee/digiKam
already read — that's the whole interoperability story. The `photocull:`
namespace is additive and safe for other tools to ignore.

## Cache sizing

`config.auto_cache_budget_bytes()` uses `psutil` to read total system RAM and
budgets ~35% of it by default (512MB floor, 32GB auto-ceiling), so the same
code gives a small laptop a sane default and a 64GB machine a large one
without editing anything. `Settings.cache_budget_bytes` overrides this
manually if you want more or less than the automatic figure.

---

# How it works inside

Everything below is for people changing the code rather than using it.
`CLAUDE.md` has the standing rules and the findings behind them; read that
before changing decode, metadata or the prefetch path.


## Why this exists, and what it deliberately isn't

There's no fast, local, Linux-native culling tool that matches the speed of
Photo Mechanic — existing options are either slow, cloud-tied, or bundled
into a full editor's workflow. This fills that gap specifically.

It is **not** trying to be a Lightroom/darktable replacement for editing.
darktable already solves RAW decode, color science, and non-destructive
editing — problems that took a decade of contributors to get right. This app
owns culling only, and writes standard XMP sidecars so darktable (or
RawTherapee, or digiKam) picks up exactly where this leaves off, with
ratings/picks/rejects already applied.

A from-scratch RAW *editor* is a real, separate, much longer-running project
— deliberately decoupled from the
culler so neither blocks on the other.

## Core decisions

- **Stack: Python + PySide6.** Fastest path to something actually usable on
  real shoots. The perf-critical work (RAW decode, image math) runs in C
  libraries underneath (libraw, OpenCV, numpy) either way, so Python's
  overhead is UI glue, not the bottleneck.
- **RAW decode: libraw via rawpy.** Handles Nikon NEF today; Canon
  CR2/CR3/CRW and most other brands go through the same code path, so that's
  a testing task later, not a rewrite.
- **Never destructive.** Rating/pick/reject only ever write XMP sidecars.
  Moving rejects out of the shoot is a separate, explicit, confirmed step,
  and nothing here deletes an original at all.
- **Metadata format: standard XMP fields** (`xmp:Rating`, `xmp:Label`) plus a
  small `photocull:` namespace for pick/reject state and the composite
  score. Interoperable with darktable/RawTherapee/digiKam by construction.

## Architecture

```
src/photocull/
  config.py            # settings, RAM-aware cache sizing, platform config dirs
  file_pairing.py       # groups RAW+JPEG by basename into one editable unit
  decode/
    base.py             # Decoder interface, DecodeError, get_decoder() GPU->CPU fallback
    cpu_decoder.py       # libraw/rawpy — always available, current default
    preview.py            # ImagePair -> upright RGB (JPEG sibling or embedded preview)
    gpu_decoder.py       # OpenCL demosaic path — phase 3, currently a stub
                          # that falls back to CPU cleanly
  cache/
    memory_cache.py      # byte-budgeted LRU cache for decoded full-res arrays
  scoring/
    blur.py               # Laplacian-variance sharpness (whole-frame, region, best tile)
    eyes.py                # YuNet finds faces, MediaPipe scores their eyes
    exposure.py           # highlight/shadow clipping fractions + overlay mask
    burst.py               # timestamp + perceptual-hash clustering
    composite.py            # combines scores, flags for review, picks best-of-burst
  metadata/
    xmp.py                 # sidecar read/write (the darktable handoff point)
    exif.py                  # exiftool wrapper — full EXIF, AF point, capture time
    orientation.py            # commits a rotation to the EXIF tag — explicit, reversible
  reject.py                   # the one operation that moves originals — explicit, reversible
  measure.py                   # decode one frame and measure it — the single pipeline
  scan.py                       # the headless run: --scan, its output and its writes
  models/                        # YuNet + MediaPipe Face Landmarker, shipped
  fonts/                          # Noto Sans, shipped — see "the font" below
  ui/
    main_window.py                 # view order, the keymap table, panel wiring
    prefetch.py                     # threads, LRU cache, and the window's warm-ahead
    screening.py                     # Ctrl+Shift+A: re-measure the folder from the RAWs
    session.py                       # swaps between start screen and culling window
    start_screen.py                   # recent folders, the chooser, drag and drop
    image_view.py                     # fit view, 1:1 zoom, clipping overlay, burst badge
    histogram.py                       # the histogram widget (the maths is in scoring/)
    analysis_panel.py                   # what was measured, and why a frame is flagged
    metadata_panel.py                   # headline EXIF fields + expandable tag dump
    panel_widgets.py                     # labels that elide or wrap instead of widening
    status_bar.py                        # the status line, as labelled parts
    theme.py                             # the palette, the font, and tip()
    settings_dialog.py                   # the knobs worth changing mid-cull
    shortcuts.py                          # the documented keys and concept notes
    help_dialog.py                         # F1 overlay, rendered from shortcuts.py
  main.py                                   # argument parsing, signals, and the dispatch
```

`measure.py` sits above `ui/` deliberately. The window runs it on a worker
thread and `--scan` runs it in a thread pool, and there is exactly one copy
so a frame's numbers cannot depend on which pass produced them — importing
it must not pull in Qt, or a scan on a machine with no display libraries
would fail on an import it never needed.

Every module below `ui/` is UI-independent and unit-testable without a
display or real camera files. The UI modules are tested too, against a fake
decoder and Qt's offscreen platform, so the whole suite (`tests/`, 257
passing) runs headless. Tests needing PySide6/rawpy skip cleanly when those
aren't installed.

**The suite never reads photos.** Fixtures are generated into `tmp_path`
(see `tests/fixtures.py`); nothing reads outside it. RAW files are not
synthesised, because forging a NEF would test the forgery rather than
libraw — the RAW paths are pinned by testing the geometry cameras report
and by a fake decoder instead.

### Orientation and crop: what real files do

Two behaviours that only show up against actual RAWs, both handled in
`decode/cpu_decoder.py`:

- **The embedded preview is not upright.** Cameras store it in sensor
  orientation with an EXIF Orientation tag; `postprocess()` meanwhile
  auto-rotates its own output. Left alone, browsing shows portrait frames
  on their side and zoom snaps them upright. Both paths now return upright
  pixels, and `decode/preview.py` applies the same fix to sibling JPEGs
  (neither PIL nor QPixmap honours the tag on its own).
- **`postprocess()` returns the masked sensor border.** On a Z 50 that's
  5600x3728, where the embedded preview, the camera JPEG, and the camera's
  own `AFImageWidth`/`AFImageHeight` tags all say 5568x3712. Full-res
  decode is cropped to the active area so it matches the preview
  pixel-for-pixel — which is what zoom and any coordinate overlay need.

Both were found by running the decoder against a real Nikon Z 50 shoot.
The fix is held in place by tests over the reported geometry (`FakeSizes`)
and, for the orientation half, by a generated JPEG carrying a real EXIF
Orientation tag.

## The font, and why a photo app ships one

photocull never used to choose a font: it drew in whatever the desktop
handed Qt, and the one family it named in its stylesheet was `monospace`.
Neither `monospace` nor `sans-serif` is a font. They are fontconfig
*aliases*, so what they resolve to is a property of the machine — and on a
minimal install whose aliases point at a bitmap face, every figure in the
side panel renders unreadably at the 10-12px this interface uses, with
nothing in the app able to detect that it happened.

Noto Sans Regular and Bold now ship in `src/photocull/fonts/` under the
SIL Open Font License 1.1, whose text travels with them. Behind them is a
stack of real family names, so a distro build that strips the files still
gets something sane, and no generic family appears anywhere — a test fails
if one comes back.

Noto Sans in particular because it is narrower than the alternatives at the
same size, which is the difference between a long lens name fitting the
side panel and widening it under the cursor. It covers Latin, Greek and
Cyrillic; Qt falls back per glyph to the system for anything outside that,
so a filename in another script still draws.

`theme.apply_theme()` sets the family in two places on purpose.
`QApplication.setFont` is what the side panel measures with `QFontMetrics`
when it decides where to elide, and the stylesheet is what Qt-styled
widgets inherit. Setting only one leaves the panel eliding to a width it is
not drawn at.

## Background prefetch (why browsing stays fast)

A preview decode measures ~140ms per 20MP NEF, so nothing decodes on the UI
thread. `ui/prefetch.py` runs decodes in a `QThreadPool`, caches results in
the byte-budgeted LRU, and keeps a window of frames either side of the
cursor warm; a cache miss shows a placeholder and returns immediately
rather than blocking. Results are addressed by index, so a decode that
lands after you've moved on is cached rather than painted.

The histogram, clipping masks, painted overlay, sharpness score and
perceptual hash are all computed in `measure.py` on that same worker — about 70ms of numpy
and OpenCV per frame. Small next to a decode, but on the UI thread it was
enough to make arrowing through *already cached* frames stutter. The
keypress handler now costs 0.32ms warm, against 160ms before the move.

## Auto-scoring / review queue

Every image gets, during background prefetch (not blocking browsing):

- **Blur score** — Laplacian variance on the preview.
- **Exposure score** — % highlight-clipped + % shadow-clipped pixels.
- **Burst membership** — via timestamp + perceptual hash.

`scoring.composite.flag_reasons()` marks anything below threshold for a
dedicated review-queue view (worst-first) and says why in the frame's own
numbers, instead of making you skim every frame. `pick_best_in_cluster()` picks the best-scoring frame within a burst
group and badges it as a recommendation — never auto-applied.

Eye-open detection and subject-region focus scoring are fields on the same
`ImageScore`, filled in only when eye detection is switched on. Subject
focus ranks frames within a burst; it does not flag them, because a face
region and a grid tile are not on the same scale.

## Zoom / full-res decode

Preview (embedded JPEG) drives normal browsing. Zoom needs a full demosaic
decode in a background thread (~700ms for a 24MP NEF), so:

- Start decoding once the cursor has settled on a frame for 350ms, before
  zoom is pressed, so it's often ready by the time you need it.
- Cache the result in `ByteBudgetLRUCache`, capped by RAM budget (see above),
  not by item count — full-res arrays are large enough that count-based
  limits don't map to actual memory pressure.

## GPU decode

There is none, on measured grounds. Of a 715ms decode on a 24MP NEF, 292ms
is libraw's unpack, which is sequential and cannot move to a GPU, and the
rest is already spread over every CPU core. Demosaic itself is about 105ms,
so a perfect kernel would save roughly 15% of a background job nobody waits
on. `decode/gpu_decoder.py` stays a clean stub: if no OpenCL device is found, `get_decoder()` falls
back to CPU automatically — the fallback point already exists and is tested
by construction (GPUDecoder raising on init is the mechanism).

## Cross-platform

Nothing in the stack (Python, PySide6, libraw, exiftool, numpy, OpenCV) is
distribution-specific, and `config.default_config_dir()` already branches
for Linux, macOS and Windows config paths.

Be aware of what has and has not actually been run:

| Platform | State |
|---|---|
| Arch Linux | Developed and used here daily. |
| Other Linux | Same code path; the AppImage exists to cover it. |
| macOS | **Never run.** Same code path, a build recipe, and nothing more. |
| Windows | Config paths branch for it; otherwise untried. Qt and the wheels support it, so it is plausible rather than promised. |

If you get it running somewhere new, saying so is genuinely useful — that
is how the second and third platforms stop being guesses.

## Packaging

The AUR `PKGBUILD`, the AppImage recipe, a macOS bundle script and a
Homebrew formula live in [packaging/](packaging/), along with what has and
has not actually been run. The AppImage is what the releases carry; the AUR
package builds and is not submitted yet; the two macOS routes are untried.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). In short: `pip install -e ".[dev]"`,
`pytest -q`, and read `CLAUDE.md` before changing anything load-bearing.

## Licence

GPL-3.0-or-later — see [LICENSE](LICENSE). You may use, modify and
redistribute photocull freely; forks must stay open under the same terms.

The two bundled face models keep their own licences: YuNet is MIT (OpenCV
Zoo), and the MediaPipe Face Landmarker is Google's. See
[packaging/README.md](packaging/README.md).
