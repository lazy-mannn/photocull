# Testing photocull

Thanks for trying this. It is a tool for **culling** a shoot — going
through a card of photographs quickly and deciding what to keep, what to
fix and what to bin — and it needs testing on cameras and photographs that
are not the two it was built against.

You do not need to know anything about the code. Just use it on a real
shoot and tell me where it annoyed you.

---

## The one thing to know first

**photocull never deletes your photographs.** Rating, picking and rejecting
only write small `.xmp` sidecar files next to your originals, the same
files Lightroom and darktable use. Your originals are not touched.

Exactly two things ever change an original, both need a confirmation, and
both can be undone:

| Key | What it does | Undo |
|---|---|---|
| `Ctrl+Shift+X` | **Moves** rejects into a `_rejected/` subfolder | `Ctrl+Shift+Z` puts them back |
| `Ctrl+Shift+R` | Writes the rotation you chose into the file's EXIF tag | `Ctrl+Shift+U` restores the old value |

Nothing else writes to your files. You can test freely.

If it would make you more comfortable, copy a folder of photographs
somewhere first and work on the copy.

---

## Getting it

**Linux:** download `photocull-x86_64.AppImage` from the
[latest release](https://github.com/lazy-mannn/photocull/releases/latest),
then:

```bash
chmod +x photocull-x86_64.AppImage
./photocull-x86_64.AppImage
```

That is the whole install — it carries everything it needs. It is ~420MB
for that reason.

For the metadata panel you also want `exiftool`
(`sudo apt install libimage-exiftool-perl` on Mint/Ubuntu,
`sudo pacman -S perl-image-exiftool` on Arch). Without it everything else
still works and the panel says what is missing.

**macOS:** there is no bundle yet. For now:

```bash
brew install python exiftool
pipx install git+https://github.com/lazy-mannn/photocull.git
photocull
```

If that fails, please tell me where — nobody has run this on a Mac yet.

## Getting started

1. Run it. You will get a **start screen** — pick a folder, drag one
   onto the window, or choose one you opened before.
2. Arrow keys move through the shoot. That is the whole interface.
3. Press **`F1`** at any time for the full list of keys.
4. Hover **any number on screen** to find out what it means. Everything the
   app shows explains itself.

### The keys you will actually use

| Key | Does |
|---|---|
| `←` `→` | Previous / next frame |
| `1`–`5` | Star rating |
| `0` | Clear the rating |
| `P` | Pick (a keeper) |
| `X` | Reject |
| `Z` | Zoom to 100% — check focus |
| `J` | Show blown highlights and crushed shadows |
| `F1` | All the keys |
| `Esc` | Back out of whatever you are in |

---

## What I would love you to try

Work through as many as you like. **Anything that felt wrong is worth
telling me about, even if it is not on this list.**

### 1. Just use it on a real shoot

The most valuable thing. Cull a folder the way you normally would and
notice where it fights you.

- Did it feel fast, or did you wait for pictures to appear?
- Did anything make you stop and think "what does that mean"?
- Anything you expected to be able to do and could not?

### 2. Your camera

It has been used seriously with **two Nikon bodies only**. Every other
camera is untested.

- Does your folder open at all, and do the frames look right?
- Is anything sideways that should not be, or upside down?
- Under **From the camera** in the side panel — is the lens, shutter,
  aperture and ISO correct?
- **If you shoot Canon:** the autofocus-point display is an outright guess
  and has never been checked. Expect it to be wrong and tell me so.

### 3. Faces and eyes

Off by default. Turn on **Detection** in settings, and also turn on **Show
faces** so you can see what it found.

- Do the boxes land on faces?
- **If it misses faces, turn Face confidence _down_, not up.** This is
  backwards from what you would expect and it is the setting most likely to
  be wrong for your photographs.
- Do you ever see a box on something that is **not** a face? That is the
  one I most want to hear about.
- Does it correctly flag someone who blinked?
- Faces that are out of focus are ignored on purpose. Tell me if you would
  rather they were not.

### 4. The review queue

`R` shows only the frames the app thinks have a problem, each with a
stated reason.

- Are the reasons fair, or is it flagging photographs that are fine?
- Is it missing obviously bad frames?
- A night shoot or a deliberately dark photograph is a good test — those
  used to get flagged wrongly.

### 5. Screening the RAWs

`Ctrl+Shift+A` re-checks the whole folder against the actual RAW data
rather than the camera's preview. It is slow on purpose — start it and go
and make coffee.

- How long did it take, and how many photographs?
- **Could you keep working while it ran?** That is the thing to watch.
- Did the numbers change much afterwards?

### 6. Changing shoots

`Ctrl+O`, or the **Open…** button at the top of the side panel.

- Switch folders and come back. Are your ratings still there?
- Try switching **while a RAW screening is running**. That is the roughest
  thing you can do to it.

### 7. Mixed RAW + JPEG folders

If you shoot RAW+JPEG, the pair should behave as one photograph.

- Does rating one affect both?
- Under **Showing** in the panel, does it say which file you are looking
  at, and does that match what you see?

### 8. From the terminal, if that is your thing

The newest part, and the one most likely to still have edges.

- `photocull --help` — does it tell you what you need?
- Start it from a shell and press **`Ctrl+C`**. It should quit at once.
- `photocull /path/to/shoot --scan` measures the whole folder and prints a
  table, without opening a window. Do the verdicts match what you see when
  you open the same folder normally?
- `photocull /path/to/shoot --scan --json | jq -r 'select(.flagged) | .frame'`
  if you have `jq`.
- It writes nothing unless you add `--write-scores` or `--reject-below`,
  and even those only touch XMP sidecars. If you find anything that
  modifies a photograph without asking, that is the most important bug you
  could find and I want to know immediately.

---

## Telling me what happened

Anything is useful. A sentence is fine. If you can, include:

- **What you did** — the keys, the folder, roughly how many photographs
- **What you expected**, and **what happened instead**
- **Your camera and file type** (`.NEF`, `.CR3`, `.ARW`, JPEG…)
- **Your operating system**
- A screenshot if it was something visual

Especially worth reporting:

- Anything that **crashed, froze, or made you wait**
- Any number that seemed **wrong or meaningless**
- Any wording you had to read twice
- Anything you **could not find** but wanted

### Known already, no need to report

- A face photographed **upside down** may be scored as blinking.
- Canon autofocus-point display is unverified.
- Very small background faces, under about 20 pixels wide in the preview,
  get no eye score.
- The GPU decode option does nothing yet; it falls back to the CPU.

---

## If it will not start

- **The window is blank or nothing opens** — check the folder actually
  contains photographs. Subfolders are not searched; open the folder the
  photographs are directly inside.
- **The metadata panel says exiftool is missing** — install it
  (`perl-image-exiftool` on Arch, `libimage-exiftool-perl` on Debian and
  Mint, `brew install exiftool` on macOS). Everything else works without
  it.
- **Your RAW files are invisible** — tell me the extension. The list of
  recognised RAW formats is broad but not infinite.

Thank you. Genuinely — the useful bugs have all come from someone using
this on their own photographs and saying "that is odd".
