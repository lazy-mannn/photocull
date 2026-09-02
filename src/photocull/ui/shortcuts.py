"""The keymap and the in-app explanations, in one place.

The help overlay reads this, so a key that exists and a key that is
documented cannot drift apart — which they did once already between the
README and the window.

The concept notes are here for the same reason. The review queue and burst
grouping were both built, both worked, and both were unusable on their
first real shoot because nothing in the window said what they were doing.
"""
from __future__ import annotations

# (keys, what it does) grouped under a section heading.
SHORTCUT_SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Rating and flags", [
        ("1 – 5", "Star rating"),
        ("0", "Clear rating"),
        ("P", "Pick (press again to clear)"),
        ("X", "Reject (press again to clear)"),
    ]),
    ("Moving around", [
        ("← / →", "Previous / next frame"),
        ("Home / End", "First / last frame"),
        ("[ / ]", "Previous / next burst group"),
        ("B", "Jump to the recommended frame in this burst"),
        ("R", "Review queue — worst frames first"),
    ]),
    ("Looking closely", [
        ("Scroll wheel", "Zoom in and out, centred where you point"),
        ("+ / −", "Zoom in and out a step"),
        ("Z", "Straight to 100% (press again for fit)"),
        ("Double click", "Toggle 100% where you clicked"),
        ("Drag / Shift+arrows", "Pan while zoomed"),
        ("C", "Re-centre the zoom"),
        ("J", "Clipping overlay — red blown, blue crushed; measures the "
              "developed RAW once you are at 1:1"),
    ]),
    ("Fixing and tuning", [
        ("Ctrl+[ / Ctrl+]", "Rotate this frame (display only, remembered)"),
        ("Ctrl+T", "Set the softness threshold from this shoot"),
        (",", "Settings — applies as you change it"),
    ]),
    ("Acting on the cull", [
        ("Ctrl+S", "Write composite scores to sidecars"),
        ("Ctrl+Shift+X", "Move rejected frames to the reject folder"),
        ("Ctrl+Shift+Z", "Move them back again"),
        ("Ctrl+Shift+R", "Write rotations into the files' EXIF"),
        ("Ctrl+Shift+U", "Put the original orientation back"),
    ]),
    ("Taking your time", [
        ("Ctrl+Shift+A", "Screen the whole folder against the RAWs — "
                         "press again to stop"),
    ]),
    ("Window", [
        ("Ctrl+O", "Open a different folder"),
        ("F11", "Full screen or a normal window with its title bar"),
        ("F1 / ?", "This list"),
        ("Esc", "Leave zoom, then the review queue, then quit"),
    ]),
]

# Short explanations of the things the window decides on your behalf. Each
# one is also visible per frame in the panel beside the picture; this is
# the general rule behind the per-frame numbers.
#
# (short label for the help window's list, heading, body). The short label
# exists because the headings are sentences, and a sentence in a 180px
# column is three wrapped lines that all begin with "How".
CONCEPT_NOTES: list[tuple[str, str, str]] = [
    ("Bursts", "How bursts are grouped",
     "Frames join the same burst when they were shot within the burst gap of "
     "each other (2s by default) AND look alike to a perceptual hash "
     "(distance ≤ 8 out of 64). Both are required, so a pause in shooting or "
     "a change of subject starts a new group. Grouping is sequential, in "
     "capture order, using sub-second timestamps — one-second timestamps "
     "cannot separate frames shot 0.28s apart.\n"
     "The ★ recommendation is the highest-scoring frame in the group and "
     "appears only once every frame in it has been measured. It is never "
     "applied for you."),
    ("Review queue", "How the review queue decides",
     "R shows only flagged frames, worst first. A frame is flagged when its "
     "sharpest region scores below the softness threshold, or more than 2% of "
     "its pixels are blown, or more than 15% are crushed. Highlights and "
     "shadows are budgeted separately on purpose: a blown highlight is lost "
     "data at any exposure, while crushed shadows are what a night shoot is "
     "meant to look like.\n"
     "Every frame's verdict, with the numbers behind it, is in the Review row "
     "of the panel beside the picture, and the status bar counts the queue by "
     "fault. If it flags too much, the threshold is wrong for your lens and "
     "subject rather than the shoot being bad — Ctrl+T sets it from this "
     "shoot's own sharpness.\n\n"
     "By default those measurements come from the camera's own preview, "
     "which is fast. Ctrl+Shift+A re-measures the folder from the raw sensor "
     "data instead, which is the stricter test — see \"Screening the RAWs\"."),
    ("Clipping overlay", "What J is measuring",
     "J paints clipped pixels onto the picture: red where highlights are "
     "blown, blue where shadows are crushed. What it measures depends on "
     "what is on screen, and the status chip says which — \"CLIP camera\" "
     "for the body's own rendering, \"CLIP RAW\" for developed sensor "
     "data.\n\n"
     "Zooming past the resolution the preview holds switches it to the "
     "developed RAW, measured on the part of the frame you are looking at. "
     "That is the test that answers \"is this recoverable\": a highlight "
     "the camera's JPEG threw away may still be sitting in the raw file, "
     "and one that is blown here is gone.\n\n"
     "So the overlay and the Clipping figure beside the picture can be two "
     "different measurements. When they are, the panel says so — \"J shows "
     "the RAW\" or \"J shows the camera's\" — rather than leaving a red "
     "frame next to a figure of 0%. Set the preview source to \"Develop the "
     "RAW\", or run a RAW screening, and they agree again."),
    ("The 1:1 view", "Why the 1:1 view can look different",
     "Browsing shows the camera's own preview: a JPEG the body rendered, "
     "with its picture control, tone curve and noise reduction baked in. "
     "Zooming develops the raw sensor data instead, with none of that "
     "styling — so the picture gets noticeably darker and flatter, and shows "
     "the sensor noise the JPEG engine was hiding.\n\n"
     "Nothing has been altered. The darker one is what the sensor recorded; "
     "the brighter one is the camera's interpretation of it. Every raw "
     "editor does the same thing.\n\n"
     "This only happens on a frame that has a RAW. A JPEG-only frame looks "
     "identical at every zoom level, because there is nothing else to "
     "switch to.\n\n"
     "Two settings change this, both under Image. Auto brightness "
     "brightens each developed frame to fill the tonal range, which makes "
     "the two look much closer; it is off by default because the amount is "
     "worked out per frame, so two frames of the same scene can land at "
     "different brightnesses and stop being comparable. Preview source set "
     "to \"Develop the RAW\" goes the other way and browses the developed "
     "frame too, so there is no jump at all — at about six times the cost "
     "per frame. The denoise control beside the picture handles the "
     "noise."),
    ("Screening the RAWs", "Screening the RAWs",
     "Ctrl+Shift+A measures every frame in the folder from its raw sensor "
     "data rather than from the camera's preview, in the background, and "
     "feeds the results to the review queue. Press it again to stop; press "
     "it once more to carry on from where it stopped.\n\n"
     "It exists because the two disagree about exposure, and the raw file "
     "is the one that decides what can be recovered. The camera's preview "
     "has a picture control and a tone curve baked into it: a highlight "
     "that reads as blown there may still be sitting in the raw data, and "
     "the frame is fine. A highlight that is blown in the raw data is gone.\n\n"
     "It is slow — about six times the work per frame — so it is built to "
     "be started and left alone. Nothing freezes, nothing is written to "
     "disk, and no original is touched: the results live in this session "
     "and Ctrl+S is still the only thing that puts a score in a sidecar.\n\n"
     "While it runs, the status bar counts frames done. Afterwards it says "
     "how much of the folder was screened, because that is what the queue "
     "is now judging — and any frame it covered says \"from the RAW\" on "
     "the Review row beside the picture.\n\n"
     "One thing to know afterwards: the verdicts are the RAW's, but you "
     "are still browsing whatever the preview source says, so the picture "
     "and the verdict can be different pixels. Setting the preview source "
     "to \"Develop the RAW\" — there is a button for it on the screening "
     "page — makes them agree, and is instant for as much of the pass as "
     "is still in memory, because these are the frames it developed."),
    ("Rotating", "Rotating a frame",
     "Ctrl+[ and Ctrl+] turn the frame on screen and remember it in the "
     "sidecar. Nothing is rewritten and no pixels move — it is a note that "
     "this frame's camera tagged it wrongly. Some bodies record no rotation "
     "at all for frames shot pointing up or down, and then no viewer can know "
     "which way is up without being told.\n\n"
     "That note is private to this app, so the frame is still sideways in "
     "darktable and in your file manager. Ctrl+Shift+R writes the correction "
     "into the files' EXIF Orientation, where everything reads it. It is the "
     "only operation here that modifies an original, it asks first, it "
     "changes one tag and no pixels, and Ctrl+Shift+U puts back exactly what "
     "was there before."),
    ("Eyes closed", "Eyes closed",
     "Only measured when eye detection is switched on in settings, and only "
     "on frames where a face was actually found. The score is how open the "
     "less-open eye is. It does not run from 0 to 1 in practice: closed eyes "
     "land around 0.55 to 0.62 and open eyes around 0.73 to 0.99, so the "
     "threshold sits at 0.68 in the gap between them. The gap is narrow, so "
     "move it in settings if your own frames disagree."),
]
