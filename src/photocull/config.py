"""Application configuration: paths, cache sizing, platform defaults."""
from __future__ import annotations

import json
import os
import platform
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import psutil

from photocull.decode.base import NR_OFF, PREVIEW_EMBEDDED, FullDecodeOptions
from photocull.scoring.composite import EYES_CLOSED_BELOW
from photocull.scoring.eyes import (
    DEFAULT_DETECT_CONFIDENCE, DEFAULT_MAX_FACES, DEFAULT_SEARCH_DEPTH,
)
from photocull.scoring.exposure import (
    ALL_CHANNELS, HIGHLIGHT_CLIP_VALUE, SHADOW_CLIP_VALUE, ClippingConfig,
)

APP_NAME = "photocull"

# Fraction of total system RAM to budget for the decoded full-res image cache.
# Conservative on purpose so the app never starves the OS or other apps.
DEFAULT_CACHE_RAM_FRACTION = 0.35
MIN_CACHE_BYTES = 512 * 1024 * 1024              # 512 MB floor, even on small machines
MAX_AUTO_CACHE_BYTES = 32 * 1024 * 1024 * 1024   # 32 GB auto-calculated ceiling; user can override higher manually


def default_config_dir() -> Path:
    """Platform-appropriate config directory (Linux, Mac, and Windows-safe)."""
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if system == "Windows":
        base = os.environ.get("APPDATA", str(Path.home()))
        return Path(base) / APP_NAME
    # Linux and everything else: XDG convention
    base = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    return Path(base) / APP_NAME


def auto_cache_budget_bytes() -> int:
    """Calculate a sane default cache budget from total system RAM.

    Scales with available hardware so the same code works on an 8 GB laptop
    and a 64 GB workstation without editing anything.
    """
    total_ram = psutil.virtual_memory().total
    budget = int(total_ram * DEFAULT_CACHE_RAM_FRACTION)
    return max(MIN_CACHE_BYTES, min(budget, MAX_AUTO_CACHE_BYTES))


# Bumped whenever a *default* changes. Without this, the settings file
# written on first run pins every default forever: a user who has run the
# app once keeps the old value of every field they never touched, and a
# fixed default silently does not reach them. See SUPERSEDED_DEFAULTS.
SETTINGS_VERSION = 2

# For each version, the defaults it shipped that have since changed. On
# load, a stored value equal to the default of its era is dropped and the
# current default takes over — "you never changed this" — while a value
# that differs is the user's own choice and is kept.
SUPERSEDED_DEFAULTS: dict[int, dict[str, object]] = {
    1: {
        # Counted a saturated blue sky as blown, which flagged every frame
        # with sky in it. See scoring/exposure.py.
        "highlight_clip_rule": "any",
        # A fixed sharpness threshold, which flagged 34 of 41 frames on a
        # real mixed folder. 0 now means "derive it from this shoot".
        "review_queue_blur_threshold": 100.0,
    },
}


@dataclass
class Settings:
    settings_version: int = SETTINGS_VERSION
    cache_budget_bytes: int | None = None    # None = auto-calculate from RAM
    prefer_gpu_decode: bool = True
    # "embedded" | "jpg_sibling" | "full_decode". The first two are the
    # camera's own rendering and cost tens of milliseconds; the third
    # develops the sensor data for every frame you browse past, which is
    # what the file really holds. Measured on a 20MP NEF: 122ms embedded
    # against 723ms full, so ~6x, and it is the whole shoot not one frame.
    raw_preview_source: str = PREVIEW_EMBEDDED

    # What counts as clipped. Both rules require all three channels: these
    # fractions are measured on the camera's 8-bit preview, where a
    # saturated colour reaches the threshold in one channel without being
    # clipped at all. See scoring/exposure.py for the measured effect on a
    # real shoot — the any-channel rule called 29% of a blue-sky frame
    # blown against a 5% reality.
    highlight_clip_value: int = HIGHLIGHT_CLIP_VALUE
    shadow_clip_value: int = SHADOW_CLIP_VALUE
    highlight_clip_rule: str = ALL_CHANNELS  # "any" | "all"
    shadow_clip_rule: str = ALL_CHANNELS

    # Review-queue thresholds. Highlights and shadows are budgeted
    # separately: a blown highlight is a fault at any exposure, while
    # crushed shadows are what a night shoot is meant to look like.
    # 0 = adapt to the shoot in front of you, which is the default because a
    # fixed number provably cannot work: on a real mixed folder, sharp frames
    # measured anywhere from 180 to 3,143 while a correctly-exposed star field
    # measured 20, and a threshold of 100 flagged 34 of 41 frames. See
    # scoring.composite.suggest_blur_threshold.
    review_queue_blur_threshold: float = 0.0         # sharpness below this = flagged
    review_queue_highlight_threshold: float = 0.02   # >2% blown = flagged
    review_queue_shadow_threshold: float = 0.15      # >15% crushed = flagged
    # Eye-open score below this = flagged, when a face was found at all.
    # A setting rather than a constant because the two classes are only
    # 0.11 apart on the one shoot it has been measured against — see
    # scoring.composite.EYES_CLOSED_BELOW for that measurement.
    review_queue_eye_open_threshold: float = EYES_CLOSED_BELOW

    # Browsing performance. A preview decode measured ~140ms per frame on a
    # 20MP NEF, so previews are decoded off the UI thread and kept warm
    # around the cursor rather than fetched on demand.
    prefetch_radius: int = 4                 # frames kept warm each side of the cursor
    prefetch_threads: int = 0                # 0 = auto from CPU count
    preview_max_edge: int = 2560             # downscale previews to this long edge for display

    # Zoom. A full demosaic is ~700ms and ~72MB on a 24MP body (the array
    # is 3 bytes a pixel, so it scales with the sensor, not the file: a 24MB
    # NEF decodes to 72MB), far too heavy to fetch on
    # keypress, so it starts in the background on arrival at a frame. Only
    # a small window is kept warm because of the size.
    zoom_prefetch_radius: int = 1

    # Ctrl+Shift+A screens the whole folder against the developed RAW
    # rather than the camera's preview. 0 = auto, which leaves a core for
    # the browsing prefetch so the app stays usable while it runs. The cap
    # is about memory, not cores: see ui/screening.py.
    screening_threads: int = 0

    # Eye-open detection. Off by default because it costs real time in the
    # background worker (26-142ms a frame, depending on search depth) and
    # most culls do not need it — not because of a download: both models
    # ship inside the package and nothing is fetched.
    detect_eyes: bool = False
    # How many faces the detector is asked to find. Cost is per face
    # actually present, not per slot, so raising this is free on a portrait
    # and only paid for on a frame that really does hold a crowd.
    eye_max_faces: int = DEFAULT_MAX_FACES
    # How hard to look for faces. The detector needs a face to fill about a
    # sixth of what it is shown, so the frame is searched in tiles at
    # several sizes; this picks how fine the finest tiles get. "near" is a
    # frame or two of people, "normal" a group, "crowd" a room. Measured on
    # a 2560px preview of a room: ~25ms, ~80ms and ~260ms a frame, and on a
    # frame with two large faces all three found both. It is a setting
    # because the cost is real and only the person looking at the shoot
    # knows how far away the people in it were.
    eye_search_depth: str = DEFAULT_SEARCH_DEPTH

    # Draw a box round every face the detector found, with its eye score.
    # Off by default because it is drawn over the photograph and culling is
    # looking at the photograph — but it is the only way to tell "no face
    # found" apart from "found the wrong thing", and the only way to see
    # which face a flag came from on a group shot.
    show_face_boxes: bool = False

    # How generously the face finder scoops. It does not decide what counts
    # as a face on its own — the eye model is the filter, and rejects a box
    # it cannot find eyes in (see VERIFY_CONFIDENCE). So this can be low.
    # Lower it further to catch faces that are turned, small or softly
    # focused; raise it if you see a box on something that is not a face.
    # Turn on "Show faces" to judge — that is what it is for.
    eye_detect_confidence: float = DEFAULT_DETECT_CONFIDENCE

    # Judge the frame on everyone in it, rather than on its subject.
    # Off by default: the largest face is the person the frame is of, and
    # flagging a keeper because someone thirty metres behind them blinked
    # is the kind of false positive that makes a review queue ignorable.
    # Worth turning on for group shots, where the whole point is that
    # nobody blinked.
    eye_check_all_faces: bool = False

    # How the RAW is developed for the 1:1 view. Both default to "what the
    # file says" rather than "what looks nice" — see FullDecodeOptions.
    raw_auto_brightness: bool = False
    raw_noise_reduction: str = NR_OFF        # "off" | "light" | "strong"

    # Burst grouping. Sub-second timestamps matter: DateTimeOriginal is
    # 1-second resolution and bursts fire faster than that.
    burst_time_window_seconds: float = 2.0
    burst_hash_distance: int = 8

    # Full screen, which is how a culling window should open: nothing sits
    # next to the photograph. F11 toggles, and windowed gives you the title
    # bar with its minimise and close buttons back.
    start_fullscreen: bool = True
    # Folders opened before, most recent first, for the start screen. Paths
    # rather than anything richer: a folder that has since been moved or
    # unplugged should show as gone, not resurrect stale counts.
    recent_folders: list[str] = field(default_factory=list)

    # Width of the side panel, in pixels. Remembered because it is a
    # workspace choice rather than a preference: you set it once for your
    # screen. Nothing in the panel is allowed to change it — see
    # ui/analysis_panel.py for why that needed saying.
    side_panel_width: int = 380

    # Rejects are moved here, inside the shoot folder, by an explicit
    # confirmed action. Never deleted.
    rejected_subfolder: str = "_rejected"

    def effective_prefetch_threads(self) -> int:
        if self.prefetch_threads > 0:
            return self.prefetch_threads
        # Decode is libraw/Pillow C code, so it genuinely parallelises, but
        # more than a handful of threads just competes with the UI thread.
        return max(2, min(4, (os.cpu_count() or 2)))

    def effective_cache_bytes(self) -> int:
        return self.cache_budget_bytes if self.cache_budget_bytes is not None else auto_cache_budget_bytes()

    def full_decode_options(self) -> FullDecodeOptions:
        return FullDecodeOptions(
            auto_brightness=self.raw_auto_brightness,
            noise_reduction=self.raw_noise_reduction,
        )

    def clipping_config(self) -> ClippingConfig:
        return ClippingConfig(
            highlight_value=self.highlight_clip_value,
            shadow_value=self.shadow_clip_value,
            highlight_rule=self.highlight_clip_rule,
            shadow_rule=self.shadow_clip_rule,
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))

    @classmethod
    def load(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            # A corrupt or unreadable settings file must not stop the app
            # starting; defaults are always usable.
            return cls()
        # Ignore keys this version doesn't know about, so a settings file
        # written by a newer build doesn't stop an older one from starting.
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in data.items() if k in known}
        return cls(**migrate(data))


# Which cached work a settings change invalidates. Kept next to the fields
# themselves because the failure mode is silent: change the clipping
# threshold, see nothing move, and conclude the setting does not work — when
# in fact every frame on screen was measured under the old one and the
# cache is handing it straight back.
# `raw_preview_source` is deliberately absent: the preview cache is keyed by
# source, so changing it selects a different entry rather than making the
# existing ones wrong. Switching modes is therefore instant for anything
# already decoded under the mode you switch to — which, after a RAW
# screening, is most of the shoot.
PREVIEW_AFFECTING_FIELDS = frozenset({
    "preview_max_edge", "prefer_gpu_decode", "detect_eyes",
    "eye_max_faces", "eye_check_all_faces", "eye_search_depth",
    "eye_detect_confidence",
    "highlight_clip_value", "shadow_clip_value",
    "highlight_clip_rule", "shadow_clip_rule",
})
FULL_DECODE_AFFECTING_FIELDS = frozenset({
    "prefer_gpu_decode", "raw_auto_brightness", "raw_noise_reduction",
})
# A RAW screening pass is minutes of work, so it is thrown away only by a
# change that genuinely alters what it measured: the pixels it developed
# (the full-decode options), the size it measured them at, or what counts
# as a clipped pixel. Deliberately *not* the review thresholds — those are
# applied when a frame is flagged, not when it is measured, so tuning the
# queue after a screening keeps the screening. `raw_preview_source` is
# absent for the same reason: the pass forces a full decode whatever
# browsing is set to.
SCREENING_AFFECTING_FIELDS = (
    (PREVIEW_AFFECTING_FIELDS - {"raw_preview_source"}) | FULL_DECODE_AFFECTING_FIELDS
)


def migrate(data: dict) -> dict:
    """Drop stored values that are only there because they were once the
    default, so a corrected default actually reaches an existing user.

    A file written before versioning is version 1 by definition — it is the
    only version that existed.
    """
    stored_version = int(data.get("settings_version", 1) or 1)
    migrated = dict(data)
    for version in range(stored_version, SETTINGS_VERSION):
        for field_name, old_default in SUPERSEDED_DEFAULTS.get(version, {}).items():
            if migrated.get(field_name) == old_default:
                migrated.pop(field_name)
    migrated["settings_version"] = SETTINGS_VERSION
    return migrated


def changed_fields(before: Settings, after: Settings) -> set[str]:
    """Names of the settings that differ between two snapshots."""
    return {
        f.name for f in fields(Settings)
        if f.name != "settings_version" and getattr(before, f.name) != getattr(after, f.name)
    }


def settings_path() -> Path:
    return default_config_dir() / "settings.json"


def load_settings() -> Settings:
    """Load settings, writing the defaults out on first run.

    Writing the file on first run is what makes the knobs discoverable —
    there is no settings UI for every field, and an empty config directory
    tells you nothing about what can be changed.
    """
    path = settings_path()
    settings = Settings.load(path)
    if not path.exists():
        try:
            settings.save(path)
        except OSError:
            pass  # read-only home, sandbox, etc. — defaults still work
    return settings
