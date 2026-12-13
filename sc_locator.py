#!/usr/bin/env python3
"""
sc_locator.py - Star Citizen coordinate locator

Reads the r_DisplayInfo debug text off the screen (screen capture + OCR only,
no game memory access), converts the planet-frame position into latitude /
longitude / height, and guides you back to saved waypoints with distance,
bearing and a turn hint.

Enable the debug HUD in the game console (~) with:
  r_DisplayInfo 2
The position row it prints looks like:
  Zone: <name> Pos: X Y Z
Coordinates are local to the body's ObjectContainer, so they are unaffected
by the planet's orbit and rotation. The HUD does not print a radius, so it is
looked up from BODY_RADII using the zone name.

Usage:
  python sc_locator.py
No arguments: the installed .exe has no console, so there is no command line.
Finding the HUD text on screen and the diagnostic log are in Settings > Other.

Left-click the pin to save (in the New waypoint window), right-click it to
open the panel; drag the readout
with the left mouse button to move it.
"""
import ctypes
import functools
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from difflib import SequenceMatcher
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:            # the maths lives beside this file
    sys.path.insert(0, str(HERE))
import databackup                        # noqa: E402
import discordshare                      # noqa: E402
import heightmap                         # noqa: E402
import maps                              # noqa: E402
import spin_analysis as spin             # noqa: E402
import starmap                           # noqa: E402
import stations                          # noqa: E402
import subtypes                          # noqa: E402
import survey                            # noqa: E402
import traces                            # noqa: E402
import updater                           # noqa: E402

# The program folder is replaced by every update and removed by an uninstall,
# so the .exe keeps your data in a folder of its own. BUNDLE is where the
# packed language data lives.
FROZEN = getattr(sys, "frozen", False)
BUNDLE = Path(getattr(sys, "_MEIPASS", HERE))
if FROZEN:
    HERE = (Path(os.environ.get("LOCALAPPDATA")
                 or Path.home() / "AppData" / "Local") / "SC Locator")
    HERE.mkdir(parents=True, exist_ok=True)

ICON_FILE = BUNDLE / "icon.ico"          # packed into the .exe, see the spec
CONFIG_FILE = HERE / "locator_config.json"
WAYPOINT_FILE = HERE / "waypoints.json"
BODIES_FILE = HERE / "bodies.json"       # what landing on a body taught us
STATIONS_FILE = HERE / "stations.json"   # UEX's station list, re-fetched weekly
HEIGHTMAP_FILE = HERE / "heightmap.json" # ground heights from survey mode
SURVEY_FILE = HERE / "survey.json"       # the last survey square, to resume
TRACES_FILE = HERE / "traces.json"       # railways traced, see traces.py
SUBTYPES_FILE = HERE / "subtypes.json"   # the SUBs in use, see subtypes.py
MAPS_FILE = HERE / "maps.json"           # maps kept to print, see maps.py
# Webhooks and read token, the org's secrets: left out of backups (not in
# data_files) and kept without copies in bak/. A wipe still deletes it.
DISCORD_FILE = HERE / "discord.json"
# Your link key, link channel, lists and share histories: backed up, so a
# new PC keeps the key and does not post everything again as new. A
# backup without it (older ones, the sample data) leaves it as it is.
DISCORD_ID_FILE = HERE / "discord-id.json"
BACKUP_DIR = HERE / "bak"
LOG_FILE = HERE / "session.log"          # Settings > Other > Diagnostic log
# The main window's background pictures: your own in BACKGROUND_DIR, the
# packed default in the bundle's (the same folder when run from source).
BACKGROUND_DIR = HERE / "backgrounds"
BACKGROUND_DIRS = tuple(dict.fromkeys((BACKGROUND_DIR,
                                       BUNDLE / "backgrounds")))
DEFAULT_BACKGROUND = "starfield-3840x2160.png"
BACKUP_KEEP = 30                         # versions of each file kept in bak/
# How often a running survey is written out. Each write also keeps a backup,
# so thirty of them cover the last hour.
HEIGHTMAP_SAVE_SECONDS = 120.0
TRACES_SAVE_SECONDS = 30.0               # and a running trace
# Fastest a survey sample may have moved since the last fix. Flight in
# atmosphere stays well under it; a misread coordinate moves the fix hundreds
# of km in a second.
SURVEY_MAX_SPEED = 3000.0                # m/s
# Fastest a trace point may climb or drop since the last one. The metro
# changed height at ~20 m/s; a misread digit, by kilometres in seconds.
TRACE_MAX_CLIMB = 100.0                  # m/s
# The fastest a trace point may have moved, by kind: max_speed and max_gap
# in traces.KINDS.
# This many fixes dropped in a row and the overlay says the trace has lost
# track: every fix is now judged against a point it has walked away from.
TRACE_LOST_DROPS = 5
# A survey starting this close to a survey waypoint does not add another.
SURVEY_MARK_SPACING_M = 5000.0

TESS_PSM = 6                             # one uniform block of text

DEFAULT_CONFIG = {
    "monitor": 1,                        # mss monitor index (1 = primary)
    # left, top, right, bottom as screen fractions. The HUD block is pinned to
    # the top-right corner, but how far down the CamPos row sits depends on how
    # many rows precede it, which varies by location and graphics settings. So
    # this starts at the very top rather than guessing an offset. Settings >
    # Other > Find HUD text narrows the sides to your own screen.
    "region": [0.60, 0.00, 1.00, 0.28],
    "log": False,                        # the diagnostic log, session.log
    # Settings > Other: the overlay on screen, and the maps keeping you in
    # view. Kept, so a second screen without the HUD stays that way.
    "hud_on": True,
    "follow_me": True,
    # Which sections of the HUD panel and of the star map's left menu were
    # left open or folded by hand: {section: open}. One missing starts
    # folded.
    "hud_sections": {},
    "menu_sections": {},
    # The main window's menu / collapse button: collapsed shows only the
    # open tab's map or list, without the tabs and side panels.
    "menu_collapsed": False,
    # Settings > Other > Background: a picture's file name in
    # BACKGROUND_DIRS, or "(none)" for the plain colour.
    "background": "starfield-3840x2160.png",
    # The first-start screen that finds the HUD text (first_setup) has been
    # done or skipped. A new config file starts at False; one from before
    # that screen existed has no key and counts as done.
    "setup_done": True,
    "scale": 2.0,                        # upscale factor before OCR
    # Text is found by local contrast, not by one brightness cut-off: see
    # preprocess. The radius is the neighbourhood each pixel is compared with,
    # in post-scale pixels, and must be wider than a stroke. The cut is how
    # much brighter than its surroundings a pixel must be to count as ink.
    "contrast_radius": 6,
    "contrast_cut": 28,
    # Retried in order when the configured cut yields no fix; whichever works
    # is promoted to the front. A faint row and a glaring one want different
    # cuts, and both occur within a few seconds of each other.
    "contrast_cuts": [28, 18, 40, 12],
    "interval": 1.0,                     # seconds between captures
    # With the game closed there is nothing to read, and each miss costs one
    # Tesseract read per contrast cut in the ladder. Idle polling only looks
    # for the game, which is why it can be this slow without being noticed.
    "idle_interval": 5.0,                # seconds between checks while idle
    "game_process": ["starcitizen.exe"], # any match means the game is up
    # Recognise only the HUD rows the parsers use once their layout is known,
    # about twice as fast; false reads every row, every time.
    "read_rows_only": True,
    # Above this height over the reference sphere you are called to be in
    # space rather than at the body, however far the body's zone reaches. A
    # zone extends Gm beyond its surface -- 55 Gm from Crusader is still
    # inside one -- so being in a zone says almost nothing about where you
    # are. This is the Karman line idea: an arbitrary height that makes the
    # answer useful. It changes what is printed, not where a waypoint is
    # saved; while there is a planet fix, saving stays in the planet frame.
    "space_line_m": 100000.0,
    # And a second line, far out, where "near <body>" stops being honest. Both
    # are arbitrary; this one is placed by measurement. Everything measured
    # that is genuinely in orbit sits far below it -- Everus Harbor 148 km,
    # Grim HEX 373 km -- while the Crusader mining base, which does not turn
    # with the planet (measured 2026-10-05), sits at 85.17 Mm and HUR-L3,
    # whose zone is Crusader's, at 6.67 Gm. 5 Mm leaves more than an order of
    # magnitude of clearance either side. Above it the body is still
    # named, because whose zone you are in is the only bearing there is, but
    # the distance is stated instead of claimed to be small.
    "far_line_m": 5.0e6,
    # Survey samples are only taken below this height over the reference
    # sphere. On a logged climb (microTech 2026-10-14) ElevationUnderCam read
    # right whenever it read at all, up to 25 km, but between 7 and 15 km it
    # never read, and it was seen changing at random there by eye. A wrong
    # value would still satisfy the height identity, so only height can keep
    # it out; below 5 km four frames in five read. Measured from the
    # position, not the HUD's heights, which are the suspect part.
    "survey_max_height_m": 5000.0,
    # A lake survey starts skimming the water, and its level is the camera's
    # height over the reference sphere at that first fix less this much. The
    # HUD cannot give it: over a microTech lake its ground read up to 73 m
    # above the water, neither the bed nor the surface (2026-10-17).
    "water_below_cam_m": 2.0,
    # A waterway is drawn this wide (to scale) on the height map. Each one
    # keeps the width it started with, as width_m in traces.json.
    "waterway_width_m": 30.0,
    # A building is walked round this far out from its walls, and its outline
    # pulled in this much. Each one keeps the offset it started with, as
    # offset_m in traces.json.
    "building_wall_offset_m": 0.5,
    # Dragging a planet's or moon's view on the star map turns it less the
    # more it is zoomed in: per pixel, divided by zoom to this power. Set in
    # Settings > Star map.
    "starmap_zoom_slowdown": 1.0,
    # How thick the star map draws its orbit rings, in pixels. Set in
    # Settings > Star map.
    "starmap_ring_width": 1,
    # What the height map's switches start as, {switch: true/false}; one not
    # named starts as shipped (main_window.HEIGHT_SWITCHES). Set in Settings >
    # Height map.
    "heightmap_switches": {},
    # Each survey kind's level and opacity on the height map,
    # {kind: {"level": n, "opacity": %}}; one not named is as shipped
    # (traces.LAYERS). Set in Settings > Height map.
    "heightmap_layers": {},
    # The colour of waypoint names on the star map and on the height map, by
    # name (main_window.LABEL_COLOURS). Set in Settings > Waypoints.
    "starmap_label_colour": "white",
    "heightmap_label_colour": "white",
    "stale_after": 3.0,                # seconds before a fix is flagged stale
    "default_radius": 1000000.0,         # used when the zone is not in BODY_RADII
    "min_move": 20.0,                    # metres moved before heading is updated
    "mirror": False,                     # flip left/right turn hint if it feels reversed
    "tesseract_cmd": None,               # e.g. r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    # The pin is anchored to a corner, not placed at an absolute point, so the
    # panel can grow without walking off the screen. "br" also keeps it clear
    # of the capture region in the top right, which it would otherwise read.
    "overlay_anchor": "br",              # br | bl | tr | tl
    "overlay_margin": [20, 20],          # pixels in from that corner
    "alpha": 0.85,
}

# ----------------------------------------------------------------------------
# JSON helpers (the previous version is kept in bak/ before being overwritten)
# ----------------------------------------------------------------------------


def load_json(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"warning: could not read {path.name}: {exc}", file=sys.stderr)
    return default


def backup_name(path, stamp=None):
    """Free path in bak/ for a copy of `path`, as '<name>.<stamp>-<n>.bak'.

    Several saves can land in the same second -- double-clicking the readout
    does it -- so the name always carries a counter rather than overwriting
    the copy already there. Both parts are fixed-width and zero-padded so that
    sorting these names sorts them by age, which is what prune_backups relies
    on: an unpadded counter sorts "-10" before "-2" and prunes the wrong
    versions.

    The counter is one past the highest in use, never the lowest free slot.
    Pruning empties the early numbers, and reusing one would make the newest
    backup sort as the oldest and be deleted on the very next save.
    """
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    prefix = f"{path.name}.{stamp}-"
    used = []
    for existing in BACKUP_DIR.glob(f"{prefix}*.bak"):
        tail = existing.name[len(prefix):-len(".bak")]
        if tail.isdigit():
            used.append(int(tail))
    return BACKUP_DIR / f"{prefix}{max(used) + 1 if used else 0:03d}.bak"


def prune_backups(name, keep=BACKUP_KEEP):
    """Drop all but the newest `keep` backups of one file. Timestamped names
    are fixed-width and zero-padded, so sorting them is sorting by age."""
    old = sorted(BACKUP_DIR.glob(f"{name}.*.bak"))
    for stale in old[:max(0, len(old) - keep)]:
        try:
            stale.unlink()
        except OSError:
            pass


def save_json(path, data, indent=2, backup=True):
    """Write JSON, keeping the previous BACKUP_KEEP versions in bak/.

    Waypoints are collected by flying to each spot, so they cost real time to
    replace and almost nothing to keep copies of. One overwritten .bak gave a
    single chance to notice a bad write before the original was gone.

    `backup` False writes without a copy: for saves that come in a run, such
    as report notes saved as you type, which would otherwise push every
    older version out of bak/ within a paragraph.
    """
    if backup and path.exists():
        BACKUP_DIR.mkdir(exist_ok=True)
        shutil.copy2(path, backup_name(path))
        prune_backups(path.name)
    path.write_text(json.dumps(data, indent=indent), encoding="utf-8")


def backfill_systems(wps):
    """Give older waypoints their system. Returns True if any were changed.

    Waypoints saved before systems existed carry only a body, and every body
    the table knows belongs to exactly one system, so this is a lookup rather
    than a guess. A body the table does not know is left alone rather than
    filed under a system it may not be in.
    """
    changed = False
    for w in wps:
        if "system" not in w and w.get("planet") in BODY_SYSTEM:
            w["system"] = BODY_SYSTEM[w["planet"]]
            changed = True
    return changed


# What a waypoint is for: a place you want to find again, or where a survey
# started. Kept apart so the survey markers do not crowd the star map.
WAYPOINT_TYPES = ("poi", "survey")
# What kind of place it is: subtypes.names(), stored as "" when not said and
# shown in the pickers as this.
NO_SUB = "none"


def backfill_types(wps):
    """Give older waypoints their type. Returns True if any were changed.

    Survey markers used to carry survey=True instead; that becomes the type.
    Everything else was saved by hand, so is a point of interest.
    """
    changed = False
    for w in wps:
        if "survey" in w:
            w["type"] = "survey" if w.pop("survey") else w.get("type", "poi")
            changed = True
        elif "type" not in w:
            w["type"] = "poi"
            changed = True
    return changed


def default_qt(frame):
    """Whether a new waypoint can be jumped to, until it is set by hand.

    Out in deep space what gets marked is a station or a jump point, and
    those have quantum markers. On a body it is mostly your own spot, which
    has none: you jump near it and fly the rest.
    """
    return frame == "system"


def backfill_sub_qt(wps):
    """Give older waypoints a SUB (empty) and a QT (see default_qt).
    Returns True if any were changed."""
    changed = False
    for w in wps:
        if "sub" not in w:
            w["sub"] = ""
            changed = True
        if "qt" not in w:
            w["qt"] = default_qt(w.get("frame", "planet"))
            changed = True
    return changed


def new_id(wps):
    """A waypoint id nobody in `wps` has. Ids are how the program finds a
    waypoint; names are only shown, and many places share one (Cave)."""
    taken = {w.get("id") for w in wps}
    while True:
        wid = uuid.uuid4().hex[:12]
        if wid not in taken:
            return wid


def backfill_ids(wps):
    """Give waypoints saved before ids existed (and any two that share one)
    an id of their own. Returns True if any were changed."""
    changed, seen = False, set()
    for w in wps:
        if not isinstance(w.get("id"), str) or w["id"] in seen:
            w["id"] = new_id(wps)
            changed = True
        seen.add(w["id"])
    return changed


def find_waypoint(wps, wid):
    """The waypoint with id `wid`, or None."""
    return next((w for w in wps if w.get("id") == wid), None)


def load_waypoints():
    """Waypoints from disk, with any missing id, system, type, SUB or QT
    filled in and saved back."""
    wps = load_json(WAYPOINT_FILE, [])
    if (backfill_ids(wps) | backfill_systems(wps) | backfill_types(wps)
            | backfill_sub_qt(wps)):
        save_json(WAYPOINT_FILE, wps)
    return wps


def sync_subs(wps):
    """Add to the SUBs in use (no icon) any SUB a waypoint carries that the
    list lacks -- from an import, or a hand-edited file -- so the Edit
    window never meets a SUB it would refuse. Returns the names added."""
    have = {n for n, _ in subtypes.current()}
    missing = sorted({w.get("sub") for w in wps if w.get("sub")} - have,
                     key=str.lower)
    if missing:
        subtypes.use(subtypes.current() + [[n, ""] for n in missing])
    return missing


def load_subtypes(wps):
    """Put the SUBs in use in place from SUBTYPES_FILE, or the built-ins
    where there is none (or it is not a list of [name, icon]); then
    sync_subs, saving the list if that added any."""
    data = load_json(SUBTYPES_FILE, None)
    good = isinstance(data, list) and all(
        isinstance(p, list) and len(p) == 2
        and all(isinstance(v, str) for v in p) for p in data)
    subtypes.use(data if good else subtypes.defaults())
    if sync_subs(wps):
        save_json(SUBTYPES_FILE, subtypes.current())


def _sub_change(state, subs, renamed=None, cleared=None):
    """Put `subs` in place and save it, carrying a rename (old, new) or a
    clear (name) onto the waypoints. Lock held. Returns how many waypoints
    changed."""
    changed = 0
    for w in state.waypoints:
        if renamed and w.get("sub") == renamed[0]:
            w["sub"], changed = renamed[1], changed + 1
        elif cleared and w.get("sub") == cleared:
            w["sub"], changed = "", changed + 1
    subtypes.use(subs)
    save_json(SUBTYPES_FILE, subtypes.current())
    if changed:
        save_json(WAYPOINT_FILE, state.waypoints)
    return changed


def sub_users(state, name):
    """How many waypoints have SUB `name`."""
    with state.lock:
        return sum(1 for w in state.waypoints if w.get("sub") == name)


def add_sub(state, name, icon=""):
    """Add a SUB (Settings tab). ValueError if the name is empty or taken."""
    with state.lock:
        subs = subtypes.added(subtypes.current(), name, icon)
        _sub_change(state, subs)
        state.flash(f"SUB {subs[-1][0]} added")


def edit_sub(state, old, name, icon):
    """Rename a SUB and set its icon; the waypoints with it follow."""
    with state.lock:
        cur = subtypes.current()
        subs = subtypes.edited(cur, old, name, icon)
        new = subs[[n for n, _ in cur].index(old)][0]
        n = _sub_change(state, subs, renamed=(old, new) if new != old else None)
        state.flash(f"SUB {new} saved" + (f", {n} waypoints" if n else ""))


def delete_sub(state, name):
    """Delete a SUB; the waypoints with it are left with none."""
    with state.lock:
        n = _sub_change(state, subtypes.removed(subtypes.current(), name),
                        cleared=name)
        state.flash(f"SUB {name} deleted" + (f", {n} waypoints cleared"
                                             if n else ""))


def restore_subs(state):
    """Add back any built-in SUB missing from the list."""
    with state.lock:
        before = len(subtypes.current())
        subs = subtypes.restored(subtypes.current())
        _sub_change(state, subs)
        state.flash(f"{len(subs) - before} built-in SUBs restored")


def load_bodies():
    """What past analyses found, keyed by body. Empty if there are none yet."""
    data = load_json(BODIES_FILE, {})
    return data if isinstance(data, dict) else {}


def load_heightmap():
    """Surveyed ground heights, keyed by body. Empty if there are none yet."""
    data = load_json(HEIGHTMAP_FILE, {})
    return data if isinstance(data, dict) else {}


def load_traces():
    """Traced lines, oldest first. Empty if there are none yet."""
    data = load_json(TRACES_FILE, [])
    return data if isinstance(data, list) else []


def load_maps():
    """Maps kept to print (maps.py), oldest first. Empty if none yet."""
    data = load_json(MAPS_FILE, [])
    return data if isinstance(data, list) else []


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_FILE, {}))
    cfg["game_process"] = [n.lower() for n in cfg["game_process"]]
    if not CONFIG_FILE.exists():
        cfg["setup_done"] = False
        save_json(CONFIG_FILE, cfg)
    return cfg


def save_setting(state, key, value):
    """A setting changed in the app: in use at once, and kept in the config
    file. Only that key is written, so the file keeps what else is in it."""
    with state.lock:
        state.cfg[key] = value
    saved = load_json(CONFIG_FILE, {})
    saved[key] = value
    save_json(CONFIG_FILE, saved)


# ----------------------------------------------------------------------------
# Sphere math
# ----------------------------------------------------------------------------


def to_latlon(x, y, z):
    """Planet-frame metres -> (lat deg, lon deg, distance from centre in m)."""
    r = math.sqrt(x * x + y * y + z * z)
    lat = math.degrees(math.asin(z / r))
    lon = math.degrees(math.atan2(y, x))
    return lat, lon, r


def surface_distance(lat1, lon1, lat2, lon2, radius):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


# Orbital markers sit at the same six points over every body, so which one is
# nearest a waypoint is geometry. Nothing to read off the HUD and nothing to
# store: it falls out of coordinates already saved, which also means every
# waypoint saved before this existed has one.
#
# OM-1 and OM-2 are the poles; the other four sit on the equator a quarter
# turn apart. Longitude here is atan2(y, x) and latitude asin(z/r), the same
# frame to_latlon reports in.
OM_POINTS = (
    ("OM-1", 90.0, 0.0),        # north pole
    ("OM-2", -90.0, 0.0),       # south pole
    ("OM-3", 0.0, 90.0),
    ("OM-4", 0.0, -90.0),
    ("OM-5", 0.0, 0.0),
    ("OM-6", 0.0, 180.0),
)


def nearest_om(lat, lon, radius=1.0):
    """(name, angle in degrees, distance over the ground) of the closest OM.

    The angle says how far off the marker sits from straight above the point;
    the distance is how far there is left to travel after dropping from it.
    """
    best = None
    for name, om_lat, om_lon in OM_POINTS:
        # surface_distance on a unit sphere is the central angle in radians.
        angle = math.degrees(surface_distance(lat, lon, om_lat, om_lon, 1.0))
        if best is None or angle < best[1]:
            best = (name, angle, surface_distance(lat, lon, om_lat, om_lon,
                                                  radius))
    return best


def bearing(lat1, lon1, lat2, lon2):
    """Initial great-circle bearing, degrees clockwise from planet north,
    with east = increasing longitude."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    yb = math.sin(dl) * math.cos(p2)
    xb = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(yb, xb)) + 360.0) % 360.0


def compass(deg):
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return names[int((deg + 22.5) // 45) % 8]


def fmt_dist(m):
    """Metres in the units the game itself uses: m, km, Mm, Gm.

    Every tier earns its place from a real reading. Gm, because distances
    between bodies run to tens of millions of km -- a jump point measured
    54.47 Gm from Crusader. Mm, because without it everything from a mining
    base to a Lagrange station printed as five- and six-digit kilometres:
    61,910.59 km reads as noise where 61.91 Mm reads as a distance.

    The suffixes are the game's own casing, as the HUD prints them on its
    position rows -- `Pos: 22487898.6236km` -- not SHOUTED.
    """
    sign = "-" if m < 0 else ""
    m = abs(m)
    if m >= 1e9:
        return f"{sign}{m / 1e9:.2f} Gm"
    if m >= 1e6:
        return f"{sign}{m / 1e6:.2f} Mm"
    if m >= 1000:
        return f"{sign}{m / 1000:.2f} km"
    return f"{sign}{m:.0f} m"


# ----------------------------------------------------------------------------
# Body radii (metres), keyed on a canonical form of the planet name.
# Only a FALLBACK: the debug HUD prints "Radius:" itself and that value wins.
# Source: starcitizen.tools per-body "Radius" measurement, retrieved 2026-10-03,
# except where a line says otherwise.
#
# The Star Citizen Wiki API (api.star-citizen.wiki/api/locations, "size",
# game version 4.10.1, checked 2026-10-08) is NOT simply the HUD's radius.
# Against radii the HUD's height identity has confirmed to 1 m it matches
# Bloom, Pyro V, Hurston, microTech and Yela, but misses Crusader by 10 m,
# Clio by 3 m and Euterpe by 167 m (API 212,833; Euterpe's waypoints were saved
# with heights against 213,000). So it is used for Pyro only, where it matched
# both bodies checked and the wiki's rounded figures missed both.
# ----------------------------------------------------------------------------

BODY_RADII_KM = {
    # Stanton
    "hurston": 1000.0, "arial": 345.0, "aberdeen": 274.0, "magda": 341.0,
    "ita": 325.0,
    # Crusader is 7450.010, not the wiki's rounded 7450. Measured: the HUD
    # prints 7,450,010 and the identity holds against it to 0.000000 m at
    # 6.67 Gm (HUR-L3) and again at 54.47 Gm (a jump point), while missing the
    # rounded figure by exactly 10 m. Do not "correct" this back to the wiki.
    "crusader": 7450.010, "cellin": 260.0, "daymar": 295.0, "yela": 313.0,
    "arccorp": 800.0, "lyria": 223.0, "wala": 284.0,
    # Clio measured: the HUD's heights agree with 337,170 (log, 2026-10-06).
    "microtech": 1000.0, "calliope": 240.0, "clio": 337.170, "euterpe": 213.0,
    # Pyro, from the Wiki API (see above). Bloom's 413,900 and Pyro V's
    # 7,812,300 are also what the HUD's heights agree with.
    "pyroi": 411.7, "monox": 529.5, "bloom": 413.9, "pyroiv": 321.4,
    "pyrov": 7812.3, "terminus": 285.0, "pyrovi": 285.0,
    "adir": 431.0, "fairo": 392.24, "fuego": 465.67, "ignis": 393.17,
    "vatra": 365.81, "vuur": 452.83,
    # Nyx I: the HUD prints 1,000,000 and the identity holds against it to the
    # millimetre (3,052.095 m both ways). Without an entry the radius was voted
    # on, and a misread 16,066 let fixes 625 km from the centre through
    # (2026-10-16).
    "nyx1": 1000.0,
}
BODY_RADII = {k: v * 1000.0 for k, v in BODY_RADII_KM.items()}

# Longest keys first so "pyroi" can never shadow "pyroiv".
_BODY_KEYS = sorted(BODY_RADII, key=len, reverse=True)

# OCR confuses these in body names: "nyx1" reads as "nyxl" against a bright
# background. Folding both ways to one form keeps a body under a single key, so
# waypoints saved on one pass are still found on the next. Applied to the table
# keys too, so lookups stay consistent.
_CONFUSE = {"l": "1", "i": "1", "o": "0", "s": "5", "b": "8"}


def canon(s):
    """Lowercase, keep only letters and digits: 'Pyro IV' -> 'pyroiv'."""
    return re.sub(r"[^a-z0-9]", "", s.lower())


def fold(s):
    """Canonical form with a trailing letter/digit confusion folded.

    Only the trailing run is folded: body names commonly end in a digit
    ("nyx1") and that is where OCR mistakes a letter for one. Folding the whole
    string would turn ordinary names into gibberish ("somewhere" -> "50mewhere")
    and those names are shown on the overlay.
    """
    c = canon(s)
    i = len(c)
    while i and c[i - 1] in _CONFUSE:
        i -= 1
    return c[:i] + "".join(_CONFUSE[ch] for ch in c[i:])


def match_key(s):
    """Aggressive fold for TABLE LOOKUP only: every confusable glyph folded.

    Safe to mangle here because a hit returns the real table key, so nothing
    folded is ever displayed. This catches mid-name confusions such as
    "Micr0Tech" that the trailing-only fold deliberately leaves alone.
    """
    return "".join(_CONFUSE.get(ch, ch) for ch in canon(s))


# aggressively folded form -> real table key
_FOLDED_KEYS = {match_key(k): k for k in BODY_RADII}
# The HUD numbers Pyro's planets with digits ("Planet:pyro5"), the table with
# Roman numerals. Unmatched, the body fell through to the zone row's system
# name and a Pyro V save was filed under OCR junk ("letanvers"). "pyro1"
# needs no alias: it already folds to the same key as "pyroi".
_FOLDED_KEYS.update({match_key(f"pyro{n}"): key for n, key in
                     ((2, "monox"), (3, "bloom"), (4, "pyroiv"),
                      (5, "pyrov"), (6, "pyrovi"))})


# Which system each body belongs to.
#
# The HUD does name the system, in the planet zone row -- "Zone:
# OOC_Stanton_4c_Euterpe" -- and "Stanton" survived OCR in every frame of a
# sample where the Planet row's copy of it came back "Stanten" each time. But
# it is not there for every body: Nyx prints only "Zone: nyx1". So the table
# is primary and the zone row is the fallback, for bodies added in later
# patches rather than for the ones already listed here.
SYSTEM_BODIES = {
    "stanton": ("hurston aberdeen arial ita magda "
                "crusader cellin daymar yela "
                "arccorp lyria wala "
                "microtech calliope clio euterpe").split(),
    "pyro": ("pyroi monox pyroiv pyrov pyrovi "
             "adir fairo fuego ignis terminus vatra vuur bloom").split(),
    "nyx": ["nyx1"],
}
BODY_SYSTEM = {body: name
               for name, bodies in SYSTEM_BODIES.items() for body in bodies}

# The "OOC" prefix is Object Container; the system name follows it. Its letters
# are the round ones OCR swaps freely (OOC, GGC, OGC, GG6C all seen), so the
# prefix is matched loosely and the system name strictly.
_OC_SYSTEM_RE = re.compile(r"(?:^|[\s:])[OG0C6]{2,4}[_ ]+([A-Za-z]{3,14})[_ ]")


# Anchored on "player", which read cleanly in every sampled frame while the
# word after it did not: "logatiogy", "logation", "locazion" were all seen, so
# that word is skipped whole rather than matched.
_LOCATION_RE = re.compile(r"p[li1]ayer\s+\S+\s*[:;]?\s*(.+)", re.I)

# Rows that only the debug HUD prints. Two must be present, so one stray line
# of quoted HUD text elsewhere on screen cannot pass for the HUD being up.
_HUD_MARKERS = ("camdir", "solarsystem", "servertime", "shardid", "fstop")


def parse_location(text):
    """The game's own name for where you are, or None.

    "Current player location : FOB Abandoned Stanton4c FOB2" -- a named place,
    which the system and body cannot give you.

    The row often says the name twice, the second time in brackets:
    "Stanton4 NewBabbage (LZ : Stanton4 NewBabbage)". Only the first is kept.
    The bracketed copy adds nothing and doubles the text OCR can mangle, and
    mangle it does -- twelve frames of one unmoving location produced six
    different strings, differing in a character or two each time.
    """
    for line in text.splitlines():
        m = _LOCATION_RE.search(line)
        if not m:
            continue
        # The HUD block is right-aligned and whatever is behind it reads as
        # junk off the end of the row; a run of spaces is where that starts.
        name = re.split(r"\s{3,}", m.group(1).strip())[0]
        name = name.split("(")[0]
        # A stray leading character was seen on its own ("; Stanton4 ...").
        name = re.sub(r"\s+", " ", name).strip(" ;:.,-")
        if 2 <= len(name) <= 48 and any(c.isalnum() for c in name):
            return name
    return None


def hud_visible(text):
    """Is the debug HUD on screen, even with no planet-local position?

    Without this, "you are between bodies" and "you forgot r_DisplayInfo 2"
    are indistinguishable: both simply produce no fix, and only one of them is
    something to act on.
    """
    low = canon(text)
    return sum(marker in low for marker in _HUD_MARKERS) >= 2


def parse_system(text):
    """System name from the HUD's zone rows, or None.

    The SolarSystem row is skipped deliberately: it carries an instance id
    ("SolarSystem_871500387367"), not a name, and the id differs between
    sessions so it cannot identify a system.
    """
    for line in text.splitlines():
        if "solarsystem" in canon(line):
            continue
        m = _OC_SYSTEM_RE.search(line)
        if m:
            name = canon(m.group(1))
            if name in SYSTEM_BODIES or len(name) >= 4:
                return name
    return None


def zone_system(text):
    """A known system named as a word of a Zone row's name, or None. Away
    from a body this is what names Nyx: "Zone: Hangar_XLTop_Rest_Nyx_9002..."
    at PSS Lambda, while the location row starts left of the capture
    (2026-12-13). Whole words only, so "Pyrotechnic" is not Pyro."""
    for line in text.splitlines():
        m = _ZONE_ROW_RE.search(line)
        if not m:
            continue
        for word in re.split(r"[\s_]+", m.group(1)):
            if canon(word) in SYSTEM_BODIES:
                return canon(word)
    return None


def resolve_system(body, text=None):
    """Which system a body is in. The table first, the HUD's zone row second."""
    if body in BODY_SYSTEM:
        return BODY_SYSTEM[body]
    found = parse_system(text) if text else None
    return found or "unknown"


def resolve_body(name):
    """Planet name -> canonical body key, or None if it is not in the table.

    Match whole token runs first, longest run first, so "Pyro I" cannot shadow
    "Pyro IV" and a substring scan cannot match "ita" inside "orbital".
    """
    if not name:
        return None
    tokens = [t for t in re.split(r"[^A-Za-z0-9]+", name) if t]
    for width in range(len(tokens), 0, -1):
        for i in range(len(tokens) - width + 1):
            key = _FOLDED_KEYS.get(match_key("".join(tokens[i:i + width])))
            if key:
                return key
    joined = match_key(name)
    for key in _BODY_KEYS:
        if match_key(key) in joined:
            return key
    return fuzzy_body(name)


# A name OCR has damaged too far for the table goes to the body whose name it
# holds closely enough, and clearly more closely than any other in its system.
# Of the 770 names in session.log that matched no body (2,631 readings),
# almost all were Pyro V or Hurston: "pyra5", "pyro55", "gocstanton1hurstan".
FUZZY_BODY_MIN = 0.8
FUZZY_BODY_MARGIN = 0.05        # Calliope holds Clio's letters: 0.93 to 0.86
FUZZY_PYRO_MOON_MIN = 0.85

# Pyro's planets are printed by number ("Planet:pyro5"), so their names differ
# in one digit and only the digit tells them apart.
PYRO_BY_NUMBER = dict(zip("123456", ("pyroi", "monox", "bloom", "pyroiv",
                                     "pyrov", "pyrovi")))

# "(Load Complete)" follows the name on the HUD and OCRs into it, where its
# letters matched the moon Adir ("pyra5soadriomptete"). Cut off from here.
_NAME_TAIL_RE = re.compile(r"[l1]?[o0]ad|[o0]mp|p[l1]ete|w[o0]rk")


def _name_system(c):
    """The system a canonical body name is written in, or None: Pyro's start
    "pyro", Stanton's carry "OOC_Stanton_" however damaged."""
    if c.startswith("py") or "pyr" in c[:4]:
        return "pyro"
    k = match_key(c)
    if any(SequenceMatcher(None, "5tant0n", k[i:i + 7]).ratio() >= 0.7
           for i in range(max(1, len(k) - 6))):
        return "stanton"
    return None


@functools.lru_cache(maxsize=1024)
def fuzzy_body(name):
    """The body a damaged name stands for, or None if it is not clearly one.

    Every reading is judged on its own; it takes PLANET_SWITCH_FRAMES of them
    in a row to change body, so an odd wrong match changes nothing.
    """
    c = canon(name)
    tail = _NAME_TAIL_RE.search(c, 2)
    if tail:
        c = c[:tail.start()]
    system = _name_system(c)
    if system is None:
        return None
    k = match_key(c)
    scores = {}
    for form, key in _FOLDED_KEYS.items():
        if len(form) < 4 or BODY_SYSTEM.get(key) != system:
            continue
        for w in (len(form) - 1, len(form), len(form) + 1):
            for i in range(max(1, len(k) - w + 1)):
                r = SequenceMatcher(None, form, k[i:i + w]).ratio()
                scores[key] = max(scores.get(key, 0.0), r)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if system == "pyro":
        moon = next((kv for kv in ranked
                     if kv[0] not in PYRO_BY_NUMBER.values()), None)
        if moon and moon[1] >= FUZZY_PYRO_MOON_MIN:
            return moon[0]
        digit = next((ch for ch in c[2:] if ch in PYRO_BY_NUMBER), None)
        return PYRO_BY_NUMBER.get(digit)
    if not ranked or ranked[0][1] < FUZZY_BODY_MIN:
        return None
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < FUZZY_BODY_MARGIN:
        return None
    return ranked[0][0]


# ----------------------------------------------------------------------------
# Screen capture + OCR + parsing
#
# The r_DisplayInfo HUD prints several position rows in DIFFERENT reference
# frames, for example:
#
#   Zone: ARGO_MOLE_871458443445 Pos: -1.00m 20.13m 0.81m      <- inside the ship
#   Zone: nyx1 Pos: 712.1792km -705.5550km 33.2624km           <- planet, in km
#   Zone: Root Pos: 6494240.6875km ...                         <- system frame
#   CamPos Planet Zone: 712179.247562 -705554.983813 33262.443965
#   Radius: 1000000.000000 ElevationUnderCam: 2073.562500 Altitude 978.532837
#   Planet:nyx1  (Load Complete)
#
# Only the CamPos row is used: it is planet-local and in metres at full
# precision. Reading any other row would silently report a position in the
# wrong frame (the ship row above would place you 20 m from the planet core).
# Radius and the planet name come from the HUD's own rows.
# ----------------------------------------------------------------------------

# Glyph confusions Tesseract makes on the debug HUD font. Applied only to
# tokens that are already mostly digits, so names are never mangled.
_DIGIT_FIXES = str.maketrans(
    {"O": "0", "o": "0", "D": "0", "@": "0", "l": "1", "I": "1", "|": "1",
     "S": "5", "B": "8", "−": "-", "—": "-", "–": "-"}
)

_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
# "CamPos", tolerant of the usual OCR slips and of a "CampPos" spelling.
_CAMPOS_RE = re.compile(r"c[a@]m\s*p?\s*p[o0]s", re.I)
_ZONE_KW_RE = re.compile(r"z[o0]ne", re.I)
_PLANET_KW_RE = re.compile(r"pl[a@]net", re.I)
# "Planet:nyx1" or "Planet:OOC Stanton 4 Microtech  (Load Complete)". Names can
# contain spaces, so capture to the trailing parenthetical or end of line.
# The separator is what distinguishes this from the CamPos row's "Planet Zone:",
# and OCR regularly renders the colon as i, l, 1, ; or . against bright
# backgrounds ("Planetinyxl"), so accept any of those.
_PLANET_NAME_RE = re.compile(r"pl[a@]net\s*[:;il1.]\s*([^(]+)", re.I)
# Label only, for corroborating that a row is the Radius row when its digits
# have not survived. See find_region.has_radius_near.
_RADIUS_LABEL_RE = re.compile(r"r[a@]d[il1]us", re.I)
_RADIUS_RE = re.compile(r"r[a@]d[il1]us\s*:?\s*(\d+(?:\.\d+)?)", re.I)

# The Radius row carries both heights too:
#   Radius: 1000000.000000 ElevationUnderCam: 2073.562500 Altitude 978.532837
# ElevationUnderCam is the terrain's height over the reference sphere;
# Altitude is height over that terrain, which is the useful one in flight.
# Altitude carries no colon in the HUD where Elevation does, so neither
# separator is required. The labels are long words and OCR them reliably --
# it is the digits that get mangled, which the identity check in State.update
# is there to catch.
# Beyond any coordinate the game produces. Stanton's bodies sit tens of Gm
# from its star, so this leaves well over an order of magnitude of headroom
# while still catching a reading that is simply garbage.
SYSTEM_EXTENT_M = 1.0e12

# The identity holds exactly in game, so this only absorbs float rounding.
HEIGHT_TOLERANCE = 1.0

# How long a believed height stays on screen without being confirmed again.
# Long enough to ride out the frames that fail the check, short enough that it
# cannot drift far: at the fastest flight seen it is a few km on a reading of
# hundreds, and the alternative is a line that changes shape twice a second.
HEIGHT_HOLD_SECONDS = 3.0

# Frames a new body name must survive before it replaces the current one.
PLANET_SWITCH_FRAMES = 3

# The same, for the place name. Lower: moving between places is far more
# frequent than moving between bodies, so the line should not lag badly.
LOCATION_SWITCH_FRAMES = 2

# Each label is anchored on the part of it that survives OCR, and the number is
# then reached over non-digits only.
#
# Pinning the whole label does not work, because the outer letters are the ones
# that go. Real captures from one session: "Glevationundercan:.",
# "ElevationUnderGam:", "ElevaticnUnderCam:", "ElevaticnUndegCam:" -- E read as
# G, C as G, m as n, and in seven frames of ten the o of "Elevation" as a c.
# Pinned to the full label, elevation went unread on every frame of the sample.
#
# So the anchor is only "levat", which survived every one of them, and the
# number is reached from there. "Altitude" came through entire every time and
# keeps a longer anchor.
#
# Skipping over [^\d] rather than a class of plausible separators also makes
# the old digit-eating bug impossible. A colon OCRs as "1", so a separator
# class containing "1" swallowed the value's first digit and read
# "Altitude 13.710187" as 3.710187; a non-digit class cannot consume a digit.
# The bounds stop a match running past a missing value into the next number.
# Elevation goes negative where the ground is below the reference sphere (a
# frozen sea), so a minus directly before the digits is kept; the lazy skip
# lets the minus be tried before it is passed over as a separator.
_ELEV_RE = re.compile(r"[li1]ev[a@]t[^\d]{0,16}?(-?\d[\d.]*)", re.I)
_ALT_RE = re.compile(r"[li1]t[li1]tude[^\d]{0,8}(\d[\d.]*)", re.I)


# Tesseract runs in-process through tesserocr, which brings the engine but not
# its language data. That comes from a Tesseract install, whose Windows
# installer does not put itself on PATH, so look in the usual places too.
_TESSERACT_GUESSES = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    "/usr/bin/tesseract",
    "/usr/local/bin/tesseract",
    "/opt/homebrew/bin/tesseract",
]


def find_tessdata(configured=None):
    """Return the folder holding eng.traineddata, or None.

    Order: beside the configured tesseract.exe, the packed copy, then beside
    tesseract on PATH and in the usual install locations. None leaves the
    choice to Tesseract itself (TESSDATA_PREFIX, or where it was built for).
    """
    dirs = [Path(configured).parent / "tessdata"] if configured else []
    if FROZEN:
        dirs.append(BUNDLE / "tesseract" / "tessdata")
    found = shutil.which("tesseract")
    dirs += [Path(p).parent / "tessdata"
             for p in ([found] if found else []) + _TESSERACT_GUESSES]
    return next((str(d) for d in dirs if (d / "eng.traineddata").is_file()),
                None)


def open_ocr(cfg, psm=TESS_PSM):
    """A Tesseract engine, kept for the life of one thread.

    Loading the language data is most of what starting a tesseract.exe per
    read used to cost, so it is loaded once here. An engine must not be shared
    between threads. Raises RuntimeError with advice when there is no data.
    """
    import tesserocr

    path = find_tessdata(cfg["tesseract_cmd"])
    try:
        api = tesserocr.PyTessBaseAPI(lang="eng", psm=psm,
                                      **({"path": path} if path else {}))
    except RuntimeError:
        raise RuntimeError(
            "Tesseract language data (eng.traineddata) not found. Install\n"
            "Tesseract, or set \"tesseract_cmd\" in locator_config.json to the\n"
            "tesseract.exe whose tessdata folder holds it, e.g.\n"
            r'  "tesseract_cmd": "C:\Program Files\Tesseract-OCR\tesseract.exe"'
        ) from None
    api.SetVariable("preserve_interword_spaces", "1")
    return api


def ocr_text(api, img):
    """Text Tesseract reads in a preprocessed image."""
    api.SetImage(img)
    return api.GetUTF8Text()


_TSV_COLUMNS = ("level", "page_num", "block_num", "par_num", "line_num",
                "word_num", "left", "top", "width", "height", "conf", "text")


def ocr_boxes(api, img):
    """Words and their boxes, as columns keyed like Tesseract's TSV output."""
    api.SetImage(img)
    data = {k: [] for k in _TSV_COLUMNS}
    for row in api.GetTSVText(0).splitlines():
        cells = row.split("\t", len(_TSV_COLUMNS) - 1)
        if len(cells) < len(_TSV_COLUMNS):
            continue
        for k, v in zip(_TSV_COLUMNS, cells):
            data[k].append(v if k == "text" else int(float(v)))
    return data


# ----------------------------------------------------------------------------
# Reading only the rows that matter
#
# Recognising text is nearly all of a read's cost, and the HUD prints some 35
# rows of which the parsers use about ten. Finding where the rows are, without
# recognising them, takes a fraction of the time (75 ms against ~980 ms for a
# full read, game running). So once a full read has parsed, its row layout is
# kept; a later frame whose rows sit in the same places has only the wanted
# rows recognised. Anything else -- rows added, removed or moved, or a partial
# read that yields less than the full read it learned from -- falls back to a
# full read on the same frame.
# ----------------------------------------------------------------------------

# Rows the parsers read: the Zone rows, the player location, Planet, CamPos and
# Radius (which also carries the heights), and the rows hud_visible looks for.
_ROW_KEYS = ("zone", "location", "planet", "campos", "radius") + _HUD_MARKERS


def _wanted_row(line):
    """Is this a row the parsers read? As forgiving of misreads as they are.

    "Current player tocation" was read once, and the parser still took it.
    """
    return bool(any(k in canon(line) for k in _ROW_KEYS)
                or _LOCATION_RE.search(line) or _ZONE_KW_RE.search(line))


def hud_fields(text, default_radius):
    """The parts of the readout a HUD read yields, as a set of names."""
    res = parse_readout(text, default_radius)
    found = {
        "fix": res is not None,
        "radius": res is not None and res[3],
        "heights": parse_heights(text) != (None, None),
        "system_pos": parse_system_pos(text) is not None,
        "system": parse_system(text) is not None,
        "location": parse_location(text) is not None,
        "hud": hud_visible(text),
        "root": any("root" in canon(ln) for ln in text.splitlines()),
    }
    return frozenset(k for k, v in found.items() if v)


def text_lines(api):
    """Boxes (left, top, right, bottom) of the text lines in the current image.

    Finds the lines without recognising them, which is what makes it cheap.
    """
    from tesserocr import RIL

    return [(b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"])
            for _, b, _, _ in api.GetComponentImages(RIL.TEXTLINE, True)]


def _row_tolerance(lines):
    """How far a row may drift between frames and still be the same row.

    Half a row's height. Rows were seen to move up to 6 px (of 22) between
    frames as letters below the line come and go; a row added above shifts
    the rest by a whole pitch, 26 px.
    """
    heights = sorted(b - t for _, t, _, b in lines)
    return heights[len(heights) // 2] / 2


def same_rows(a, b):
    """Do two sets of line boxes describe the same rows, give or take jitter?

    Row centres move a pixel or two between frames. A row added or removed
    changes the count; a row grown or shrunk vertically moves a centre.
    """
    if not a or len(a) != len(b):
        return False
    tol = _row_tolerance(a)
    return all(abs((p[1] + p[3]) - (q[1] + q[3])) / 2 <= tol
               for p, q in zip(a, b))


def row_bands(lines, wanted, width):
    """Boxes (left, top, right, bottom) covering the wanted rows.

    Wanted rows at most one row apart share a band: reading the row between
    them costs less than another recognition. Each band spans the full width,
    since a row grows and shrinks with its numbers, and reaches halfway to
    the rows either side so that none of them is cut through.
    """
    groups = []
    for i in sorted(wanted):
        if groups and i - groups[-1][-1] <= 2:
            groups[-1].append(i)
        else:
            groups.append([i])
    margin = int(_row_tolerance(lines))
    bands = []
    for g in groups:
        rows = lines[g[0]:g[-1] + 1]
        top = min(t for _, t, _, _ in rows)
        bottom = max(b for _, _, _, b in rows)
        above = lines[g[0] - 1][3] if g[0] > 0 else top - 2 * margin
        below = lines[g[-1] + 1][1] if g[-1] + 1 < len(lines) else bottom + 2 * margin
        top = max(0, top - margin, (top + above) // 2)
        bottom = min(bottom + margin, (bottom + below) // 2)
        bands.append((0, top, width, bottom))
    return bands


class RowReader:
    """Full reads until the layout is known, then only the wanted rows.

    `fields(text)` names what a read yields (see hud_fields), and a full read
    that yields anything teaches the layout. A partial read that loses the fix
    or the radius the full read had is redone in full on the same frame. One
    that loses something else (a Zone row misread, say) is kept: full reads
    drop those now and then too, and the State settles them over frames. But
    SHORT_LIMIT such reads in a row mean a wanted row is being missed, not
    misread, so the next frame relearns the rows. So does every REFRESH-th.
    """

    REFRESH = 60
    SHORT_LIMIT = 3
    CORE = frozenset({"fix", "radius"})

    def __init__(self, api, fields):
        self.api = api
        self.fields = fields
        self.lines = None       # line boxes at the last read that was trusted
        self.wanted = None      # indices into lines of the rows to recognise
        self.learned = None     # what the full read the layout came from yielded
        self.partials = 0       # partial reads since the last full one
        self.short = 0          # partial reads in a row that yielded less
        self.partial = False    # whether the last read was partial

    def read(self, img):
        api = self.api
        self.partial = False
        api.SetImage(img)
        if self.lines is not None and self.partials < self.REFRESH:
            lines = text_lines(api)
            if same_rows(lines, self.lines):
                # Each band is cropped rather than set as a rectangle: a
                # rectangle starting at x=0 and spanning the full width makes
                # Tesseract 5.5 read the bottom of the image instead.
                text = "".join(ocr_text(api, img.crop(band)) for band
                               in row_bands(lines, self.wanted, img.width))
                got = self.fields(text)
                if got >= self.learned & self.CORE:
                    self.short = 0 if got >= self.learned else self.short + 1
                    # follow the rows' slow drift, or relearn next frame
                    self.lines = lines if self.short < self.SHORT_LIMIT else None
                    self.partials += 1
                    self.partial = True
                    return text
                api.SetImage(img)           # back from the last band
        self.lines = None
        text = api.GetUTF8Text()
        found = self.fields(text)
        if found:
            self._learn(found)
        return text

    def _learn(self, found):
        """Note the layout of the full read just made, and its wanted rows."""
        from tesserocr import RIL

        centres = []
        it = self.api.GetIterator()
        while it is not None:
            if _wanted_row(it.GetUTF8Text(RIL.TEXTLINE) or ""):
                _, t, _, b = it.BoundingBox(RIL.TEXTLINE)
                centres.append((t + b) / 2)
            if not it.Next(RIL.TEXTLINE):
                break
        lines = text_lines(self.api)
        if not centres or not lines:
            return
        tol = _row_tolerance(lines)
        wanted = [i for i, (_, t, _, b) in enumerate(lines)
                  if any(abs((t + b) / 2 - c) <= tol for c in centres)]
        if wanted:
            self.lines, self.wanted, self.learned = lines, wanted, found
            self.partials = self.short = 0


def open_capture():
    """mss renamed mss.mss to mss.MSS; accept either."""
    import mss

    return (getattr(mss, "MSS", None) or mss.mss)()

def grab_region(sct, cfg):
    from PIL import Image

    mons = sct.monitors
    mon = mons[min(cfg["monitor"], len(mons) - 1)]
    l, t, r, b = cfg["region"]
    box = {
        "left": mon["left"] + int(mon["width"] * l),
        "top": mon["top"] + int(mon["height"] * t),
        "width": max(1, int(mon["width"] * (r - l))),
        "height": max(1, int(mon["height"] * (b - t))),
    }
    shot = sct.grab(box)
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def preprocess(img, cfg, cut=None):
    """Isolate the HUD text, as black on white for Tesseract.

    Each pixel is compared with the average of its own neighbourhood rather
    than with one brightness cut-off for the whole frame. A global cut-off
    cannot work here: the HUD is light text, and so is a sunlit planet surface
    behind it, so no single value separates them. On a ten-frame sample taken
    over Euterpe the global cut-off recovered 1 fix, and inverted the bright
    ground into a solid black block that swallowed whole rows.

    Local contrast sidesteps that. Text strokes are brighter than the few
    pixels around them wherever they sit, so background brightness stops
    mattering. `contrast_radius` must be comfortably wider than a stroke, and
    `cut` is how much brighter than its surroundings a pixel must be to count
    as ink.
    """
    from PIL import Image, ImageChops, ImageFilter

    g = img.convert("L")
    s = cfg["scale"]
    g = g.resize((int(g.width * s), int(g.height * s)), Image.LANCZOS)
    local_mean = g.filter(ImageFilter.BoxBlur(cfg["contrast_radius"]))
    # subtract clamps at zero, so anything darker than its surroundings is
    # flattened to nothing and only light-on-dark strokes survive.
    lift = ImageChops.subtract(g, local_mean)
    c = cfg["contrast_cut"] if cut is None else cut
    return lift.point(lambda v: 0 if v > c else 255)


def _repair_number(tok):
    """Repair OCR confusions in a token that is already mostly digits."""
    digits = sum(c.isdigit() for c in tok)
    if digits and digits >= len(tok) - 3:
        tok = tok.translate(_DIGIT_FIXES)
        # thousands separators; this HUD never uses a decimal comma
        tok = re.sub(r"(?<=\d),(?=\d)", "", tok)
    return tok


def restore_decimal(tok, min_digits=9):
    """Reinsert a decimal point Tesseract dropped, if the token must have had one.

    Coordinates and heights always carry six decimals, so a run of digits with
    no point means it vanished: "-261592703280" is "-261592.703280". Nine
    digits already exceeds the largest body radius, so no coordinate reaches
    that length as a whole number and the repair is unambiguous.

    Heights pass a shorter `min_digits`: they share the six decimals but are
    far smaller, so an altitude under 10 m leaves only seven digits
    ("13710187" is 13.710187) and would not trigger the coordinate rule.
    """
    if "." not in tok and sum(c.isdigit() for c in tok) >= min_digits:
        return tok[:-6] + "." + tok[-6:]
    return tok


def extract_numbers(tail):
    """Pull numeric tokens out of a run of HUD text.

    Tesseract sometimes puts a space either side of a decimal point
    ("744846 .976767"), which would otherwise read as two separate values and
    silently truncate a coordinate. Rejoin those before splitting.
    """
    tail = re.sub(r"(?<=\d)\s+(?=[.,]\d)", "", tail)
    tail = re.sub(r"(?<=\d[.,])\s+(?=\d)", "", tail)
    out = []
    for tok in tail.split():
        fixed = restore_decimal(_repair_number(tok))
        m = _NUM_RE.search(fixed)
        # Require a substantial number filling most of the token. A garbled
        # token such as "SO" would otherwise repair to "50" and be accepted as
        # a coordinate, shifting every value after it.
        if m and len(m.group(0)) >= 3 and len(m.group(0)) >= 0.6 * len(fixed):
            out.append(float(m.group(0)))
    return out


def campos_position(line):
    """Planet-local metres from the 'CamPos Planet Zone:' row, else None.

    Identified by carrying both the "Planet" and "Zone" keywords (or a legible
    "CamPos"); no other HUD row does. Numbers are taken after the last keyword
    so the row's own words cannot be read as coordinates.
    """
    ends = [m.end() for m in _CAMPOS_RE.finditer(line)]
    zone = [m.end() for m in _ZONE_KW_RE.finditer(line)]
    planet = [m.end() for m in _PLANET_KW_RE.finditer(line)]
    if not ends and not (zone and planet):
        return None
    nums = extract_numbers(line[max(ends + zone + planet):])
    return tuple(nums[:3]) if len(nums) >= 3 else None


# On foot the HUD can drop the CamPos row altogether (seen 2026-10-11 on
# microTech, walking), while the body's own zone row stays:
#   Zone: OOC_Stanton_4_Microtech Pos: -681.1418km 726.1471km 98.0756km
# Same planet-local frame as CamPos, but in km to four places: 0.1 m rather
# than a micrometre, which is plenty for a waypoint. Its |pos| - radius agreed
# with ElevationUnderCam + Altitude to 0.07 m on that capture.
_ZONE_ROW_RE = re.compile(r"z[o0]ne\s*[:;]?\s*(.+?)\s+p[o0a]s\b\s*[:;]?\s*(.+)",
                          re.I)


def planet_zone_position(zones, planet):
    """Planet-local metres from the body's own Zone row, else None.

    `zones` is (name, values) for every Zone row. The ship, container and
    system rows are told apart by name: only the body's row is named after the
    body. With the Planet row unread, a name the body table knows still counts.
    """
    want = resolve_body(planet) or fold(planet) if planet else None
    for name, tail in zones:
        key = resolve_body(name) or fold(name)
        if key == want or (want is None and resolve_body(name)):
            values = _sys_values(tail)
            if values:
                return values
    return None


# Automatic page segmentation for the find pass. Sparse mode (psm 11) finds the
# words but does not group them into lines, and the find pass needs whole lines
# so it can test each one for a parseable CamPos row.
TESS_FIND_PSM = 3


def find_region(sct, cfg):
    """OCR the whole screen and return region fractions around the HUD rows.

    Requires a CamPos row with a plausible Radius row within a few lines of it.
    A single CamPos line is not enough: quoted HUD text in a chat window, editor
    or terminal would match, and that text is usually not accompanied by the
    Radius row the game always prints directly underneath.

    Returns [left, top, right, bottom] as monitor fractions, or None.
    """
    full = dict(cfg)
    full["region"] = [0.0, 0.0, 1.0, 1.0]
    raw = grab_region(sct, full)
    with open_ocr(cfg, TESS_FIND_PSM) as api:
        data = ocr_boxes(api, preprocess(raw, full))

    rows = {}
    for i, txt in enumerate(data["text"]):
        if txt.strip():
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            rows.setdefault(key, []).append(i)

    def box(idx):
        return (min(data["left"][i] for i in idx),
                min(data["top"][i] for i in idx),
                max(data["left"][i] + data["width"][i] for i in idx),
                max(data["top"][i] + data["height"][i] for i in idx))

    lines = []
    for idx in rows.values():
        order = sorted(idx)
        words = [data["text"][i] for i in order]
        lines.append((order, words, " ".join(words), box(order)))

    heights = sorted(data["height"][i] for idx in rows.values() for i in idx)
    row_h = heights[len(heights) // 2] if heights else 12.0

    def has_radius_near(mid):
        """Is the Radius row within a few lines of this one?

        Corroboration only, so the row is identified by its labels rather than
        by a parseable number. The digits are the first thing to go: a real
        capture of this row read "Radius: 1x@0000.@00000", which no number
        pattern accepts, while every label on it stayed legible. Demanding a
        number here meant find_region located nothing at all.

        The case this guards against is quoted HUD text in a chat window or
        editor, which carries a CamPos line and no Radius row whatsoever, so
        the label alone still rules it out.
        """
        for _, _, text, b in lines:
            if abs((b[1] + b[3]) / 2.0 - mid) > 4.0 * row_h:
                continue
            if not _RADIUS_LABEL_RE.search(text):
                continue
            m = _RADIUS_RE.search(text)
            if (m and float(m.group(1)) >= 1000.0) or _ALT_RE.search(text) \
                    or _ELEV_RE.search(text):
                return True
        return False

    anchor = None
    for order, words, text, b in lines:
        if campos_position(text) is None:
            continue
        if not has_radius_near((b[1] + b[3]) / 2.0):
            continue
        # Tesseract groups text across the whole screen width into one line, so
        # a row can begin with unrelated game content far to the left. Keep only
        # the words from "CamPos" (or its "Planet" keyword) rightward.
        start = next((k for k, w in enumerate(words)
                      if _CAMPOS_RE.search(w) or _PLANET_KW_RE.search(w)), 0)
        anchor = box(order[start:])
        break
    if anchor is None:
        return None

    mid = (anchor[1] + anchor[3]) / 2.0
    # The HUD block is right-aligned; allow neighbouring rows to start a little
    # further left than the CamPos row, but not across the whole screen.
    left_limit = anchor[0] - 0.15 * raw.width * cfg["scale"]

    # Keep the neighbouring rows too: Planet sits just above the CamPos row and
    # Radius/Altitude just below, and all are worth having inside the crop.
    boxes = [anchor]
    for order, _, _, _ in lines:
        kept = [i for i in order if data["left"][i] >= left_limit]
        if not kept:
            continue
        b = box(kept)
        if abs((b[1] + b[3]) / 2.0 - mid) <= 3.0 * row_h:
            boxes.append(b)

    s = cfg["scale"]  # boxes are in upscaled pixels
    l = min(b[0] for b in boxes) / s
    t = min(b[1] for b in boxes) / s
    r = max(b[2] for b in boxes) / s
    b = max(b[3] for b in boxes) / s
    # The session QR code (r_DisplaySessionInfo, mostly on PTU) sits in the
    # top-right corner and pushes the HUD left by its width. Text ending well
    # short of the edge means it is showing: the area then already holds the
    # HUD both ways once it reaches the edge. Text at the edge means it is
    # not: reach further left by its width, for when it comes on.
    qr = SESSION_QR_SIDE * raw.height
    qr_on = raw.width - r > qr / 2
    if not qr_on:
        l -= qr
    # Pad vertically by ~3 rows: the block shifts as the number of Zone rows
    # changes with how deeply the player is nested in object containers.
    pad_x = 0.02 * raw.width
    pad_y = 3.0 * row_h / s
    right = (r + pad_x) / raw.width
    top = (t - pad_y) / raw.height
    # The HUD block is pinned to the top-right corner of the screen, so snap
    # out to both edges rather than trusting the measured sides. On the right,
    # OCR loses the last glyph or two and truncates the final coordinate. At
    # the top, the number of rows above CamPos changes with location and
    # graphics settings, which slides the whole block up and down - a region
    # measured in one place otherwise stops working in another.
    if right > 0.90 or qr_on:
        right = 1.0
    if top < 0.33:
        top = 0.0
    return [
        max(0.0, (l - pad_x) / raw.width),
        max(0.0, top),
        min(1.0, right),
        min(1.0, (b + pad_y) / raw.height),
    ]


FIND_SECONDS = 30       # how long Find HUD text keeps looking
# The session QR code's side as a fraction of the screen height: 200 px at
# 2560x1440 (PTU, 2026-11-15). Assumed to grow with the screen's height.
SESSION_QR_SIDE = 0.14


def find_hud(sct, cfg, seconds=FIND_SECONDS, progress=lambda text: None):
    """Settings > Other > Find HUD text: look on every screen for the HUD
    rows, again and again for up to `seconds`, so there is time to switch
    to the game after pressing the button. Each screen is read whole, 1-2 s
    a screen from 1440p to 4K.

    Returns {"monitor", "region", "read"} once found, "read" saying what a
    read of that area gives; else {"why"}, what most likely stopped it.
    Text under about 10 px high (seen on synthetic screens) is not found.
    """
    end = time.time() + seconds
    while True:
        count = len(sct.monitors) - 1
        black = []
        for m in range(1, count + 1):
            progress(f"screen {m} of {count}, "
                     f"{max(0.0, end - time.time()):.0f} s left")
            on = dict(cfg, monitor=m)
            found = find_region(sct, on)
            if found:
                region = [round(v, 4) for v in found]
                return {"monitor": m, "region": region,
                        "read": read_once(sct, dict(on, region=region))}
            whole = grab_region(sct, dict(on, region=[0.0, 0.0, 1.0, 1.0]))
            if whole.convert("L").getextrema()[1] < 16:
                black.append(m)
        if time.time() >= end:
            return {"why": find_failed(cfg, black, count)}


def find_failed(cfg, black, count):
    """Why Find HUD text found nothing, most likely cause first. `black`:
    the screens that came back black, as one the game has in fullscreen."""
    if game_running(cfg["game_process"]) is False:
        return "Star Citizen is not running."
    if black:
        return (f"Screen {', '.join(map(str, black))} came back black. Set "
                "the game to Borderless Window in its graphics settings.")
    where = "the screen" if count == 1 else f"any of the {count} screens"
    return (f"No HUD text found on {where}. In the game, press ~ and type "
            "r_DisplayInfo 2: the text must show at the top right. On a "
            "small screen the text may be too small to read.")


def read_once(sct, cfg):
    """One read of `cfg`'s area, as the screen reader does it: a line saying
    what it gave."""
    raw = grab_region(sct, cfg)
    with open_ocr(cfg) as api:
        for cut in [cfg["contrast_cut"]] + cfg["contrast_cuts"]:
            res = parse_readout(ocr_text(api, preprocess(raw, cfg, cut)),
                                cfg["default_radius"])
            if res is not None:
                planet, radius, pos, _ = res
                lat, lon, r = to_latlon(*pos)
                return (f"{planet}: lat {lat:+.4f}, lon {lon:+.4f}, "
                        f"height {r - radius:,.0f} m")
    return "the rows are there, but no position was read from them yet"


def trailing_zeros(v):
    digits = f"{int(round(v))}"
    return len(digits) - len(digits.rstrip("0"))


def best_radius(votes, r):
    """Pick the most credible radius seen for a body, or None.

    Body radii in game are round numbers (1,000,000 / 295,000 / 7,450,000) and
    OCR noise destroys that roundness, turning zeros into 6s and 8s. So among
    the readings that agree with the current position, prefer the roundest,
    then the most frequent, then the smallest -- misreads inflate digits more
    often than they shrink them.
    """
    cands = [v for v in votes if plausible(r, v, True)]
    if not cands:
        return None
    return max(cands, key=lambda v: (trailing_zeros(v), votes[v], -v))


def above_space_line(r, radius, cfg):
    """Is this high enough above the body to call it space rather than the body?

    Measured over the reference sphere, not over terrain: the sphere height
    can be worked out on every frame, so the answer cannot flicker with
    whether the HUD's height values happened to parse.
    """
    return (r - radius) > cfg["space_line_m"]


def in_orbit(w, cfg):
    """Is waypoint `w` up in orbit over its body -- a station such as Port
    Thresler, 124 km up -- rather than on or near the ground? Then it has
    no ground under it for the height map to show."""
    if w.get("frame", "planet") != "planet":
        return False
    r = math.dist((w["x"], w["y"], w["z"]), (0.0, 0.0, 0.0))
    return above_space_line(r, w.get("radius", cfg["default_radius"]), cfg)


def has_ground(w, cfg):
    """Does waypoint `w` have ground under it for the height map to show: on
    a body, and not up in orbit over it?"""
    return w.get("frame", "planet") == "planet" and not in_orbit(w, cfg)


def far_from_body(r, radius, cfg):
    """Too far for "near <body>" to mean anything?

    A zone reaches Gm past its surface, so the space line alone leaves one
    wording covering everything from a station in low orbit to a Lagrange
    station four orders of magnitude further out. HUR-L3 reads 6.67 Gm from
    Crusader, whose zone it is in; "In Space near crusader" is a false claim
    at that distance, and the body is still the only bearing available.
    """
    return (r - radius) > cfg["far_line_m"]


def plausible(r, radius, radius_known):
    """Is a distance from this body's centre a possible one?

    Only the floor says anything about the body: you cannot be inside it.

    There is deliberately no proximity ceiling. A body's zone reaches vastly
    further than its surface -- a real reading 55.85 Gm from Crusader, with
    the HUD's own height values agreeing with it exactly, was being thrown
    away by a ceiling of five radii, and the looser branch for an unread
    radius topped out at 50 Gm and threw it away too. Both were guesses about
    how far a zone extends, and both were wrong by orders of magnitude.

    What remains only rejects magnitudes no coordinate in the game reaches.
    Readings far from a body are corroborated instead by the height identity
    in State.update, which is evidence rather than an assumption.
    """
    if not 0.0 < r <= SYSTEM_EXTENT_M:
        return False
    return r >= 0.9 * radius if radius_known else r >= 100_000.0


def parse_heights(text):
    """Return (elevation_under_cam, altitude) in metres, each None if unread.

    Both come off the Radius row. Neither is trusted here: State.update checks
    them against |CamPos| - radius before showing either, because that sum is
    the only handle on whether the digits OCRed correctly.
    """
    elev = alt = None
    for line in text.splitlines():
        if elev is None:
            m = _ELEV_RE.search(line)
            if m:
                elev = _as_height(m.group(1))
        if alt is None:
            m = _ALT_RE.search(line)
            if m:
                alt = _as_height(m.group(1))
    return elev, alt


def _as_height(tok):
    """A height token as a float, or None if it is not a usable number."""
    tok = restore_decimal(tok.rstrip("."), min_digits=7)
    try:
        return float(tok)
    except ValueError:
        return None


def parse_readout(text, default_radius):
    """Return (planet, radius, pos, radius_known) or None if no fix was found.

    `pos` is planet-local metres from the CamPos row. `radius` comes from the
    HUD's Radius row, falling back to BODY_RADII by planet name and then to
    `default_radius`; `radius_known` is False only in that last case.
    """
    pos = planet = radius = None
    zones = []
    for line in text.splitlines():
        if pos is None:
            pos = campos_position(line)
        m = _ZONE_ROW_RE.search(line)
        if m:
            zones.append(m.groups())
        if planet is None:
            m = _PLANET_NAME_RE.search(line)
            if m and m.group(1).strip():
                planet = m.group(1).strip()
        if radius is None:
            m = _RADIUS_RE.search(line)
            if m and float(m.group(1)) >= 1000.0:
                radius = float(m.group(1))
    if pos is None:
        pos = planet_zone_position(zones, planet)
    if pos is None:
        return None
    # Canonical key where possible: the HUD writes the same body as "nyx1" or
    # "OOC Stanton 4 Microtech", and waypoints must group under one name.
    key = resolve_body(planet)
    known = radius is not None
    if radius is None and key:
        radius, known = BODY_RADII[key], True
    if radius is None:
        radius = float(default_radius)
    return (key or fold(planet or "") or "unknown", radius, pos, known)

# ----------------------------------------------------------------------------
# The system frame
#
# Everything else here is planet-local, which exists only inside a body's zone.
# A ship parked between bodies has no such position, so it cannot be marked at
# all without this. The HUD prints a system-frame position on two rows:
#
#   Zone: SolarSystem_871500387367 Pos: 22487898.6236km 37081092.2270km -4126.10m
#   Zone: Root Pos: 22487898.6236km 37081092.2270km -4126.10m
#
# Note the units differ within one row: two values in km, one in m.
#
# The two rows carry the same numbers, which looks like a free cross-check and
# is not one. They are the same glyphs in the same font, so they garble the
# same way: across ten captured frames the rows agreed twice, and both of those
# agreements were on a wrong value ("37681092" for a true "37081092", and a
# truncated "4177km"). Agreement is therefore used only to reject a frame where
# they differ -- it is never taken as evidence that a reading is right.
#
# What does work is time. The true value moved smoothly, 37081092 -> ...091 ->
# ...090 -> ...089, while a digit error jumps by 600,000 km. So a reading is
# believed only once it is consistent with the one before it.
# ----------------------------------------------------------------------------

# Rounding between the two rows; anything larger means one of them is garbled.
SYSTEM_ROW_TOLERANCE_M = 1000.0

# Biggest step between frames still treated as flight rather than a misread.
# Measured flight ran about 2.4 km per frame at the default interval, so this
# allows some forty times that and still rejects what was seen going wrong: a
# frame whose third value read +882 km among neighbours at -77 km slipped
# through a 2,000 km limit and put the position 960 km out.
#
# Quantum travel outruns this. The Root row froze for a whole jump once
# (Euterpe to Hurston, 2026-10-14: the same value for 226 s), but ArcCorp to
# Wala (2026-10-25) it kept moving every frame, and every reading was refused:
# so a jump is followed by on_course instead.
SYSTEM_LOCK_KM = 100.0

# A jump flies a straight line, so readings beyond the lock are believed when
# three in a row run on one course: the second step within COURSE_DEG of the
# first's direction, and no faster than COURSE_MAX_M_S. Twice light, as the
# times are when a read finished, not when the frame was taken: one logged
# step came out at 1.6c. The speed itself is not compared step to step: it
# changed sevenfold between frames slowing down at Wala.
COURSE_DEG = 5.0
COURSE_MAX_M_S = 2 * starmap.LIGHT_M_S

# How still you must be for the position to be worth marking. Marking a parked
# ship is the point, so this only has to be tight enough to exclude a misread.
SYSTEM_STABLE_KM = 10.0

# Frames in a row whose two positions must put a body's star within
# SPIN_AGREE_DEG of each other before its spin anchor is re-checked, and how
# far out the anchor must be to be corrected and saved. Measured parked, the
# angle wandered by 0.02 deg.
SPIN_VOTES = 3
SPIN_AGREE_DEG = 0.1
SPIN_CORRECT_DEG = 0.1

# Agreeing frames needed before a position is believed from nothing. Three
# rather than two, because one digit can be misread the same way twice running
# and a pair of matching errors is indistinguishable from a pair of truths.
SYSTEM_RELOCK_FRAMES = 3

# How often the believed system position is logged, with how far it has moved
# since the last line. Purely a measurement: the planet frame rotates with its
# body -- 0.021 deg/s on Crusader, which sweeps a motionless ship 18,583 km/s
# at 54 Gm -- and whether the root frame does the same decides which frame a
# waypoint out in space belongs in. Nothing here has ever measured it. Parked
# and still, these lines say: metres over a minute is a static frame,
# thousands of km is not. Twelve lines a minute, which the log can carry.
SYSTEM_LOG_SECONDS = 5.0

# Stands where a body name would for a waypoint out between them, so that
# grouping, naming and the panel need no special case for it.
DEEP_SPACE = "deep-space"

# "Pos" reads as "Pas" often enough to matter, so the vowel is loose.
_SYS_ROW_RE = re.compile(r"\bp[o0a]s\b\s*[:;]?\s*(.+)", re.I)

# The values run together on this row -- "37168944.6349km-~73.0260km" -- and
# whatever sits between them takes the minus with it: "km-~", "km-+" and "km--"
# were all captured for the same negative value. Reading the sign from a single
# character lost it and turned -73 into +73, which then made the two rows look
# like they disagreed and threw the frame away. So the sign comes from a run of
# characters before the digits, and a minus anywhere in that run means negative.
_SYS_VALUE_RE = re.compile(r"([-+~\s]*)(\d[\d.,\s]*?)\s*(km|m)\b", re.I)


def _sys_values(tail):
    """The three numbers off a system-frame row, in metres, or None.

    Each value carries its own unit and they are not the same unit, so the
    suffix has to be read per value rather than once for the row.
    """
    out = []
    for sign, raw, unit in _SYS_VALUE_RE.findall(tail):
        # Tesseract puts spaces and commas inside long numbers:
        # "22487898. 6236km" and "37681092,2270km" both occur.
        cleaned = raw.replace(" ", "").replace(",", ".").rstrip(".")
        if cleaned.count(".") > 1:          # "37,081,092.2270" -> keep the last
            head, _, frac = cleaned.rpartition(".")
            cleaned = head.replace(".", "") + "." + frac
        try:
            value = float(cleaned)
        except ValueError:
            return None
        if "-" in sign:
            value = -abs(value)
        out.append(value * 1000.0 if unit.lower() == "km" else value)
        if len(out) == 3:
            return tuple(out)
    return None


def on_course(a, b, c):
    """a, b, c: (time, system position), oldest first. Do they run on one
    straight course, as a quantum jump does? A misread digit moves one value
    by a power of ten, which turns the course or outruns COURSE_MAX_M_S."""
    (_, pa), (tb, pb), (tc, pc) = a, b, c
    one = [q - p for p, q in zip(pa, pb)]
    two = [q - p for p, q in zip(pb, pc)]
    n1, n2 = math.hypot(*one), math.hypot(*two)
    if n1 == 0 or n2 == 0 or n2 > COURSE_MAX_M_S * max(tc - tb, 1.0):
        return False
    cos = sum(p * q for p, q in zip(one, two)) / (n1 * n2)
    return cos >= math.cos(math.radians(COURSE_DEG))


def parse_system_pos(text):
    """System-frame position in metres, or None.

    Read from the Root row, with the SolarSystem row used only to contradict
    it. Where both parse and disagree, the frame is thrown away: one of them
    is garbled and there is no way to tell which.
    """
    root = solar = None
    for line in text.splitlines():
        low = canon(line)
        if "root" not in low and "solarsystem" not in low:
            continue
        m = _SYS_ROW_RE.search(line)
        if not m:
            continue
        values = _sys_values(m.group(1))
        if values is None:
            continue
        if "solarsystem" in low:
            solar = values
        else:
            root = values
    if root and solar and math.dist(root, solar) > SYSTEM_ROW_TOLERANCE_M:
        return None
    return root or solar


# A parked ship on a spinning body moves the system position by metres a second,
# so the same reading for this long is not a ship that has stopped. A 5-minute
# freeze was seen with the HUD visibly changing; this says which part stood still.
FREEZE_LOG_SECONDS = 20.0


class FreezeWatch:
    """Says why the system position stopped changing, once per freeze.

    Fed every frame with a hash of the captured image and the position read from
    it. If the position repeats while the image keeps changing, the game is
    drawing and the row or the reader is stuck; if the image is identical too,
    the capture is returning a stale frame or the HUD stopped redrawing.
    """

    def __init__(self, after=FREEZE_LOG_SECONDS):
        self.after = after
        self.last_hash = None
        self.pos = None
        self.since = None
        self.reads = 0           # frames that parsed to the same position
        self.dropped = 0         # frames whose position did not parse at all
        self.changed = 0
        self.said = False

    def feed(self, now, frame_hash, pos, row=""):
        """Log lines to write for this frame (usually none).

        A frame that parsed to nothing counts too: the held position is simply
        repeated while the reader fails, which looks like a freeze from outside
        and used to go unreported.
        """
        out = []
        changed = self.last_hash is not None and frame_hash != self.last_hash
        self.last_hash = frame_hash
        if pos is not None and pos != self.pos:
            if self.said:
                out.append(f"system row moving again after "
                           f"{now - self.since:.0f} s")
            self.pos, self.since = pos, now
            self.reads, self.dropped, self.changed, self.said = 0, 0, 0, False
            return out
        if self.since is None:
            return out
        if pos is None:
            self.dropped += 1
        else:
            self.reads += 1
        self.changed += changed
        if not self.said and now - self.since >= self.after:
            self.said = True
            if self.dropped > self.reads:
                verdict = ("most frames did not parse, so the reader is "
                           "losing the row" + ("" if row else " (no Root row "
                                               "text seen at all)"))
            elif self.changed == 0:
                verdict = "the capture looks stale or the HUD stopped redrawing"
            else:
                verdict = ("the screen is redrawing, so the row or the reader "
                           "is stuck")
            out.append(f"system pos unchanged for {now - self.since:.0f} s "
                       f"({self.reads} reads, {self.dropped} unparsed); screen "
                       f"image changed {self.changed} times: {verdict}; "
                       f"row {row!r}")
        return out


# A step of the screen reader's frame (the game check, the grab, the OCR read,
# the update) this long is stuck. On building-008 (microTech, 2026-11-07) the
# reader logged nothing for 115 s while the hotkeys still worked, so the
# overlay only said the fix was going stale and the log could not say why.
STUCK_SECONDS = 15.0


class StepWatch:
    """Which step of a frame the screen reader is in, and since when, so a
    watchdog in another thread (watch_reader) can tell when it is stuck in
    one and say where. Only the step and the time are shared, under a lock.
    """

    def __init__(self, after=STUCK_SECONDS):
        self.after = after
        self.lock = threading.Lock()
        self.step = None        # None: waiting between frames, never stuck
        self.since = None
        self.thread = None      # the reader's thread id, for its stack
        self.stuck = False

    def enter(self, step, now):
        """The reader starts `step`, or None to wait for the next frame.
        Returns a line to log when it had been reported stuck, else None."""
        with self.lock:
            out = (f"screen reader moving again after "
                   f"{now - self.since:.0f} s in {self.step}"
                   if self.stuck else None)
            self.step, self.since, self.stuck = step, now, False
            self.thread = threading.get_ident()
        return out

    def check(self, now):
        """The step the reader has been in for `after` seconds, the first
        time it has, or None."""
        with self.lock:
            if (self.step is None or self.stuck
                    or now - self.since < self.after):
                return None
            self.stuck = True
            return self.step


def watch_reader(state, stop, every=1.0):
    """The screen reader's watchdog, in a thread of its own: logs once when
    the reader is stuck in a step (state.reader), with where in the code its
    thread is, and the overlay says so while it is (health)."""
    while not stop.wait(every):
        step = state.reader.check(time.time())
        if step is None:
            continue
        frame = sys._current_frames().get(state.reader.thread)
        where = " < ".join(f"{f.name} ({os.path.basename(f.filename)}:"
                           f"{f.lineno})" for f in reversed(
                               traceback.extract_stack(frame)[-6:])) \
            if frame else ("its thread has ended: the error that ended it "
                           "is in the console")
        state.log(f"screen reader stuck {state.reader.after:.0f} s in "
                  f"{step}: {where}")


# ----------------------------------------------------------------------------
# Shared state
# ----------------------------------------------------------------------------


class State:
    def __init__(self, cfg, waypoints):
        self.lock = threading.Lock()
        self.reader = StepWatch()   # where the screen reader is in a frame
        self.cfg = cfg
        self.waypoints = waypoints
        self.planet = None
        self.radius = cfg["default_radius"]
        self.pos = None
        self.latlon = None
        self.fix_time = 0.0
        self.ref = None
        self.heading = None
        self.heading_time = 0.0
        self.target = None       # the id of the waypoint navigated to
        self.status = "starting..."
        self.note = ""
        self.note_time = 0.0
        self.restart = False     # start again once closed (a restore or wipe)
        self.startup_notice = None      # what the start did to the data
        self.hits = 0            # OCR cycles that produced a usable fix
        self.misses = 0
        self.radius_votes = {}   # planet -> {radius reading: times seen}
        self.elev = None         # terrain height over the reference sphere, m
        self.agl = None          # height over that terrain, m; None if unsure
        self.replaced = None     # (planet, record it replaced) until reviewed
        self.heights_bad = 0     # height reads dropped for failing the identity
        self.heights_time = 0.0  # when heights were last believed
        self.heights_conflict = False   # last frame's heights contradicted it
        self.heights_seen = None # (elev, alt, |pos| - radius, radius) when they did
        self.game_up = None      # True / False / None when it cannot be told
        self.planet_misses = 0   # frames whose Planet row could not be read
        self.radius_from_table = 0  # frames whose radius reading was overruled
        self.radius_corrected = 0   # frames where the table lost to the HUD
        self.sys_pos = None      # system-frame position, once it is believed
        self.sys_prev = None     # the one before it, for the stillness test
        self.sys_candidate = None   # a reading waiting to be corroborated
        self.sys_path = []       # last (time, reading)s beyond the lock: a jump?
        self.sys_log_time = 0.0  # when the system position was last logged
        self.sys_log_pos = None  # and what it was, to measure drift against
        self.sys_hits = 0        # how many frames have agreed with it
        self.spin_votes = []     # (body, time, star's longitude) not yet agreed
        self.system = None       # which star system the body is in
        self.location = None     # the game's own name for the place, if read
        self.location_seen = None   # a different name, not yet believed
        self.location_hits = 0
        self.hud_up = False      # debug HUD on screen, fix or no fix
        self.planet_candidate = None      # a different body name, not yet believed
        self.planet_candidate_hits = 0
        self.planet_unmatched = None     # last name that matched no body
        self.analysis = None     # a spin.SpinSession while one is running
        self.bodies = {}         # planet -> what its analysis found
        self.stations = {}       # {"fetched": time, "data": UEX records}
        self.survey = False      # recording ground heights into the height map
        self.survey_marked = set()  # bodies this survey has put a waypoint on
        self.survey_pattern = "free fly"   # the last one started, see survey.py
        self.survey_plan = None  # the course being flown, None for free fly
        self.survey_saved = None  # the last square, flown or not: SURVEY_FILE
        self.survey_guide = None  # what survey.step said at the last fix
        self.heightmap = {}      # body -> surveyed cells, see heightmap.py
        self.heightmap_dirty = False
        self.heightmap_saved = 0.0
        self.traces = []         # traced lines, see traces.py: TRACES_FILE
        self.trace = None        # the one being traced, also in self.traces
        self.trace_last = None   # (pos, time) of its last point
        self.trace_held = None   # (planet, pos, time): first fix, unconfirmed
        self.trace_why = None    # why the last fix added no point, or None
        self.trace_drops = 0     # fixes dropped in a row since the last point
        self.trace_rejoin = None  # (planet, pos, time): the last fix dropped
        self.trace_kept = None   # points a resumed trace had, else None
        self.trace_back = False  # resumed, and not back where it ended yet
        self.traces_dirty = False
        self.traces_saved = 0.0
        self.maps = []           # maps kept to print, see maps.py: MAPS_FILE
        self.checked_pos = None  # (planet, pos, time) the heights last backed
        self.log = lambda msg: None

    def flash(self, text):  # call with lock held
        self.note = text
        self.note_time = time.time()

    @staticmethod
    def _heights_back_the_reading(heights, r, radius, radius_known, table):
        """Do the HUD's heights vouch for this frame's radius over the table's?

        True only when the identity holds for one and not the other, so a
        frame that cannot tell them apart leaves the table in charge.
        """
        elev, alt = heights or (None, None)
        if not radius_known or elev is None or alt is None or radius == table:
            return False
        total = elev + alt
        return (abs(total - (r - radius)) <= HEIGHT_TOLERANCE
                and abs(total - (r - table)) > HEIGHT_TOLERANCE)

    def _settle_system_pos(self, pos, now):
        """The system-frame position to believe. Call with the lock held.

        A reading is taken only when it is consistent with one already
        believed. A misread digit moves the position by 600,000 km where
        flight moves it by under one, so consistency over time is what
        separates them -- the two HUD rows cannot, as they garble identically.

        With nothing believed yet, SYSTEM_RELOCK_FRAMES readings have to agree
        before one is. Two would not be enough: the same digit can be misread
        the same way twice running, and a pair of matching errors would take
        the lock exactly as a pair of matching truths would.

        Quantum travel outruns the limit, and is followed instead while three
        readings in a row run on one course (see on_course).
        """
        if pos is None:
            return self.sys_pos
        limit = SYSTEM_LOCK_KM * 1000.0
        near = (self.sys_pos is not None
                and math.dist(pos, self.sys_pos) <= limit)
        if near:
            self.sys_candidate = None               # flight, not a misread
            self.sys_hits = 0
            self.sys_path = []
            self.sys_prev = self.sys_pos
            return pos
        if self._on_jump(pos, now):
            self.sys_candidate = None
            self.sys_hits = 0
            self.sys_prev = None                    # moving: not still
            return pos
        if self.sys_pos is not None:
            # Only jumps and misreads get here; logged, with sub-second
            # times, as this is what showed the row freezing in a jump.
            self.log(f"system reading {math.dist(pos, self.sys_pos) / 1000:,.0f}"
                     f" km out, held: t={now:.2f} {pos}")
        if (self.sys_candidate is not None
                and math.dist(pos, self.sys_candidate) <= limit):
            self.sys_hits += 1
            self.sys_candidate = pos                # follow the drift
            if self.sys_hits >= SYSTEM_RELOCK_FRAMES:
                self.sys_candidate = None
                self.sys_hits = 0
                self.sys_path = []
                self.sys_prev = None
                return pos
            return self.sys_pos
        self.sys_candidate = pos
        self.sys_hits = 1
        return self.sys_pos

    def _on_jump(self, pos, now):
        """Is this reading beyond the lock the next one of a jump? Call with
        the lock held. The last two readings are kept for the next frame; a
        reading off the course already believed is dropped, not kept, so one
        misread costs one frame rather than the course."""
        path = self.sys_path + [(now, pos)]
        if len(path) >= 3 and on_course(*path[-3:]):
            self.sys_path = path[-2:]
            return True
        if not (self.sys_path and self.sys_path[-1][1] == self.sys_pos):
            self.sys_path = path[-2:]
        return False

    def system_still(self):
        """Is the system position steady enough to be worth marking?

        Marking a parked ship is the point, so this only has to be tight
        enough to exclude a misread, not to demand perfect stillness.
        """
        with self.lock:
            return (self.sys_pos is not None and self.sys_prev is not None
                    and math.dist(self.sys_pos, self.sys_prev)
                    <= SYSTEM_STABLE_KM * 1000.0)

    def _recheck_spin(self, planet, pos, sys_pos, now):
        """Re-anchor the body's spin on where its star is now, once
        SPIN_VOTES frames in a row agree on it, and save it when the record
        was SPIN_CORRECT_DEG out (see spin.reanchor). Call with the lock held.
        """
        rec = self.bodies.get(planet)
        sub = spin.measured_subsolar(rec, sys_pos, pos)
        if sub is None:
            self.spin_votes = []
            return
        votes = [v for v in self.spin_votes if v[0] == planet]
        omega = rec["omega_deg_s"]
        if any(abs(spin.wrap180(s - omega * (now - t) - sub)) > SPIN_AGREE_DEG
               for _, t, s in votes):
            votes = []                              # start again from this one
        self.spin_votes = votes + [(planet, now, sub)]
        if len(self.spin_votes) < SPIN_VOTES:
            return
        self.spin_votes = []
        new, err = spin.reanchor(rec, sub, now)
        if abs(err) < SPIN_CORRECT_DEG:
            return
        self.bodies[planet] = new
        save_json(BODIES_FILE, self.bodies)
        self.log(f"spin of {planet} re-anchored: record {err:+.3f} deg out, "
                 f"rate {omega:.9f} -> {new['omega_deg_s']:.9f} deg/s")
        self.flash(f"{planet}: spin corrected by {err:+.1f} deg")

    def _settle_location(self, name):
        """The place name to believe this frame. Call with the lock held.

        The row OCRs badly: twelve frames of one unmoving location gave six
        different strings -- "NewBabbage" read as "KewBabbage", "RewBabbage",
        even "Heyfphhrge" -- so taking whatever the latest frame said made the
        line flicker between misreadings of the same name.

        A new name therefore has to repeat before it replaces the one on
        screen, the same rule the body name uses, and for the same reason: a
        garbled name rarely repeats identically, a real move always does.
        """
        if not name or name == self.location:
            self.location_seen = None
            self.location_hits = 0
            return self.location
        if self.location is None:
            return name                   # nothing on screen yet to protect
        if name == self.location_seen:
            self.location_hits += 1
        else:
            self.location_seen = name
            self.location_hits = 1
        if self.location_hits >= LOCATION_SWITCH_FRAMES:
            return name
        return self.location

    def _log_system_drift(self, now):
        """Log the system position and its drift since the last line.

        Raw metres rather than fmt_dist: the question is whether a parked ship
        holds still to centimetres, and the metre tier rounds 8 cm to "0 m".
        """
        if self.sys_pos is None or now - self.sys_log_time < SYSTEM_LOG_SECONDS:
            return
        # The last body fix beside it, with its own time: the star map turns
        # that into a system position (starmap.system_point), and a parked
        # ship is where the two can be checked against each other.
        fix = (f"; planet {self.planet} {self.pos} at t={self.fix_time:.2f}"
               if self.pos is not None else "")
        if self.sys_log_pos is None:
            self.log(f"system pos {self.sys_pos}{fix}")
        else:
            self.log(f"system pos {self.sys_pos} moved "
                     f"{math.dist(self.sys_pos, self.sys_log_pos):,.3f} m in "
                     f"{now - self.sys_log_time:.1f}s{fix}")
        self.sys_log_pos, self.sys_log_time = self.sys_pos, now

    def _set_system(self, name):
        """Set the system, logging a change. Call with the lock held."""
        if name != self.system:
            self.log(f"system now {name}")
            self.system = name

    def _settle_planet(self, planet):
        """The body to believe this frame. Call with the lock held.

        Changing body is rare -- it means flying to another planet -- while
        misreading its name happens whenever the view changes. The Planet row
        is separate from CamPos and fails independently of it, and the name
        OCRs badly enough that "Planetinyxl" is normal; the repair table
        catches "nyxl" and "micr0Tech" but not "microTecn" or "rnicroTech".

        Each unrepaired variant is a different body as far as the waypoint
        list is concerned, which emptied the panel mid-flight and resized it.
        A save during one of those frames would have been filed under a body
        that does not exist. So a new name has to repeat before it is
        believed: a garbled one rarely repeats identically, a real one always
        does. Keeping the old body also keeps its agreed radius, and with it
        the height, instead of dropping to default_radius.
        """
        if planet not in BODY_SYSTEM and planet != "unknown":
            # No body by that name, even allowing for OCR damage (see
            # fuzzy_body): a misread, which repeats as long as the screen
            # does not change, so it is never believed. A body missing from
            # the table has to be added to it.
            if planet != self.planet_unmatched:
                self.planet_unmatched = planet
                self.log(f"planet read as {planet}: no such body")
            planet = "unknown"
        if self.planet in (None, "unknown"):
            return planet                      # nothing worth protecting yet
        if planet == self.planet:
            self.planet_candidate = None
            self.planet_candidate_hits = 0
            return planet
        if planet == "unknown":                # row unread; not a body at all
            self.planet_misses += 1
            if self.planet_misses == 1:
                self.log(f"planet row unread - keeping {self.planet}")
            return self.planet
        if planet == self.planet_candidate:
            self.planet_candidate_hits += 1
        else:
            self.planet_candidate = planet
            self.planet_candidate_hits = 1
            self.log(f"planet read as {planet}, holding {self.planet} "
                     f"until it repeats")
        if self.planet_candidate_hits >= PLANET_SWITCH_FRAMES:
            self.log(f"planet changed {self.planet} -> {planet}")
            return planet
        return self.planet

    def set_hud_visible(self, up):
        """Record whether the debug HUD is on screen. Logs each change.

        A fix needs the HUD; the absence of one does not mean the absence of
        the HUD. Knowing which it is separates "between bodies" from "the HUD
        is off", and only the second is something to go and fix.
        """
        with self.lock:
            if up == self.hud_up:
                return
            self.hud_up = up
            self.log("debug HUD visible" if up else "debug HUD not on screen")

    def set_game_up(self, up):
        """Record whether the game is running, and log each change.

        A closed game must not leave its last position on the overlay, so the
        fix is dropped with it: a stale readout that looks live is worse than
        no readout. None means detection failed and is treated as running.
        """
        with self.lock:
            if up is self.game_up:
                return
            self.game_up = up
            if up is False:
                self.pos = self.latlon = None
                self.elev = self.agl = None
                self.heights_conflict = False
                self.location = None
                self.sys_pos = self.sys_prev = self.sys_candidate = None
                self.sys_hits = 0
                self.sys_path = []
                self.analysis = None
                self.status = "game not running"
                self.log("game not running - idling, no capture")
            elif up is True:
                self.log("game detected - capturing")
            else:
                self.log("cannot tell if the game is running - capturing anyway")

    def update(self, res, heights=None, system=None, location=None,
               sys_pos=None):
        now = time.time()
        with self.lock:
            # Tracked whatever else the frame held: it is the only position
            # there is with no body in range, and it is what a waypoint out
            # there is measured against.
            self.sys_pos = self._settle_system_pos(sys_pos, now)
            self._log_system_drift(now)
            # A place with no ground is sampled whether or not a body is in
            # range, and only on a reading this frame produced.
            if (isinstance(self.analysis, spin.SpaceSession)
                    and sys_pos is not None and self.sys_pos == sys_pos):
                self.analysis.add(now, sys_pos)
            if res is None:
                missing = ("readout not found - try Find HUD text in "
                           "Settings > Other")
                if self.status != missing:
                    self.log("fix lost: no CamPos row in the capture"
                             if self.status == "ok" else
                             "no CamPos row in the capture - is the debug HUD "
                             "on? (r_DisplayInfo 2)")
                self.status = missing
                self.misses += 1
                self.elev = self.agl = None
                self.heights_conflict = False
                # Between bodies the zone rows are the only thing that names
                # the system (zone_system): without them the star map stayed
                # on Stanton in Nyx.
                self._set_system(system or self.system)
                return
            self.location = self._settle_location(location)
            planet, radius, pos, radius_known = res
            settled = self._settle_planet(planet)
            planet = settled
            # The table wins: it is keyed on the body, which has already been
            # settled, whereas the HUD's own copy of the system name is only
            # there for some bodies. The reading is the fallback for a body
            # added after this table was written.
            self._set_system(BODY_SYSTEM.get(planet) or system or self.system)
            r = math.sqrt(sum(c * c for c in pos))
            # The Radius row OCRs badly (a 0 read as 6 turns 1,000,000 into
            # 1,600,000) and a wrong radius both throws away good positions and
            # corrupts the height. Collect the readings that agree with the
            # position and use the roundest, rather than trusting this frame.
            # Readings are collected either way: for a body the table does not
            # know, and for one whose table entry a patch has made stale, they
            # are the only source there is.
            if radius_known and plausible(r, radius, True):
                votes = self.radius_votes.setdefault(planet, {})
                votes[radius] = votes.get(radius, 0) + 1

            table = BODY_RADII.get(planet)
            if table is not None and self._heights_back_the_reading(
                    heights, r, radius, radius_known, table):
                # The table is exact where a reading is noisy, but it is not
                # beyond being wrong. Where the HUD's own two height values
                # agree with the frame's radius and disagree with the table's,
                # the reading wins: that is evidence, where preferring the
                # table is assumption.
                #
                # Crusader's entry was 10 m out. Small enough to navigate by,
                # large enough to break the identity, so every height reading
                # on Crusader was being thrown away -- and, once a save
                # consulted the identity, every save there too whenever the
                # Radius row failed to parse. That entry is corrected now;
                # this branch stays for the next one a patch makes stale,
                # which will not announce itself either.
                self.radius_corrected += 1
                if self.radius_corrected == 1:
                    self.log(f"table has {table:,.0f} for {planet}, but the "
                             f"HUD's heights agree with {radius:,.0f}")
            elif table is not None:
                # The table is exact where the reading is noisy, and voting on
                # noise only picks the least bad of several wrong answers: one
                # session settled on 213,601 m for Euterpe, whose radius is
                # 213,000 m, and carried that 601 m error into every height.
                # So a body the table knows takes its radius from the table.
                #
                # Applied whether or not the position agrees with it, so that
                # the gate below judges the fix against the body's real size.
                # Conditioning this on agreement left an unreadable Radius row
                # falling through to default_radius, whose window spans
                # 100km-50,000km -- which is how a fix 4,000 km from Clio was
                # once accepted and saved.
                #
                # This is not a staleness check. If a patch changed a body's
                # radius the table would keep winning and every height would
                # be wrong by the difference, with nothing here able to tell.
                # BODY_RADII has to be corrected when the game changes one.
                if radius_known and radius != table:
                    self.radius_from_table += 1
                    if self.radius_from_table == 1:
                        self.log(f"radius read {radius:,.0f}, using the "
                                 f"table's {table:,.0f} for {planet}")
                radius, radius_known = table, True
            else:
                agreed = best_radius(self.radius_votes.get(planet, {}), r)
                if agreed is not None:
                    if agreed != radius:
                        self.log(f"radius read {radius:,.0f}, "
                                 f"using {agreed:,.0f}")
                    radius, radius_known = agreed, True
            if not plausible(r, radius, radius_known):
                self.log(f"fix rejected: r={r:,.0f} radius={radius:,.0f} "
                         f"pos={pos}")
                self.status = f"ignored implausible reading (r={r:,.0f} m)"
                self.misses += 1
                self.elev = self.agl = None
                self.heights_conflict = False
                return
            # Heights are only shown when the HUD's own two values add up to
            # the height the position implies:
            #   |CamPos| - radius == ElevationUnderCam + Altitude
            # verified exact in game. Neither reading has a roundness or table
            # fallback to lean on, so this sum is the only evidence the digits
            # OCRed correctly -- a 0 read as 6 breaks it by thousands. Checked
            # against the agreed radius, since that is the one trusted by now.
            # Held briefly rather than dropped the instant one frame fails.
            # Otherwise the height line alternates between two different
            # quantities several times a second, which reads as the altitude
            # itself jumping around.
            elev, alt = heights or (None, None)
            fresh_elev = None
            if elev is not None and alt is not None:
                if abs((elev + alt) - (r - radius)) <= HEIGHT_TOLERANCE:
                    self.elev, self.agl = elev, alt
                    fresh_elev = elev
                    self.heights_time = now
                    self.heights_conflict = False
                else:
                    # Recorded, not only counted: a save consults this, since
                    # the disagreement is as likely to be the position's fault
                    # as the heights'.
                    self.heights_conflict = True
                    self.heights_seen = (elev, alt, r - radius, radius)
                    self.heights_bad += 1
                    if self.heights_bad == 1:
                        self.log(f"heights dropped: elev {elev:,.1f} + alt "
                                 f"{alt:,.1f} != {r - radius:,.1f}")
            else:
                # Unread heights contradict nothing.
                self.heights_conflict = False
            if now - self.heights_time > HEIGHT_HOLD_SECONDS:
                self.elev = self.agl = None
            lat, lon, _ = to_latlon(*pos)
            if planet != self.planet:
                self.ref = None
                self.heading = None
            if self.ref is None:
                self.ref = (lat, lon)
            else:
                d = surface_distance(self.ref[0], self.ref[1], lat, lon, radius)
                if d >= self.cfg["min_move"]:
                    self.heading = bearing(self.ref[0], self.ref[1], lat, lon)
                    self.heading_time = now
                    self.ref = (lat, lon)
            # Judged against the last position the heights vouched for, not
            # the last one read: a frame with its heights unread carries a
            # position nothing has checked, and measuring from a misread one
            # dropped good frames after it (Harper's Point, 2026-10-14).
            ref = self.checked_pos
            jumped = (ref is not None and ref[0] == planet
                      and too_fast(ref[1], ref[2], pos, now))
            if fresh_elev is not None:
                self.checked_pos = (planet, pos, now)
            self.planet, self.radius, self.pos = planet, radius, pos
            self.latlon = (lat, lon)
            self.fix_time = now
            if self.status != "ok":
                self.log("first fix" if self.misses == 0
                         else f"fix regained after {self.misses} misses")
                self.misses = 0
            self.status = "ok"
            self.hits += 1
            # Only a height this frame read and the identity backed: the one
            # on screen is held for HEIGHT_HOLD_SECONDS, and recording that
            # would copy it onto ground the ship has since flown over. Nothing
            # above survey_max_height_m either, where the HUD's ground is a
            # unreadable or suspect -- and so stations never shape the ground.
            # Nor a position that jumped: a dropped minus sign mirrors the fix
            # to the far side of the body at the same distance from its
            # centre, which the height identity cannot see (microTech,
            # 2026-10-14: longitude 39.7 read as 140.3, 1,093 km away).
            if self.survey:
                why = survey_refusal(elev, alt, fresh_elev, jumped, planet,
                                     r - radius, self.cfg)
                if why is None:
                    heightmap.add_sample(self.heightmap, planet, radius, pos,
                                         fresh_elev)
                    self.heightmap_dirty = True
                    if planet not in self.survey_marked:
                        self.survey_marked.add(planet)
                        mark_survey_start(self)
                # Every frame, kept or not, with the raw readings: where the
                # HUD's ground turns to noise on a climb is read off this.
                self.log(f"survey h {r - radius:,.1f} elev {elev} alt {alt} "
                         f"{why or 'kept'}")
                # Not on a jump either: a misread could pass a corner.
                if self.survey_plan is not None and not jumped:
                    plan = self.survey_plan
                    was = (plan["leg"], plan["joined"], plan["origin"])
                    moving = (self.heading if self.heading is not None
                              and now - self.heading_time < 15 else None)
                    self.survey_guide = survey.step(plan, planet, pos, radius,
                                                    moving)
                    if (plan["leg"], plan["joined"], plan["origin"]) != was:
                        save_json(SURVEY_FILE, plan)  # resumable from here
            if self.trace is not None:
                trace_fix(self, planet, radius, pos, now)
            # A sample is the system position and the planet-frame position
            # from the same frame. Only a reading this frame produced and the
            # settling accepted counts: otherwise a held value would be
            # sampled over and over and read as a ship that has stopped.
            #
            # Not while the HUD's own heights contradict the position: the
            # analysis trusts that one planet-frame position throughout, and a
            # misread digit that repeats on a parked ship (the image does not
            # change, so neither does the misread) turned Clio's spin into
            # "moving".
            if (isinstance(self.analysis, spin.SpinSession)
                    and sys_pos is not None and self.sys_pos == sys_pos
                    and not self.heights_conflict):
                if not self.analysis.add(now, sys_pos, pos):
                    self.log("analysis: ship moved - starting again")
            # The same pairing keeps an analysed body's spin anchor current,
            # on the same conditions, and not from a fix that jumped: a
            # dropped minus sign mirrors it at the same distance and height.
            if (sys_pos is not None and self.sys_pos == sys_pos
                    and not self.heights_conflict and not jumped):
                self._recheck_spin(planet, pos, sys_pos, now)
            # In space but inside a body's zone: whether the place holds still
            # over the body decides how it is found again (see nearest_space).
            if (isinstance(self.analysis, spin.SpaceSession)
                    and not self.heights_conflict):
                self.analysis.add_over(planet, pos)

    def set_error(self, msg):
        with self.lock:
            if not self.status.startswith("error:"):
                self.log(f"error: {msg}")
            self.status = f"error: {msg}"


# ----------------------------------------------------------------------------
# Is the game running?
#
# With no game there is no HUD, and OCRing an empty desktop costs one Tesseract
# read per contrast cut in the ladder, every interval. When each read was its
# own tesseract.exe that was some 9,500 processes across one idle session, the
# likeliest cause of the heap corruption Tesseract was reported to die of. So
# look for the process first and skip the capture entirely when it is absent.
#
# Fails soft: an unreadable process list returns None, meaning "cannot tell",
# and None is treated as running so a detection problem can never stop the
# program working. Only an explicit False idles it.
# ----------------------------------------------------------------------------

_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE = ctypes.c_void_p(-1).value

# Spelled out rather than taken from ctypes.wintypes, which does not import off
# Windows and would make this module unimportable there.
_DWORD, _HANDLE, _BOOL = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int32


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", _DWORD), ("cntUsage", _DWORD),
                ("th32ProcessID", _DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", _DWORD),
                ("cntThreads", _DWORD),
                ("th32ParentProcessID", _DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", _DWORD),
                ("szExeFile", ctypes.c_char * 260)]


def _kernel32():
    """kernel32 with argtypes set. A HANDLE returned as a default int would be
    truncated on 64-bit, so the signatures are not optional here."""
    k = ctypes.windll.kernel32
    k.CreateToolhelp32Snapshot.argtypes = [_DWORD, _DWORD]
    k.CreateToolhelp32Snapshot.restype = _HANDLE
    for fn in (k.Process32First, k.Process32Next):
        fn.argtypes = [_HANDLE, ctypes.POINTER(_PROCESSENTRY32)]
        fn.restype = _BOOL
    k.CloseHandle.argtypes = [_HANDLE]
    k.CloseHandle.restype = _BOOL
    return k


def running_processes():
    """Lowercased names of every running process, or None if they cannot be listed."""
    if sys.platform != "win32":
        return None
    try:
        k = _kernel32()
        snap = k.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE:
            return None
        try:
            ent = _PROCESSENTRY32()
            ent.dwSize = ctypes.sizeof(ent)
            names = set()
            ok = k.Process32First(snap, ctypes.byref(ent))
            while ok:
                names.add(ent.szExeFile.decode("latin-1", "replace").lower())
                ok = k.Process32Next(snap, ctypes.byref(ent))
            return names
        finally:
            k.CloseHandle(snap)
    except OSError:
        return None


_ERROR_ALREADY_EXISTS = 183

# Held for the life of the process. A mutex handle closes when the last
# reference to it goes, which would release the claim while still running.
_instance_claim = None


def claim_single_instance(name="sc-locator-overlay"):
    """Claim the one-overlay-per-session lock. True if it is ours to take.

    Two copies ruin each other quietly. Both draw in the same corner, so the
    overlay ghosts and shows two readouts at once. Neither symptom points anywhere near the cause -- it cost a round of
    confused screenshots to notice a forgotten instance was still running.

    Fails open: if the claim cannot be made or tested, the answer is yes. A
    second overlay is a nuisance, refusing to start is worse.
    """
    global _instance_claim
    if sys.platform != "win32":
        return True
    try:
        k = ctypes.windll.kernel32
        k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        k.CreateMutexW.restype = _HANDLE
        handle = k.CreateMutexW(None, 1, "Local\\" + name)
        if not handle:
            return True
        if ctypes.GetLastError() == _ERROR_ALREADY_EXISTS:
            k.CloseHandle(handle)
            return False
        _instance_claim = handle
        return True
    except OSError:
        return True


def game_running(wanted, listing=None):
    """True / False / None ("cannot tell") for whether the game is up."""
    names = running_processes() if listing is None else listing
    if names is None:
        return None
    return any(n.lower() in names for n in wanted)


LOG_HOLD_LINES = 10_000     # lines held at most while the log is locked


def make_logger(path):
    """Append-only diagnostic log, or a no-op when `path` is None (the log
    switched off in Settings).

    A line that cannot be written, as while another program has the file
    open (a sync tool copying it, a virus scan), is held and written with the
    next one that can be, so logging never fails its caller. On 2026-11-07 a
    PermissionError here, raised again by the screen reader's own error
    handler, ended the reader's thread three times: the overlay just said the
    fix was going stale, for good.
    """
    if not path:
        return lambda msg: None
    lock = threading.Lock()
    held = []                   # lines not written yet, oldest first

    def log(msg):
        line = "%s %s\n" % (time.strftime("%H:%M:%S"), msg)
        with lock:
            out = held + ([f"{line[:9]}log file was locked: the {len(held)} "
                           f"lines above, from {held[0][:8]}, were held\n"]
                          if held else []) + [line]
            try:
                with open(path, "a", encoding="utf-8") as fh:
                    fh.writelines(out)
            except OSError:
                held.append(line)
                del held[:-LOG_HOLD_LINES]
                return
            held.clear()

    log("--- run started ---")
    return log


def on_hotkey(state, label, fn):
    """Record every button press before acting on it.

    Tk only prints an exception raised inside a callback, so without this a
    failing save would look exactly like a click that never arrived.
    """
    def handler():
        state.log("key %s" % label)
        try:
            fn(state)
        except Exception as exc:
            with state.lock:
                state.flash("%s failed: %s" % (label, exc))
            state.log("key %s FAILED: %r" % (label, exc))

    return handler


# ----------------------------------------------------------------------------
# Waypoint edits
#
# Plain functions over a list of waypoint dicts: no I/O, no Tk, no state. The
# CLI loads a list, calls one of these, then saves; the overlay calls the same
# function against the list it already holds in memory. Both paths therefore
# enforce identical rules, and the overlay no longer has to duplicate them.
# Each raises ValueError carrying a message fit to show the user directly.
# ----------------------------------------------------------------------------


def auto_name(wps, planet):
    """Next free '<planet>-NNN', counting the waypoints already on that body."""
    existing = {w["name"] for w in wps}
    n = sum(1 for w in wps if w["planet"] == planet) + 1
    while f"{planet}-{n:03d}" in existing:
        n += 1
    return f"{planet}-{n:03d}"


def add_waypoint(wps, planet, pos, radius, name=None, elev=None, agl=None,
                 system=None, frame="planet", wtype="poi", sub="", qt=None):
    """Append a waypoint in place and return its name. None auto-names it.

    `sub` is what kind of place it is (subtypes.names(), or "" for not
    said) and `qt` whether it can be jumped to; None takes default_qt.

    `elev` is the terrain's height over the reference sphere at this spot and
    `agl` how far above that terrain you were. Both are recorded only when the
    HUD agreed with itself (see State.update), and left out otherwise, because
    height over the reference sphere is not a number a player can use: a
    hangar on microTech reads 1,771 m there while standing on the ground.
    """
    if name is None:
        name = auto_name(wps, planet)
    else:
        name = name.strip()
        if not name:
            raise ValueError("name cannot be empty")
    x, y, z = pos
    entry = {
        "id": new_id(wps),
        "name": name, "planet": planet,
        "system": system or BODY_SYSTEM.get(planet, "unknown"),
        # Which frame x, y and z are in. "planet" is planet-local metres, as
        # every waypoint was before deep space; "system" is the system frame,
        # which is the only one that exists with no body in range.
        "frame": frame,
        "type": wtype,
        "sub": sub,
        "qt": default_qt(frame) if qt is None else bool(qt),
        "x": x, "y": y, "z": z,
        "saved": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if radius is not None:
        entry["radius"] = radius
    if elev is not None:
        entry["elev"] = elev
        entry["agl"] = agl
    wps.append(entry)
    return name


def _waypoint(wps, wid):
    """The waypoint with id `wid`; ValueError if there is none."""
    target = find_waypoint(wps, wid)
    if target is None:
        raise ValueError("that waypoint is gone")
    return target


def rename_waypoint(wps, wid, new):
    """Rename in place. Names need not be unique: many places are a Cave."""
    new = new.strip()
    if not new:
        raise ValueError("name cannot be empty")
    _waypoint(wps, wid)["name"] = new


def delete_waypoint(wps, wid):
    """Remove a waypoint in place."""
    wps.remove(_waypoint(wps, wid))


def set_waypoint_note(wps, wid, note):
    """Set a waypoint's note in place. An empty note removes it."""
    target = _waypoint(wps, wid)
    note = note.strip()
    if note:
        target["note"] = note
    else:
        target.pop("note", None)


def set_waypoint_sub(wps, wid, sub):
    """Set what kind of place a waypoint is: one of subtypes.names(), or ""
    for not said."""
    target = _waypoint(wps, wid)
    if sub and sub not in subtypes.names():
        raise ValueError(f"'{sub}' is not a SUB")
    target["sub"] = sub


def set_waypoint_qt(wps, wid, qt):
    """Set whether a waypoint can be quantum travelled to."""
    _waypoint(wps, wid)["qt"] = bool(qt)


def edit_waypoint(wps, wid, new, sub, qt):
    """Rename and set SUB and QT in one go, as the overlay's EDIT row does.
    Everything is checked before anything changes."""
    _waypoint(wps, wid)
    if sub and sub not in subtypes.names():
        raise ValueError(f"'{sub}' is not a SUB")
    rename_waypoint(wps, wid, new)
    set_waypoint_sub(wps, wid, sub)
    set_waypoint_qt(wps, wid, qt)


def update_waypoint(wps, wid, name, sub, qt, note, parent=None,
                    private=None, share=None):
    """Everything the Edit window sets, all checked before anything changes:
    the name (need not be unique), SUB, QT, the note (empty removes it),
    for a deep-space waypoint only, the body it is shown around (`parent`,
    as set_waypoint_parent takes it; None hands it back to distance),
    whether it is private and whether it is shared to Discord (None leaves
    either as it is; a private one cannot be shared)."""
    w = _waypoint(wps, wid)
    if not name.strip():
        raise ValueError("name cannot be empty")
    if sub and sub not in subtypes.names():
        raise ValueError(f"'{sub}' is not a SUB")
    if share and (private or (private is None and w.get("private"))):
        raise ValueError(PRIVATE_NOT_SHARED)
    edit_waypoint(wps, wid, name, sub, qt)
    set_waypoint_note(wps, wid, note)
    if w.get("frame") == "system":
        set_waypoint_parent(wps, wid, parent)
    if private is not None:
        set_waypoint_private(wps, wid, private)
    if share is not None:
        set_share(w, share)


def set_waypoint_private(wps, wid, private):
    """A private waypoint is never exported. Kept only while it is: no
    "private" means no, as on every waypoint from before it existed."""
    set_private(_waypoint(wps, wid), private)


# Any item (waypoint, report, trace, height map, map) can be flagged to share
# to Discord, unless it is private. Both flags are kept only while set, as
# "private" always was on waypoints.
PRIVATE_NOT_SHARED = "a private item cannot be shared"
IMPORTED_NOT_SHARED = "an item from someone else cannot be shared on"
FLAGS = ("private", "share")


def set_private(rec, private):
    """Make an item private or not. Made private, it is no longer shared."""
    if private:
        rec["private"] = True
        rec.pop("share", None)
    else:
        rec.pop("private", None)


def set_share(rec, share):
    """Flag an item to share to Discord or not. ValueError for a private
    one, or one imported from someone else on Discord."""
    if share and rec.get("private"):
        raise ValueError(PRIVATE_NOT_SHARED)
    if share and rec.get(discordshare.FROM):
        raise ValueError(IMPORTED_NOT_SHARED)
    if share:
        rec["share"] = True
    else:
        rec.pop("share", None)


def shareable(rec):
    """Whether an item goes to Discord: flagged to share, not private and
    not imported from someone else."""
    return (bool(rec.get("share")) and not rec.get("private")
            and not rec.get(discordshare.FROM))


def flag_items(recs, flag, on):
    """Set `flag` ("private" or "share") on each item of `recs`. Returns how
    many were left as they were: the private ones and those imported from
    someone else, when asked to share."""
    skipped = 0
    for rec in recs:
        if flag == "share" and on and (rec.get("private")
                                       or rec.get(discordshare.FROM)):
            skipped += 1
        elif flag == "share":
            set_share(rec, on)
        else:
            set_private(rec, on)
    return skipped


def flag_saved(state, kind, keys, flag, on):
    """flag_items on the items of `kind` named by `keys`, and save:
    "waypoint" and "map" by id, "report" by its key in bodies.json, "trace"
    by name, "heightmap" by body. Returns (items found, left as they were)."""
    if flag not in FLAGS:
        raise ValueError(f"'{flag}' is not a flag")
    keys = set(keys)
    with state.lock:
        if kind == "waypoint":
            recs = [w for w in state.waypoints if w["id"] in keys]
        elif kind == "report":
            recs = [r for k, r in state.bodies.items() if k in keys]
        elif kind == "trace":
            recs = [t for t in state.traces if t["name"] in keys]
        elif kind == "heightmap":
            recs = [r for b, r in state.heightmap.items() if b in keys]
        elif kind == "map":
            recs = [m for m in state.maps if m["id"] in keys]
        else:
            raise ValueError(f"'{kind}' is not a kind of item")
        skipped = flag_items(recs, flag, on)
        if recs and kind == "waypoint":
            save_json(WAYPOINT_FILE, state.waypoints)
        elif recs and kind == "report":
            save_json(BODIES_FILE, state.bodies)
        elif recs and kind == "trace":
            state.traces_dirty = True
        elif recs and kind == "heightmap":
            state.heightmap_dirty = True
    # These take the lock themselves.
    if recs and kind == "trace":
        save_traces(state, force=True)
    elif recs and kind == "heightmap":
        save_heightmap(state, force=True)
    elif recs and kind == "map":
        save_maps(state)
    return len(recs), skipped


def shareable_items(state):
    """(kind, id, record) of every item to share to Discord, as copies, so a
    thread can post them while the originals change: each kind by the key
    flag_saved finds it by."""
    with state.lock:
        found = ([("waypoint", w["id"], w) for w in state.waypoints]
                 + [("report", k, r) for k, r in state.bodies.items()]
                 + [("trace", t["name"], t) for t in state.traces]
                 + [("heightmap", b, r) for b, r in state.heightmap.items()]
                 + [("map", m["id"], m) for m in state.maps])
        return [(kind, key, json.loads(json.dumps(rec)))
                for kind, key, rec in found if shareable(rec)]


def share_label(kind, key, item):
    """What an item is called in a list of what was posted."""
    name = item.get("name") or item.get("label") or key
    return f"{SHARE_KIND_NAMES[kind]} '{name}'"


SHARE_KIND_NAMES = {"waypoint": "waypoint", "report": "report",
                    "trace": "survey", "heightmap": "height map",
                    "map": "map"}


def share_text(kind, key, item, update=False):
    """The readable part of a Discord post: what people in the channel see.
    The program reads the attached file, not this. Nothing here says where
    the sharer is now."""
    if kind == "waypoint":
        text = waypoint_text(item)
    elif kind == "report":
        text = (f"**Report: {item.get('label') or key}** — "
                f"{item.get('system', 'unknown').title()}")
        notes = (item.get("notes") or "").strip()
        if notes:
            text += f"\nNotes: {notes}"
    elif kind == "trace":
        where = (item.get("planet") or "unknown").title()
        text = (f"**{item['name']}** — {item.get('kind', 'trace')} on "
                f"{where}, {fmt_dist(traces.length(item))} long")
    elif kind == "heightmap":
        text = (f"**Height map: {key.title()}** — "
                f"{len(item.get('cells') or {}):,} cells")
    else:
        text = (f"**Map: {item['name']}** — "
                f"{item.get('body', 'unknown').title()}, "
                f"{fmt_dist(item.get('width_m', 0))} across")
        notes = (item.get("notes") or "").strip()
        if notes:
            text += f"\nNotes: {notes}"
    return ("Update: " if update else "") + text


def exportable(wps):
    """The waypoints Export writes out and Copy copies: all but the private
    ones."""
    return [w for w in wps if not w.get("private")]


def set_waypoint_parent(wps, wid, parent):
    """Which body a deep-space waypoint is shown around on the star map.

    A body key attaches it there, "none" keeps it off every body, and None
    hands it back to distance (see starmap.attached_body).
    """
    target = _waypoint(wps, wid)
    if target.get("frame") != "system":
        raise ValueError(f"'{target['name']}' is on a body already")
    if parent is None:
        target.pop("parent", None)
    else:
        target["parent"] = parent


def filter_waypoints(wps, system, body, wtype="all"):
    """What the waypoint list shows: (shown, systems, bodies).

    `system` and `body` are a name or "all"; a name nothing carries any more
    counts as "all". `wtype` is one of WAYPOINT_TYPES or "all". `systems` are
    those of every waypoint of that type, `bodies` only those in the chosen
    system, both sorted, for the filter's choices.
    """
    def sys_of(w):
        return w.get("system", "unknown")

    wps = [w for w in wps if wtype == "all" or w.get("type", "poi") == wtype]
    systems = sorted({sys_of(w) for w in wps})
    in_sys = [w for w in wps if system not in systems or sys_of(w) == system]
    bodies = sorted({w["planet"] for w in in_sys})
    shown = [w for w in in_sys if body not in bodies or w["planet"] == body]
    return shown, systems, bodies


def search_waypoints(wps, text):
    """The waypoints whose name holds `text`, ignoring case. Blank text (or
    only spaces) matches every one."""
    text = text.strip().casefold()
    return [w for w in wps if text in w["name"].casefold()]


# A number in a list's cell: signed only at the start or after a space, so
# the dash in railway-001 is not a minus. Thousands commas are dropped first
# (15,708 cells), not those between coordinates (12850,0,0).
_SORT_PART = re.compile(r"(?:(?<=\s)|^)[-+]?\d+(?:\.\d+)?|\d+(?:\.\d+)?|\D+")


def sort_key(text):
    """What a list's column is sorted by: its text, ignoring case, with each
    number in it by its value (9 before 10, -2.5 before +1.0). Blank first."""
    text = re.sub(r"\b\d{1,3}(?:,\d{3})+\b",
                  lambda m: m.group().replace(",", ""), str(text)).strip()
    key = []
    for part in _SORT_PART.findall(text):
        try:
            key.append((0, float(part), ""))
        except ValueError:
            key.append((1, 0.0, part.casefold()))
    return key


TYPE_NAMES = {"poi": "point of interest", "survey": "survey"}


def waypoint_text(w, around=None, bold=True):
    """A waypoint as a few lines to paste into a chat such as Discord.

    `around` is the body a deep-space waypoint is shown around, if any: out
    there it is the only place a reader can find on their own map. `bold`
    marks the name up as Discord bold.
    """
    kind = TYPE_NAMES.get(w.get("type", "poi"))
    if kind and w.get("sub"):
        kind += f", {w['sub']}"
    if kind and "qt" in w:
        kind += ", QT" if w["qt"] else ", no QT"
    name = f"**{w['name']}**" if bold else w["name"]
    lines = [name + (f" — {kind}" if kind else "")]
    system = w.get("system", "unknown").title()
    if w.get("frame") == "system":
        lines.append(f"{system} › deep space"
                     + (f", near {around.title()}" if around else ""))
    else:
        lat, lon, _ = to_latlon(w["x"], w["y"], w["z"])
        lines.append(f"{system} › {w['planet'].title()}")
        lines.append(f"lat {lat:+.3f}  lon {lon:+.3f}  · "
                     + " ".join(describe_height(w).split()))
    note = (w.get("note") or "").strip()
    if note:
        lines.append(f"Note: {note}")
    return "\n".join(lines)


def waypoint_details_text(w, around=None, here=None):
    """Show details for a waypoint: what Copy gives, then the orbital
    marker to drop from, how far it is from you, and when it was saved.

    `here` is {"system", "planet", "latlon", "radius", "sys_pos"} from the
    current fix (any of them None), or None with no fix: the distance is
    only given where it means something (see waypoint_groups).
    """
    lines = waypoint_text(w, around, bold=False).splitlines()
    here = here or {}
    if w.get("frame", "planet") == "planet":
        tlat, tlon, _ = to_latlon(w["x"], w["y"], w["z"])
        om, _, gap = nearest_om(tlat, tlon, w.get("radius", 1e6))
        lines.append(f"Nearest orbital marker {om}, {fmt_dist(gap)} over the "
                     "ground")
        if here.get("planet") == w["planet"] and here.get("latlon"):
            lat, lon = here["latlon"]
            dist = surface_distance(lat, lon, tlat, tlon,
                                    here.get("radius") or w.get("radius", 1e6))
            lines.append(f"From you {fmt_dist(dist)}, bearing "
                         f"{bearing(lat, lon, tlat, tlon):03.0f}")
    elif (here.get("sys_pos") is not None
          and here.get("system") == w.get("system")):
        lines.append("From you " + fmt_dist(math.dist(
            here["sys_pos"], (w["x"], w["y"], w["z"]))) + " direct")
    if w.get("saved"):
        lines.append(f"Saved {w['saved']}")
    if w.get("private"):
        lines.append("Private: never exported or shared")
    elif w.get("share"):
        lines.append("Shared to Discord")
    return "\n".join(lines)


def body_details_text(body, system, report, wps, cells, all_traces,
                      radius=None):
    """Show details for a planet or moon: its analysis report lines if it
    has one (`report`, else None), then what has been gathered there."""
    lines = [f"{body.upper()} - {(system or 'unknown').title()}"]
    if report:
        lines += [""] + list(report) + [""]
    else:
        lines.append("Not analysed yet: ANALYSE in the overlay measures it.")
        if radius:
            lines.append(f"Radius {fmt_dist(radius)}")
    on = [w for w in wps if w.get("planet") == body]
    poi = sum(1 for w in on if w.get("type", "poi") == "poi")
    lines.append(f"Waypoints: {poi} POI, {len(on) - poi} survey")
    if cells:
        lines.append(f"Surveyed: {cells:,} height cells")
    traced = [t for t in all_traces if t["planet"] == body]
    if traced:
        counts = {k: sum(1 for t in traced if t["kind"] == k)
                  for k in traces.KINDS}
        lines.append("Traced: " + ", ".join(
            f"{n} {k}{'' if n == 1 else 's'}" for k, n in counts.items() if n))
    return "\n".join(lines)


def building_details_text(t, facts):
    """Show details for a building: its names, its outline, squared or as
    walked (traces.building_facts), and the walk it came from."""
    head = t.get("label") or t["name"]
    lines = [head + (f" ({t['name']})" if t.get("label") else ""),
             f"{(t.get('planet') or 'unknown').title()}",
             f"{facts['size'][0]:.0f} x {facts['size'][1]:.0f} m, "
             f"{facts['area']:,.0f} m2, {facts['corners']} corners",
             # Walls run both ways: the nearer to north reads best.
             f"Walls {facts['angle']:.0f} deg east of north"
             if facts["angle"] <= 45.0 else
             f"Walls {90.0 - facts['angle']:.0f} deg west of north",
             f"Walked {fmt_dist(traces.length(t))} round, "
             f"{len(t['points'])} points, outline "
             + (f"as walked, smoothed to {traces.WALKED_TOL_M:g} m"
                if t.get("shape") == "walked" else
                f"{t.get('offset_m', 0.0):g} m in from the walk")]
    if t.get("started") is not None:
        lines.append("Walked on " + time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(t["started"])))
    return "\n".join(lines)


def export_json(path, data):
    """Write waypoints or reports to `path` in the format of their own file."""
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


IMPORT_NEAR_M = 1000.0   # an imported waypoint this close to one of ours asks
# What an imported waypoint may carry; anything else in the file is dropped.
IMPORT_FIELDS = ("name", "planet", "system", "frame", "type", "sub", "qt",
                 "x", "y", "z", "radius", "elev", "agl", "parent", "note")


def _is_number(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


def check_import_record(w):
    """What stops a waypoint from a shared file being used; [] if nothing.

    Every field a waypoint is placed by is required. Not every waypoint has
    every field, though: radius is only on the planet frame, elev and agl only
    where the HUD agreed with itself, and frame is missing on the oldest
    (which are all planet frame). Those are checked only when present.
    """
    if not isinstance(w, dict):
        return ["not a waypoint"]
    problems = []
    for key in ("name", "planet", "system"):
        if not isinstance(w.get(key), str) or not w[key].strip():
            problems.append(f"{key} missing" if key not in w
                            else f"{key} is not a name")
    if "type" not in w:
        problems.append("type missing")
    elif w["type"] not in WAYPOINT_TYPES:
        problems.append(f"type '{w['type']}' unknown")
    for key in ("x", "y", "z"):
        if key not in w:
            problems.append(f"{key} missing")
        elif not _is_number(w[key]):
            problems.append(f"{key} is not a number")
    frame = w.get("frame", "planet")
    if frame not in ("planet", "system"):
        problems.append(f"frame '{frame}' unknown")
    elif frame == "planet":
        if "radius" not in w:
            problems.append("radius missing")
        elif not _is_number(w["radius"]) or w["radius"] <= 0:
            problems.append("radius is not a size")
    for key in ("elev", "agl"):
        if w.get(key) is not None and not _is_number(w[key]):
            problems.append(f"{key} is not a number")
    for key in ("note", "parent", "sub"):
        if key in w and not isinstance(w[key], str):
            problems.append(f"{key} is not text")
    if "qt" in w and not isinstance(w["qt"], bool):
        problems.append("qt is not yes or no")
    return problems


def read_import_file(path):
    """(good, bad) from a shared waypoints file.

    `bad` is [(label, problems)] for the records that cannot be used. A file
    that is not a list of records at all raises ValueError.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"not a waypoints file: {exc}") from None
    if not isinstance(data, list):
        raise ValueError("not a waypoints file: expected a list of waypoints")
    good, bad = [], []
    for i, w in enumerate(data, 1):
        problems = check_import_record(w)
        if problems:
            name = w.get("name") if isinstance(w, dict) else None
            bad.append((f"'{name}'" if isinstance(name, str) and name.strip()
                        else f"record {i}", problems))
        else:
            good.append(w)
    return good, bad


def prepare_import(w, now):
    """A checked record as our waypoint: saved now, with the note saying so."""
    out = {k: w[k] for k in IMPORT_FIELDS if k in w}
    out["name"] = out["name"].strip()
    out["frame"] = out.get("frame", "planet")
    backfill_sub_qt([out])
    out["saved"] = now
    note = (w.get("note") or "").strip()
    out["note"] = f"Imported on : {now}" + (f"\n{note}" if note else "")
    return out


def waypoint_gap(a, b):
    """Metres between two waypoints, or None where their coordinates cannot be
    compared: planet-frame ones only on the same body, system-frame ones only
    in the same system."""
    frame = a.get("frame", "planet")
    if frame != b.get("frame", "planet"):
        return None
    if a.get("system") != b.get("system"):
        return None
    if frame == "planet" and a["planet"] != b["planet"]:
        return None
    return math.dist((a["x"], a["y"], a["z"]), (b["x"], b["y"], b["z"]))


def import_conflicts(w, wps, near_m=IMPORT_NEAR_M):
    """[(metres, waypoint)] for our waypoints within near_m of an imported
    one, nearest first. A name of ours it shares is no clash: names repeat
    (many places are a Cave), and two Caves far apart are two Caves."""
    nearby = []
    for q in wps:
        gap = waypoint_gap(w, q)
        if gap is not None and gap <= near_m:
            nearby.append((gap, q))
    nearby.sort(key=lambda p: p[0])
    return nearby


def conflict_text(w, nearby):
    """The warning shown before an imported waypoint that clashes is added."""
    def block(q):
        lines = waypoint_text(q, bold=False).splitlines()
        if q.get("saved"):
            lines.insert(1, f"saved {q['saved']}")
        return "\n".join("    " + line for line in lines)

    out = [f"'{w['name']}' in the file clashes with your waypoints.", "",
           "Imported:", block(w), "",
           f"Is within {IMPORT_NEAR_M:,.0f} m of yours:"]
    for gap, q in nearby:
        out += [f"  {fmt_dist(gap)} away:", block(q)]
    out += ["", "Yes adds it as well, No leaves it out, Replace puts it in "
            f"place of '{nearby[0][1]['name']}' ({fmt_dist(nearby[0][0])} "
            "away)."]
    return "\n".join(out)


def import_waypoint(wps, w, replace=None):
    """Add an imported waypoint in place, with an id of our own, in place of
    the one whose id is `replace`.

    Checked before anything is removed, so a refused import loses nothing.
    """
    if replace is not None:
        _waypoint(wps, replace)
    w["id"] = new_id(wps)
    if replace is not None:
        delete_waypoint(wps, replace)
    wps.append(w)


def import_summary(source, added, replaced, declined, bad):
    """What an import did, for the message at its end."""
    out = [f"From {source}:",
           f"  {len(added)} added",
           f"  {len(replaced)} replaced one of yours",
           f"  {len(declined)} left out by you",
           f"  {len(bad)} skipped with problems"]
    if bad:
        out.append("")
        out += [f"{label}: {', '.join(problems)}" for label, problems in bad]
    return "\n".join(out)


def set_report_notes(bodies, key, notes):
    """Set the notes on an analysis report in place. Empty removes them."""
    rec = bodies.get(key)
    if rec is None:
        raise ValueError(f"no report for '{key}'")
    notes = notes.strip()
    if notes:
        rec["notes"] = notes
    else:
        rec.pop("notes", None)


def delete_reports(bodies, keys):
    """Take reports out, notes and all. The place is then as if never
    analysed: a body leaves the star map until ANALYSE is run there again.
    Waypoints are not touched. Returns the keys that were there."""
    gone = [k for k in keys if k in bodies]
    for k in gone:
        del bodies[k]
    return gone


def deleted_reports(bodies, backups=None):
    """Reports in the kept backups of bodies.json that are gone from
    `bodies` now: [(key, report, gone since)], most recently gone first.

    Each comes from the newest backup holding it, the last version before
    it went; "gone since" is that backup's time ("YYYY-MM-DD HH:MM"), the
    save that replaced it. A place in space that has a report again within
    SPACE_MATCH_M (analysed again, under a slightly different key) is not
    gone. Only the BACKUP_KEEP newest versions are kept, so a report
    deleted long enough ago is no longer there to find.
    """
    found = {}
    for data, since in backed_up(BODIES_FILE, backups):
        if not isinstance(data, dict):
            continue
        for key, rec in data.items():
            if key in found or not isinstance(rec, dict):
                continue
            same, nearby = report_conflicts(key, rec, bodies)
            if same is None and not nearby:
                found[key] = (key, rec, since)
    return list(found.values())


def backed_up(path, backups=None):
    """(data, time) for each kept backup of the file `path`, newest first:
    what it held, and when that version was replaced ("YYYY-MM-DD HH:MM").
    `backups` are the backup files to read (default: all of path's in
    bak/); one that cannot be read is skipped."""
    if backups is None:
        backups = BACKUP_DIR.glob(path.name + ".*.bak")
    for p in sorted(backups, key=lambda p: p.name, reverse=True):
        data = load_json(p, None)
        if data is None:
            continue
        s = p.name[len(path.name) + 1:]
        yield data, f"{s[:4]}-{s[4:6]}-{s[6:8]} {s[9:11]}:{s[11:13]}"


def deleted_waypoints(wps, backups=None):
    """Waypoints in the kept backups of waypoints.json that are gone from
    `wps`: [(id, waypoint, gone since)], as deleted_reports. Matched by id,
    which is never given out twice."""
    have = {w.get("id") for w in wps}
    found = {}
    for data, since in backed_up(WAYPOINT_FILE, backups):
        for w in data if isinstance(data, list) else []:
            wid = w.get("id") if isinstance(w, dict) else None
            if wid and wid not in have and wid not in found:
                found[wid] = (wid, w, since)
    return list(found.values())


def restore_waypoints(wps, picks):
    """Put waypoints back, as deleted_waypoints found them. Returns their
    names."""
    have = {w.get("id") for w in wps}
    back = [w for w in picks if w.get("id") not in have]
    wps.extend(back)
    return [w["name"] for w in back]


def delete_traces(state, names):
    """Delete traces (railways, lakes, buildings...) by name and save. The
    one being traced now is left: it would be saved again when it ends.
    Returns the names deleted."""
    with state.lock:
        running = state.trace["name"] if state.trace else None
        gone = [t for t in state.traces
                if t["name"] in names and t["name"] != running]
        for t in gone:
            state.traces.remove(t)
        if gone:
            state.traces_dirty = True
    save_traces(state, force=True)
    return [t["name"] for t in gone]


def merge_traces(state, names, level=None):
    """Merge the traces named into one (traces.merge), in the place of the
    one kept, and save; the others are gone as delete_traces leaves them.
    Returns the merged one's name, or None if one is being traced now or
    is no longer there."""
    with state.lock:
        running = state.trace["name"] if state.trace else None
        ts = [t for t in state.traces if t["name"] in names]
        if running in names or len(ts) != len(set(names)) or len(ts) < 2:
            return None
        merged = traces.merge(ts, level)
        at = next(i for i, t in enumerate(state.traces)
                  if t["name"] == merged["name"])
        state.traces[at] = merged
        for t in ts:
            if t["name"] != merged["name"]:
                state.traces.remove(t)
        state.traces_dirty = True
    save_traces(state, force=True)
    return merged["name"]


def deleted_traces(all_traces, backups=None):
    """Traces in the kept backups of traces.json that are gone now:
    [(name, trace, gone since)], as deleted_reports. A name is given out
    again once free, so a trace is matched by its name and when it was
    started."""
    have = {(t["name"], t.get("started")) for t in all_traces}
    found = {}
    for data, since in backed_up(TRACES_FILE, backups):
        for t in data if isinstance(data, list) else []:
            if not isinstance(t, dict) or "name" not in t:
                continue
            k = (t["name"], t.get("started"))
            if k not in have and k not in found:
                found[k] = (t["name"], t, since)
    return list(found.values())


def restore_traces(state, picks):
    """Put traces back, as deleted_traces found them, and save. One whose
    name is taken by now gets the next free one of its kind. Returns the
    names they came back under."""
    names = []
    with state.lock:
        for t in picks:
            t = dict(t)
            if any(q["name"] == t["name"] for q in state.traces):
                t["name"] = traces.trace_name(state.traces, t["kind"])
            state.traces.append(t)
            names.append(t["name"])
        if names:
            state.traces_dirty = True
    save_traces(state, force=True)
    return names


def save_maps(state, backup=True):
    """Write the maps (maps.py). `backup` False keeps no copy: for the run
    of saves while a map's switches, layers or notes are being set."""
    with state.lock:
        save_json(MAPS_FILE, state.maps, backup=backup)


def add_map(state, m):
    """Keep a new map and save."""
    with state.lock:
        state.maps.append(m)
        state.flash(f"map {m['name']} made")
    save_maps(state)


def update_map(state, mid, fields, backup=True, now=None):
    """Set `fields` ({key: value}) on map `mid`, and save. Returns the map,
    or None if it is gone."""
    with state.lock:
        m = next((m for m in state.maps if m["id"] == mid), None)
        if m is None:
            return None
        m.update(fields)
        m["updated"] = time.time() if now is None else now
    save_maps(state, backup)
    return m


def delete_maps(state, ids):
    """Delete maps by id and save. Returns the names deleted."""
    with state.lock:
        gone = [m for m in state.maps if m["id"] in ids]
        for m in gone:
            state.maps.remove(m)
    if gone:
        save_maps(state)
    return [m["name"] for m in gone]


def deleted_maps(all_maps, backups=None):
    """Maps in the kept backups of maps.json that are gone now:
    [(id, map, gone since)], as deleted_waypoints. Matched by id."""
    have = {m.get("id") for m in all_maps}
    found = {}
    for data, since in backed_up(MAPS_FILE, backups):
        for m in data if isinstance(data, list) else []:
            mid = m.get("id") if isinstance(m, dict) else None
            if mid and mid not in have and mid not in found:
                found[mid] = (mid, m, since)
    return list(found.values())


def restore_maps(state, picks):
    """Put maps back, as deleted_maps found them, and save. Returns their
    names."""
    with state.lock:
        have = {m["id"] for m in state.maps}
        back = [dict(m) for m in picks if m.get("id") not in have]
        state.maps.extend(back)
    if back:
        save_maps(state)
    return [m["name"] for m in back]


def delete_heightmaps(state, bodies):
    """Delete the whole height map of each body in `bodies` and save. A body
    being surveyed now is left. Returns the bodies deleted."""
    with state.lock:
        busy = state.planet if state.survey else None
        gone = [b for b in bodies if b in state.heightmap and b != busy]
        for b in gone:
            del state.heightmap[b]
        if gone:
            state.heightmap_dirty = True
    save_heightmap(state, force=True)
    return gone


def deleted_heightmaps(store, backups=None):
    """Bodies' height maps in the kept backups of heightmap.json whose body
    has none now: [(body, its record, gone since)], as deleted_reports. A
    body surveyed again since has one, so is not offered."""
    found = {}
    for data, since in backed_up(HEIGHTMAP_FILE, backups):
        for body, rec in (data.items() if isinstance(data, dict) else ()):
            if (body not in store and body not in found
                    and isinstance(rec, dict) and rec.get("cells")):
                found[body] = (body, rec, since)
    return list(found.values())


def restore_heightmaps(state, picks):
    """Put height maps back, as deleted_heightmaps found them: [(body,
    record)], and save. One whose body has a height map again is left."""
    with state.lock:
        back = [(b, rec) for b, rec in picks if b not in state.heightmap]
        for b, rec in back:
            state.heightmap[b] = rec
        if back:
            state.heightmap_dirty = True
    save_heightmap(state, force=True)
    return [b for b, _ in back]


def restore_reports(bodies, picks):
    """Put reports back, as deleted_reports found them: [(key, report)].
    One whose key has a report again is left as it is. Returns the keys
    put back."""
    back = [(k, rec) for k, rec in picks if k not in bodies]
    for k, rec in back:
        bodies[k] = rec
    return [k for k, _ in back]


def place_report_lines(state, key):
    """The report lines for one place, None if it has no report: live (sun
    figures as of now) where you are, stored anywhere else.

    The lock is let go before body_report, which takes it itself: holding
    it there deadlocked the program -- the Reports tab asks every second,
    so it froze as soon as the report of the body you were on was selected.
    """
    with state.lock:
        rec = state.bodies.get(key)
        live = rec is not None and current_place(state)[0] == key
    if live:
        return body_report(state)
    return None if rec is None else stored_report_lines(rec)


def stored_report_lines(rec):
    """A report as the viewer shows it for a place you are not at."""
    lines = spin.report_lines(rec)
    if rec.get("station"):
        lines += stations.report_lines(rec["station"], READOUT_COLS)
    return lines


def report_text(title, rec, lines):
    """A report to paste into a chat such as Discord: the report itself in a
    code block, so its columns stay lined up, then the notes."""
    out = [f"**{title}** — {rec.get('system', 'unknown').title()}",
           "```", *lines, "```"]
    notes = (rec.get("notes") or "").strip()
    if notes:
        out.append(f"Notes: {notes}")
    return "\n".join(out)


# What each kind of report is placed and drawn by, from what the analysis
# writes (spin.make_record, spin.make_space_record) and the report reads.
REPORT_COMMON = {"body": "planet system radius_m kind site samples duration_s",
                 "space": "system kind site_sys samples duration_s"}
REPORT_NEEDS = {
    ("body", "rotating"): "rho_m rho_local_m omega_deg_s period_s sigma "
                          "arc_deg axis axis_tilt_deg centre star_distance_m "
                          "declination_deg t_ref subsolar_lon_ref",
    ("body", "moving"): "rho_m rho_local_m",
    ("body", "static"): "period_longer_than_s",
    ("space", "fixed"): "",
    ("space", "moving"): "speed_mps direction",
}
_VECTORS = {"axis", "centre", "site_sys", "site_over", "direction"}
_TEXTS = {"planet", "system", "kind", "label", "notes", "over", "analysed"}


def _field_problem(key, v):
    """What is wrong with one report field's value, or None."""
    if key in _VECTORS:
        ok = (isinstance(v, list) and len(v) == 3
              and all(_is_number(c) for c in v))
        return None if ok else f"{key} is not a position"
    if key == "site":
        ok = isinstance(v, dict) and all(_is_number(v.get(c))
                                         for c in ("lat", "lon"))
        return None if ok else "site is not a lat/lon"
    if key == "station":
        ok = isinstance(v, dict) and isinstance(v.get("name"), str)
        return None if ok else "station has no name"
    if key in _TEXTS:
        return None if isinstance(v, str) else f"{key} is not text"
    return None if _is_number(v) else f"{key} is not a number"


def check_report_record(key, rec):
    """What stops a report from a shared file being used; [] if nothing.

    The fields required depend on what the report is: a body (rotating,
    static or moving) or a place in space (fixed or moving). Label, notes,
    station and the analysed date are optional; the date is replaced anyway.
    """
    if not isinstance(rec, dict):
        return ["not a report"]
    scope = "space" if rec.get("scope") == "space" else "body"
    if "scope" in rec and rec["scope"] != "space":
        return [f"scope '{rec['scope']}' unknown"]
    kind = rec.get("kind")
    if kind is None:
        return ["kind missing"]
    if (scope, kind) not in REPORT_NEEDS:
        return [f"kind '{kind}' unknown for a {scope} report"]
    need = (REPORT_COMMON[scope] + " " + REPORT_NEEDS[scope, kind]).split()
    if "over" in rec or "site_over" in rec:
        need += ["over", "site_over"]
    problems = []
    for field in need:
        if field not in rec:
            problems.append(f"{field} missing")
        elif _field_problem(field, rec[field]):
            problems.append(_field_problem(field, rec[field]))
    for field in ("label", "notes", "station", "analysed"):
        if field in rec and _field_problem(field, rec[field]):
            problems.append(_field_problem(field, rec[field]))
    if scope == "body" and isinstance(rec.get("planet"), str) \
            and key != rec["planet"]:
        problems.append(f"filed under '{key}', not its body '{rec['planet']}'")
    if scope == "space" and not key.startswith("space "):
        problems.append(f"'{key}' is not a place name")
    return problems


def read_report_file(path):
    """(good, bad) from a shared reports file.

    `good` is [(key, record)]; `bad` is [(key, problems)] for the records
    that cannot be used. A file that is not a set of reports raises
    ValueError.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"not a reports file: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("not a reports file: expected reports by place")
    good, bad = [], []
    for key, rec in data.items():
        problems = check_report_record(key, rec)
        if problems:
            bad.append((f"'{key}'", problems))
        else:
            good.append((key, rec))
    return good, bad


def prepare_report_import(rec, now):
    """A checked report as ours: dated now, with the notes saying so."""
    out = dict(rec)
    for flag in FLAGS:                  # theirs to set, not ours
        out.pop(flag, None)
    out["analysed"] = now
    notes = (rec.get("notes") or "").strip()
    out["notes"] = f"Imported on : {now}" + (f"\n{notes}" if notes else "")
    return out


# --- Taking in what org mates shared on Discord ------------------------------
#
# discordshare sorts a channel's posts; these check each kind of item, find
# what of ours one clashes with, and put it in. What comes in is marked as
# its sharer's (discordshare.FROM), so it cannot be shared on, except a
# height map: its cells are merged into ours, and ours are kept where both
# have one.

_CELL_RE = re.compile(r"\d+,\d+,\d+")


def _is_point(p):
    return (isinstance(p, list) and len(p) == 3
            and all(_is_number(c) for c in p))


def _text_problems(rec, keys):
    return [f"{k} is not text" for k in keys
            if k in rec and not isinstance(rec[k], str)]


def check_trace_record(name, rec):
    """What stops a shared survey (trace) being used; [] if nothing."""
    if not isinstance(rec, dict):
        return ["not a survey"]
    problems = []
    if not isinstance(rec.get("name"), str) or not rec["name"].strip():
        problems.append("name missing")
    elif rec["name"] != name:
        problems.append(f"posted as '{name}', named '{rec['name']}'")
    if rec.get("kind") not in traces.KINDS:
        problems.append(f"kind '{rec.get('kind')}' unknown")
    if rec.get("planet") is not None and not isinstance(rec["planet"], str):
        problems.append("planet is not a name")
    pts = rec.get("points")
    if not isinstance(pts, list) or not pts:
        problems.append("points missing")
    elif not all(map(_is_point, pts)):
        problems.append("points are not positions")
    elif "breaks" in rec and not (
            isinstance(rec["breaks"], list)
            and all(isinstance(b, int) and 0 < b < len(pts)
                    for b in rec["breaks"])
            and rec["breaks"] == sorted(set(rec["breaks"]))):
        problems.append("breaks are not places in its points")
    for key in ("started", "level", "width_m", "offset_m"):
        if key in rec and not _is_number(rec[key]):
            problems.append(f"{key} is not a number")
    return problems + _text_problems(rec, ("label", "notes", "shape"))


def check_heightmap_record(body, rec):
    """What stops a shared height map being used; [] if nothing."""
    if not isinstance(rec, dict):
        return ["not a height map"]
    problems = []
    if not body.strip():
        problems.append("body missing")
    if not isinstance(rec.get("n"), int) or isinstance(rec.get("n"), bool) \
            or rec["n"] <= 0:
        problems.append("n is not a grid size")
    if not _is_number(rec.get("radius")) or rec["radius"] <= 0:
        problems.append("radius is not a size")
    cells = rec.get("cells")
    if not isinstance(cells, dict):
        problems.append("cells missing")
    elif not all(_CELL_RE.fullmatch(k) and isinstance(v, list)
                 and len(v) == 2 and _is_number(v[0])
                 and isinstance(v[1], int) and v[1] > 0
                 for k, v in cells.items()):
        problems.append("cells are not heights")
    return problems


def check_map_record(mid, rec):
    """What stops a shared map being used; [] if nothing."""
    if not isinstance(rec, dict):
        return ["not a map"]
    problems = []
    for key in ("name", "body"):
        if not isinstance(rec.get(key), str) or not rec[key].strip():
            problems.append(f"{key} missing")
    if not _is_point(rec.get("centre")):
        problems.append("centre is not a position")
    if not _is_number(rec.get("width_m")) or rec["width_m"] <= 0:
        problems.append("width_m is not a size")
    for key in ("switches", "layers", "legend", "compass"):
        if key in rec and not isinstance(rec[key], dict):
            problems.append(f"{key} is not a set of settings")
    if "hidden" in rec and not (isinstance(rec["hidden"], list) and all(
            isinstance(h, str) for h in rec["hidden"])):
        problems.append("hidden is not a list of kinds")
    return problems + _text_problems(rec, ("ink", "notes"))


# sort_imports' checks: (id, item) -> problems.
DISCORD_CHECKS = {"waypoint": lambda _id, w: check_import_record(w),
                  "report": check_report_record,
                  "trace": check_trace_record,
                  "heightmap": check_heightmap_record,
                  "map": check_map_record}


def discord_clash(state):
    """sort_imports' clash test, f(kind, id, item) -> [what of ours it
    clashes with], against a copy of our items as they are now. A waypoint
    clashes by nearness, a report by its place, a survey or map by name; a
    height map never: it is merged."""
    with state.lock:
        wps = json.loads(json.dumps(state.waypoints))
        bodies = json.loads(json.dumps(state.bodies))
        trace_names = {t["name"] for t in state.traces}
        map_names = {m["name"] for m in state.maps}

    def clash(kind, item_id, item):
        if kind == "waypoint":
            return [q["name"] for _gap, q in import_conflicts(item, wps)]
        if kind == "report":
            same, nearby = report_conflicts(item_id, item, bodies)
            return ([item_id] if same is not None else []) \
                + [k for _gap, k, _q in nearby]
        if kind == "trace":
            return [item["name"]] if item["name"] in trace_names else []
        if kind == "map":
            return [item["name"]] if item["name"] in map_names else []
        return []
    return clash


def free_name(names, name, sharer):
    """`name`, or if one of ours has it, `name (sharer)`, numbered on if
    that is taken too."""
    if name not in names:
        return name
    n, out = 1, f"{name} ({sharer})"
    while out in names:
        n += 1
        out = f"{name} ({sharer} {n})"
    return out


def _keep_private(new, old):
    """An update keeps our own Private mark on the item it replaces."""
    if old and old.get("private"):
        new["private"] = True


def _take_waypoint(st, entry, action, now):
    w = discordshare.mark_imported(prepare_import(entry["item"], now), entry)
    old = find_waypoint(st.waypoints, entry.get("ours")) \
        if action == "update" else None
    if old is not None:
        _keep_private(w, old)
        w["id"] = old["id"]
        st.waypoints[st.waypoints.index(old)] = w
    else:
        replace = None
        if action == "replace":
            nearby = import_conflicts(w, st.waypoints)
            if not nearby:
                raise ValueError("it no longer clashes with any of yours")
            replace = nearby[0][1]["id"]
        import_waypoint(st.waypoints, w, replace)
        if replace is not None and st.target == replace:
            st.target = w["id"]
    save_json(WAYPOINT_FILE, st.waypoints)
    if sync_subs(st.waypoints):             # a SUB of theirs, now ours
        save_json(SUBTYPES_FILE, subtypes.current())
    return w["id"]


def _take_report(st, entry, action, now):
    key = entry["id"]
    rec = discordshare.mark_imported(
        prepare_report_import(entry["item"], now), entry)
    replace = None
    if action == "update" and entry.get("ours") in st.bodies:
        replace = entry["ours"]
        _keep_private(rec, st.bodies[replace])
    elif action in ("replace", "update"):
        same, nearby = report_conflicts(key, rec, st.bodies)
        if same is not None:
            replace = key
        elif nearby:
            replace = nearby[0][1]
        elif action == "replace":
            raise ValueError("it no longer clashes with any of yours")
    import_report(st.bodies, key, rec, replace)
    save_json(BODIES_FILE, st.bodies)
    return key


def _take_named(items, entry, action, sharer, fresh):
    """Put a survey or map, `fresh`, among `items` (ours, named): in place
    of ours on an update or a replace, else under a free name. Returns it."""
    if action == "update":
        old = next((x for x in items if x.get(fresh["key"]) ==
                    entry.get("ours")), None)
    elif action == "replace":
        old = next((x for x in items if x["name"] == fresh["item"]["name"]),
                   None)
        if old is None:
            raise ValueError("it no longer clashes with any of yours")
    else:
        old = None
    new = fresh["item"]
    if old is not None:
        _keep_private(new, old)
        if action == "update":
            new["name"] = old["name"]
        if "id" in old:                     # a map keeps its place
            new["id"] = old["id"]
        items[items.index(old)] = new
    else:
        new["name"] = free_name({x["name"] for x in items}, new["name"],
                                sharer)
        items.append(new)
    return new


def _take_trace(st, entry, action, now):
    t = discordshare.mark_imported(dict(entry["item"]), entry)
    _take_named(st.traces, entry, action, entry["name"],
                {"key": "name", "item": t})
    st.traces_dirty = True
    return t["name"]


def _take_map(st, entry, action, now):
    m = discordshare.mark_imported(dict(entry["item"]), entry)
    m.pop("numbers", None)          # theirs are by their waypoints' ids
    m["id"] = uuid.uuid4().hex[:12]
    m["updated"] = time.time()
    return _take_named(st.maps, entry, action, entry["name"],
                       {"key": "id", "item": m})["id"]


def merge_heights(ours, theirs):
    """Their height map's cells into ours, where ours has none: ours are
    kept where both have one. ValueError if the grids differ. Returns how
    many cells were added."""
    if ours["n"] != theirs["n"] or ours["radius"] != theirs["radius"]:
        raise ValueError(
            f"their grid differs from yours ({theirs['n']} cells a face at "
            f"{theirs['radius']:,.0f} m, yours {ours['n']} at "
            f"{ours['radius']:,.0f} m)")
    added = 0
    for k, v in theirs["cells"].items():
        if k not in ours["cells"]:
            ours["cells"][k] = list(v)
            added += 1
    return added


def _take_heightmap(st, entry, action, now):
    body, item = entry["id"], entry["item"]
    if body in st.heightmap:
        merge_heights(st.heightmap[body], item)
    else:
        st.heightmap[body] = {"n": item["n"], "radius": item["radius"],
                              "cells": {k: list(v) for k, v in
                                        item["cells"].items()}}
    st.heightmap_dirty = True
    return body


_TAKE = {"waypoint": _take_waypoint, "report": _take_report,
         "trace": _take_trace, "heightmap": _take_heightmap,
         "map": _take_map}


def take_in(state, entry, action, now):
    """Put one sorted post's item (discordshare.sort_imports) among ours,
    and save. `action`: "add" (a new one, or one that clashes, as well),
    "replace" (in place of what it clashes with) or "update" (in place of
    what it came in as before). Returns its key with us, for the imported
    history. ValueError, changing nothing, if it cannot go in."""
    if entry["kind"] not in _TAKE:
        raise ValueError(f"a {entry['kind']} cannot be taken in")
    entry = dict(entry, item=json.loads(json.dumps(entry["item"])))
    with state.lock:
        ours = _TAKE[entry["kind"]](state, entry, action, now)
    if entry["kind"] == "trace":
        save_traces(state, force=True)
    elif entry["kind"] == "heightmap":
        save_heightmap(state, force=True)
    elif entry["kind"] == "map":
        save_maps(state)
    return ours

def place_gap(a, b):
    """Metres between two places in space, or None where they cannot be
    compared. As spin.nearest_space matches them: a place that turns with a
    body only by its position over that same body, any other by its system
    position in the same system."""
    if a.get("system") != b.get("system"):
        return None
    if a.get("site_over") is not None or b.get("site_over") is not None:
        if a.get("over") != b.get("over") or None in (a.get("site_over"),
                                                     b.get("site_over")):
            return None
        return math.dist(a["site_over"], b["site_over"])
    return math.dist(a["site_sys"], b["site_sys"])


def place_waypoint(rec, wps):
    """The waypoint saved at a place in space, None if none: the nearest
    within SPACE_MATCH_M, matched as place_gap matches reports (by its
    position over the body for a place that turns with one)."""
    if rec.get("site_over") is not None and rec.get("over"):
        at, near = rec["site_over"], [
            w for w in wps if w["planet"] == rec["over"]
            and w.get("frame", "planet") == "planet"]
    elif rec.get("site_sys") is not None:
        at, near = rec["site_sys"], [
            w for w in wps if w.get("frame") == "system"
            and w.get("system") == rec.get("system")]
    else:
        return None

    def gap(w):
        return math.dist(at, (w["x"], w["y"], w["z"]))

    best = min(near, key=lambda w: (gap(w), w["name"]), default=None)
    return best if best and gap(best) <= spin.SPACE_MATCH_M else None


def place_name(rec, wps):
    """The name of the waypoint saved at a place in space, "" if none."""
    w = place_waypoint(rec, wps)
    return w["name"] if w else ""


def waypoint_report(w, bodies, wps):
    """The key of the report that applies to waypoint `w`, None if none: the
    one made at it, else the report of the body it is on."""
    for key, rec in bodies.items():
        if rec.get("scope") == "space":
            at = place_waypoint(rec, wps)
            if at and at["id"] == w["id"]:
                return key
    if w.get("frame", "planet") == "planet" and w["planet"] in bodies:
        return w["planet"]
    return None


def report_columns(key, rec, wps):
    """(name, type, coordinates) of a report for the Reports list.

    A body is named by its key and is a planet or moon (or what its label
    says). A place in space has no name of its own: it takes the waypoint
    saved there, and its label (Lagrange station, jump point...) is its
    type. Coordinates are system-frame Mm (1,000 km), short enough for a
    column; the report has them in full: a body's centre, a place's
    position when analysed."""
    def mm(p):
        return ",".join(str(round(c / 1e6)) for c in p) if p else ""  # no -0

    if rec.get("scope") == "space":
        return (place_name(rec, wps), rec.get("label") or "place in space",
                mm(rec.get("site_sys")))
    moon = any(key in m for m in starmap.MOONS.values())
    return (key, rec.get("label") or ("moon" if moon else "planet"),
            mm(rec.get("centre")))


def report_conflicts(key, rec, bodies):
    """(same, nearby) for an imported report against ours.

    `same` is our report under the same key, or None. `nearby` is
    [(metres, key, report)] for our other places in space close enough to
    count as the same place, nearest first.
    """
    same = bodies.get(key)
    nearby = []
    if rec.get("scope") == "space":
        for k, q in bodies.items():
            if k == key or not isinstance(q, dict) \
                    or q.get("scope") != "space":
                continue
            gap = place_gap(rec, q)
            if gap is not None and gap <= spin.SPACE_MATCH_M:
                nearby.append((gap, k, q))
        nearby.sort(key=lambda p: p[0])
    return same, nearby


def report_conflict_text(key, rec, same, nearby):
    """The warning shown before an imported report that clashes is added.
    With `same`, only No and Replace are offered: one key holds one report."""
    def block(r):
        lines = stored_report_lines(r)
        notes = (r.get("notes") or "").strip()
        if notes:
            lines += [f"Notes    {line}" if i == 0 else f"         {line}"
                      for i, line in enumerate(notes.splitlines())]
        return "\n".join("    " + line for line in lines)

    out = [f"'{rec.get('label') or key}' in the file clashes with your "
           "reports.", "", "Imported:", block(rec)]
    if same is not None:
        out += ["", "Yours for the same "
                + ("place:" if rec.get("scope") == "space" else "body:"),
                block(same)]
    if nearby:
        out += ["", f"Within {fmt_dist(spin.SPACE_MATCH_M)} of yours, which "
                "the app counts as the same place:"]
        for gap, _, q in nearby:
            out += [f"  {fmt_dist(gap)} away:", block(q)]
    if same is not None:
        out += ["", "Only one report is kept here: No keeps yours, Replace "
                "takes theirs."]
    else:
        target = nearby[0][2].get("label") or nearby[0][1]
        out += ["", "Yes adds it as well, No leaves it out, Replace puts it "
                f"in place of '{target}'."]
    return "\n".join(out)


def import_report(bodies, key, rec, replace=None):
    """Add an imported report in place, in place of the one under `replace`.

    Checked before anything is removed, so a refused import loses nothing.
    """
    if replace is not None and replace not in bodies:
        raise ValueError(f"no report for '{replace}'")
    if key in bodies and key != replace:
        raise ValueError(f"'{key}' already has a report")
    if replace is not None:
        del bodies[replace]
    bodies[key] = rec


def save_waypoint(state, name=None):
    """Save a waypoint where you are, now: the panel's SAVE and the hotkey."""
    with state.lock:
        spot = waypoint_here(state)
        if spot is not None:
            add_saved_waypoint(state, spot, name)


def waypoint_here(state):
    """Where a waypoint saved now would go, as add_waypoint's arguments, or
    None if it cannot be saved (flashed and logged). Call with the lock held.

    Split from the adding so the HUD pin can take the place at the click and
    add it only once the New waypoint window is saved."""
    if state.pos is None:
        return _system_spot(state)
    age = time.time() - state.fix_time
    if age > state.cfg["stale_after"]:
        state.flash(f"fix is {age:.0f}s old - not saved")
        state.log(f"save refused: fix {age:.1f}s old")
        return
    # Above the far line the planet frame is not a place. It rotates with
    # its body -- 0.021 deg/s on Crusader -- so only something turning
    # with the body holds still in it. The ground does, and a synchronous
    # station does, which is why everything at or below 373 km measured
    # here is stored that way and stays correct. A jump point does not: at
    # 54.47 Gm the same spin sweeps it 18,583 km/s, and the waypoint saved
    # there was wrong seconds after it was written.
    #
    # The system frame is static -- measured parked at a jump point, nine
    # readings over 52 s, 0.000 m -- and planets do not orbit, so a point
    # out there keeps its coordinates indefinitely. Checked after the
    # staleness gate so a fresh fix decides this, and before the height
    # check because the heights gate what a planet-frame save stores and
    # have no bearing on a system-frame one.
    r = math.sqrt(sum(c * c for c in state.pos))
    if far_from_body(r, state.radius, state.cfg):
        state.log(f"{fmt_dist(r - state.radius)} over {state.planet} - "
                  f"saving in the system frame")
        return _system_spot(state)
    # |CamPos| - radius == ElevationUnderCam + Altitude holds exactly in
    # game, so a frame where it fails has mangled digits on one side or the
    # other, and nothing says which. Dropping only the heights kept the
    # position, which is the half a waypoint is made of: Everus Harbor
    # saved 117 km from where it stands that way, and the record looked no
    # different from a good one. A refused save costs a second.
    if state.heights_conflict:
        state.flash("HUD heights disagree with the position - not saved")
        elev, alt, h, radius = state.heights_seen
        state.log(f"save refused: heights contradict pos={state.pos}: "
                  f"elev {elev:,.1f} + alt {alt:,.1f} != {h:,.1f} "
                  f"(radius {radius:,.0f})")
        return
    return {"planet": state.planet, "pos": tuple(state.pos),
            "radius": state.radius, "elev": state.elev, "agl": state.agl,
            "system": state.system, "frame": "planet"}


def add_saved_waypoint(state, spot, name=None, **fields):
    """Add the waypoint at `spot` (waypoint_here) and write the file. `fields`
    are the New waypoint window's, as update_waypoint takes them less the
    name; all checked before the waypoint is kept. Call with the lock held.
    Returns its name, or None if refused (flashed and logged)."""
    try:
        name = add_waypoint(state.waypoints, name=name, **spot)
        if fields:
            try:
                update_waypoint(state.waypoints, state.waypoints[-1]["id"],
                                name, **fields)
            except ValueError:
                state.waypoints.pop()
                raise
    except ValueError as exc:
        state.flash(str(exc))
        state.log(f"save refused: {exc}")
        return None
    save_json(WAYPOINT_FILE, state.waypoints)
    if spot["frame"] == "system":
        state.flash(f"saved {name} in deep space")
        state.log(f"saved {name} at system {spot['pos']}")
    else:
        state.flash(f"saved {name}")
        state.log(f"saved {name} at {spot['pos']} on {spot['planet']}")
    return name


def _system_spot(state):
    """A point in the static system frame, as waypoint_here returns it. Call
    with the lock held.

    Two callers. A ship parked between bodies has no planet-local position at
    all, so without this it cannot be marked. And anything above the far line
    has one that is useless: the planet frame turns with its body, so a point
    not turning with it sweeps away at thousands of km a second.

    The position has to have settled first. A misread digit moves it by
    600,000 km, and unlike a planet fix there is no radius or terrain height
    to contradict one -- the only thing that can is the position holding still
    across frames, so that is what is required before anything is saved.
    """
    if state.sys_pos is None:
        state.flash("no fix yet - not saved")
        state.log("save refused: no fix, and no system position either")
        return
    if (state.sys_prev is None
            or math.dist(state.sys_pos, state.sys_prev)
            > SYSTEM_STABLE_KM * 1000.0):
        state.flash("position still settling - not saved")
        state.log("save refused: system position has not settled")
        return
    return {"planet": DEEP_SPACE, "pos": tuple(state.sys_pos), "radius": None,
            "system": state.system or "unknown", "frame": "system"}


# ----------------------------------------------------------------------------
# Body analysis
#
# Landed on a body you turn with it, so the system-frame position sweeps a
# circle about the spin axis. The maths is in spin_analysis; this is only the
# plumbing: start a session, let State.update feed it, and write the result
# down when it is as good as it will get.
# ----------------------------------------------------------------------------


def in_space(state):
    """Is the ship somewhere with no ground under it? Call with the lock held.

    Between bodies there is no planet-frame position at all; near one, above
    the space line is a station or a Lagrange point, not the surface.
    """
    if state.pos is None:
        return True
    r = math.sqrt(sum(c * c for c in state.pos))
    return above_space_line(r, state.radius, state.cfg)


def current_place(state):
    """(key, record) for where the ship is, or (None, None). Lock held."""
    if in_space(state):
        return spin.nearest_space(state.bodies, state.sys_pos, state.planet,
                                  state.pos)
    return state.planet, state.bodies.get(state.planet)


def start_analysis(state):
    """Begin sampling the body the ship is on, or the place it is parked at."""
    with state.lock:
        if state.analysis is not None:
            state.flash("already analysing")
            return
        if state.pos is None and state.sys_pos is None:
            state.flash("no fix - cannot analyse")
            return
        if state.sys_pos is None:
            state.flash("no system position yet - wait a few seconds")
            return
        if in_space(state):
            state.analysis = spin.SpaceSession(time.time())
            state.flash(f"analysing this place - {ANALYSIS_ADVICE}")
            state.log("analysis started in space")
            return
        if state.planet in (None, "unknown"):
            state.flash("no fix on a body - cannot analyse")
            return
        state.analysis = spin.SpinSession(state.planet, time.time())
        state.flash(f"analysing {state.planet} - {ANALYSIS_ADVICE}")
        state.log(f"analysis started on {state.planet}")


def finish_analysis(state, why="stopped"):
    """Close the session and keep what it found. Returns the record or None.

    A run that said nothing writes nothing: an earlier, better record is not
    to be replaced by an empty one because a second try was cut short.
    """
    with state.lock:
        session, state.analysis = state.analysis, None
        if session is None:
            return None
        stamp = time.strftime("%Y-%m-%d %H:%M")
        state.replaced = None
        if isinstance(session, spin.SpaceSession):
            record = spin.make_space_record(session, state.system or "unknown",
                                            stamp)
            key = None
            if record is not None:
                key = (spin.nearest_space(state.bodies, record["site_sys"],
                                          record.get("over"),
                                          record.get("site_over"))[0]
                       or spin.space_key(record["site_sys"]))
        else:
            # The name the session started under can be an OCR misread that
            # the reader later corrected; the held name is the better one.
            if state.planet not in (None, "unknown"):
                session.planet = state.planet
            key = session.planet
            record = spin.make_record(session, session.fit(), session.planet,
                                      state.system or "unknown", state.radius,
                                      stamp)
        if record is None:
            state.flash("not enough to say - hold still longer")
            state.log(f"analysis ended ({why}): no result")
            return None
        old = state.bodies.get(key)
        for kept in ("label", "station", "notes"):  # a new run keeps these
            if old and old.get(kept):
                record[kept] = old[kept]
        state.replaced = (key, old)
        state.bodies[key] = record
        save_json(BODIES_FILE, state.bodies)
        state.flash(f"{key}: {record['kind']}")
        state.log(f"analysis of {key} ended ({why}): {record['kind']}"
                  f", {record['samples']} samples")
        return record


def poll_analysis(state, now=None):
    """Finish the session if it has what it needs. True if it just finished."""
    now = time.time() if now is None else now
    with state.lock:
        session = state.analysis
        if session is None:
            return False
        done, why = session.verdict(now)
    if done:
        finish_analysis(state, why)
    return done


def analysis_progress(state, now=None):
    """One line on how a running analysis is getting on, or ''."""
    now = time.time() if now is None else now
    with state.lock:
        return state.analysis.progress(now) if state.analysis else ""


def body_report(state, now=None):
    """The report lines for the body the ship is on, sun figures live."""
    now = time.time() if now is None else now
    with state.lock:
        record = current_place(state)[1]
        here = state.latlon if state.pos is not None else None
    if record is None or record.get("kind") != "rotating" or here is None:
        lines = spin.report_lines(record)
    else:
        lines = spin.report_lines(record, here[0], here[1], now)
    if record is not None and record.get("station"):
        lines += stations.report_lines(record["station"], READOUT_COLS)
    return lines


def too_fast(prev, prev_time, pos, now, limit=SURVEY_MAX_SPEED):
    """Did the fix move faster than `limit` m/s since the previous one?

    A misread the heights cannot see (a dropped minus sign keeps the distance
    from the centre) becomes the reference, so the frame after it is dropped
    too and the one after that is clean again. Two samples lost, against one
    cell on the wrong side of the body.
    """
    d = math.sqrt(sum((a - b) ** 2 for a, b in zip(pos, prev)))
    return d > limit * max(now - prev_time, 1.0)


# The pilot's reminder while surveying: speed against sample spacing. Measured
# at Harper's Point (microTech, 2026-10-14): 33 m/s gave a sample every 92 m,
# 107 m/s every 450 m, 180 m/s every 365 m -- a frame every 1.5-2.1 s, and a
# quarter to a half of them dropped. A line crossing 70-100 m cells at an
# angle needs closer than that, so 33 m/s still left gaps. Flown low at just
# under 20 m/s (17.7 m/s): a sample every ~34 m, and 18 of 22 steps between
# new cells went to the neighbouring cell.
SURVEY_SPEEDS = [
    "   20 m/s   ~35 m apart   almost no gaps",
    "   30 m/s   ~90 m apart   small gaps",
    "  100 m/s  ~300 m apart   overview",
    "  200 m/s  ~400 m apart   rough shapes",
]


def survey_refusal(elev, alt, fresh_elev, jumped, planet, height, cfg):
    """Why this frame gives no survey sample, or None to keep it.

    `elev`, `alt` are this frame's raw readings, `fresh_elev` the elevation if
    it passed the identity, `height` the fix's height over the sphere.
    """
    if elev is None or alt is None:
        return "dropped: heights unread"
    if fresh_elev is None:
        return "dropped: heights fail the identity"
    if height > cfg["survey_max_height_m"]:
        return "dropped: above survey_max_height_m"
    if jumped:
        return "dropped: position jumped"
    if planet not in BODY_RADII:
        return "dropped: unknown body"
    return None


def toggle_survey(state):
    """Start or stop recording ground heights. Stopping saves them; starting
    flies the pattern started last."""
    with state.lock:
        on = state.survey
    if on:
        stop_survey(state)
    else:
        start_survey(state, state.survey_pattern)


def start_survey(state, pattern):
    """Start recording ground heights, flying `pattern` (survey.PATTERNS).

    A square starts at the targeted waypoint, so a point of interest is at
    its middle; with nothing targeted, where you are at the next fix.
    """
    with state.lock:
        wp = find_waypoint(state.waypoints, state.target)
        if wp is not None and wp.get("frame", "planet") != "planet":
            wp = None                   # deep space: no ground to start on
        state.survey, state.survey_marked = True, set()
        state.survey_pattern = pattern
        plan = survey.new_plan(
            pattern, wp and wp["planet"], wp and (wp["x"], wp["y"], wp["z"]))
        state.survey_plan, state.survey_guide = plan, None
        if plan is not None:            # a new square replaces the last one
            if wp is not None:
                plan["start"] = wp["name"]
            state.survey_saved = plan
            save_json(SURVEY_FILE, plan)
        state.flash(f"survey on: {pattern}")
    state.log(f"survey on: {pattern}")


def resume_survey(state, skip=False):
    """Fly the last square on, from the start of the leg it stopped on, or
    with `skip` from the first leg past those already flown."""
    with state.lock:
        plan = state.survey_saved
        if plan is None:
            state.flash("no survey square to resume")
            return
        if skip:
            plan["leg"] = resume_leg(state, plan)
        plan["joined"] = False
        state.survey, state.survey_marked = True, set()
        state.survey_pattern = plan["pattern"]
        state.survey_plan, state.survey_guide = plan, None
        save_json(SURVEY_FILE, plan)
        state.flash(f"survey resumed at LEG {plan['leg'] + 1}")
    state.log(f"survey resumed at leg {plan['leg'] + 1}: {plan['pattern']}")


def resume_leg(state, plan):
    """The leg skipping ahead would resume `plan` at: survey.skip_to over the
    cells measured round its start. Call with the lock held."""
    rec = state.heightmap.get(plan["planet"])
    if rec is None or plan["origin"] is None:
        return plan["leg"]
    frame = heightmap.local_frame(plan["origin"])
    # 30 x 30 km: at 100 m/s a 500 m square that size is 2.5 hours flying.
    reach = 15_000.0
    cells = heightmap.local_cells(rec, rec["radius"], frame, reach, reach)
    return survey.skip_to(plan, [(x, y) for x, y, _ in cells])


def stop_survey(state):
    """Stop recording ground heights and save them. A square stays saved,
    at the leg it stopped on, for resume_survey."""
    with state.lock:
        state.survey = False
        state.survey_plan = state.survey_guide = None
        if state.survey_saved is not None:
            save_json(SURVEY_FILE, state.survey_saved)
        state.flash("survey off")
    state.log("survey off")
    save_heightmap(state, force=True)


def start_trace(state, kind):
    """Start tracing a line of `kind` (traces.KINDS) from the next fix."""
    with state.lock:
        name = traces.trace_name(state.traces, kind)
        state.trace = traces.new_trace(kind, name, time.time())
        if kind == "waterway":
            state.trace["width_m"] = state.cfg["waterway_width_m"]
        if kind == "building":
            state.trace["offset_m"] = state.cfg["building_wall_offset_m"]
        state.traces.append(state.trace)
        state.trace_last = state.trace_why = state.trace_held = None
        state.trace_rejoin = state.trace_kept = None
        state.trace_drops, state.trace_back = 0, False
        state.flash(f"tracing {name}")
    state.log(f"trace on: {name}")


def last_trace(all_traces):
    """The trace started last, which SURVEY offers to resume, or None."""
    return max(all_traces, key=lambda t: t.get("started") or 0, default=None)


def resume_trace(state, name):
    """Go on with trace `name` from where it ended. Its next point is judged
    against its last, as any other, so walk back there first: until then
    nothing is added and the overlay says how far it is (trace_back). CANCEL
    takes it back to the points it had rather than throwing it away."""
    with state.lock:
        t = next((t for t in state.traces if t["name"] == name), None)
        if t is None or state.trace is not None or not t["points"]:
            return
        state.trace = t
        state.trace_last = (tuple(t["points"][-1]), time.time())
        state.trace_why = "walk back to where it ended"
        state.trace_held = state.trace_rejoin = None
        state.trace_drops, state.trace_back = 0, True
        state.trace_kept = len(t["points"])
        state.flash(f"resuming {name}")
    state.log(f"trace resumed: {name}, {len(t['points'])} points")


def trace_fix(state, planet, radius, pos, now):
    """Add this fix to the trace being flown. Call with the lock held.

    A lake's (or sea's) first point also sets its level: the camera's height
    over the reference sphere less water_below_cam_m, as it starts skimming
    the water.

    The HUD's heights are not asked to vouch for the position, as survey
    mode does: on foot they are often not shown, and on the metro they
    contradicted good positions on 45 of 107 fixes (New Babbage, 2026-10-17).
    The position is judged against the last point instead. One whose height
    over the centre changed faster than TRACE_MAX_CLIMB is a misread: a 0
    read as 6 moves the fix ~6 km and, at New Babbage, ~3 km up or down. One
    that moved faster than its kind's max_speed (traces.KINDS) is too (a
    dropped minus sign keeps the height).

    The first fix has no point before it to be judged against, so it is held
    until the next one agrees with it, and replaced by that one if it does
    not. sea-001 (microTech, 2026-10-18) started on y read with a minus sign,
    858 km off at the right height: every fix for 13 minutes was dropped as
    a jump from it, and the sea was lost.

    A kind with a max_gap is judged over no more than that many seconds
    since its last point, so standing still does not let a misread through.
    Fixes dropped in a row are counted in trace_drops (see TRACE_LOST_DROPS),
    and two of them that agree pick the trace up again (trace_rejoin).

    A resumed trace adds nothing until a fix is back near where it ended:
    the others say how far that is, and are not counted as dropped.
    """
    kind = traces.KINDS[state.trace["kind"]]
    limit = kind["max_speed"]
    if not state.trace["points"]:
        held, state.trace_held = state.trace_held, (planet, pos, now)
        if held is None or held[0] != planet or trace_jump(
                held[1], held[2], pos, now, limit):
            state.trace_why = "first fix held: the next one must agree"
            state.log(f"trace {state.trace['name']}: {state.trace_why}")
            return
        state.trace_held = None
        trace_add(state, *held, radius)
    last, since = state.trace_last
    then = since if kind["max_gap"] is None else max(since,
                                                    now - kind["max_gap"])
    why = trace_jump(last, then, pos, now, limit)
    if why is not None and state.trace_back:
        why = f"walk back to where it ended: {math.dist(pos, last):,.0f} m"
    elif why is not None:
        why = trace_rejoin(state, planet, radius, pos, now, kind, since) or why
    else:
        state.trace_back = False
        why = trace_add(state, planet, pos, now, radius)
    if why is None or why.startswith("rejoined"):
        state.trace_drops = 0
        state.trace_rejoin = None
    elif why.startswith("dropped"):
        state.trace_drops += 1
    state.trace_why = why
    state.log(f"trace {state.trace['name']}: {why or 'added'}")


def trace_rejoin(state, planet, radius, pos, now, kind, since):
    """After a dropped fix: pick the trace up again where this fix and the
    one dropped before it agree, the way a first fix is confirmed. Returns
    what to say if it did, else None, and this fix is the one the next must
    agree with. Call with the lock held.

    The first of the two must be reachable from the last point at the kind's
    speed over the real time since it (`since`), not only over max_gap: on
    building-011 (microTech, 2026-11-07) one frame took 8 s to read, the
    walk went on ~40 m, past the 32 m that 4 s at 8 m/s allows, and every
    fix after was dropped. A misread does not do this: the next fix does not
    agree with it. Nor does one repeated on a still image: the two must be
    apart.
    """
    cand, state.trace_rejoin = state.trace_rejoin, (planet, pos, now)
    if cand is None or cand[0] != planet or tuple(cand[1]) == tuple(pos):
        return None
    limit, gap = kind["max_speed"], kind["max_gap"]
    then = cand[2] if gap is None else max(cand[2], now - gap)
    last = state.trace_last[0]
    if (trace_jump(cand[1], then, pos, now, limit) is not None
            or trace_jump(last, since, cand[1], cand[2], limit) is not None):
        return None
    n = state.trace_drops
    trace_add(state, *cand, radius)
    trace_add(state, planet, pos, now, radius)
    return (f"rejoined after {n} dropped fixes, "
            f"{math.dist(last, cand[1]):,.0f} m on")


def trace_jump(last, then, pos, now, limit):
    """Why a fix at `pos` cannot follow one at `last`, or None if it can."""
    climb = abs(math.dist(pos, (0, 0, 0)) - math.dist(last, (0, 0, 0)))
    if climb > TRACE_MAX_CLIMB * max(now - then, 1.0):
        return f"dropped: height jumped {climb:,.0f} m"
    if too_fast(last, then, pos, now, limit):
        return "dropped: position jumped"
    return None


def trace_add(state, planet, pos, now, radius):
    """Add a point to the trace; a lake's or sea's first sets its level.
    Returns why it was not added, or None."""
    why = traces.add_point(state.trace, planet, pos)
    if why is None:
        state.trace_last = (pos, now)
        state.traces_dirty = True
        if state.trace["kind"] in traces.WATER \
                and "level" not in state.trace:
            state.trace["level"] = round(
                math.dist(pos, (0, 0, 0)) - radius
                - state.cfg["water_below_cam_m"], 1)
    return why


def stop_trace(state):
    """Stop tracing and save. A trace of fewer points than its kind needs
    (least in traces.KINDS: two for a line, three for a lake) is dropped."""
    with state.lock:
        t, state.trace = state.trace, None
        if t is None:
            return
        if len(t["points"]) < traces.KINDS[t["kind"]]["least"]:
            state.traces.remove(t)
            state.flash(f"{t['name']} dropped: too short")
        else:
            # An area drawn by pattern is drawn without its misread spikes;
            # the points stay as flown.
            gone = (sum(b - a + 1 for a, b in traces.spikes(t["points"]))
                    if "fill" in traces.KINDS[t["kind"]] else 0)
            left = f", {gone} misread points left out" if gone else ""
            state.flash(f"saved {t['name']}: "
                        f"{fmt_dist(traces.length(t))}{left}")
        state.traces_dirty = True
    state.log(f"trace off: {t['name']}, {len(t['points'])} points")
    if t["points"] and "fill" in traces.KINDS[t["kind"]]:
        for a, b in traces.spikes(t["points"]):
            state.log(f"trace {t['name']}: points {a}-{b} drawn as a "
                      f"misread spike, left out")
    save_traces(state, force=True)


def cancel_trace(state):
    """Stop tracing and throw the trace away: one that has gone wrong. A
    resumed one goes back to the points it had (trace_kept)."""
    with state.lock:
        t, state.trace = state.trace, None
        if t is None:
            return
        kept, state.trace_kept = state.trace_kept, None
        if kept is None:
            state.traces.remove(t)
            state.flash(f"{t['name']} cancelled")
        else:
            del t["points"][kept:]
            state.flash(f"{t['name']} back to its {kept} points")
        state.traces_dirty = True
    state.log(f"trace cancelled: {t['name']}, {len(t['points'])} points")
    save_traces(state, force=True)


def trace_labels(all_traces, kind):
    """The names given to traces of `kind` so far, to pick from: many
    share one (there is a Mining Control at every mining area)."""
    return sorted({t["label"] for t in all_traces
                   if t["kind"] == kind and t.get("label")},
                  key=str.lower)


def label_trace(state, name, label):
    """Give the trace `name` its `label`, a name for what it is that need not
    be unique (building-001 stays its own). An empty label removes it."""
    label = " ".join(label.split())
    with state.lock:
        t = next((t for t in state.traces if t["name"] == name), None)
        if t is None:
            return
        if label:
            t["label"] = label
            state.flash(f"{name}: {label}")
        else:
            t.pop("label", None)
        state.traces_dirty = True
    state.log(f"trace {name} labelled {label!r}")
    save_traces(state, force=True)


def note_trace(state, name, notes, backup=True):
    """Keep `notes` on the trace `name` (what it is like there: cover,
    ground, ...), as written in the Surveys tab, and save. Blank removes
    them. `backup` False for the saves after the first while they are
    written (see save_json)."""
    notes = notes.rstrip()
    with state.lock:
        t = next((t for t in state.traces if t["name"] == name), None)
        if t is None or t.get("notes", "") == notes:
            return
        if notes:
            t["notes"] = notes
        else:
            t.pop("notes", None)
        state.traces_dirty = True
    save_traces(state, force=True, backup=backup)


def shape_building(state, name, shape):
    """Draw building `name` "squared" or "walked" (traces.outline), and
    save. Squared, the way every building starts, keeps no key."""
    with state.lock:
        t = next((t for t in state.traces if t["name"] == name), None)
        if t is None:
            return
        if shape == "walked":
            t["shape"] = shape
        else:
            t.pop("shape", None)
        state.flash(f"{name}: drawn "
                    + ("as walked" if shape == "walked" else shape))
        state.traces_dirty = True
    state.log(f"trace {name} shaped {shape}")
    save_traces(state, force=True)


def save_traces(state, force=False, now=None, backup=True):
    """Write the traces if they changed and TRACES_SAVE_SECONDS have passed
    since the last write, or at once with `force`. True if written.
    `backup` False keeps no copy (see save_json)."""
    now = time.time() if now is None else now
    with state.lock:
        if not state.traces_dirty or (
                not force and now - state.traces_saved < TRACES_SAVE_SECONDS):
            return False
        save_json(TRACES_FILE, state.traces, indent=None, backup=backup)
        state.traces_dirty = False
        state.traces_saved = now
    return True


def survey_name(wps):
    """First free 'survey-NNN'."""
    existing = {w["name"] for w in wps}
    n = 1
    while f"survey-{n:03d}" in existing:
        n += 1
    return f"survey-{n:03d}"


def mark_survey_start(state):
    """A waypoint where a survey first recorded the ground on this body, so
    the height map can always be found again from the waypoint list. None
    when one is already within SURVEY_MARK_SPACING_M: a survey paused and
    resumed would otherwise leave a cluster of them. Call with the lock held,
    on a frame the survey kept."""
    for w in state.waypoints:
        if (w.get("type") == "survey" and w["planet"] == state.planet
                and math.dist((w["x"], w["y"], w["z"]), state.pos)
                <= SURVEY_MARK_SPACING_M):
            return
    name = add_waypoint(state.waypoints, state.planet, state.pos,
                        state.radius, survey_name(state.waypoints),
                        state.elev, state.agl, state.system,
                        wtype="survey")
    state.waypoints[-1]["note"] = "start of a survey"
    save_json(WAYPOINT_FILE, state.waypoints)
    state.flash(f"survey started: saved {name}")
    state.log(f"saved {name} at {state.pos} on {state.planet}")


def save_heightmap(state, force=False, now=None):
    """Write the height map if it changed and HEIGHTMAP_SAVE_SECONDS have
    passed since the last write, or at once with `force`. True if written."""
    now = time.time() if now is None else now
    with state.lock:
        if not state.heightmap_dirty or (
                not force and now - state.heightmap_saved
                < HEIGHTMAP_SAVE_SECONDS):
            return False
        # Compact: indented, every cell would take four lines.
        save_json(HEIGHTMAP_FILE, state.heightmap, indent=None)
        state.heightmap_dirty = False
        state.heightmap_saved = now
    return True


def load_stations(state):
    """The saved station list, fetched again if missing or a week old.

    Runs on its own thread: the fetch can take seconds and the overlay must
    not wait for it. A failed fetch keeps whatever list was saved before.
    """
    cache = load_json(STATIONS_FILE, {})
    with state.lock:
        state.stations = cache
    if not stations.stale(cache):
        return
    try:
        data = stations.fetch()
    except Exception as exc:
        state.log(f"station list not fetched: {exc!r}")
        return
    cache = {"fetched": time.time(), "data": data}
    # Downloaded, not collected: no backups, unlike the files in bak/.
    STATIONS_FILE.write_text(json.dumps(cache), encoding="utf-8")
    with state.lock:
        state.stations = cache
    state.log(f"station list fetched: {len(data)} stations")


def station_choices(state):
    """Names for the station menu: this system's, this body's first. Lock held."""
    return stations.choices(state.stations.get("data", []), state.system,
                            state.planet, resolve_body)


def link_station(state, name):
    """Link the report for this place to station `name`, or unlink on None.

    Only a place in space: a station is something the ship is parked at, and
    a planet's report is about the planet.
    """
    with state.lock:
        key, rec = current_place(state)
        if rec is None or rec.get("scope") != "space":
            state.flash("analyse this place in space first")
            return
        if name is None:
            rec.pop("station", None)
            state.flash("station unlinked")
        else:
            found = next((s for s in state.stations.get("data", [])
                          if s["name"] == name), None)
            if found is None:
                state.flash(f"{name} is not in the station list")
                return
            rec["station"] = stations.summary(
                found, state.stations.get("fetched", time.time()))
            state.flash(f"linked {name}")
        save_json(BODIES_FILE, state.bodies)
        state.log(f"{key}: station {name or 'unlinked'}")


def label_place(state, value):
    """Write what this place is (PLACE_LABELS) into its report."""
    with state.lock:
        rec = current_place(state)[1]
        if rec is None:
            state.flash("analyse this place first")
            return
        rec["label"] = value
        save_json(BODIES_FILE, state.bodies)
        state.flash(f"labelled {value}")


def discard_analysis(state):
    """Drop the result just taken, putting back the record it replaced."""
    with state.lock:
        if state.replaced is not None:
            planet, old = state.replaced
            state.replaced = None
            if old is None:
                state.bodies.pop(planet, None)
            else:
                state.bodies[planet] = old
            save_json(BODIES_FILE, state.bodies)
            state.flash(f"{planet}: analysis discarded")


def health(state):
    """"ok" | "stale" | "error" | "off" | "nohud" | "space" | "stuck".

    Takes the lock itself, so it must not be called from inside render();
    render reports the same thing through health_locked.
    """
    with state.lock:
        return health_locked(state)


def health_locked(state):
    """As health, but for a caller that already holds the lock.

    "off" and "nohud" need the game detection to have reported; when it has
    not (game_up is None, as in a bare State) the older three are returned, so
    a caller that knows nothing about the game still gets a sensible answer.
    """
    if state.game_up is False:
        return "off"
    # The reader stuck in a step (watch_reader): the fix only goes stale, but
    # waiting for it to come back would not help.
    if state.reader.stuck:
        return "stuck"
    if state.status.startswith("error:"):
        return "error"
    if state.pos is None:
        if not state.game_up:
            return "stale"
        # The HUD is up and still no position: you are between bodies, which
        # is a normal place to be and not something to go and fix.
        return "space" if state.hud_up else "nohud"
    if time.time() - state.fix_time > state.cfg["stale_after"]:
        return "stale"
    return "ok" if state.status == "ok" else "stale"


def render_status(state):
    """The health line, alone: the panel puts it above the location block."""
    with state.lock:
        return f"Status: {STATUS_TEXT[health_locked(state)]}"


def render_location(state, with_status=True):
    """Where you are: the top block of the readout.

    Split from the target block so the panel can rule a line between them.
    """
    with state.lock:
        status = f"Status: {STATUS_TEXT[health_locked(state)]}"
        if state.pos is None:
            # Being between bodies is a place, not a failure, so it is reported
            # as one. Anything else here is the HUD or the game being absent,
            # and the status line says which.
            where = "In Space" if state.game_up and state.hud_up else "unknown"
            lines = [f"Current location: {where}"]
            if with_status:
                lines.append(status)
            if state.location:
                lines.append(state.location)
            return "\n".join(lines)
        lat, lon = state.latlon
        r = math.sqrt(sum(c * c for c in state.pos))
        # A stale fix is reported on the status line rather than as a marker on
        # the location, which is about where you are and not how fresh the
        # reading of it is.
        # Being inside a body's zone is not the same as being at the body.
        # "In Space, 1000.00 Gm from microtech" is the widest this line gets,
        # and is what READOUT_COLS is sized for.
        if far_from_body(r, state.radius, state.cfg):
            where = f"In Space, {fmt_dist(r - state.radius)} from {state.planet}"
        elif above_space_line(r, state.radius, state.cfg):
            where = f"In Space near {state.planet}"
        else:
            where = f"{state.system or '?'}, {state.planet}"
        lines = [f"Current location: {where}"]
        if with_status:
            lines.append(status)
        # The game's own name for where you are. Neither the system nor the
        # body can give you that, and it is the name you would actually use.
        if state.location:
            lines.append(state.location)
        lines.append(f"LAT {lat:+9.3f}")
        lines.append(f"LON {lon:+9.3f}")
        # Height over terrain is the useful one in flight, and is only shown
        # when the HUD's own two values agreed with the position -- see the
        # identity check in State.update.
        # Height above the ground leads, because that is the one that means
        # anything wherever you are. Leading with the terrain's own elevation
        # put a 55 m figure in front of someone 955 km above it.
        if state.agl is not None:
            lines.append(f"H   {fmt_dist(state.agl)} up"
                         f"   (terrain at {fmt_dist(state.elev)})")
        else:
            lines.append(f"H   {fmt_dist(r - state.radius)} "
                         f"over reference sphere")
        return "\n".join(lines)


def render_survey(state):
    """The survey block: cells so far, the ceiling, and the speed reminder,
    or on a square the course to fly. Empty while not surveying. Its own
    block, as the location block is full."""
    return "\n".join(p for p in survey_parts(state)[:3] if p)


def survey_parts(state):
    """The survey block as (top line, middle two, bottom two, colour).

    On a square the middle two are what to fly, and `colour` is the one the
    panel draws them in, bold, to stand out from the rest of the HUD text:
    TURN_COLOUR as a corner comes up, else DIRECTIONS. Free fly has none
    (None): the middle carries the speed table on. All "" while not
    surveying.
    """
    with state.lock:
        if state.trace is not None:
            parts = trace_parts(state.trace, state.trace_why)
            n = state.trace_drops
            if n < TRACE_LOST_DROPS:
                return parts
            # Lost track: in the middle, bold, where it catches the eye.
            return (parts[0], f"LOST TRACK: {n} fixes dropped in a row\n"
                              "keep going: two that agree pick it up",
                    parts[2], TURN_COLOUR)
        if not state.survey:
            return "", "", "", None
        cells = heightmap.cell_count(state.heightmap, state.planet)
        top = fmt_dist(state.cfg["survey_max_height_m"])
        plan, g = state.survey_plan, state.survey_guide
    head = f"SURVEY {cells:,} cell{'' if cells == 1 else 's'}"
    if plan is None:
        return (f"{head} - records below {top}",
                "\n".join(SURVEY_SPEEDS[:2]), "\n".join(SURVEY_SPEEDS[2:]),
                None)
    course = course_lines(plan, g)
    speed = (g or {}).get("speed") or survey.speed_for(plan["leg"],
                                                       plan["spacing"])
    legs = "short" if speed == survey.SLOW_MS else "long"
    return (f"{head} - {plan['pattern']}", "\n".join(course[:2]),
            "\n".join(course[2:] + [f"fly {speed:.0f} m/s on {legs} legs"
                                    f" - stay below {top}"]),
            TURN_COLOUR if (g or {}).get("turn") else DIRECTIONS)


def trace_parts(trace, why):
    """survey_parts while tracing: how far it has come, and how to fly it."""
    n = len(trace["points"])
    top = (f" {trace['name']} - {fmt_dist(traces.length(trace))}, "
           f"{n:,} point{'' if n == 1 else 's'}")
    if trace["kind"] in traces.WATER:
        level = trace.get("level")
        kind = trace["kind"].upper()
        return (kind + top,
                "skim the water: the first fix sets its level"
                if level is None else f"water level {level:,.0f} m\n"
                "fly right along the waterline, all round",
                f"{why or 'last fix added'}\n"
                f"END {kind} closes it back to the start",
                None)
    if trace["kind"] == "waterway":
        return ("WATERWAY" + top,
                f"fly along its middle, {trace['width_m']:g} m wide\n"
                "about 30 m/s: a point every ~60 m",
                f"{why or 'last fix added'}\n"
                "END TRACE when you reach its end",
                None)
    if trace["kind"] == "building":
        bottom = (f"{why or 'last fix added'}\n"
                  "END BUILDING closes it back to the start")
        # Round: say so, bold, or the walk goes on past the start (Pad 2).
        if trace["points"] and traces.lap_end(trace["points"]) is not None:
            return ("BUILDING" + top,
                    "BACK AT THE START\npress END BUILDING now", bottom,
                    TURN_COLOUR)
        return ("BUILDING" + top,
                "first person, walk close along the wall\n"
                "all the way round, every corner", bottom, None)
    if trace["kind"] in traces.CLOSED:      # an area drawn by pattern
        bottom = (f"{why or 'last fix added'}\n"
                  "END AREA closes it back to the start")
        if trace["points"] and traces.lap_end(
                trace["points"], traces.AREA_LAP_M,
                traces.AREA_LAP_M) is not None:
            return ("AREA" + top, "BACK AT THE START\npress END AREA now",
                    bottom, TURN_COLOUR)
        return ("AREA" + top,
                "fly along its border, all the way round\n"
                "back to where you started", bottom, None)
    return ("TRACE" + top,
            "fly along it, right over it\n"
            "about 30 m/s: a point every ~60 m",
            f"{why or 'last fix added'}\n"
            "END TRACE when you reach its end",
            None)


def end_label(kind):
    """What the SURVEY button says while tracing `kind`: END TRACE for a
    line, END AREA for an area drawn by pattern, else END and the kind."""
    k = traces.KINDS[kind]
    if k["group"] == "line":
        return "END TRACE"
    return "END AREA" if "style" in k else f"END {kind.upper()}"


def to_name(state, ended):
    """Whether trace `ended`, just stopped, is to be asked its name: a kind
    that is named, kept (not dropped as too short), and not named already
    (a resumed one)."""
    with state.lock:
        kept = any(t is ended for t in state.traces)
    return (traces.KINDS[ended["kind"]]["named"] and kept
            and not ended.get("label"))


def survey_menu_items(state):
    """What SURVEY offers: the patterns, the traces by group, the last trace
    to resume, then the last square to resume, if there is one. Entries are
    ("command", label, key, fn), ("cascade", label, [entries]) or
    ("separator",); key is what on_hotkey logs, fn takes the state."""
    items = [("command", p, "survey", lambda st, p=p: start_survey(st, p))
             for p in survey.PATTERNS]
    items.append(("separator",))
    for group, label in traces.GROUPS.items():
        items.append(("cascade", label, [
            ("command", k["menu"], "trace",
             lambda st, kind=kind: start_trace(st, kind))
            for kind, k in traces.KINDS.items() if k["group"] == group]))
    with state.lock:
        last = last_trace(state.traces)
    if last is not None:
        items.append((
            "command", f"resume {last['name']}"
            + (f" ({last['label']})" if last.get("label") else ""), "trace",
            lambda st, n=last["name"]: resume_trace(st, n)))
    with state.lock:
        plan = state.survey_saved
        if plan is None:
            return items
        ahead = resume_leg(state, plan)
    size = f"{plan['spacing']:g} m square"
    items += [("separator",),
              ("command", f"resume {size} at LEG {plan['leg'] + 1}", "survey",
               resume_survey)]
    if ahead > plan["leg"]:
        items.append(("command",
                      f"resume {size}, skip ahead to LEG {ahead + 1}",
                      "survey", lambda st: resume_survey(st, skip=True)))
    return items


def fill_menu(menu, items, run):
    """Fill tk `menu` from survey_menu_items' entries; a pick calls
    run(key, fn). Sub-menus take the menu's own look."""
    import tkinter as tk
    for child in menu.winfo_children():      # the last fill's sub-menus
        child.destroy()
    menu.delete(0, "end")
    look = {k: menu.cget(k) for k in ("font", "bg", "fg", "activebackground")}
    for item in items:
        if item[0] == "separator":
            menu.add_separator()
        elif item[0] == "cascade":
            sub = tk.Menu(menu, tearoff=False, **look)
            fill_menu(sub, item[2], run)
            menu.add_cascade(label=item[1], menu=sub)
        else:
            _, label, key, fn = item
            menu.add_command(label=label,
                             command=lambda k=key, f=fn: run(k, f))


def course_lines(plan, g):
    """Up to three lines on what to fly next, from survey.step's `g`."""
    # Cut to fit "square round " in the block's width.
    start = (plan.get("start") or "")[:READOUT_COLS - 13]
    round_ = [f"square round {start}"] if start else []
    if g is None:
        if plan["origin"] is None:
            return ["the square starts where you are", "at the next fix"]
        return [f"fly to LEG {plan['leg'] + 1} start", "waiting for a fix"] \
            + round_
    if "away" in g:
        return [f"the square is on {g['away']}", "fly there first"]
    if "to_join" in g:
        brg = "" if g["bearing"] is None else f", bearing {g['bearing']:03.0f}"
        return [f"fly to LEG {g['leg']} start: {fmt_dist(g['to_join'])}{brg}",
                f"then {g['heading']:03d} {g['name']} - joins within "
                f"{survey.START_M:.0f} m"] + round_
    if abs(g["off"]) < survey.ON_LINE_M:
        line = "on the line"
    else:
        side = "right" if g["off"] > 0 else "left"
        line = (f"{fmt_dist(abs(g['off']))} {side} of the line"
                f" - steer {g['steer']:03.0f}")
    w, h = g["size"]
    fly = f"LEG {g['leg']}  FLY {g['heading']:03d} {g['name']}  "
    then = f"{g['next_heading']:03d} {g['next_name']}"
    if g["turn"] == "late":             # past the corner, not round yet
        fly = f"LEG {g['leg']}  TURN NOW to {g['heading']:03d} {g['name']}"
    elif g["turn"] == "now":
        fly = f"LEG {g['leg']}  TURN NOW to {then}"
    elif g["turn"] == "soon":
        fly += f"TURN {then} in {fmt_dist(g['to_go'])}"
    else:
        fly += f"{fmt_dist(g['to_go'])} to go, then {then}"
    return [fly,
            line,
            f"covered {w / 1000:.1f} x {h / 1000:.1f} km"
            f"  ({w * h / 1e6:.1f} km2)"]


def latlon_point(lat, lon, r):
    """(x, y, z) in the planet frame: the inverse of to_latlon."""
    p, l = math.radians(lat), math.radians(lon)
    return (r * math.cos(p) * math.cos(l), r * math.cos(p) * math.sin(l),
            r * math.sin(p))


def qt_hop(wps, wp):
    """Where to jump to for `wp` when it has no quantum marker (QT no).

    On a body: the nearest over the ground of the QT-yes waypoints on that
    body and its six orbital markers, which can always be jumped to, so there
    is always an answer. In deep space: the nearest QT-yes waypoint in the
    same system, or None if it has none. None too when `wp` itself is QT yes.

    Returns {"name", "point" (in wp's frame), "dist" (m from there to wp),
    "bearing" (from there to wp, or None where it means nothing: deep space,
    or setting out from a pole), "om" (True for an orbital marker)}.
    """
    frame = wp.get("frame", "planet")
    if wp.get("qt", default_qt(frame)):
        return None
    if frame == "system":
        best = None
        for q in wps:
            if (q is wp or q.get("frame") != "system" or not q.get("qt")
                    or q.get("system") != wp.get("system")):
                continue
            gap = math.dist((q["x"], q["y"], q["z"]), (wp["x"], wp["y"], wp["z"]))
            if best is None or gap < best["dist"]:
                best = {"name": q["name"], "point": (q["x"], q["y"], q["z"]),
                        "dist": gap, "bearing": None, "om": False}
        return best
    tlat, tlon, _ = to_latlon(wp["x"], wp["y"], wp["z"])
    radius = wp.get("radius", 1e6)
    om, _, gap = nearest_om(tlat, tlon, radius)
    hlat, hlon = next((la, lo) for n, la, lo in OM_POINTS if n == om)
    best = {"name": om, "point": latlon_point(hlat, hlon, radius),
            "dist": gap, "om": True, "lat": hlat, "lon": hlon}
    for q in wps:
        if (q is wp or q.get("frame", "planet") != "planet" or not q.get("qt")
                or q["planet"] != wp["planet"]
                or q.get("system") != wp.get("system")):
            continue
        qlat, qlon, _ = to_latlon(q["x"], q["y"], q["z"])
        gap = surface_distance(qlat, qlon, tlat, tlon, radius)
        if gap < best["dist"]:
            best = {"name": q["name"], "point": (q["x"], q["y"], q["z"]),
                    "dist": gap, "om": False, "lat": qlat, "lon": qlon}
    hlat, hlon = best.pop("lat"), best.pop("lon")
    best["bearing"] = (None if abs(hlat) > 89.99
                       else bearing(hlat, hlon, tlat, tlon))
    return best


def route_points(a, b, radius, n=64):
    """`n` + 1 planet-frame points on the great circle from a to b, at
    `radius`: the overland leg from a qt_hop to its target, to draw."""
    ua = [v / math.sqrt(sum(c * c for c in a)) for v in a]
    ub = [v / math.sqrt(sum(c * c for c in b)) for v in b]
    angle = math.acos(max(-1.0, min(1.0, sum(p * q for p, q in zip(ua, ub)))))
    if angle < 1e-12:
        return [tuple(radius * v for v in ua)] * (n + 1)
    out = []
    for i in range(n + 1):
        t = i / n
        s1 = math.sin((1 - t) * angle) / math.sin(angle)
        s2 = math.sin(t * angle) / math.sin(angle)
        out.append(tuple(radius * (s1 * p + s2 * q) for p, q in zip(ua, ub)))
    return out


def hop_line(hop, over="over ground"):
    """The target block's VIA line for a qt_hop result, cut to fit."""
    tail = f"  then {fmt_dist(hop['dist'])} {over}"
    if hop["bearing"] is not None:
        tail += f" BRG {hop['bearing']:03.0f}"
    return f"VIA  {hop['name'][:max(8, READOUT_COLS - 5 - len(tail))]}{tail}"


def render_target(state):
    """Where you are going: the lower block of the readout.

    Never empty. The panel gives this block a fixed height and rules a line
    above it either way, so returning nothing left a blank gap that read as
    something broken rather than as nothing to show.

    The orbital marker is shown whether or not there is a fix. It is a
    property of the target, not a reading, so it is exactly what can be
    planned from orbit before any position is available.
    """
    now = time.time()
    with state.lock:
        wp = find_waypoint(state.waypoints, state.target)
        if wp is None:
            return "no target - select one and press TARGET"

        lines = [f"TARGET {wp['name']}"]

        if wp.get("frame") == "system":
            # Out between bodies there is no surface to measure over and no
            # north to bear from, so the straight-line distance is all there
            # is -- and all that is needed to fly back to it.
            lines.append(f"DEEP SPACE in {wp.get('system', 'unknown')}")
            hop = qt_hop(state.waypoints, wp)
            if hop is not None:
                lines.append(hop_line(hop, "direct"))
            if state.sys_pos is None:
                lines.append("no system position yet")
            else:
                gap = math.dist(state.sys_pos, (wp["x"], wp["y"], wp["z"]))
                lines.append(f"DIST {fmt_dist(gap)} direct")
            return chr(10).join(lines)

        tlat, tlon, tr = to_latlon(wp["x"], wp["y"], wp["z"])
        # A target in orbit is reached directly, so the orbital marker and the
        # distance over the ground below it are legs nobody flies.
        in_orbit = above_space_line(tr, wp.get("radius", 1e6), state.cfg)
        if not in_orbit:
            # QT no: jump to the nearest place that can be, and fly the rest.
            hop = qt_hop(state.waypoints, wp)
            lines.append("QT   straight to it" if hop is None
                         else hop_line(hop))

        # Distances are planet-local, so they mean nothing without a fix on
        # the same body. The marker above still does.
        if state.pos is None or wp.get("planet") != state.planet:
            lines.append("no fix here - distance unavailable")
            return chr(10).join(lines)

        lat, lon = state.latlon
        R = state.radius
        r = math.sqrt(sum(c * c for c in state.pos))
        surf = surface_distance(lat, lon, tlat, tlon, R)
        straight = math.dist(state.pos, (wp["x"], wp["y"], wp["z"]))
        brg = bearing(lat, lon, tlat, tlon)
        if in_orbit:
            lines.append(f"DIST {fmt_dist(straight)} direct")
        else:
            lines.append(f"DIST {fmt_dist(surf)} surface / "
                         f"{fmt_dist(straight)} direct")
        line = f"BRG  {brg:03.0f} {compass(brg)}"
        if state.heading is not None and now - state.heading_time < 15:
            rel = (brg - state.heading + 540.0) % 360.0 - 180.0
            if state.cfg["mirror"]:
                rel = -rel
            side = "RIGHT" if rel > 0 else "LEFT"
            line += f"   HDG {state.heading:03.0f}   turn {side} {abs(rel):.0f}"
        else:
            line += "   (move to get heading)"
        lines.append(line)
        lines.append(f"ALT  {fmt_dist(tr - r)} vs you")
        return chr(10).join(lines)


def target_turn(state, now=None):
    """Degrees to turn for the target, + right and - left, or None.

    None whenever the text block would say it cannot tell: no target, a
    deep-space target, no fix on the target's body, or no recent heading.
    """
    now = time.time() if now is None else now
    with state.lock:
        wp = find_waypoint(state.waypoints, state.target)
        if (wp is None or wp.get("frame") == "system" or state.pos is None
                or wp.get("planet") != state.planet
                or state.heading is None or now - state.heading_time >= 15):
            return None
        tlat, tlon, _ = to_latlon(wp["x"], wp["y"], wp["z"])
        lat, lon = state.latlon
        rel = (bearing(lat, lon, tlat, tlon) - state.heading + 540.0) % 360.0 - 180.0
        return -rel if state.cfg["mirror"] else rel


def arrow_polygon(rel, cx, cy, size):
    """Flat x,y list for an arrow turned `rel` degrees clockwise from up."""
    a = math.radians(rel)
    sin, cos = math.sin(a), math.cos(a)
    pts = []
    for x, y in ((0, -1), (0.55, 0.6), (0, 0.25), (-0.55, 0.6)):
        pts += [cx + size * (x * cos - y * sin), cy + size * (x * sin + y * cos)]
    return pts


def compass_arrow(canvas, rel):
    """The turn arrow on `canvas` (ARROW_PX square): `rel` degrees to turn,
    from target_turn; a grey arrow straight up when None."""
    canvas.delete("all")
    c, r = ARROW_PX / 2, ARROW_PX / 2 - 4
    canvas.create_oval(c - r, c - r, c + r, c + r, outline="#243040")
    canvas.create_line(c, c - r - 2, c, c - r + 5, fill="#8FA0B4")
    canvas.create_polygon(arrow_polygon(rel or 0.0, c, c, r - 4),
                          fill=arrow_colour(rel), outline="")


def toggle_target(st, wid):
    """Set waypoint `wid` as the target, or clear it if it already is.

    A toggle rather than a second button: untargeting is the same thought
    as targeting, and the panel has enough controls. The label says which
    it will do, so nothing is hidden behind the gesture.
    """
    with st.lock:
        if wid is None:
            st.flash("select a waypoint first")
            return
        if st.target == wid:
            st.target = None
            st.flash("target cleared")
        else:
            st.target = wid
            st.flash(f"target: {find_waypoint(st.waypoints, wid)['name']}")


def arrow_colour(rel):
    """Green on course, amber off it, red well off; grey with nothing to show."""
    if rel is None:
        return "#3a4654"
    off = abs(rel)
    return STATUS_COLOURS["ok" if off < 10 else "stale" if off < 45 else "error"]


def render(state, notes=True):
    """The whole readout, for console mode and for tests.

    The panel draws the two blocks separately with a rule between them, and
    turns `notes` off because it has its own line for those.
    """
    parts = [render_location(state), render_survey(state),
             render_target(state)]
    with state.lock:
        if notes and state.status != "ok":
            parts.append(f"!! {state.status}")
        if notes and time.time() - state.note_time < 4:
            parts.append(f">> {state.note}")
    return "\n".join(p for p in parts if p)


# ----------------------------------------------------------------------------
# Workers and UI
# ----------------------------------------------------------------------------


def ocr_worker(state, cfg, stop):
    try:
        api = open_ocr(cfg)
    except Exception as exc:
        state.set_error(f"missing dependency: {exc}")
        return
    if cfg["read_rows_only"]:
        read = RowReader(api, functools.partial(
            hud_fields, default_radius=cfg["default_radius"])).read
    else:
        read = functools.partial(ocr_text, api)
    # The HUD is near-white, but so is bright terrain and sky. One fixed cut-off
    # cannot suit every background, so retry the same frame at other cut-offs
    # before giving up, and keep whichever worked at the front of the list.
    ladder = [cfg["contrast_cut"]] + [c for c in cfg["contrast_cuts"]
                                      if c != cfg["contrast_cut"]]
    watch = FreezeWatch()

    def step(name):             # for watch_reader: None waits for a frame
        line = state.reader.enter(name, time.time())
        if line:
            state.log(line)

    with open_capture() as sct:  # mss handles are per-thread, so create it here
        while not stop.is_set():
            t0 = time.time()
            # No game means no HUD, and a miss costs one Tesseract read per
            # contrast cut in the ladder. Skip the capture entirely rather than
            # OCRing an empty desktop several times a second.
            step("game check")
            state.set_game_up(game_running(cfg["game_process"]))
            if state.game_up is False:
                step(None)
                stop.wait(max(0.05, cfg["idle_interval"] - (time.time() - t0)))
                continue
            try:
                step("screen grab")
                raw = grab_region(sct, cfg)
                res = sys_pos = None
                step("OCR read")
                for i, thr in enumerate(ladder):
                    text = read(preprocess(raw, cfg, thr))
                    # From the first cut that reads it. With no body in range
                    # every cut is tried, and the last is the poorest.
                    sys_pos = sys_pos or parse_system_pos(text)
                    res = parse_readout(text, cfg["default_radius"])
                    if res is not None:
                        if i:
                            state.log(f"contrast cut {ladder[0]} failed, "
                                      f"{thr} worked - switching")
                            ladder.insert(0, ladder.pop(i))
                        break
                step("update")
                state.set_hud_visible(hud_visible(text))
                row = next((ln for ln in text.splitlines()
                            if "root" in canon(ln)), "")
                for line in watch.feed(time.time(),
                                       hashlib.md5(raw.tobytes()).digest(),
                                       sys_pos, row):
                    state.log(line)
                state.update(res,
                             parse_heights(text) if res else None,
                             parse_system(text) if res else zone_system(text),
                             parse_location(text),
                             sys_pos)
            except Exception as exc:
                state.set_error(str(exc))
            step(None)
            stop.wait(max(0.05, cfg["interval"] - (time.time() - t0)))


# ----------------------------------------------------------------------------
# Overlay
#
# One window at two sizes. Collapsed it is a status pin, which is all that is
# wanted while flying; right-clicking expands it into a panel for naming,
# retargeting and deleting waypoints.
#
# The pin sits bottom-right for two reasons: the game draws little there, and
# the capture region is top-right -- an overlay inside it reads its own text
# back as a fix.
#
# Left-click on the pin saves, because that is the one thing worth doing
# without opening anything first. Collapsed there is no room for a readout, so
# the result of a save appears beside the pin for a few seconds: without it a
# click gives no sign of whether it worked, and that silence has cost whole
# debugging rounds before.
# ----------------------------------------------------------------------------

PIN_W, PIN_H = 30, 40

# The readout's box, in characters. Large enough for the longest line it can
# produce and the most lines it can produce, so that neither ever changes the
# window's size. The widest is the location line carrying the stale marker,
# "Current location: stanton, microtech   ** STALE **"; the tallest is a fix
# with a named place and a target set. A test asserts the worst case fits,
# because Tesseract-style silent clipping is what Tk does here too.
# The readout's two blocks, in characters. Each has a fixed size so that an
# ordinary frame cannot resize the window; a test asserts the worst case fits,
# because Tk clips silently. The location block is at most "Current location",
# "Status", the place name, LAT, LON and height; the target block is TARGET,
# the orbital marker, DIST, BRG and ALT.
READOUT_COLS = 53
ARROW_COLS = 9          # the compass arrow beside the target block
TARGET_COLS = READOUT_COLS - ARROW_COLS
ARROW_PX = 72
LOCATION_ROWS = 6
SURVEY_ROWS = 5
DIRECTIONS = "#FFFFFF"  # the survey's what-to-fly lines: apart from all else
TURN_COLOUR = "#FFE45C"  # and as a corner comes up: catches the eye
TARGET_ROWS = 5
REPORT_ROWS = 14        # the body analysis, in its block under the status
NO_LABEL = "(not labelled)"
NO_STATION = "(no station)"
# The HUD is read off the screen, so a bright light behind the CamPos row (a
# cockpit lamp, sunlit ground) garbles it. Shown while an analysis runs.
ANALYSIS_ADVICE = "hold still, look at a dark area"
PLACE_LABELS = ["planet", "moon", "orbital station", "Lagrange station",
                "jump point", "mining base", "PIO", "other"]

STATUS_COLOURS = {"ok": "#7CFFB2", "stale": "#FFC861", "error": "#FF6B6B",
                  "nohud": "#FFC861", "off": "#6A7785", "space": "#8FB8FF",
                  "stuck": "#FF6B6B"}
STATUS_TEXT = {
    "ok": "fix live",
    "stale": "fix going stale",
    "error": "capture error - see the log",
    "stuck": "screen reader stuck - see the log",
    "nohud": "no HUD: press ~ then r_DisplayInfo 2",
    "off": "game not running",
    "space": "no body in range",
}


def monitor_box(cfg):
    """(left, top, width, height) of the monitor the capture reads, else None.

    Taken from mss rather than Tk so the overlay lands on the same screen the
    region is cropped from; Tk only knows about the primary one.
    """
    try:
        with open_capture() as sct:
            mons = sct.monitors
            mon = mons[min(cfg["monitor"], len(mons) - 1)]
            return mon["left"], mon["top"], mon["width"], mon["height"]
    except Exception:
        return None


def waypoint_rows(state):
    """(name, surface distance, bearing) per waypoint on the current planet.

    Distance and bearing are None when there is no fix to measure from, so the
    panel can still list and edit waypoints with the game closed.
    """
    with state.lock:
        planet, pos, R = state.planet, state.pos, state.radius
        rows = []
        for w in state.waypoints:
            # With no body named yet, list everything rather than nothing: an
            # empty panel reads as "no waypoints", which would be a lie.
            if planet not in (None, "unknown") and w["planet"] != planet:
                continue
            if pos is None:
                rows.append((w["name"], None, None))
                continue
            lat, lon = state.latlon
            tlat, tlon, _ = to_latlon(w["x"], w["y"], w["z"])
            rows.append((w["name"],
                         surface_distance(lat, lon, tlat, tlon, R),
                         bearing(lat, lon, tlat, tlon)))
        return rows


def waypoint_groups(state):
    """[(system, body, rows), ...] over every waypoint, nearest context first.
    Each row is (id, name, distance, bearing, (lat, lon)).

    Distance and bearing only mean anything within one body: coordinates are
    planet-local, so a waypoint on another moon has no computable distance from
    here. Those rows carry None rather than a number that would be fiction.

    The body you are on comes first, then the rest of its system, so the list
    you can act on is at the top without hiding everything else.
    """
    with state.lock:
        here_body, here_system = state.planet, state.system
        pos, radius, latlon = state.pos, state.radius, state.latlon
        sys_pos = state.sys_pos
        waypoints = list(state.waypoints)

    groups = {}
    for w in waypoints:
        groups.setdefault((w.get("system", "unknown"),
                           w.get("planet", "unknown")), []).append(w)

    out = []
    for (system, body), members in groups.items():
        rows = []
        for w in sorted(members, key=lambda q: q["name"].lower()):
            if w.get("frame") == "system":
                # Measured from the system position, which exists wherever you
                # are, so a parked ship stays reachable from a planet too.
                # No LAT/LON: there is no body to take them on.
                rows.append((w["id"], w["name"],
                             None if sys_pos is None
                             else math.dist(sys_pos, (w["x"], w["y"], w["z"])),
                             None, None))
                continue
            # LAT/LON are the waypoint's own, so every body has them, fix or not.
            tlat, tlon, _ = to_latlon(w["x"], w["y"], w["z"])
            if body == here_body and pos is not None and latlon is not None:
                rows.append((w["id"], w["name"],
                             surface_distance(latlon[0], latlon[1], tlat, tlon,
                                              radius),
                             bearing(latlon[0], latlon[1], tlat, tlon),
                             (tlat, tlon)))
            else:
                rows.append((w["id"], w["name"], None, None, (tlat, tlon)))
        out.append((system, body, rows))
    out.sort(key=lambda g: (g[1] != here_body, g[0] != here_system, g[0], g[1]))
    return out


def format_row(name, dist, brg, latlon=None, width=16):
    """One waypoint as a fixed-width line for the panel's list.

    A deep-space waypoint has a distance but no bearing: there is no north out
    there to take one from. Nor does it have LON/LAT, which follow at the
    location readout's precision when there are any. Columns as in
    list_header.
    """
    if dist is None:
        row = f"{name[:width]:<{width}}         --"
    elif brg is None:
        row = f"{name[:width]:<{width}} {fmt_dist(dist):>9}    "
    else:
        row = f"{name[:width]:<{width}} {fmt_dist(dist):>9} {brg:03.0f}"
    if latlon is None:
        return row
    # Padded first: the no-fix row is shorter, and the columns must line up.
    return f"{row:<{width + 14}}  {latlon[1]:+8.3f} {latlon[0]:+7.3f}"


def list_header(width=16):
    """Column titles over the list, at format_row's widths."""
    return f"{'Location':<{width}} {'Distance':>9} HDG  {'LON':>8} {'LAT':>7}"


def anchor_position(box, size, anchor, margin, corner=None):
    """Top-left to give a window of `size` so its anchored corner stays put.

    `box` is (left, top, width, height) of the monitor, `anchor` names the
    corner to pin ("br", "bl", "tr", "tl"), and `corner` overrides the
    computed corner once the window has been dragged somewhere.

    Anchoring a corner rather than the top-left is what lets the panel grow up
    and to the left: Tk grows a window right and down from its top-left, so a
    readout one line longer would otherwise walk it off the screen.
    """
    w, h = size
    left, top, mw, mh = box
    if corner:
        cx, cy = corner
    else:
        cx = left + mw - margin[0] if "r" in anchor else left + margin[0]
        cy = top + mh - margin[1] if "b" in anchor else top + margin[1]
    return (int(cx - w) if "r" in anchor else int(cx),
            int(cy - h) if "b" in anchor else int(cy))


def set_no_activate(root, on):
    """Stop clicks on the overlay taking focus from the game, or allow it again.

    Windows makes any window that is clicked the active one, so a click on the
    pin or the open panel left the game without keyboard input. With
    WS_EX_NOACTIVATE the click still reaches the widget but focus stays where
    it was. Tk leaves the bit alone through -topmost, -transparentcolor and
    geometry changes (checked), so setting it once holds.
    """
    if os.name != "nt":
        return
    u = ctypes.windll.user32
    u.GetAncestor.restype = ctypes.c_void_p
    u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    u.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
    root.update_idletasks()
    hwnd = u.GetAncestor(root.winfo_id(), 2)    # GA_ROOT: Tk's outer window
    style = u.GetWindowLongW(hwnd, -20)         # GWL_EXSTYLE
    u.SetWindowLongW(hwnd, -20, (style | 0x08000000) if on
                     else (style & ~0x08000000))


def keep_on_top(root):
    """Put the overlay back on top, and back on screen if it was minimized.

    -topmost is set once, but other topmost windows (Discord, Steam and GPU
    overlays, Task Manager) and the game's own display-mode changes on alt-tab
    can end up above it, and Win+D minimizes it. With no taskbar button or
    alt-tab entry there is then no way to bring it back by hand. The game
    keeps the keyboard throughout.
    """
    if os.name != "nt":
        return
    u = ctypes.windll.user32
    u.GetAncestor.restype = ctypes.c_void_p
    u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    u.IsIconic.argtypes = [ctypes.c_void_p]
    u.IsWindowVisible.argtypes = [ctypes.c_void_p]
    u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               ctypes.c_uint]
    u.FindWindowW.restype = ctypes.c_void_p
    # An open dropdown is a separate topmost window; raising the overlay now
    # would put the panel over its own menu.
    menu = u.FindWindowW("#32768", None)        # the popup-menu window class
    if menu and u.IsWindowVisible(menu):
        return
    if tk_list_open():
        return
    hwnd = u.GetAncestor(root.winfo_id(), 2)    # GA_ROOT: Tk's outer window
    if u.IsIconic(hwnd) or not u.IsWindowVisible(hwnd):
        # Restoring from minimized activates the window even with
        # SW_SHOWNOACTIVATE and WS_EX_NOACTIVATE (tested 2026-10-11), so
        # focus is handed straight back.
        had_focus = foreground_handle()
        u.ShowWindow(hwnd, 4)                   # SW_SHOWNOACTIVATE
        give_focus_to(had_focus)
    # HWND_TOPMOST; SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    u.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0013)


def tk_list_open():
    """Whether one of this program's drop-down lists (a ttk Combobox's
    window, titled "popdown") is showing. keep_on_top raised the overlay,
    and with it the New waypoint window it owns, over its SUB list four
    times a second (2026-12-13)."""
    u = ctypes.windll.user32
    found = []

    def look(h, _):
        title = ctypes.create_unicode_buffer(16)
        u.GetWindowTextW(h, title, 16)
        if title.value == "popdown" and u.IsWindowVisible(h):
            found.append(h)
            return False
        return True

    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    u.EnumThreadWindows(ctypes.windll.kernel32.GetCurrentThreadId(),
                        proc(look), None)
    return bool(found)


def foreground_handle():
    """The window that has focus now, to give it back later. None off Windows."""
    if os.name != "nt":
        return None
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = ctypes.c_void_p
    return u.GetForegroundWindow()


def give_focus_to(hwnd):
    """Hand focus back after a dropdown pick.

    A dropdown works in the no-activate overlay, but picking from it makes the
    overlay the active window regardless (tested 2026-10-08), which takes the
    game's keyboard away exactly as a plain click used to.
    """
    if hwnd and os.name == "nt":
        u = ctypes.windll.user32
        u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        u.SetForegroundWindow(hwnd)


def run_overlay(state, cfg):
    import tkinter as tk

    BG, DIM, ACCENT, FIELD = "#05080c", "#8FA0B4", "#7CFFB2", "#0d141c"

    root = tk.Tk()
    root.title("SC Locator")
    try:                    # default: every window opened after it too
        root.iconbitmap(default=str(ICON_FILE))
    except tk.TclError:     # missing: Tk's own icon
        pass
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", cfg["alpha"])
    root.configure(bg=BG)

    def set_transparent(on):
        """Make the window background vanish, or bring it back.

        Collapsed, only the pin should be visible: a dark card around it is
        exactly the clutter the corner is meant to avoid. Windows also makes
        the transparent pixels click-through, so the pin stays clickable while
        the space around it belongs to the game again.

        Expanded this must be off, or the panel's text floats unreadably over
        whatever is behind it. Unsupported elsewhere, hence the guard.
        """
        try:
            root.attributes("-transparentcolor", BG if on else "")
        except tk.TclError:
            pass

    # The screen the HUD is read from, which Find HUD text can change.
    screen = {"monitor": cfg["monitor"],
              "box": monitor_box(cfg) or (0, 0, root.winfo_screenwidth(),
                                          root.winfo_screenheight())}
    anchor, margin = cfg["overlay_anchor"], cfg["overlay_margin"]
    dragged = {"corner": None}

    def reposition():
        root.update_idletasks()
        size = (root.winfo_reqwidth(), root.winfo_reqheight())
        x, y = anchor_position(screen["box"], size, anchor, margin,
                               dragged["corner"])
        root.geometry(f"+{x}+{y}")
        # Moved now, not when Tk next idles. keep_on_top runs before that, and
        # its SetWindowPos reports the old position back to Tk, which then
        # keeps the old top: a block showing up grew the panel down past its
        # corner instead of up.
        root.update_idletasks()

    def button(parent, text, fn, width=7, bg=ACCENT):
        b = tk.Button(parent, text=text, font=("Consolas", 10, "bold"),
                      width=width, pady=3, fg=BG, bg=bg,
                      activebackground="#B8FFD8", relief="flat",
                      borderwidth=0, cursor="hand2")
        # Press, not release, and not the command option. A Tk button fires
        # only once it sees press AND release inside the widget, and over a
        # fullscreen game the release goes astray: the press lands and the
        # button never fires.
        b.bind("<ButtonPress-1>", lambda e: fn())
        return b

    # --- collapsed: the pin, with room for a short result beside it ---------
    collapsed = tk.Frame(root, bg=BG)
    note = tk.Label(collapsed, text="", font=("Consolas", 10), fg=DIM, bg=BG,
                    anchor="e", justify="right")
    note.pack(side="left", padx=(8, 6))
    pin = tk.Canvas(collapsed, width=PIN_W, height=PIN_H, bg=BG,
                    highlightthickness=0, cursor="hand2")
    pin.pack(side="left")

    def draw_pin(colour):
        pin.delete("all")
        pin.create_oval(3, 2, PIN_W - 3, PIN_W - 2, fill=colour, outline="")
        pin.create_polygon(PIN_W * 0.30, PIN_W * 0.76,
                           PIN_W * 0.70, PIN_W * 0.76,
                           PIN_W * 0.50, PIN_H - 2, fill=colour, outline="")
        # FIELD, not BG: BG is the transparent colour, so a hole painted in it
        # would be a click-through hole in the middle of the pin -- which is
        # exactly where the pin gets clicked.
        pin.create_oval(PIN_W * 0.37, PIN_W * 0.30,
                        PIN_W * 0.63, PIN_W * 0.56, fill=FIELD, outline="")

    # --- expanded: the panel, in sections ------------------------------------
    panel = tk.Frame(root, bg=BG, pady=4)
    # Anchored at a bottom corner the panel grows upward, so each section's
    # title row sits under what it holds: opening one pushes the panel up and
    # leaves the title just pressed under the mouse. At a top corner, the
    # other way round.
    up = "b" in anchor

    class Section:
        """A block of the panel that folds to its title row. The row holds
        the title, pressed to fold or open the block, and the section's main
        button, which the caller packs into .tools: shown only while the
        block is open. What the block holds goes in .body."""

        def __init__(self, title, opened=False):
            self.title = title
            # As it was left by hand, else folded.
            opened = state.cfg["hud_sections"].get(title, opened)
            self.frame = tk.Frame(panel, bg=BG, highlightthickness=1,
                                  highlightbackground="#243040")
            self.frame.pack(fill="x", padx=10, pady=(6, 0))
            self.head = tk.Frame(self.frame, bg=BG)
            self.head.pack(side="bottom" if up else "top", fill="x", padx=6,
                           pady=3)
            self.lbl = tk.Label(self.head, font=("Consolas", 11, "bold"),
                                fg=ACCENT, bg=BG, cursor="hand2")
            self.lbl.pack(side="left")
            # On press, as the buttons are (see button).
            self.lbl.bind("<ButtonPress-1>", lambda e: self.pressed())
            self.tools = tk.Frame(self.head, bg=BG)
            self.body = tk.Frame(self.frame, bg=BG)
            self.fold(opened)

        def fold(self, opened):
            self.open = opened
            if opened:
                self.body.pack(side="bottom" if up else "top", fill="x",
                               padx=6, pady=(4, 0) if up else (0, 4))
                self.tools.pack(side="right")
            else:
                self.body.pack_forget()
                self.tools.pack_forget()
            mark = ("▲" if up else "▼") if opened else ("▼" if up else "▶")
            self.lbl.config(text=f"{mark} {self.title}")

        def pressed(self):
            """Its title pressed: fold or open it, and keep that for the
            next start. A section opened by the program is not kept."""
            self.fold(not self.open)
            save_setting(state, "hud_sections",
                         dict(state.cfg["hud_sections"],
                              **{self.title: self.open}))

    # The health line, which a save, an edit or a running analysis takes over
    # as a toast while it has something to say. Two rows so a long message
    # wraps rather than resizing the window. With CLOSE and QUIT, next to the
    # anchored corner: packed first at a top corner, last at a bottom one.
    status_row = tk.Frame(panel, bg=BG)
    health_lbl = tk.Label(status_row, text="", justify="left", anchor="nw",
                          width=READOUT_COLS - 14, height=2, wraplength=330,
                          font=("Consolas", 11), fg=ACCENT, bg=BG)
    health_lbl.pack(side="left")
    button(status_row, "QUIT", lambda: root.destroy(), width=5,
           bg="#6A7785").pack(side="right", anchor="n")
    button(status_row, "CLOSE", lambda: collapse()).pack(side="right",
                                                         anchor="n",
                                                         padx=(0, 6))
    if not up:
        status_row.pack(fill="x", padx=10, pady=(4, 0))

    # Fixed width and height in characters. A Label sizes itself to its text,
    # so a readout that gains a line when a target is set, or widens when a
    # distance grows a digit, would resize the window on an ordinary frame.
    loc_sec = Section("Location")
    # One row shorter than LOCATION_ROWS: the status line is apart from it.
    fix_lbl = tk.Label(loc_sec.body, text="", justify="left", anchor="nw",
                       width=READOUT_COLS, height=LOCATION_ROWS - 1,
                       font=("Consolas", 11), fg=ACCENT, bg=BG)
    fix_lbl.pack(fill="x")

    # Shown only while there is a target; refresh packs and forgets it.
    target_sec = Section("Target")
    target_sec.frame.pack_forget()
    target_row = tk.Frame(target_sec.body, bg=BG)
    target_row.pack(fill="x")
    target_lbl = tk.Label(target_row, text="", justify="left", anchor="nw",
                          width=TARGET_COLS, height=TARGET_ROWS,
                          font=("Consolas", 11), fg=ACCENT, bg=BG)
    target_lbl.pack(side="left")
    # FIELD, not BG, for the same reason as the pin: BG is click-through.
    compass = tk.Canvas(target_row, width=ARROW_PX, height=ARROW_PX, bg=FIELD,
                        highlightthickness=0)
    compass.pack(side="right", anchor="n")

    def draw_compass(rel):
        compass_arrow(compass, rel)

    # Folded until a survey or trace starts; refresh opens it then.
    survey_sec = Section("Survey")
    survey_idle = tk.Label(survey_sec.body, font=("Consolas", 10), fg=DIM,
                           bg=BG, anchor="w",
                           text="SURVEY picks a pattern or a trace")
    survey_idle.pack(fill="x")
    # Shown only while surveying; refresh packs and forgets it.
    survey_block = tk.Frame(survey_sec.body, bg=BG)
    # Three labels so the directions can be bold and their own colours; the
    # rows add up to SURVEY_ROWS, so the block never changes height.
    survey_lbls = [tk.Label(survey_block, text="", justify="left", anchor="nw",
                            width=READOUT_COLS, height=rows,
                            font=("Consolas", 11), fg=ACCENT, bg=BG)
                   for rows in (1, 2, SURVEY_ROWS - 3)]
    for lbl in survey_lbls:
        lbl.pack(fill="x")
    # Under them while tracing only: throw away a trace that has gone wrong.
    # refresh packs and forgets it.
    cancel_row = tk.Frame(survey_block, bg=BG)
    button(cancel_row, "CANCEL", lambda: fire("cancel", cancel_trace)(),
           bg="#FF9B9B").pack(side="left")

    # Folded until a run starts or a result waits; refresh opens it then.
    analysis_sec = Section("Analysis")
    # How a run is going, or what this place has.
    analysis_lbl = tk.Label(analysis_sec.body, text="", justify="left",
                            anchor="nw", width=READOUT_COLS, height=2,
                            font=("Consolas", 10), fg=ACCENT, bg=BG)
    analysis_lbl.pack(fill="x")

    wp_sec = Section("Waypoints")
    if up:
        status_row.pack(fill="x", padx=10, pady=(6, 0))

    # Only shown while a waypoint is being edited (EDIT opens it, OK or
    # Enter accepts, X or Escape cancels). SAVE auto-names, like the pin.
    name_row = tk.Frame(wp_sec.body, bg=BG)
    # Below the name: what kind of place it is, and whether it can be jumped to.
    kind_row = tk.Frame(wp_sec.body, bg=BG)
    tk.Label(kind_row, text="sub ", font=("Consolas", 10), fg=DIM,
             bg=BG).pack(side="left")
    sub_var = tk.StringVar(value=NO_SUB)
    # Its choices are filled in each time EDIT opens (see sub_choices): the
    # SUBs can be changed in the main window's Settings tab meanwhile.
    sub_menu = tk.OptionMenu(kind_row, sub_var, NO_SUB)
    sub_menu.config(font=("Consolas", 10), bg=FIELD, fg="#DCE6F0",
                    activebackground="#1d4f3a", activeforeground="#FFFFFF",
                    highlightthickness=0, relief="flat", width=15, anchor="w")
    sub_menu["menu"].config(font=("Consolas", 10), bg=FIELD, fg="#DCE6F0",
                            activebackground="#1d4f3a")
    sub_menu.pack(side="left", padx=6)
    qt_var = tk.BooleanVar(value=False)
    tk.Checkbutton(kind_row, text="QT", variable=qt_var, font=("Consolas", 10),
                   fg="#DCE6F0", bg=BG, selectcolor=FIELD,
                   activebackground=BG, activeforeground="#DCE6F0",
                   highlightthickness=0).pack(side="left")
    tk.Label(name_row, text="name", font=("Consolas", 10), fg=DIM,
             bg=BG).pack(side="left")
    name_var = tk.StringVar()
    name_entry = tk.Entry(name_row, textvariable=name_var, width=17,
                          font=("Consolas", 11), bg=FIELD, fg="#DCE6F0",
                          insertbackground="#DCE6F0", relief="flat")
    name_entry.pack(side="left", padx=6)
    ok_btn = button(name_row, "OK", lambda: fire("rename", do_rename)(),
                    width=3)
    ok_btn.pack(side="left")
    # Cancelling has to be possible with the mouse alone: Escape needs the
    # keyboard, and typing needs F held for a cursor.
    button(name_row, "X", lambda: end_rename(), width=2,
           bg="#6A7785").pack(side="left", padx=(6, 0))

    # Shown after END BUILDING, or END TRACE of a kind that is named
    # (traces.KINDS): what it is. Not unique (there is a Mining Control at
    # every mining area), so the names given before to that kind are
    # offered under the arrow. OK or Enter keeps it; X or Escape, no name.
    bname_row = tk.Frame(survey_sec.body, bg=BG)
    tk.Label(bname_row, text="name", font=("Consolas", 10), fg=DIM,
             bg=BG).pack(side="left")
    bname_var = tk.StringVar()
    bname_entry = tk.Entry(bname_row, textvariable=bname_var, width=17,
                           font=("Consolas", 11), bg=FIELD, fg="#DCE6F0",
                           insertbackground="#DCE6F0", relief="flat")
    bname_entry.pack(side="left", padx=6)
    bname_menu = tk.Menu(root, tearoff=False, font=("Consolas", 10),
                         bg=FIELD, fg="#DCE6F0", activebackground="#1d4f3a")

    def show_bname_menu():
        bname_menu.delete(0, "end")
        with state.lock:
            names = trace_labels(state.traces, naming["kind"])
        if not names:
            bname_menu.add_command(label="(none given yet)", state="disabled")
        for n in names:
            bname_menu.add_command(label=n,
                                   command=lambda n=n: bname_var.set(n))
        bname_menu.tk_popup(bname_btn.winfo_rootx(),
                            bname_btn.winfo_rooty() + bname_btn.winfo_height())

    bname_btn = button(bname_row, "▼", show_bname_menu, width=2)
    bname_btn.pack(side="left")
    button(bname_row, "OK", lambda: fire("name trace", do_bname)(),
           width=3).pack(side="left", padx=(6, 0))
    button(bname_row, "X", lambda: end_bname(), width=2,
           bg="#6A7785").pack(side="left", padx=(6, 0))

    # Grouped by body, so the list is longer than the waypoint count and a
    # scrollbar is the only sign that there is more below the fold.
    # Column titles outside the list, so they stay put when it scrolls and
    # cannot be selected. The two spaces match the indent on every row, and
    # padx=11 is the list's 10 plus its 1 px border, so the text lines up.
    tk.Label(wp_sec.body, text="  " + list_header(), font=("Consolas", 10),
             fg=DIM, bg=BG, anchor="w", padx=0, borderwidth=0).pack(
                 fill="x", padx=1)
    list_frame = tk.Frame(wp_sec.body, bg=BG)
    list_frame.pack(fill="both", expand=True, pady=(0, 6))
    listbox = tk.Listbox(list_frame, height=9, font=("Consolas", 10), bg=FIELD,
                         fg="#DCE6F0", selectbackground="#1d4f3a",
                         selectforeground="#FFFFFF", highlightthickness=0,
                         relief="flat", activestyle="none",
                         exportselection=False)
    scroll = tk.Scrollbar(list_frame, orient="vertical", command=listbox.yview,
                          width=10, relief="flat", borderwidth=0,
                          highlightthickness=0, troughcolor=FIELD,
                          bg="#2b3847", activebackground=DIM)
    listbox.config(yscrollcommand=scroll.set)
    listbox.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    # The report on this place, with where you are: REPORT in the Location
    # title shows it, under the readout. show_report packs it.
    report_box = tk.Text(loc_sec.body, height=REPORT_ROWS, width=READOUT_COLS,
                         font=("Consolas", 10), bg=FIELD, fg="#DCE6F0",
                         relief="flat", wrap="none", highlightthickness=0,
                         state="disabled", cursor="arrow")

    # What the place is, which the measurement cannot say: a jump point, a
    # mining base and a Lagrange station all just sit still. Picking one
    # writes it straight into the stored record.
    # A pick from either dropdown activates the overlay; give_focus_to hands
    # the game back the focus it had when the menu opened.
    menu_from = {"hwnd": None}

    def menu_opened():
        menu_from["hwnd"] = foreground_handle()

    def picked(label, fn):
        fire(label, fn)()
        give_focus_to(menu_from["hwnd"])

    label_row = tk.Frame(analysis_sec.body, bg=BG)
    tk.Label(label_row, text="label", font=("Consolas", 10), fg=DIM,
             bg=BG).pack(side="left")
    label_var = tk.StringVar(value=NO_LABEL)
    label_menu = tk.OptionMenu(
        label_row, label_var, *PLACE_LABELS,
        command=lambda v: picked("label", lambda st: do_label(st, v)))
    label_menu.config(font=("Consolas", 10), bg=FIELD, fg="#DCE6F0",
                      activebackground="#1d4f3a", activeforeground="#FFFFFF",
                      highlightthickness=0, relief="flat", width=18,
                      anchor="w")
    label_menu["menu"].config(font=("Consolas", 10), bg=FIELD, fg="#DCE6F0",
                              activebackground="#1d4f3a",
                              postcommand=menu_opened)
    label_menu.pack(side="left", padx=6)
    label_row.pack(fill="x", pady=(4, 0))

    # Which station this is, from UEX's list. The menu is rebuilt each time it
    # opens: the list arrives on another thread and depends on where you are.
    # Only for a place in space; refresh packs and forgets it.
    station_row = tk.Frame(analysis_sec.body, bg=BG)
    tk.Label(station_row, text="station", font=("Consolas", 10), fg=DIM,
             bg=BG).pack(side="left")
    station_var = tk.StringVar(value=NO_STATION)
    station_btn = tk.Menubutton(
        station_row, textvariable=station_var, font=("Consolas", 10),
        bg=FIELD, fg="#DCE6F0", activebackground="#1d4f3a",
        activeforeground="#FFFFFF", highlightthickness=0, relief="flat",
        width=24, anchor="w", indicatoron=True)
    station_menu = tk.Menu(station_btn, tearoff=False, font=("Consolas", 10),
                           bg=FIELD, fg="#DCE6F0", activebackground="#1d4f3a")
    station_btn["menu"] = station_menu

    def fill_station_menu():
        menu_opened()
        station_menu.delete(0, "end")
        with state.lock:
            names = station_choices(state)
        if not names:
            station_menu.add_command(label="(no station list yet)",
                                     state="disabled")
            return
        station_menu.add_command(
            label=NO_STATION,
            command=lambda: picked("station", lambda st: (
                link_station(st, None), refresh_report())))
        for name in names:
            station_menu.add_command(
                label=name, command=lambda n=name: picked(
                    "station", lambda st: (link_station(st, n),
                                           refresh_report())))

    station_menu.config(postcommand=fill_station_menu)
    station_btn.pack(side="left", padx=6)

    # After a run that wrote a result, while state.replaced holds the record
    # it replaced. The result is already saved, so KEEP only lets it be;
    # refresh packs and forgets the row.
    review_row = tk.Frame(analysis_sec.body, bg=BG)
    tk.Label(review_row, text="new analysis", font=("Consolas", 10), fg=DIM,
             bg=BG).pack(side="left")
    button(review_row, "KEEP", lambda: fire("keep", do_keep)(),
           width=7).pack(side="left", padx=(8, 0))
    button(review_row, "DISCARD", lambda: fire("discard", do_discard)(),
           width=9, bg="#FF9B9B").pack(side="left", padx=(6, 0))

    # The waypoints' buttons, under the list.
    btn_row = tk.Frame(wp_sec.body, bg=BG)
    btn_row.pack(fill="x", pady=(0, 4))

    shown = []            # (kind, id) per visible line; kind is row or head

    def selected_id():
        """The waypoint on the selected line, or None on a heading or nothing."""
        sel = listbox.curselection()
        if sel and sel[0] < len(shown) and shown[sel[0]][0] == "row":
            return shown[sel[0]][1]
        return None

    # --- panel actions ------------------------------------------------------
    # Each takes the state so it can go through on_hotkey, which logs the press
    # and reports an exception rather than letting Tk swallow it silently.

    def do_save_quick(st):
        """The pin's save. Deliberately ignores the name field.

        Star Citizen only shows a mouse cursor while F is held, so clicking the
        pin means holding F -- and the click moves focus here, which sends
        those held keystrokes straight into the name field. A quick save that
        read the field named a waypoint "fffffffff". The pin auto-names; the
        panel is where a name is chosen on purpose.
        """
        save_waypoint(st)
        refresh_list()

    def do_save_ask(st, at):
        """The pin's left-click: the place is taken now, then named and set in
        the New waypoint window by the click `at`, and saved only from there
        (main_window.ask_new_waypoint). Refused here, no window opens."""
        with st.lock:
            spot = waypoint_here(st)
        if spot is None:
            return
        import main_window      # loaded by now: open_main runs at start
        # The keyboard is taken here, in the click: the one moment this
        # program had the last input, which Windows requires. Asked for once
        # the window was built, F's repeats had given it back to the game
        # and it was refused (2026-12-13). In front, the program can then
        # pass it on to the window.
        set_no_activate(root, False)
        game, how = main_window.take_foreground(root)
        st.log(f"pin click: keyboard {how}")
        try:
            main_window.ask_new_waypoint(root, st, sys.modules[__name__],
                                         spot, at)
        finally:
            set_no_activate(root, True)
            main_window.give_foreground(game)
        refresh_list()

    editing = {"old": None}     # the id of the waypoint the field is editing

    def end_rename():
        name_row.pack_forget()
        kind_row.pack_forget()
        editing["old"] = None
        name_var.set("")
        listbox.focus_set()
        set_no_activate(root, True)

    # The trace the name field is naming, and its kind.
    naming = {"trace": None, "kind": None}

    def start_bname(name, kind):
        naming["trace"], naming["kind"] = name, kind
        bname_var.set("")
        bname_row.pack(fill="x", pady=(4, 0))
        survey_sec.fold(True)
        # Typing takes focus, as EDIT does; end_bname gives it back.
        set_no_activate(root, False)
        root.focus_force()
        bname_entry.focus_set()

    def end_bname():
        bname_row.pack_forget()
        naming["trace"] = None
        bname_var.set("")
        listbox.focus_set()
        set_no_activate(root, True)

    def do_bname(st):
        if naming["trace"] is not None:
            label_trace(st, naming["trace"], bname_var.get())
        end_bname()

    def sub_choices():
        """The SUB picker's choices: none, then the SUBs in use now."""
        menu = sub_menu["menu"]
        menu.delete(0, "end")
        for name in [NO_SUB] + subtypes.names():
            menu.add_command(label=name,
                             command=lambda n=name: sub_var.set(n))

    def do_start_rename(st):
        chosen = selected_id()
        sub_choices()
        with st.lock:
            if chosen is None:
                st.flash("select a waypoint first")
                return
            w = find_waypoint(st.waypoints, chosen) or {}
            sub_var.set(w.get("sub") or NO_SUB)
            qt_var.set(w.get("qt", default_qt(w.get("frame", "planet"))))
        editing["old"] = chosen
        name_var.set(w.get("name", ""))
        name_row.pack(fill="x", pady=(0, 2), before=btn_row)
        kind_row.pack(fill="x", pady=(0, 6), before=btn_row)
        # The only place anything is typed, so the only time the overlay
        # takes focus; end_rename gives the game its clicks back.
        set_no_activate(root, False)
        root.focus_force()
        name_entry.focus_set()
        name_entry.select_range(0, "end")
        name_entry.icursor("end")

    def do_rename(st):
        chosen, new = editing["old"], name_var.get().strip()
        with st.lock:
            if chosen is None:
                st.flash("select a waypoint first")
                return
            if not new:
                st.flash("type the new name first")
                return
            sub = "" if sub_var.get() == NO_SUB else sub_var.get()
            try:
                edit_waypoint(st.waypoints, chosen, new, sub, qt_var.get())
            except ValueError as exc:
                st.flash(str(exc))
                return
            save_json(WAYPOINT_FILE, st.waypoints)
            st.flash(f"saved {new}")
        end_rename()
        refresh_list()

    def do_delete(st):
        chosen = selected_id()
        with st.lock:
            if chosen is None:
                st.flash("select a waypoint first")
                return
            name = (find_waypoint(st.waypoints, chosen) or {}).get("name")
            try:
                delete_waypoint(st.waypoints, chosen)
            except ValueError as exc:
                st.flash(str(exc))
                return
            if st.target == chosen:
                st.target = None
            save_json(WAYPOINT_FILE, st.waypoints)
            st.flash(f"deleted {name}")
        refresh_list()

    def do_target(st):
        toggle_target(st, selected_id())

    view = {"report": False, "busy": False, "analysing": False}

    def do_label(st, value):
        label_place(st, value)
        refresh_report()

    def refresh_report():
        text = chr(10).join(body_report(state))
        if text == report_box.get("1.0", "end-1c"):
            return
        report_box.config(state="normal")
        report_box.delete("1.0", "end")
        report_box.insert("end", text)
        report_box.config(state="disabled")

    def show_report(open_section=True):
        """The report in the Location section, under the readout."""
        if open_section:
            loc_sec.fold(True)
        if not view["report"]:
            report_box.pack(fill="x", pady=(6, 0), after=fix_lbl)
            report_btn.config(text="HIDE")
            view["report"] = True
        refresh_report()

    def hide_report():
        if not view["report"]:
            return
        report_box.pack_forget()
        report_btn.config(text="REPORT")
        view["report"] = False

    def do_report(st):
        """REPORT / HIDE pressed: kept for the next start, with the
        sections. A report shown by the program is not kept."""
        hide_report() if view["report"] else show_report()
        save_setting(state, "hud_sections",
                     dict(state.cfg["hud_sections"], Report=view["report"]))

    def show_review():
        """A just-finished analysis: its report with where you are, and the
        Analysis section open for KEEP / DISCARD."""
        show_report()
        analysis_sec.fold(True)

    def do_keep(st):
        with st.lock:
            st.replaced = None

    def do_discard(st):
        discard_analysis(st)
        refresh_report()

    def do_analyse(st):
        """Start sampling the spin, or stop and keep what there is so far."""
        if st.analysis is None:
            start_analysis(st)
        else:
            finish_analysis(st, "stopped")
            show_review()

    def fire(label, fn):
        return lambda: on_hotkey(state, label, fn)()

    button(btn_row, "SAVE", fire("save", do_save_quick)).pack(side="left")
    # Wide enough for "UNTARGET" too, so swapping the label cannot resize it.
    target_btn = button(btn_row, "TARGET", fire("target", do_target), width=9)
    target_btn.pack(side="left", padx=(6, 0))
    button(btn_row, "EDIT", fire("rename", do_start_rename)).pack(
        side="left", padx=(6, 0))
    button(btn_row, "DELETE", fire("delete", do_delete),
           bg="#FF9B9B").pack(side="left", padx=(6, 0))
    # Each section's main button in its title row, while it is open.
    analyse_btn = button(analysis_sec.tools, "ANALYSE",
                         fire("analyse", do_analyse), width=8)
    analyse_btn.pack(side="right")
    report_btn = button(loc_sec.tools, "REPORT", fire("report", do_report),
                        width=7)
    report_btn.pack(side="right")
    # SURVEY asks which pattern to fly; END SURVEY just ends it.
    survey_menu = tk.Menu(root, tearoff=False, font=("Consolas", 10),
                          bg=FIELD, fg="#DCE6F0", activebackground="#1d4f3a")
    def fill_survey_menu():
        fill_menu(survey_menu, survey_menu_items(state), picked)

    def on_survey():
        if state.trace is not None:
            ended = state.trace
            fire("trace", stop_trace)()
            if to_name(state, ended):
                start_bname(ended["name"], ended["kind"])
            return
        if state.survey:
            fire("survey", stop_survey)()
            return
        fill_survey_menu()
        menu_opened()
        survey_menu.tk_popup(survey_btn.winfo_rootx(),
                             survey_btn.winfo_rooty()
                             + survey_btn.winfo_height())

    # Wide enough for "END BUILDING", so swapping the label cannot resize it.
    survey_btn = button(survey_sec.tools, "SURVEY", on_survey, width=12)
    survey_btn.pack(side="right")
    if state.cfg["hud_sections"].get("Report"):     # as it was left
        show_report(open_section=False)

    # --- collapse / expand --------------------------------------------------
    showing = {"panel": False}

    def expand():
        if showing["panel"]:
            return
        collapsed.pack_forget()
        panel.pack(fill="both", expand=True)
        showing["panel"] = True
        set_transparent(False)
        refresh_list()
        reposition()
        # No focus_force here: the panel is often left open while playing, and
        # taking focus would take it off the game. EDIT takes it when needed.
        listbox.focus_set()
        state.log("panel opened")

    def collapse():
        if not showing["panel"]:
            return
        panel.pack_forget()
        collapsed.pack()
        showing["panel"] = False
        # Anything typed by accident goes with it, and focus leaves the field
        # so a held key cannot keep filling it while the pin is all that shows.
        end_rename()
        end_bname()                 # the building stays, without a name
        set_transparent(True)
        reposition()
        state.log("panel closed")

    pin.bind("<ButtonPress-1>", lambda e: fire(
        "save", lambda st: do_save_ask(st, (e.x_root, e.y_root)))())
    pin.bind("<ButtonPress-3>", lambda e: expand())
    panel.bind("<ButtonPress-3>", lambda e: collapse())
    fix_lbl.bind("<ButtonPress-3>", lambda e: collapse())
    name_entry.bind("<Return>", lambda e: fire("rename", do_rename)())
    name_entry.bind("<Escape>", lambda e: end_rename())
    bname_entry.bind("<Return>", lambda e: fire("name trace", do_bname)())
    bname_entry.bind("<Escape>", lambda e: end_bname())

    # Dragging moves the window by its readout, not by the pin: the pin's left
    # button is the save, so a drag started there would save before it moved.
    drag = {"x": 0, "y": 0}
    fix_lbl.bind("<ButtonPress-1>", lambda e: drag.update(x=e.x, y=e.y))

    def on_drag(event):
        nx = root.winfo_x() + event.x - drag["x"]
        ny = root.winfo_y() + event.y - drag["y"]
        root.geometry(f"+{nx}+{ny}")
        w, h = root.winfo_width(), root.winfo_height()
        dragged["corner"] = (nx + w if "r" in anchor else nx,
                             ny + h if "b" in anchor else ny)

    fix_lbl.bind("<B1-Motion>", on_drag)

    # Every click is logged, so one that lands beside a button is
    # distinguishable from one that never reached the window at all.
    # A click in a combobox's drop-down list arrives as a path string, not a
    # widget, so there is no class to ask for.
    root.bind_all("<Button-1>", lambda e: state.log(
        f"click at ({e.x},{e.y}) on "
        f"{getattr(e.widget, 'winfo_class', lambda: e.widget)()}"), add="+")

    def refresh_list():
        """Rebuild the list, keeping the selection on the same waypoint.

        Distances move every second, so the rows are rewritten rather than
        patched; restoring the selection by id is what stops that rewrite
        from stealing it out from under an edit.
        """
        chosen = selected_id()
        top = listbox.yview()[0]      # delete() resets the scroll to the top
        groups = waypoint_groups(state)
        shown[:] = []
        listbox.delete(0, "end")
        if not groups:
            # An empty box looks identical to a fault, so say which it is.
            # Recorded as a heading, so it can never be selected and acted on.
            shown.append(("head", None))
            listbox.insert("end", "  no waypoints saved yet")
        for system, body, rows in groups:
            shown.append(("head", None))
            listbox.insert("end", f"{system} / {body}")
            listbox.itemconfig("end", foreground=DIM)
            for row in rows:
                shown.append(("row", row[0]))
                listbox.insert("end", "  " + format_row(*row[1:]))
        if chosen is not None:
            for i, (kind, wid) in enumerate(shown):
                if kind == "row" and wid == chosen:
                    listbox.selection_set(i)
                    break
        listbox.yview_moveto(top)

    ticks = {"n": 0}
    last_size = {"wh": None}

    def reposition_if_resized():
        """Re-anchor whenever the content changes the window's size.

        Tk grows a window right and down from its top-left, so a readout that
        gets one line longer walks the panel off the right of the screen
        unless the anchored corner is reapplied.
        """
        root.update_idletasks()
        wh = (root.winfo_reqwidth(), root.winfo_reqheight())
        if wh != last_size["wh"]:
            last_size["wh"] = wh
            reposition()

    def refresh():
        if poll_analysis(state) and showing["panel"]:
            show_review()           # it finished by itself: show what it found
        if cfg["monitor"] != screen["monitor"]:     # the HUD found elsewhere
            screen.update(monitor=cfg["monitor"],
                          box=monitor_box(cfg) or screen["box"])
            dragged["corner"] = None
            reposition()
        state_health = health(state)
        colour = STATUS_COLOURS[state_health]
        draw_pin(colour)
        fresh = time.time() - state.note_time < 4
        if showing["panel"]:
            fix_lbl.config(text=render_location(state, with_status=False),
                           fg=colour)
            busy = bool(state.survey) or state.trace is not None
            if busy != bool(survey_block.winfo_manager()):
                if busy:
                    survey_idle.pack_forget()
                    survey_block.pack(fill="x", before=bname_row
                                      if bname_row.winfo_manager() else None)
                else:
                    survey_block.pack_forget()
                    survey_idle.pack(fill="x")
            if busy and not view["busy"]:
                survey_sec.fold(True)       # one just started: show its way
            view["busy"] = busy
            if (state.trace is not None) != bool(cancel_row.winfo_manager()):
                if state.trace is not None:
                    cancel_row.pack(fill="x", pady=(2, 4))
                else:
                    cancel_row.pack_forget()
            *texts, directions = survey_parts(state)
            for lbl, text in zip(survey_lbls, texts):
                lbl.config(text=text, fg=colour, font=("Consolas", 11))
            if directions:
                survey_lbls[1].config(fg=directions,
                                      font=("Consolas", 11, "bold"))
            targeting = state.target is not None
            if targeting != bool(target_sec.frame.winfo_manager()):
                if targeting:
                    target_sec.frame.pack(fill="x", padx=10, pady=(6, 0),
                                          before=survey_sec.frame)
                else:
                    target_sec.frame.pack_forget()
            target_lbl.config(text=render_target(state), fg=colour)
            draw_compass(target_turn(state))
            chosen = selected_id()
            with state.lock:
                targeted = chosen is not None and chosen == state.target
            target_btn.config(text="UNTARGET" if targeted else "TARGET")
            analysing = analysis_progress(state)
            with state.lock:
                key, rec = current_place(state)
                review = state.replaced is not None
                had, rec = rec is not None, dict(rec or {})
            if analysing:
                place = f"{analysing}{chr(10)}{ANALYSIS_ADVICE}"
            elif key is None:
                place = "no fix - nothing to analyse"
            else:
                place = f"{key}: {'analysed' if had else 'not analysed yet'}"
            analysis_lbl.config(text=place, fg=colour)
            label_var.set(rec.get("label") or NO_LABEL)
            station_var.set((rec.get("station") or {}).get("name")
                            or NO_STATION)
            space = rec.get("scope") == "space"
            if space != bool(station_row.winfo_manager()):
                if space:
                    station_row.pack(fill="x", pady=(4, 0), after=label_row)
                else:
                    station_row.pack_forget()
            if review != bool(review_row.winfo_manager()):
                if review:
                    review_row.pack(fill="x", pady=(4, 0))
                else:
                    review_row.pack_forget()
            if (analysing or review) and not view["analysing"]:
                analysis_sec.fold(True)     # a run began, or a result waits
            view["analysing"] = bool(analysing or review)
            analyse_btn.config(text="STOP" if analysing else "ANALYSE")
            tracing = state.trace       # once: END can clear it meanwhile
            survey_btn.config(
                text=end_label(tracing["kind"]) if tracing is not None
                else "END SURVEY" if state.survey else "SURVEY")
            # Toast: what a save or an edit just reported replaces the health
            # line until it fades.
            toast = f">> {state.note}" if fresh else ""
            health_lbl.config(text=toast or render_status(state), fg=colour)
            ticks["n"] += 1
            if ticks["n"] % 4 == 0:          # once a second, not every frame
                refresh_list()
                if view["report"]:
                    refresh_report()
        else:
            # Collapsed, this note is the only feedback a click produces.
            analysing = analysis_progress(state)
            note.config(text=analysing or (state.note if fresh else ""),
                        fg=colour if (fresh or analysing) else DIM)
        save_heightmap(state)
        save_traces(state)
        reposition_if_resized()
        if hud["on"]:               # hidden on purpose: keep_on_top shows it
            keep_on_top(root)
        root.after(250, refresh)

    hud = {"on": True}

    def set_hud(on):
        """Show or hide the overlay; the main window's HUD switch."""
        hud["on"] = on
        if on:
            root.deiconify()
        else:
            root.withdraw()
        state.log(f"HUD {'on' if on else 'off'}")

    collapsed.pack()
    set_transparent(True)
    set_no_activate(root, True)
    reposition()
    refresh()
    import main_window
    # The module itself is handed over, not imported there: a second import of
    # this file would carry its own file paths and its own copy of the data.
    main_window.open_main(root, state, sys.modules[__name__], set_hud)
    root.mainloop()


# ----------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------


def data_files():
    """Every file of yours. Backup, restore, wipe and the first-start import
    all go by this list."""
    return [CONFIG_FILE, WAYPOINT_FILE, BODIES_FILE, STATIONS_FILE,
            HEIGHTMAP_FILE, SURVEY_FILE, TRACES_FILE, SUBTYPES_FILE,
            MAPS_FILE, DISCORD_ID_FILE]


def data_names():
    return [path.name for path in data_files()]


def pending_dir():
    """Where a restore or wipe waits for the next start (see databackup)."""
    return CONFIG_FILE.parent / "restore-pending"


def back_up_all(state, dest):
    """Everything in one zip at `dest`, with what is still only in memory
    written out first."""
    save_heightmap(state, force=True)
    save_traces(state, force=True)
    databackup.create(dest, data_files(), BACKUP_DIR, updater.VERSION)


def request_restore(state, path):
    """Check the backup at `path` and restore it at the restart that follows
    closing. Raises databackup.BackupError or OSError, changing nothing."""
    databackup.stage_restore(path, pending_dir(), data_names())
    state.restart = True


def request_wipe(state):
    """Wipe all data at the restart that follows closing."""
    databackup.stage_wipe(pending_dir())
    state.restart = True


def apply_pending_data():
    """Do any restore or wipe that is waiting, before any data is loaded.
    Returns ("restored" / "wiped" / None, what to tell the user or None)."""
    extras = [CONFIG_FILE.parent / n
              for n in ("calib_raw.png", "calib_processed.png")]
    extras.append(DISCORD_FILE)
    try:
        outcome = databackup.apply_pending(data_files(), BACKUP_DIR,
                                           pending_dir(), extras,
                                           updater.VERSION,
                                           keep=[DISCORD_ID_FILE])
    except (OSError, databackup.BackupError) as exc:
        again = (" It will be tried again the next time SC Locator starts: "
                 "close it now." if pending_dir().exists() else "")
        return None, f"The restore or wipe did not finish: {exc}.{again}"
    if outcome == "restored":
        return outcome, ("Your backup has been restored. The data you had "
                         "before it is in bak\\before-restore-*.zip, which "
                         "Restore can also read.")
    if outcome == "wiped":
        return outcome, "All data has been wiped. SC Locator is as new."
    return None, None


def restart_program():
    """Start this program again, as it was started. The lock is let go first
    or the new copy would find this one still running."""
    global _instance_claim
    if _instance_claim:
        ctypes.windll.kernel32.CloseHandle(_instance_claim)
        _instance_claim = None
    start = [sys.executable] if FROZEN else [sys.executable, sys.argv[0]]
    subprocess.Popen(start + sys.argv[1:])


def copy_old_data(folder):
    """Copy the data files an earlier version kept in `folder`, and their
    backups, into the data folder. Returns how many data files came over.
    Copied, not moved, and nothing already here is overwritten: the old
    folder stays as it was whatever happens here."""
    folder = Path(folder)
    copied = 0
    for path in data_files():
        old = folder / path.name
        if old.is_file() and not path.exists():
            shutil.copy2(old, path)
            copied += 1
    for old in (folder / BACKUP_DIR.name).glob("*.bak"):
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        if not (BACKUP_DIR / old.name).exists():
            shutil.copy2(old, BACKUP_DIR / old.name)
    return copied


def offer_old_data():
    """First start of an installed copy: bring over what an earlier version
    kept beside its .exe? Asked before anything is loaded, as the data in
    memory is written back over the files on closing."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()                     # placed before it is seen
    root.title("SC Locator")
    try:
        root.iconbitmap(str(ICON_FILE))
    except tk.TclError:
        pass
    text = tk.StringVar(value=(
        "Have you used an earlier version of SC Locator?\n\n"
        "Choose the folder its sc-locator.exe is in to bring over your "
        "waypoints, settings and maps. That folder is left as it is."))
    tk.Label(root, textvariable=text, justify="left", wraplength=420,
             padx=14, pady=12).pack()

    def choose():
        folder = filedialog.askdirectory(parent=root,
                                         title="The earlier version's folder")
        if not folder:
            return
        try:
            copied = copy_old_data(folder)
        except OSError as exc:
            text.set(f"Could not copy from that folder:\n{exc}")
            return
        if copied:
            root.destroy()
        else:
            text.set("No SC Locator data in that folder. Choose another, or "
                     "start fresh.")

    row = tk.Frame(root)
    row.pack(anchor="e", padx=14, pady=(0, 12))
    tk.Button(row, text="Choose folder...", command=choose).pack(side="left")
    tk.Button(row, text="Start fresh", command=root.destroy).pack(
        side="left", padx=(6, 0))
    root.update_idletasks()
    x, y = root.winfo_pointerxy()
    x = min(x + 12, root.winfo_screenwidth() - root.winfo_reqwidth() - 20)
    y = min(y + 12, root.winfo_screenheight() - root.winfo_reqheight() - 80)
    root.geometry(f"+{max(0, x)}+{max(0, y)}")
    root.deiconify()
    root.mainloop()


def keep_settings(cfg, values):
    """Settings changed before the program's state exists: into `cfg` and
    the config file, leaving the file's other keys as they are."""
    cfg.update(values)
    saved = load_json(CONFIG_FILE, {})
    saved.update(values)
    save_json(CONFIG_FILE, saved)


def first_setup(cfg):
    """First start: how to show the HUD text, and a search for it, before
    the program opens. Calibrate (when found) or Skip mark it done; closing
    the window leaves it for the next start."""
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()                     # placed before it is seen
    root.title("SC Locator - first start")
    try:
        root.iconbitmap(str(ICON_FILE))
    except tk.TclError:
        pass
    tk.Label(root, justify="left", wraplength=480, padx=14, pady=12, text=(
        "SC Locator reads the game's debug text off your screen. Show it "
        "where SC Locator can find it:\n\n"
        "1. Start Star Citizen and set it to Borderless Window in its "
        "graphics settings.\n"
        "2. In the game, press ~ and type r_DisplayInfo 2. Text appears at "
        "the top right. The session QR code (r_DisplaySessionInfo, mostly "
        "on PTU) may be on or off: both work.\n"
        "3. Look at a dark area, so the text stands out.\n"
        f"4. Press Calibrate, then switch to the game. SC Locator keeps "
        f"looking for {FIND_SECONDS} s.")).pack(anchor="w")
    status = tk.Label(root, justify="left", wraplength=480, padx=14)
    status.pack(anchor="w")
    row = tk.Frame(root)
    row.pack(anchor="e", padx=14, pady=12)
    go = tk.Button(row, text="Calibrate", width=10)
    go.pack(side="left")
    skip = tk.Button(row, text="Skip", width=10)
    skip.pack(side="left", padx=(6, 0))

    def finish(text):
        go.pack_forget()
        skip.config(text="OK", state="normal", command=root.destroy)
        status.config(text=text)

    def skipped():
        keep_settings(cfg, {"setup_done": True})
        finish("You can do this later in Settings > Other > Find HUD text.")

    def calibrate():
        found = {"step": "starting"}

        def run():
            try:
                with open_capture() as sct:
                    found["result"] = find_hud(
                        sct, dict(cfg),
                        progress=lambda t: found.update(step=t))
            except Exception as exc:        # shown, not lost on a thread
                found["result"] = {"why": f"The search failed: {exc}"}

        def watch():
            if "result" not in found:
                status.config(text="Switch to the game now. Looking: "
                                   f"{found['step']}...")
                root.after(250, watch)
                return
            res = found["result"]
            if "why" in res:
                go.config(text="Try again", state="normal")
                skip.config(state="normal")
                status.config(text=f"Not found. {res['why']}")
                return
            keep_settings(cfg, {"monitor": res["monitor"],
                                "region": res["region"], "setup_done": True})
            finish(f"Found on screen {res['monitor']}. A read there gave: "
                   f"{res['read']}")

        go.config(state="disabled")
        skip.config(state="disabled")
        threading.Thread(target=run, daemon=True).start()
        root.after(250, watch)

    go.config(command=calibrate)
    skip.config(command=skipped)
    root.update_idletasks()
    x, y = root.winfo_pointerxy()
    x = min(x + 12, root.winfo_screenwidth() - root.winfo_reqwidth() - 20)
    y = min(y + 12, root.winfo_screenheight() - root.winfo_reqheight() - 80)
    root.geometry(f"+{max(0, x)}+{max(0, y)}")
    root.deiconify()
    root.focus_force()
    root.mainloop()


def tell_already_running():
    """A second start: say so in a small window by the pointer, as there is
    no console to say it in. Two overlays draw in the same corner, so the
    readout ghosts."""
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()                     # placed before it is seen
    root.title("SC Locator")
    try:
        root.iconbitmap(str(ICON_FILE))
    except tk.TclError:
        pass
    tk.Label(root, justify="left", wraplength=380, padx=14, pady=12,
             text="SC Locator is already running. Look for it in the "
                  "taskbar, or end sc-locator.exe in Task Manager if it "
                  "cannot be found.").pack()
    tk.Button(root, text="OK", width=8, command=root.destroy).pack(
        anchor="e", padx=14, pady=(0, 12))
    root.bind("<Return>", lambda e: root.destroy())
    root.bind("<Escape>", lambda e: root.destroy())
    root.update_idletasks()
    x, y = root.winfo_pointerxy()
    x = min(x + 12, root.winfo_screenwidth() - root.winfo_reqwidth() - 20)
    y = min(y + 12, root.winfo_screenheight() - root.winfo_reqheight() - 80)
    root.geometry(f"+{max(0, x)}+{max(0, y)}")
    root.deiconify()
    root.focus_force()
    root.mainloop()


def log_errors(state):
    """Errors, into the log as well: the installed program has no console,
    so they would otherwise be lost. Nothing is logged while the log is
    off. Run from Python, they still show in its console too."""
    import tkinter

    def write(kind, exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb)).rstrip()
        state.log(f"{kind}: {text}")
        print(text, file=sys.stderr)

    sys.excepthook = lambda t, e, tb: write("error", t, e, tb)
    threading.excepthook = lambda a: write(
        f"error in thread {a.thread.name if a.thread else '?'}",
        a.exc_type, a.exc_value, a.exc_traceback)
    tkinter.Tk.report_callback_exception = (
        lambda self, t, e, tb: write("error in a window", t, e, tb))


def set_log(state, on):
    """Switch the diagnostic log on or off, at once."""
    state.log = make_logger(LOG_FILE if on else None)


def run_program():
    # The .exe is built without a console: Python leaves these as None, and
    # anything writing to them would fail.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if not claim_single_instance():
        tell_already_running()
        return
    outcome, notice = apply_pending_data()
    if (FROZEN and outcome != "wiped"
            and not CONFIG_FILE.exists() and not WAYPOINT_FILE.exists()):
        offer_old_data()
    cfg = load_config()
    if not cfg["setup_done"]:
        first_setup(cfg)
    state = State(cfg, load_waypoints())
    state.startup_notice = notice
    load_subtypes(state.waypoints)
    state.bodies = load_bodies()
    state.heightmap = load_heightmap()
    state.traces = load_traces()
    state.maps = load_maps()
    state.survey_saved = load_json(SURVEY_FILE, None)
    set_log(state, cfg["log"])
    log_errors(state)
    stop = threading.Event()
    threading.Thread(target=ocr_worker, args=(state, cfg, stop), daemon=True).start()
    threading.Thread(target=watch_reader, args=(state, stop), daemon=True).start()
    threading.Thread(target=load_stations, args=(state,), daemon=True).start()

    try:
        run_overlay(state, cfg)
    finally:
        stop.set()
        save_heightmap(state, force=True)
        save_traces(state, force=True)
    if state.restart:
        restart_program()


def describe_height(w):
    """How high this waypoint is, in terms a player can use.

    Height over the reference sphere is not one: a hangar standing on the
    ground at microTech reads 1,771 m. Where the terrain height was recorded,
    report the ground's own elevation and how far above it the waypoint sits.

    Height above the surface is reported plainly and not flagged. Stations in
    low orbit, asteroid bases and other structures are ordinary places to mark
    -- Port Thresler sits 124 km up -- so a large altitude says what kind of
    place it is, not that the reading went wrong.

    Waypoints saved before the terrain values were stored fall back to the old
    figure, labelled so it is not mistaken for a height above ground.
    """
    if w.get("frame") == "system":
        return "deep space"
    if "elev" not in w:
        _, _, r = to_latlon(w["x"], w["y"], w["z"])
        # Through fmt_dist like every other distance here: these run to Gm
        # once a waypoint is out at a Lagrange station, and 61,910,589 m is
        # not a figure anyone reads.
        # Under 10 km it stays in metres: ground waypoints sit here, and 1.77
        # km throws away the resolution that 1,771 m had.
        over = r - w.get("radius", 1e6)
        shown = f"{over:,.0f} m" if abs(over) < 10_000 else fmt_dist(over)
        return f"sphere {shown:>11}"
    agl = w.get("agl") or 0.0
    if agl < 25.0:
        return f"ground {w['elev']:>9,.0f} m  on the surface"
    return f"ground {w['elev']:>9,.0f} m  {fmt_dist(agl):>10} up"


if __name__ == "__main__":
    run_program()
