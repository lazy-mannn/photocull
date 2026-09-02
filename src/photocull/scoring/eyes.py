"""Face finding and eye-open scoring.

Two models, and they do different jobs. Knowing which is which matters,
because for a long time this file used one model for both and found nothing.

**Finding faces: YuNet** (`face_detection_yunet`, ~228KB, OpenCV's DNN
module). An anchor-free detector with a feature pyramid inside it, so one
pass covers faces from close-up to across a room.

**Scoring eyes: MediaPipe Face Landmarker.** Handed a crop around a face,
it emits 478 landmarks and ~52 blendshapes, of which two matter:
`eyeBlinkLeft` and `eyeBlinkRight`.

**Why the split, and what it replaced.** The landmarker is a *bundle* — its
own face detector is BlazeFace short-range, built for selfie distance, and
it squashes whatever it is given to 128x128 before looking. So what decided
whether a face was found was the fraction of the frame it filled, not its
pixel size. Measured by resizing crops of one frame to an identical 1024px
width and changing only the framing: a face filling ~12% of the width
scored 0, ~15% scored 1, ~20% scored 2. The same frame at 512, 1024, 2560,
4096 and its native 6036px found zero at every one — resolution was never
the lever.

A photograph of a room puts a foreground face at about a twelfth of the
width. On a 231-frame folder of party photographs the whole-frame search
found faces in **0 of 20** sampled frames.

That was worked around by searching a pyramid of overlapping tiles, so a
distant face filled enough of *some* tile. It worked — 45 faces over the
same 20 frames — but it cost 21 detector passes a frame, and because the
landmarker cannot be run without its detector, overlapping tiles recomputed
478 landmarks for the same face several times over and the merge threw all
but one away. Measured against what replaced it:

| | faces scored | median |
|---|---|---|
| tile pyramid, 21 passes | 45 | 83ms |
| YuNet + crops, 1 pass | **68** | **66ms** |

More faces and less time, so the pyramid is gone. Two things about YuNet
that shape the code below:

* **It is upright-only.** Rotated 90, 180 or 270 degrees it finds nothing
  at all — measured on two frames, every angle, zero. So the retry for
  bodies that write no orientation tag (the D5600 writes none, ever) is
  still needed, and is now one cheap pass per angle.
* **Its confidence threshold is load-bearing.** At 0.6 it put a box on a
  clothing rather than a face. At 0.9 it found 8 of 8 people in a group shot, 2
  of 2 in a portrait and 3 real faces in a hall where the pyramid found
  none, with no false positives in any of them. Hence DETECT_CONFIDENCE.

**The blendshape does not saturate, and assuming it did broke the flag.**
A shut eye does not score 1.0. Measured over ten faces on a real shoot,
the blink score for an eye that is visibly closed peaked at 0.46, so
`1 - blink` for a closed eye landed at 0.54-0.62 while open eyes sat at
0.73-0.99. The first threshold here was 0.3 — chosen from the assumption
that a blink saturates — and it could not fire on any frame ever taken.
See EYES_CLOSED_BELOW.

**Opt-in, because this is the only thing here that touches the network.**
Both models download once and then live in the config directory. Nothing
else in this app makes a request, so turning it on is a decision the user
makes rather than one that happens to them.

Every failure path returns None rather than raising: no mediapipe, no
OpenCV DNN, no model, no network, no face. A frame with no eye score is a
frame judged on its other measurements, which is exactly what happened
before any of this existed.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import numpy as np

# MediaPipe logs its delegate setup to stderr on first use, which lands in
# the middle of the app's own output for no benefit to anyone running a
# cull. Set before the first import of mediapipe, below.
os.environ.setdefault("GLOG_minloglevel", "2")

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)
MODEL_FILENAME = "face_landmarker.task"

FINDER_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
FINDER_FILENAME = "face_detection_yunet.onnx"

DOWNLOAD_TIMEOUT_SECONDS = 60

# Two thresholds, and they do opposite jobs. YuNet scoops generously and
# the landmarker is the filter that decides what was really a face.
#
# **The scoop.** How sure YuNet has to be. Low on purpose: it was 0.9 and
# that dropped real faces, including a large, sharp, close-up face — the
# easiest possible case — which measured exactly 0.90. Against the tile
# pyramid this replaced, 0.9 found fewer faces on 10 frames of 77; at 0.80
# that fell to 1, and lower still costs nothing because of the filter below.
DEFAULT_DETECT_CONFIDENCE = 0.6
DETECT_NMS = 0.3

# **The filter.** The landmarker's own confidence, raised from its default
# of 0.5. This is what makes a generous scoop safe, and it is the number
# that had to be found rather than assumed: at 0.5 a YuNet box on a patch
# of patterned clothing produced blendshapes and scored 0.55 — below the
# closed-eyes threshold, so a false face would have flagged a keeper. At
# 0.85 it starts rejecting real faces instead. Measured across five frames
# of known content, 0.7 was the only value that got every one of them right
# at every scoop setting.
#
# A face this rejects is a face with no usable eye score, which is the
# honest answer for the case it mostly rejects: a background face at
# shallow depth of field, too blurred to tell a blink from a squint.
VERIFY_CONFIDENCE = 0.7

# How much of the frame the detector is shown, by long edge. This is the
# quality/cost knob: YuNet finds smaller faces in a larger input, and the
# cost is roughly linear in pixels. Measured over 20 frames of a real
# party shoot, detection alone:
#
#   640 -> 30 faces, 15/20 frames,   5ms
#  1600 -> 70 faces, 20/20 frames,  33ms
#  2560 -> 81 faces, 20/20 frames, 104ms
SEARCH_SIZES = {
    "near": 640,
    "normal": 1600,
    "crowd": 2560,
}
DEFAULT_SEARCH_DEPTH = "normal"

# Named for the size of face they reach, because that is the question
# somebody asks when the panel says no face — not how many pixels the
# detector was handed.
EYE_SEARCH_DEPTH_LABELS = {
    "near": "close-up faces only (fastest)",
    "normal": "most faces (recommended)",
    "crowd": "small and distant faces (slowest)",
}

# How much wider than the detected box the crop handed to the landmarker
# is. The landmarker runs its own detector on that crop, so the face has
# to fill it without being cut off. 1.4, 1.8 and 2.4 all scored 68 of 70
# found faces, so this is the cheapest of three equals.
CROP_PADDING = 1.4

# As given, then a quarter turn each way, and only when nothing was found.
# 180 is deliberately absent: the failure being recovered from is a body
# that recorded no orientation at all, and such a body was held either
# level or on end.
ROTATION_RETRIES = (1, 3)

# Blendshape names the landmarker emits for a closed eye.
BLINK_SHAPES = ("eyeBlinkLeft", "eyeBlinkRight")

# How many faces are scored, largest first. Unlike the old pyramid, cost
# here really is per face — each one is a crop and a landmarker pass — so
# this is a genuine cap rather than a formality.
DEFAULT_MAX_FACES = 10


def search_depth_label(depth: str) -> str:
    """The depth as the side panel says it, without the settings aside.

    Derived from the settings labels rather than kept as a second table:
    two lists of names for the same three things drift, and the one that
    drifts is the one nobody is looking at.
    """
    label = EYE_SEARCH_DEPTH_LABELS.get(
        depth, EYE_SEARCH_DEPTH_LABELS[DEFAULT_SEARCH_DEPTH]
    )
    return label.split(" (")[0]


@dataclass
class FaceResult:
    """What one detection pass found."""
    eye_open: float               # 0-1, higher = wider open; the largest face
    face_count: int
    # Largest face as (x, y, w, h) in pixels of the array that was passed
    # in, for narrowing a sharpness measure to the subject.
    face_box: tuple[int, int, int, int]
    # Quarter-turns counter-clockwise the frame had to be turned before a
    # face appeared. Non-zero is hard evidence the frame is displayed on
    # its side, which no camera tag was able to tell us.
    found_at_turns: int = 0
    # Every face that produced a usable score, largest first, so
    # `eye_open_all[0]` is `eye_open`. The caller decides whether a frame is
    # judged on its subject or on everyone in it; both readings are
    # defensible and only one of them can be the default.
    eye_open_all: tuple[float, ...] = ()
    # Where each of those faces is, same order, same pixels as `face_box`.
    # Carried so the view can draw them: a detector that reports "2 faces"
    # on a frame holding nine is indistinguishable from one that is working,
    # until you can see which two it meant.
    face_boxes: tuple[tuple[int, int, int, int], ...] = ()

    @property
    def worst_eye_open(self) -> float:
        """The most closed pair of eyes in the frame."""
        return min(self.eye_open_all) if self.eye_open_all else self.eye_open


# Both models ship inside the package. They are small (3.6MB and 228KB
# together) and shipping them is what makes eye detection work on a machine
# that has never been online — the alternative was a first-run download that
# failed silently and left the feature looking broken.
#
# The download below is kept as a fallback for a source checkout where the
# files are absent, so nothing has to be fetched by hand to run the tests.
BUNDLED_MODELS = Path(__file__).resolve().parent.parent / "models"


def _bundled(filename: str) -> Path | None:
    path = BUNDLED_MODELS / filename
    return path if path.exists() and path.stat().st_size > 0 else None


def model_path(config_dir: Path) -> Path:
    return config_dir / "models" / MODEL_FILENAME


def finder_path(config_dir: Path) -> Path:
    return config_dir / "models" / FINDER_FILENAME


def _fetch(url: str, path: Path) -> Path | None:
    """Download one model, or None. Never raises."""
    if path.exists() and path.stat().st_size > 0:
        return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with urlopen(url, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            payload = response.read()
        if not payload:
            return None
        # Written via a temporary name so an interrupted download cannot
        # leave a truncated file that looks present forever after.
        partial = path.with_suffix(path.suffix + ".partial")
        partial.write_bytes(payload)
        partial.replace(path)
        return path
    except (URLError, OSError, TimeoutError):
        return None


def ensure_model(config_dir: Path, download: bool = True) -> Path | None:
    """The eye-scoring model: bundled, else already fetched, else fetch."""
    bundled = _bundled(MODEL_FILENAME)
    if bundled is not None:
        return bundled
    path = model_path(config_dir)
    if path.exists() and path.stat().st_size > 0:
        return path
    return _fetch(MODEL_URL, path) if download else None


def ensure_finder(config_dir: Path, download: bool = True) -> Path | None:
    """The face-finding model: bundled, else already fetched, else fetch."""
    bundled = _bundled(FINDER_FILENAME)
    if bundled is not None:
        return bundled
    path = finder_path(config_dir)
    if path.exists() and path.stat().st_size > 0:
        return path
    return _fetch(FINDER_URL, path) if download else None


class EyeOpenDetector:
    """Finds faces with YuNet, scores their eyes with MediaPipe.

    Holds one of each per worker thread. MediaPipe's task objects are not
    documented as safe to call from several threads at once, and OpenCV's
    `FaceDetectorYN` carries per-instance input-size state that two threads
    would race on. The prefetch pool runs four; one shared instance behind a
    lock would serialise every frame behind the slowest.
    """

    def __init__(self, model_file: Path, finder_file: Path,
                 max_faces: int = DEFAULT_MAX_FACES,
                 search_depth: str = DEFAULT_SEARCH_DEPTH,
                 confidence: float = DEFAULT_DETECT_CONFIDENCE):
        self.model_file = Path(model_file)
        self.finder_file = Path(finder_file)
        self.max_faces = max(1, int(max_faces))
        self.confidence = float(min(0.99, max(0.05, confidence)))
        self.search_depth = search_depth
        self.search_size = SEARCH_SIZES.get(
            search_depth, SEARCH_SIZES[DEFAULT_SEARCH_DEPTH]
        )
        self._local = threading.local()

    # ---- the two models, built per thread on first use ------------------

    def _landmarker(self):
        existing = getattr(self._local, "landmarker", None)
        if existing is not None:
            return existing
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision

        options = vision.FaceLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(self.model_file)),
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=False,
            # One per crop: the crop is built around a single face, and
            # asking for more invites the landmarker to score a bystander
            # who happens to be in the padding.
            num_faces=1,
            # The filter, not a formality — see VERIFY_CONFIDENCE.
            min_face_detection_confidence=VERIFY_CONFIDENCE,
            min_face_presence_confidence=VERIFY_CONFIDENCE,
        )
        landmarker = vision.FaceLandmarker.create_from_options(options)
        self._local.landmarker = landmarker
        return landmarker

    def _finder(self):
        existing = getattr(self._local, "finder", None)
        if existing is not None:
            return existing
        import cv2

        finder = cv2.FaceDetectorYN.create(
            str(self.finder_file), "", (320, 320),
            self.confidence, DETECT_NMS, 5000,
        )
        self._local.finder = finder
        return finder

    # ---- detection ------------------------------------------------------

    def detect(self, rgb: np.ndarray) -> FaceResult | None:
        """Eye-open score and face boxes for one frame, or None if no face.

        Faces are found once, on a copy scaled to the search size, and the
        crops handed to the landmarker are taken from the *full* array
        rather than that copy — the box only needs to be roughly right,
        while the eyes are being measured and want the detail.

        The frame is tried as given, then turned a quarter each way, because
        YuNet finds nothing at all in a rotated frame and a body that wrote
        no orientation tag hands us portraits still lying on their side.
        """
        if rgb is None or rgb.ndim != 3 or rgb.shape[2] != 3:
            return None
        try:
            import cv2

            for turns in (0, *ROTATION_RETRIES):
                frame = (
                    np.ascontiguousarray(np.rot90(rgb, turns)) if turns else rgb
                )
                boxes = self._find(frame, cv2)
                if not boxes:
                    continue
                scored = []
                for box in boxes[:self.max_faces]:
                    eye_open = self._score(frame, box)
                    if eye_open is not None:
                        scored.append((box, eye_open))
                if not scored:
                    continue

                height, width = frame.shape[:2]
                upright = tuple(
                    unrotate_box(box, width, height, turns) for box, _ in scored
                )
                return FaceResult(
                    eye_open=scored[0][1],
                    face_count=len(scored),
                    face_box=upright[0],
                    found_at_turns=turns,
                    eye_open_all=tuple(value for _box, value in scored),
                    face_boxes=upright,
                )
        except Exception:
            # A detector that fails must cost the frame its eye score and
            # nothing else — this runs in a worker thread.
            return None
        return None

    def _find(self, frame: np.ndarray, cv2) -> list[tuple[int, int, int, int]]:
        """YuNet's boxes, largest first, in `frame`'s own pixels."""
        height, width = frame.shape[:2]
        longest = max(height, width)
        if longest == 0:
            return []
        scale = min(1.0, self.search_size / longest)
        small = (
            cv2.resize(
                frame,
                (max(1, round(width * scale)), max(1, round(height * scale))),
                interpolation=cv2.INTER_AREA,
            )
            if scale < 1.0 else frame
        )
        # YuNet is an OpenCV model and expects OpenCV's channel order.
        bgr = cv2.cvtColor(small, cv2.COLOR_RGB2BGR)
        finder = self._finder()
        finder.setInputSize((bgr.shape[1], bgr.shape[0]))
        _retval, faces = finder.detect(bgr)
        if faces is None or not len(faces):
            return []
        inverse = 1.0 / scale if scale else 1.0
        boxes = [
            (int(face[0] * inverse), int(face[1] * inverse),
             max(1, int(face[2] * inverse)), max(1, int(face[3] * inverse)))
            for face in faces
        ]
        # Largest first, so index 0 is the subject and the rest are whoever
        # else is in the frame, nearest to furthest.
        boxes.sort(key=lambda box: -(box[2] * box[3]))
        return boxes

    def _score(
        self, frame: np.ndarray, box: tuple[int, int, int, int]
    ) -> float | None:
        """The eye-open score for one found face, or None if unscorable."""
        import mediapipe as mp

        crop = _padded_crop(frame, box, CROP_PADDING)
        if crop is None:
            return None
        result = self._landmarker().detect(
            mp.Image(image_format=mp.ImageFormat.SRGB, data=crop)
        )
        return _eye_open_from_blendshapes(
            getattr(result, "face_blendshapes", None) or [], 0
        )


def _padded_crop(
    frame: np.ndarray, box: tuple[int, int, int, int], padding: float
) -> np.ndarray | None:
    """The region around a face box, widened and clamped to the frame."""
    height, width = frame.shape[:2]
    x, y, box_width, box_height = box
    centre_x, centre_y = x + box_width / 2, y + box_height / 2
    half_width, half_height = box_width * padding / 2, box_height * padding / 2
    left, top = max(0, int(centre_x - half_width)), max(0, int(centre_y - half_height))
    right = min(width, int(centre_x + half_width))
    bottom = min(height, int(centre_y + half_height))
    if right <= left or bottom <= top:
        return None
    return np.ascontiguousarray(frame[top:bottom, left:right])


def unrotate_box(
    box: tuple[int, int, int, int],
    turned_width: int,
    turned_height: int,
    turns: int,
) -> tuple[int, int, int, int]:
    """A box measured in a rot90'd array, back in the original's pixels.

    `turns` counts counter-clockwise quarter turns, matching np.rot90, and
    `turned_width`/`turned_height` describe the rotated array the box came
    from. A box that survives the round trip is the only proof that the
    sharpness measure lands on the face rather than somewhere reflected
    across the frame — test_unrotate_box_matches_numpy pins it against
    np.rot90 itself rather than against this arithmetic.
    """
    x, y, width, height = box
    turns %= 4
    if turns == 1:
        return (turned_height - y - height, x, height, width)
    if turns == 2:
        return (turned_width - x - width, turned_height - y - height, width, height)
    if turns == 3:
        return (y, turned_width - x - width, height, width)
    return (x, y, width, height)


def _eye_open_from_blendshapes(blendshapes, index: int) -> float | None:
    """1 - the more closed eye, so one shut eye is enough to score low.

    The worse of the two on purpose: a portrait with one eye closed is a
    reject, and averaging would hide it behind the open one.
    """
    if index >= len(blendshapes):
        return None
    scores = {
        category.category_name: category.score
        for category in blendshapes[index]
    }
    blinks = [scores[name] for name in BLINK_SHAPES if name in scores]
    if not blinks:
        return None
    return float(max(0.0, min(1.0, 1.0 - max(blinks))))
