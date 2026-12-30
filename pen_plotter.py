#!/usr/bin/env python3
"""
pen_plotter.py: turns an Ender 3 fitted with a pen into a plotter. It opens G-code
made with Gcodetools (Inkscape) or images, places them on the sheet, and draws them
over USB or writes a file for the SD card.

Setup (once):
    pip install tkinterdnd2 pyserial pillow
(all are optional: tkinterdnd2 is for drag and drop, pyserial is for
controlling the printer over USB from the Printer tab, pillow is for turning
images into drawings)

Run:
    python pen_plotter.py

The user defines the sheet in the Printer tab: with the pen on the paper, one
click at each of two corners sets the corner and Z = 0. Sheets are saved under a
name and chosen from a list before drawing. Nothing moves unless a button is clicked.
A converted file (SD card) homes X and Y; Z = 0 must be set before (G92 Z0).

Open a file, place the drawing in the preview (drag, mouse wheel, position
buttons), then click Convert to get a file for the SD card, or go to the
Printer tab to draw it directly over USB. What you see is what will be drawn.

Settings are saved automatically in the .nettoyer_gui.json file in your user
folder. Its keys are in French because the first version of the tool was.
"""
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    DND_OK = True
except ImportError:
    DND_OK = False

try:
    import serial
    from serial.tools import list_ports
    SERIAL_OK = True
except ImportError:
    SERIAL_OK = False

try:
    from PIL import Image, ImageFilter, ImageGrab, ImageOps, ImageTk
    IMAGE_OK = True
except ImportError:
    IMAGE_OK = False
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff")

CONFIG_FILE = Path.home() / ".nettoyer_gui.json"

DEFAULTS = {
    "dossier_sortie": "",          # empty = same folder as the source file
    "plateau_x": 235.0,            # bed size: display and limits of manual moves
    "plateau_y": 235.0,
    "coin_bg_x": None,             # bottom-left corner (None = not measured)
    "coin_bg_y": None,
    "coin_hd_x": None,             # top-right corner
    "coin_hd_y": None,
    "z_fin_course": 0.0,           # Z of the endstop when the paper is Z = 0 (<= 0)
    "feuilles": [],                # saved sheets: a name and the five values above
    "feuille": "",                 # name of the chosen one, copied in the values above
    "reduire": False,              # shrink drawings that are too large
    "z_leve": 1.5,
    "z_contour": 1.5,              # pen height during the outline test
    "vitesse_z": 600.0,
    "vitesse_dessin": 3000.0,
    "vitesse_deplacement": 8000.0,
    "acceleration": 1000.0,        # 0 = send nothing
    "jerk": 10.0,                  # 0 = send nothing
    "tolerance": 0.05,
    "fusion_mm": 0.5,              # 0 = disabled
}

# (key, label, hint, smallest value allowed)
FIELDS = [
    ("plateau_x", "Bed width X (mm)", "Ender 3: 235. Also limits the moves", 10),
    ("plateau_y", "Bed depth Y (mm)", "Ender 3: 235. Also limits the moves", 10),
    ("z_leve", "Pen up height (mm)", "1.5 recommended, 2 to 2.5 if the paper is wavy", 0.1),
    ("z_contour", "Pen height, outline test (mm)", "0 = the pen touches the paper", 0),
    ("vitesse_z", "Z speed (mm/min)", "Limited by Marlin anyway", 1),
    ("vitesse_dessin", "Drawing speed (mm/min)", "Lower it if the line gets faint", 1),
    ("vitesse_deplacement", "Travel speed (mm/min)", "Lower it if the printer skips steps", 1),
    ("acceleration", "Acceleration (mm/s²)", "0 = send nothing. Stock: about 500", 0),
    ("jerk", "Jerk (mm/s)", "0 = send nothing. Stock: about 8", 0),
    ("tolerance", "Curve smoothness (mm)", "Larger = shorter file", 0.001),
    ("fusion_mm", "Join nearby paths (mm)", "0 = disabled", 0),
]

# Speed levels: name, then drawing speed, travel speed, acceleration, jerk
SPEED_KEYS = ("vitesse_dessin", "vitesse_deplacement", "acceleration", "jerk")
SPEEDS = [
    ("Slow", 900, 3000, 300, 5),
    ("Gentle", 1800, 5000, 500, 8),
    ("Normal", 3000, 8000, 1000, 10),
    ("Fast", 6000, 12000, 2000, 12),
    ("Very fast", 10000, 18000, 3000, 15),
    ("Insane", 18000, 24000, 5000, 20),
]

# (prefix of the setting keys, label)
CORNERS = [
    ("coin_bg", "Bottom-left corner"),
    ("coin_hd", "Top-right corner"),
]
CORNER_KEYS = [p + s for p, _ in CORNERS for s in ("_x", "_y")]
SHEET_KEYS = CORNER_KEYS + ["z_fin_course"]


# ------------------------------------------------------------------
# Drawing area
# ------------------------------------------------------------------
def parse_corner(text):
    """Read X and Y from an M114 reply such as
    'X:25.00 Y:20.00 Z:0.00 E:0.00 Count X:2000 Y:1600 Z:0'.
    The first match is used, so the 'Count' step values are ignored."""
    m = re.search(r"X:\s*(-?\d+(?:\.\d+)?)\s*Y:\s*(-?\d+(?:\.\d+)?)", text, re.I)
    if not m:
        raise ValueError("paste the M114 reply, for example: X:25.00 Y:20.00 Z:0.00")
    return float(m.group(1)), float(m.group(2))


def area_is_set(c):
    return all(c.get(k) is not None for k in CORNER_KEYS)


def usable_area(c):
    """Return the sheet as (x_min, y_min, x_max, y_max)."""
    if not area_is_set(c):
        raise ValueError("No sheet: create or choose one in the Printer tab.")
    x0, y0, x1, y1 = (c[k] for k in CORNER_KEYS)
    if x1 - x0 < 1 or y1 - y0 < 1:
        raise ValueError("Invalid sheet: the top-right corner must be to the right of and above "
                         "the bottom-left corner.")
    return x0, y0, x1, y1


def display_area(c):
    """Area used by the preview: (area, True if it is the measured one)."""
    try:
        return usable_area(c), True
    except ValueError:
        return (0.0, 0.0, c["plateau_x"], c["plateau_y"]), False


# ------------------------------------------------------------------
# Reading the G-code
# ------------------------------------------------------------------
# A lowercase 'e' is an exponent (1e-05); an uppercase E is the extruder axis.
WORD = re.compile(r"([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)")


def parse_line(line):
    """Return (codes, args, understood), e.g. (['G1'], {'X': 10.0}, True)."""
    line = re.sub(r"\(.*?\)", "", line).split(";")[0].strip()
    if not line or line.startswith("%"):
        return [], {}, True
    codes, args = [], {}
    for letter, number in WORD.findall(line):
        letter = letter.upper()
        if letter in "GM":
            codes.append("%s%g" % (letter, float(number)))
        else:
            args[letter] = float(number)
    understood = not WORD.sub("", line).strip() or line[0] in "Mm"
    return codes, args, understood


def arc(x0, y0, x1, y1, i, j, clockwise, tol):
    cx, cy = x0 + i, y0 + j
    r0 = math.hypot(x0 - cx, y0 - cy)
    r1 = math.hypot(x1 - cx, y1 - cy)
    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    if clockwise:
        while a1 >= a0:
            a1 -= 2 * math.pi
    else:
        while a1 <= a0:
            a1 += 2 * math.pi
    r = max(r0, r1, 0.1)
    step = 2 * math.acos(max(0.0, 1 - tol / r))
    n = max(2, math.ceil(abs(a1 - a0) / max(step, 1e-6)))
    pts = []
    for k in range(1, n + 1):
        t = k / n
        a = a0 + (a1 - a0) * t
        rr = r0 + (r1 - r0) * t
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    pts[-1] = (x1, y1)
    return pts


def extract_paths(text, tol):
    """Return (paths, warnings). Refuses files it would draw wrongly."""
    x = y = 0.0
    pen_down = False
    path = []
    paths = []
    motion = None       # last G0-G3, reused by lines holding only coordinates
    skipped = []
    for number, line in enumerate(text.splitlines(), 1):
        codes, a, understood = parse_line(line)
        if not understood:
            skipped.append(number)
        if "G20" in codes:
            raise ValueError("Line %d: the file is in inches (G20). Set Gcodetools to "
                             "millimetres." % number)
        if "G91" in codes:
            raise ValueError("Line %d: relative coordinates (G91) are not supported." % number)
        moves = [k for k in codes if k in ("G0", "G1", "G2", "G3")]
        if moves:
            motion = moves[-1]
        elif codes:
            continue    # another command (G21, G28, G92, M3...)
        if motion is None or not any(k in a for k in "XYZ"):
            continue

        nx, ny = a.get("X", x), a.get("Y", y)
        before = pen_down
        after = (a["Z"] <= 0) if "Z" in a else before
        if after and not before:
            path = [(x, y)]
        if after and motion in ("G2", "G3"):
            if "I" not in a and "J" not in a:
                raise ValueError("Line %d: arc without I/J (radius format) is not supported." % number)
            path += arc(x, y, nx, ny, a.get("I", 0), a.get("J", 0),
                        motion == "G2", tol)
        elif after and ("X" in a or "Y" in a):
            path.append((nx, ny))
        if before and not after:
            if len(path) > 1:
                paths.append(path)
            path = []
        pen_down = after
        x, y = nx, ny
    if pen_down and len(path) > 1:
        paths.append(path)

    warnings = []
    if skipped:
        shown = ", ".join(map(str, skipped[:5])) + ("..." if len(skipped) > 5 else "")
        warnings.append("%d line(s) not understood (line %s): check the preview."
                        % (len(skipped), shown))
    return paths, warnings


# ------------------------------------------------------------------
# Path order
# ------------------------------------------------------------------
def order_paths(paths):
    """Nearest neighbour order. End points are sorted into a grid so that only
    the cells around the pen are searched."""
    n = len(paths)
    if n < 2:
        return [list(t) for t in paths]
    ends = [(t[0], t[-1]) for t in paths]
    xs = [p[0] for e in ends for p in e]
    ys = [p[1] for e in ends for p in e]
    size = max(max(xs) - min(xs), max(ys) - min(ys), 1e-6) / math.sqrt(n)

    def cell(p):
        return math.floor(p[0] / size), math.floor(p[1] / size)

    grid = {}
    for i, e in enumerate(ends):
        for rev in (False, True):
            grid.setdefault(cell(e[rev]), []).append((i, rev))
    remaining = set(range(n))

    def dist(i, rev, pos):
        p = ends[i][rev]
        return (p[0] - pos[0]) ** 2 + (p[1] - pos[1]) ** 2

    def nearest(pos):
        gx, gy = cell(pos)
        best = None
        visited = ring = 0
        while visited <= len(remaining) + 9:
            if ring == 0:
                cells = [(gx, gy)]
            else:
                span = range(-ring, ring + 1)
                cells = [(gx + d, gy + s) for d in span for s in (-ring, ring)]
                cells += [(gx + s, gy + d) for d in span[1:-1] for s in (-ring, ring)]
            visited += len(cells)
            for k in cells:
                for i, rev in grid.get(k, ()):
                    cand = (dist(i, rev, pos), i, rev)
                    if best is None or cand < best:
                        best = cand
            # everything closer than ring * size has now been seen
            if best is not None and best[0] <= (ring * size) ** 2:
                return best
            ring += 1
        # nearly empty surroundings: a plain scan is cheaper
        return min((dist(i, rev, pos), i, rev)
                   for i in remaining for rev in (False, True))

    result = []
    pos = paths[0][0]
    while remaining:
        _, i, rev = nearest(pos)
        remaining.remove(i)
        for r in (False, True):
            grid[cell(ends[i][r])].remove((i, r))
        t = list(reversed(paths[i])) if rev else list(paths[i])
        result.append(t)
        pos = t[-1]
    return result


def merge_paths(paths, threshold):
    if threshold <= 0:
        return paths
    res = [list(paths[0])]
    for t in paths[1:]:
        end = res[-1][-1]
        if math.hypot(t[0][0] - end[0], t[0][1] - end[1]) <= threshold:
            res[-1].extend(t)
        else:
            res.append(list(t))
    return res


def lengths(paths):
    drawn = sum(math.hypot(b[0] - a[0], b[1] - a[1])
                for t in paths for a, b in zip(t, t[1:]))
    travel = sum(math.hypot(paths[k + 1][0][0] - paths[k][-1][0],
                            paths[k + 1][0][1] - paths[k][-1][1])
                 for k in range(len(paths) - 1))
    return drawn, travel


def estimate(drawn, travel, count, c):
    """Minimum time in seconds (acceleration is not counted)."""
    return 60 * (drawn / c["vitesse_dessin"] + travel / c["vitesse_deplacement"]
                 + count * 2 * c["z_leve"] / c["vitesse_z"])


def format_time(secs):
    return "%d min %02d s" % divmod(round(secs), 60)


# ------------------------------------------------------------------
# Drawing and placement
# ------------------------------------------------------------------
@dataclass
class Placement:
    x: float = 0.0          # centre of the drawing, machine coordinates
    y: float = 0.0
    scale: float = 1.0
    quarter: int = 0        # quarter turns, counter-clockwise
    anchor: tuple = (0, 0)  # (-1/0/1, -1/0/1), None = placed by hand
    auto: bool = True       # not touched by the user yet


@dataclass
class Drawing:
    source: str
    text: str
    paths: list
    count_before: int
    warnings: list
    cx: float
    cy: float
    width: float
    height: float
    drawn: float
    travel: float
    place: Placement = field(default_factory=Placement)


def prepare_paths(text, c, scale=1.0):
    """Extract, order and merge. The settings are in final millimetres, so
    they are divided by the scale the drawing will get."""
    paths, warnings = extract_paths(text, c["tolerance"] / scale)
    if not paths:
        raise ValueError(
            "No path found: the Gcodetools file is empty.\nCheck the depth (-1) of the "
            "orientation points and the selection of your paths in Inkscape.")
    merged = merge_paths(order_paths(paths), c["fusion_mm"] / scale)
    return merged, len(paths), warnings


def load_drawing(path, c):
    with open(path, encoding="utf-8", errors="ignore") as f:
        return make_drawing(path, f.read(), c)


def make_drawing(path, text, c):
    paths, before, warnings = prepare_paths(text, c)
    xs = [p[0] for t in paths for p in t]
    ys = [p[1] for t in paths for p in t]
    drawn, travel = lengths(paths)
    return Drawing(path, text, paths, before, warnings,
                   (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2,
                   max(xs) - min(xs), max(ys) - min(ys), drawn, travel)


def placed_size(d, pl):
    w, h = d.width * pl.scale, d.height * pl.scale
    return (h, w) if pl.quarter % 2 else (w, h)


def fill_scale(d, quarter, area):
    """Largest scale at which the drawing still fits the area."""
    w, h = placed_size(d, Placement(quarter=quarter))
    return min((area[2] - area[0]) / max(w, 1e-6),
               (area[3] - area[1]) / max(h, 1e-6))


def apply_anchor(d, pl, area):
    if pl.anchor is None:
        return
    w, h = placed_size(d, pl)
    ax, ay = pl.anchor
    pl.x = (area[0] + area[2]) / 2 + ax * (area[2] - area[0] - w) / 2
    pl.y = (area[1] + area[3]) / 2 + ay * (area[3] - area[1] - h) / 2


def auto_place(d, area, shrink):
    """Centre the drawing. If it is too large: turn it if that is enough,
    otherwise shrink it if allowed."""
    pl = Placement()
    normal, turned = fill_scale(d, 0, area), fill_scale(d, 1, area)
    if normal < 0.99999:
        if turned >= 1:
            pl.quarter = 1
        elif shrink:
            pl.quarter = 1 if turned > normal else 0
            pl.scale = max(normal, turned)
    apply_anchor(d, pl, area)
    return pl


def is_inside(d, pl, area, eps=0.01):
    w, h = placed_size(d, pl)
    return (pl.x - w / 2 >= area[0] - eps and pl.x + w / 2 <= area[2] + eps
            and pl.y - h / 2 >= area[1] - eps and pl.y + h / 2 <= area[3] + eps)


def transform(paths, d, pl):
    q = pl.quarter % 4
    c, s = ((1, 0), (0, 1), (-1, 0), (0, -1))[q]
    c, s = c * pl.scale, s * pl.scale
    return [[(pl.x + (x - d.cx) * c - (y - d.cy) * s,
              pl.y + (x - d.cx) * s + (y - d.cy) * c) for x, y in t]
            for t in paths]


# ------------------------------------------------------------------
# Writing the G-code
# ------------------------------------------------------------------
def motion_limits(c):
    """Commands that set the acceleration and the jerk."""
    out = []
    if c["acceleration"] > 0:
        a = int(c["acceleration"])
        out.append("M201 X%d Y%d" % (a, a))  # firmware limit, often 500 by default
        out.append("M204 P%d T%d" % (a, a))
    if c["jerk"] > 0:
        out.append("M205 X%g Y%g" % (c["jerk"], c["jerk"]))
    return out


def gcode_start(c, home):
    fz = int(c["vitesse_z"])
    out = ["G21", "G90"] + motion_limits(c)
    out.append("G0 Z%.3f F%d" % (c["z_leve"], fz))
    if home:
        out.append("G28 X Y")   # Z is never homed: the user sets Z = 0
        out.append("G0 Z%.3f F%d" % (c["z_leve"], fz))
    return out


def build_gcode(paths, c, home=True):
    """Build the output from paths already placed in machine coordinates."""
    area = usable_area(c)
    fz, fd, ft = int(c["vitesse_z"]), int(c["vitesse_dessin"]), int(c["vitesse_deplacement"])

    def xy(p):  # never leave the area, even by a rounding error
        return "X%.3f Y%.3f" % (min(max(p[0], area[0]), area[2]),
                                min(max(p[1], area[1]), area[3]))

    out = gcode_start(c, home)
    for t in paths:
        out.append("G0 %s F%d" % (xy(t[0]), ft))
        out.append("G1 Z0.000 F%d" % fz)
        out.append("G1 F%d" % fd)
        out.extend("G1 " + xy(p) for p in t[1:])
        out.append("G0 Z%.3f F%d" % (c["z_leve"], fz))
    return "\n".join(out) + "\n"


def build_outline(d, pl, c, home=True):
    """Pen up trip around the drawing, to check where it falls on the paper."""
    area = usable_area(c)
    w, h = placed_size(d, pl)
    x0, x1 = max(pl.x - w / 2, area[0]), min(pl.x + w / 2, area[2])
    y0, y1 = max(pl.y - h / 2, area[1]), min(pl.y + h / 2, area[3])
    out = gcode_start(c, home)
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
        out.append("G0 X%.3f Y%.3f F%d" % (x, y, int(c["vitesse_dessin"])))
        out.append("G4 P400")  # short stop on each corner
    return "\n".join(out) + "\n"


def make_gcode(d, pl, c, outline=False, home=True):
    """Return (gcode, file_suffix, list_of_messages)."""
    area = usable_area(c)
    w, h = placed_size(d, pl)
    if not is_inside(d, pl, area):
        aw, ah = area[2] - area[0], area[3] - area[1]
        if w > aw + 0.01 or h > ah + 0.01:
            raise ValueError("Drawing too large: %.1f x %.1f mm for a sheet of %.1f x %.1f mm. "
                             "Use 'Fill sheet' or reduce its size." % (w, h, aw, ah))
        raise ValueError("The drawing sticks out of the sheet. Move it back inside.")
    if outline:
        result, suffix = build_outline(d, pl, dict(c, z_leve=c["z_contour"]), home), "_outline.gcode"
        msgs = ["The pen goes around the drawing (%.1f x %.1f mm), %g mm above the paper."
                % (w, h, c["z_contour"])]
    else:
        paths, before, _ = prepare_paths(d.text, c, pl.scale)
        paths = transform(paths, d, pl)
        result, suffix = build_gcode(paths, c, home), "_ready.gcode"
        msgs = ["%d paths (%d before merging), drawing of %.1f x %.1f mm at %.0f %%"
                % (len(paths), before, w, h, pl.scale * 100),
                "Estimated time: about %s (minimum)"
                % format_time(estimate(*lengths(paths), len(paths), c))]
    return result, suffix, msgs


def convert_drawing(d, pl, c, outline=False):
    """Write the file. Returns (output_path, list_of_messages)."""
    result, suffix, msgs = make_gcode(d, pl, c, outline)
    msgs.append("Before printing: pen on the paper, then G92 Z0. The file homes X and Y.")

    folder = c["dossier_sortie"].strip() or os.path.dirname(os.path.abspath(d.source))
    os.makedirs(folder, exist_ok=True)
    output = os.path.join(folder, os.path.splitext(os.path.basename(d.source))[0] + suffix)
    with open(output, "w", encoding="ascii") as f:
        f.write(result)
    return output, msgs


# ------------------------------------------------------------------
# Images
# ------------------------------------------------------------------
class Gray:
    """Grey picture, 0 = black. Everything outside is white."""

    def __init__(self, width, height, data):
        self.width, self.height, self.data = width, height, data

    def rows_with_border(self):
        blank = bytes([255]) * (self.width + 2)
        yield blank
        for y in range(self.height):
            yield b"\xff" + self.data[y * self.width:(y + 1) * self.width] + b"\xff"
        yield blank


def prepare_image(image, size=700):
    """Turn a Pillow image into a Gray one: white behind, limited size."""
    image = ImageOps.exif_transpose(image).convert("RGBA")
    image.thumbnail((size, size), Image.LANCZOS)
    white = Image.new("RGBA", image.size, "white")
    white.alpha_composite(image)
    gray = ImageOps.autocontrast(white.convert("L")).filter(ImageFilter.GaussianBlur(0.6))
    return Gray(gray.width, gray.height, gray.tobytes())


def invert(gray):
    return Gray(gray.width, gray.height, bytes(255 - v for v in gray.data))


def best_threshold(gray):
    """Otsu: the level that best separates the dark from the light."""
    counts = [0] * 256
    for v in gray.data:
        counts[v] += 1
    total, whole = len(gray.data), sum(i * n for i, n in enumerate(counts))
    best, level, n0, s0 = -1.0, 128, 0, 0
    for i, n in enumerate(counts):
        n0 += n
        s0 += i * n
        n1 = total - n0
        if n0 and n1:
            spread = n0 * n1 * (s0 / n0 - (whole - s0) / n1) ** 2
            if spread > best:
                best, level = spread, i + 1
    return min(max(level, 10), 245)


def simplify(pts, tol):
    """Douglas-Peucker: drop the points that do not change the shape."""
    keep = {0, len(pts) - 1}
    todo = [(0, len(pts) - 1)]
    while todo:
        a, b = todo.pop()
        (x0, y0), (x1, y1) = pts[a], pts[b]
        dx, dy = x1 - x0, y1 - y0
        size = math.hypot(dx, dy)
        worst, where = tol, None
        for i in range(a + 1, b):
            px, py = pts[i][0] - x0, pts[i][1] - y0
            d = abs(px * dy - py * dx) / size if size > 1e-9 else math.hypot(px, py)
            if d > worst:
                worst, where = d, i
        if where is not None:
            keep.add(where)
            todo += [(a, where), (where, b)]
    return [pts[i] for i in sorted(keep)]


# Marching squares: corners 1 = top left, 2 = top right, 4 = bottom right,
# 8 = bottom left. Each segment keeps the dark side on its left.
SQUARES = {1: ("LT",), 2: ("TR",), 3: ("LR",), 4: ("RB",), 5: ("LT", "RB"), 6: ("TB",),
           7: ("LB",), 8: ("BL",), 9: ("BT",), 10: ("TR", "BL"), 11: ("BR",),
           12: ("RL",), 13: ("RT",), 14: ("TL",)}


def trace_outlines(gray, level, smallest=6):
    """Outline of each dark shape, as closed paths in pixels."""
    follow, points = {}, {}
    rows = list(gray.rows_with_border())
    for y in range(len(rows) - 1):
        up, low = rows[y], rows[y + 1]
        if min(up) >= level and min(low) >= level:
            continue
        for x in range(len(up) - 1):
            a, b, c, d = up[x], up[x + 1], low[x + 1], low[x]
            case = ((a < level) + 2 * (b < level) + 4 * (c < level) + 8 * (d < level))
            if case in (0, 15):
                continue
            for start, end in SQUARES[case]:
                keys = []
                for side in (start, end):
                    if side in "TB":
                        yy, p, q = (y, a, b) if side == "T" else (y + 1, d, c)
                        key = (x, yy, 0)
                        if key not in points:
                            points[key] = (x + (level - 0.5 - p) / (q - p), yy)
                    else:
                        xx, p, q = (x, a, d) if side == "L" else (x + 1, b, c)
                        key = (xx, y, 1)
                        if key not in points:
                            points[key] = (xx, y + (level - 0.5 - p) / (q - p))
                    keys.append(key)
                follow[keys[0]] = keys[1]
    paths = []
    while follow:
        first, k = follow.popitem()
        loop = [points[first], points[k]]
        while k != first:
            k = follow.pop(k)
            loop.append(points[k])
        if len(loop) > smallest:
            half = len(loop) // 2   # a closed path has no chord to compare with
            paths.append(simplify(loop[:half + 1], 0.35) + simplify(loop[half:], 0.35)[1:])
    return paths


AROUND = ((0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1))


def thin(dark):
    """Zhang-Suen: reduce the strokes to one pixel in the middle."""
    edge = {p for p in dark if any((p[0] + dx, p[1] + dy) not in dark for dx, dy in AROUND)}
    while True:
        removed_any = False
        for step in (0, 1):
            gone = []
            for x, y in edge:
                n = [(x + dx, y + dy) in dark for dx, dy in AROUND]
                if not 2 <= sum(n) <= 6:
                    continue
                if sum(not n[i] and n[(i + 1) % 8] for i in range(8)) != 1:
                    continue
                up, right, down, left = n[0], n[2], n[4], n[6]
                if step == 0:
                    keep = (up and right and down) or (right and down and left)
                else:
                    keep = (up and right and left) or (up and down and left)
                if not keep:
                    gone.append((x, y))
            dark.difference_update(gone)
            edge.difference_update(gone)
            for x, y in gone:
                edge.update(q for q in ((x + dx, y + dy) for dx, dy in AROUND) if q in dark)
            removed_any = removed_any or bool(gone)
        if not removed_any:
            return dark


def trace_centres(gray, level, smallest=5):
    """One line in the middle of each stroke, as paths in pixels."""
    w = gray.width
    dark = thin({(i % w, i // w) for i, v in enumerate(gray.data) if v < level})

    def linked(p):
        x, y = p
        out = [q for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if q in dark]
        for dx, dy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            # a diagonal only counts if there is no way around the corner
            if (x + dx, y + dy) in dark and (x + dx, y) not in dark and (x, y + dy) not in dark:
                out.append((x + dx, y + dy))
        return out
    links = {p: linked(p) for p in dark}
    used, paths = set(), []

    def walk(p, q):
        path = [p, q]
        used.add(frozenset((p, q)))
        while len(links[q]) == 2 and q != path[0]:
            n = next((n for n in links[q] if frozenset((q, n)) not in used), None)
            if n is None:
                break
            used.add(frozenset((q, n)))
            path.append(n)
            q = n
        return path
    nodes = [p for p in dark if len(links[p]) != 2]
    for p in nodes + sorted(dark):      # sorted(dark): the loops without any end
        for q in links[p]:
            if frozenset((p, q)) in used:
                continue
            path = walk(p, q)
            ends = sorted((len(links[path[0]]), len(links[path[-1]])))
            if len(path) < smallest and ends[0] == 1 and ends[1] > 2:
                continue                # small whisker left by the thinning
            smooth = [path[0]] + [((a[0] + 2 * b[0] + c[0]) / 4, (a[1] + 2 * b[1] + c[1]) / 4)
                                  for a, b, c in zip(path, path[1:], path[2:])] + [path[-1]]
            paths.append(simplify(smooth, 0.45))
    paths += [[p, (p[0] + 0.7, p[1])] for p in dark if not links[p]]    # dots
    return paths


def trace_hatching(gray, level, gap):
    """Grey levels as crossed lines: the darker, the more lines."""
    w, h, data = gray.width, gray.height, gray.data
    paths = []
    diagonal = w + h
    s = math.sqrt(0.5)
    for i, share in enumerate((1.5, 1.05, 0.65, 0.3)):
        limit = min(level * share, 250)
        sign = 1 if i % 2 == 0 else -1
        v = (0.25 if i < 2 else 0.75) * gap - diagonal * s
        while v < diagonal * s:
            start = last = None
            for k in range(int(-diagonal * s), int(diagonal * s) + 1):
                # line at 45 degrees through the middle of the picture
                x, y = w / 2 + (k - v) * s, h / 2 + sign * (k + v) * s
                if 0 <= x < w and 0 <= y < h and data[int(y) * w + int(x)] < limit:
                    if start is None:
                        start = (x, y)
                    last = (x, y)
                elif start is not None:
                    if last[0] - start[0] > 2:
                        paths.append([start, last])
                    start = None
            if start is not None and last[0] - start[0] > 2:
                paths.append([start, last])
            v += gap
    return paths


def trace_image(gray, mode, level, spacing, size):
    """Return G-code (same form as Gcodetools) of a picture placed in a
    rectangle of the given size in mm. spacing: hatching, in mm."""
    k = min(size[0] / gray.width, size[1] / gray.height)
    if mode == "contours":
        paths = trace_outlines(gray, level)
    elif mode == "centre":
        paths = trace_centres(gray, level)
    else:
        paths = trace_hatching(gray, level, max(spacing / k, 1.5))
    out = ["G21"]
    for t in paths:
        pts = ["X%.3f Y%.3f" % (x * k, (gray.height - y) * k) for x, y in t]
        out += ["G0 Z5", "G0 " + pts[0], "G1 Z-1"] + ["G1 " + p for p in pts[1:]]
    out.append("G0 Z5")
    return "\n".join(out) + "\n", len(paths)


# ------------------------------------------------------------------
# Printer over USB
# ------------------------------------------------------------------
class PrinterError(Exception):
    """The connection cannot be used any more."""


class Refused(Exception):
    """The request is refused, the connection is still fine."""


class Job:
    """G-code to send, with the pen position after each line."""

    def __init__(self, gcode, name, outline=False):
        self.name, self.outline = name, outline
        self.lines = [s for s in gcode.splitlines() if s.strip()]
        self.track = []     # (x, y, z) after each line, x = None before the first move
        self.times = []     # estimated seconds since the start, after each line
        x = y = z = None
        f, secs = 1000.0, 0.0
        for line in self.lines:
            codes, a, _ = parse_line(line)
            if codes and codes[0] in ("G0", "G1"):
                f = a.get("F", f)
                nx, ny, nz = a.get("X", x), a.get("Y", y), a.get("Z", z)
                if None not in (x, y, z, nx, ny, nz):
                    secs += 60 * math.dist((x, y, z), (nx, ny, nz)) / f
                x, y, z = nx, ny, nz
            self.track.append((x, y, z))
            self.times.append(secs)

    def check_limits(self, c):
        """Never send a move past the bed, or into the top of the printer."""
        for x, y, z in self.track:
            if z is not None and z > 200:
                raise ValueError("Pen height too large: 200 mm at most.")
            if (x is not None and not -0.01 <= x <= c["plateau_x"] + 0.01) \
                    or (y is not None and not -0.01 <= y <= c["plateau_y"] + 0.01):
                raise ValueError("The drawing goes past the bed (X%.1f Y%.1f). Check the chosen "
                                 "sheet and the bed size." % (x, y))


def keep_awake(on):
    """Stop Windows from going to sleep while drawing (current thread)."""
    if sys.platform.startswith("win"):
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


class PrinterLink:
    """Talks to Marlin from its own thread, one line at a time: each line is
    numbered, has a checksum, and waits for the 'ok' of the previous one.

    open_port() returns an object with write, readline (short timeout) and
    close. emit(kind, data) receives the events; it must be thread safe."""

    SILENCE = 120       # seconds without any answer before giving up
    CONNECT_TIME = 15
    KILLED = ("Emergency stop sent. Turn the printer off and on, then connect again.")

    def __init__(self, open_port, emit):
        self.open_port, self.emit = open_port, emit
        self.port = None
        self.buffer = b""
        self.number = 0
        self.actions = queue.Queue()
        self.write_lock = threading.Lock()
        self.closing = threading.Event()
        self.killed = threading.Event()
        self.pausing = threading.Event()
        self.stopping = threading.Event()
        self.ready = self.homed = False
        self.endstop = None         # Z of the endstop, in the user's coordinates
        self.pos = None
        self.job_state = None       # None, "run" or "pause"
        self.live = queue.Queue()   # commands to insert in the current job
        self.job_speed = None       # drawing speed written in the current job
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    # --- called from the window ---
    def do(self, action, *args):
        self.actions.put((action, args))

    def start_job(self, job, c):
        self.pausing.clear()
        self.stopping.clear()
        self.job_state = "run"
        self.job_speed = c["vitesse_dessin"]
        while not self.live.empty():
            self.live.get_nowait()
        self.do(self.send_job, job, c)

    def change_speed(self, c):
        """Change the speed of the job being drawn, from its next line."""
        percent = min(max(round(100 * c["vitesse_dessin"] / self.job_speed), 10), 999)
        for line in motion_limits(c) + ["M220 S%d" % percent]:
            self.live.put(line)

    def stop(self):
        self.stopping.set()

    def close(self):
        self.stopping.set()
        self.closing.set()

    def emergency(self):
        """M112 is sent without waiting for the other lines."""
        port = self.port
        if port is not None:
            try:
                with self.write_lock:
                    port.write(b"M112\n")
            except Exception:  # noqa: BLE001  (port already gone)
                pass
        self.killed.set()

    # --- thread ---
    def publish(self):
        self.emit("pstate", {"ready": self.ready, "homed": self.homed,
                             "pos": self.pos, "job": self.job_state})

    def run(self):
        error = None
        try:
            self.port = self.open_port()
            self.handshake()
            # The firmware limits would block Z below its power-on height. Motors
            # stay held, or Z = 0 would be lost after two minutes without moving.
            for line in ("M211 S0", "M84 S0", "G21", "G90", "M115"):
                self.send(line)
            self.read_position()
            self.ready = True
            self.publish()
            while not self.closing.is_set():
                try:
                    action, args = self.actions.get_nowait()
                except queue.Empty:
                    self.listen()
                    continue
                try:
                    action(*args)
                except Refused as e:
                    self.emit("plog", (str(e), "error"))
                self.publish()
            for line in ("M211 S1", "M84 S120"):
                self.send(line)
        except Exception as e:  # noqa: BLE001  (the window must always be told)
            error = str(e) or type(e).__name__
        finally:
            if self.port is not None:
                if self.killed.is_set():
                    time.sleep(0.3)     # let M112 leave the computer
                try:
                    self.port.close()
                except Exception:  # noqa: BLE001
                    pass
            self.port = None
            self.ready = False
            self.emit("pclosed", error)

    def write(self, line):
        with self.write_lock:
            if self.killed.is_set():
                raise PrinterError(self.KILLED)
            self.port.write(line.encode("ascii") + b"\n")

    def listen(self):
        """Return one complete line, or '' if there is none yet."""
        if self.killed.is_set():
            raise PrinterError(self.KILLED)
        self.buffer += self.port.readline()
        if not self.buffer.endswith(b"\n"):
            return ""
        line = self.buffer.decode("utf-8", "replace").strip()
        self.buffer = b""
        if "kill()" in line or "Printer halted" in line:
            raise PrinterError("The printer stopped itself: %s. Turn it off and on." % line)
        if line == "start" and self.ready:
            raise PrinterError("The printer restarted. Connect again, then click Home.")
        if line and not line.startswith(("ok", "X:", "echo:busy")):
            self.emit("plog", (line, "info"))
        return line

    def handshake(self):
        """Opening the port often restarts the board: wait until it answers,
        then until it is quiet, so that no old 'ok' is left."""
        end = time.monotonic() + self.CONNECT_TIME
        while True:
            sent = answered = None
            while not answered:
                now = time.monotonic()
                if self.closing.is_set():
                    raise PrinterError("Connection cancelled.")
                if now > end:
                    raise PrinterError("No answer from the printer. Check the port, the speed, "
                                       "and that Pronterface is closed.")
                if sent is None or now - sent > 2:
                    self.write("M110 N0")
                    sent = now
                answered = self.listen().startswith("ok")
            quiet, restarted = time.monotonic(), False
            while time.monotonic() - quiet < 1 and time.monotonic() < end:
                line = self.listen()
                if line:
                    quiet = time.monotonic()
                    restarted = restarted or line == "start"
            if not restarted:
                self.number = 0
                return

    def send(self, line):
        """Send one line and wait for its 'ok'. Returns the answer lines."""
        self.emit("plog", ("> " + line, "sent"))
        self.number += 1
        body = "N%d %s" % (self.number, line)
        check = 0
        for byte in body.encode("ascii"):
            check ^= byte
        for _ in range(6):
            self.write("%s*%d" % (body, check))
            answers, resend = [], None
            last = time.monotonic()
            while True:
                answer = self.listen()
                if answer:
                    last = time.monotonic()
                    answers.append(answer)
                    m = re.match(r"(?:Resend|rs)\D*(\d+)", answer, re.I)
                    if m:
                        resend = int(m.group(1))
                    elif answer.startswith("ok"):
                        break
                elif time.monotonic() - last > self.SILENCE:
                    raise PrinterError("The printer does not answer any more.")
            if resend is None or resend == self.number + 1:
                return answers      # accepted (or already received)
            if resend != self.number:
                raise PrinterError("Connection out of step (line %d asked instead of %d)."
                                   % (resend, self.number))
        raise PrinterError("Too many transmission errors. Check the USB cable.")

    def read_position(self):
        for line in self.send("M114"):
            m = re.search(r"X:\s*(-?[\d.]+)\s*Y:\s*(-?[\d.]+)\s*Z:\s*(-?[\d.]+)", line)
            if m:
                self.pos = tuple(float(v) for v in m.groups())
                return
        raise PrinterError("The printer did not give its position.")

    # --- actions, run by the thread ---
    def home(self, c):
        """G28 on the three axes, then Z = 0 of the user if it is not the
        height of the endstop."""
        self.send("G28")
        self.homed = True
        self.read_position()
        self.endstop = c["z_fin_course"]
        # Some firmwares keep the old G92 after homing, and then give a negative Z.
        z = self.endstop + max(self.pos[2], 0.0)
        if abs(z - self.pos[2]) > 0.0005:
            self.send("G92 Z%.3f" % z)
        if self.endstop:
            self.send("G0 Z0.000 F%d" % int(c["vitesse_z"]))
        self.read_position()

    def change_sheet(self, endstop):
        """Z = 0 becomes the height of another sheet. Nothing moves."""
        if not self.homed or abs(endstop - self.endstop) < 0.0005:
            return
        self.read_position()
        self.send("G92 Z%.3f" % (self.pos[2] - self.endstop + endstop))
        self.endstop = endstop
        self.read_position()

    def jog(self, axis, step, c):
        """Move by the chosen step, nothing else."""
        i = "XYZ".index(axis)
        target = self.pos[i] + step
        if axis == "Z":
            speed = c["vitesse_z"]
            if step < 0 and self.endstop is not None:
                if self.pos[2] <= self.endstop + 0.001:
                    raise Refused("Z endstop: cannot go any lower.")
                target = max(target, self.endstop)
        else:
            if not self.homed:
                raise Refused("Click Home first.")
            target = min(max(target, 0), c["plateau_" + axis.lower()])
            speed = min(3000, c["vitesse_deplacement"])
        self.send("G0 %s%.3f F%d" % (axis, target, int(speed)))
        self.read_position()

    def corner(self, prefix, lowest):
        """Read a corner. Z = 0 is the lowest height among the corners read for
        this sheet (lowest: the previous ones, or None), because the pen may
        still be lifted from the last move. Nothing moves."""
        if not self.homed:
            raise Refused("Click Home first.")
        self.read_position()
        x, y, z = self.pos
        here = min(self.endstop - z, 0.0)
        self.change_sheet(here if lowest is None else max(here, lowest))
        self.emit("pcorner", (prefix, x, y, here, self.endstop))

    def send_job(self, job, c):
        fz = int(c["vitesse_z"])
        up = "G0 Z%.3f F%d" % (c["z_contour" if job.outline else "z_leve"], fz)
        try:
            if not self.homed:
                raise Refused("Click Home before drawing.")
            keep_awake(True)
            self.publish()
            self.send("M220 S100")
            begin, paused, shown = time.monotonic(), 0.0, 0.0
            z, feed = None, None
            for i, line in enumerate(job.lines):
                if self.pausing.is_set() and not self.stopping.is_set():
                    t0 = time.monotonic()
                    self.send(up)
                    self.send("M400")
                    self.read_position()
                    self.job_state = "pause"
                    self.publish()
                    while self.pausing.is_set() and not self.stopping.is_set():
                        self.listen()
                    if not self.stopping.is_set():
                        if z is not None:
                            self.send("G0 Z%.3f F%d" % (z, fz))
                        if feed is not None:
                            self.send("G1 F%g" % feed)
                        self.job_state = "run"
                        self.publish()
                    paused += time.monotonic() - t0
                if self.stopping.is_set():
                    break
                while not self.live.empty():
                    self.send(self.live.get_nowait())
                self.send(line)
                _, a, _ = parse_line(line)
                z, feed = a.get("Z", z), a.get("F", feed)
                now = time.monotonic()
                if now - shown > 0.15:
                    shown = now
                    self.emit("pprogress", (i + 1, now - begin - paused))
            stopped = self.stopping.is_set()
            if stopped:
                self.send(up)
            self.send("M400")   # wait for the last move
            self.send("M220 S100")
            self.read_position()
            total = time.monotonic() - begin - paused
            if stopped:
                self.emit("plog", ("Stopped, pen up.", "error"))
            else:
                self.emit("pprogress", (len(job.lines), total))
                self.emit("plog", ("%s: finished in %s." % (job.name, format_time(total)), "ok"))
        finally:
            self.job_state = None
            keep_awake(False)


# ------------------------------------------------------------------
# Settings
# ------------------------------------------------------------------
def check_number(key, value):
    """Return the value as a float, or raise ValueError with a clear message."""
    label, low = next((lab, low) for k, lab, _, low in FIELDS if k == key)
    try:
        v = float(str(value).strip().replace(",", "."))
    except ValueError:
        raise ValueError("%s: not a number." % label) from None
    if not math.isfinite(v) or v < low:
        raise ValueError("%s: the smallest value is %g." % (label, low))
    return v


def clean_sheet(s):
    """Return a valid sheet read from the file, or None."""
    try:
        out = {k: float(s[k]) for k in CORNER_KEYS}
        z = s.get("z_fin_course", 0)
        out["z_fin_course"] = float(z) if -250 < z <= 0 else 0.0
        out["nom"] = str(s["nom"])
        usable_area(out)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return out if all(math.isfinite(out[k]) for k in SHEET_KEYS) else None


def find_sheet(c, name):
    return next((s for s in c["feuilles"] if s["nom"] == name), None)


def use_sheet(c, sheet):
    """Make this sheet the current one (None = no sheet)."""
    for k in SHEET_KEYS:
        c[k] = sheet[k] if sheet else DEFAULTS[k]
    c["feuille"] = sheet["nom"] if sheet else ""


def load_settings():
    """Read the file; any missing or damaged value falls back to its default."""
    c = dict(DEFAULTS, feuilles=[])
    try:
        saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return c
    if not isinstance(saved, dict):
        return c
    c.update({k: v for k, v in saved.items() if k not in DEFAULTS})
    c.pop("z_feuille", None)    # written by an older version
    for key, _, _, _ in FIELDS:
        try:
            c[key] = check_number(key, saved.get(key, DEFAULTS[key]))
        except ValueError:
            pass
    sheets = saved.get("feuilles")
    if not isinstance(sheets, list):    # older version: only one, without a name
        sheets = [dict(saved, nom="Sheet 1")]
    c["feuilles"] = []
    for s in sheets:
        s = clean_sheet(s)
        if s and not find_sheet(c, s["nom"]):
            c["feuilles"].append(s)
    s = find_sheet(c, saved.get("feuille")) or (c["feuilles"] or [None])[0]
    use_sheet(c, s)
    c["reduire"] = bool(saved.get("reduire", False))
    c["dossier_sortie"] = str(saved.get("dossier_sortie") or "")
    return c


def save_settings(c):
    """Return True if the file was written."""
    try:
        CONFIG_FILE.write_text(json.dumps(c, indent=2), encoding="utf-8")
        return True
    except OSError:
        return False


def open_folder(folder):
    if sys.platform.startswith("win"):
        os.startfile(folder)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", folder])
    else:
        subprocess.Popen(["xdg-open", folder])


# ------------------------------------------------------------------
# Interface
# ------------------------------------------------------------------
BG, CARD, TEXT, MUTED = "#eef1f6", "#ffffff", "#1f2937", "#6b7280"
ACCENT, ACCENT_DARK, BORDER = "#2f6fed", "#2459c4", "#d5dbe6"
OK, BAD = "#15803d", "#c81e1e"
BED, GRID, GRID_STRONG, PAPER = "#dfe4ec", "#d3d9e3", "#bcc5d3", "#ffffff"
INK, TRAVEL = "#1d3fae", "#f0a35e"
WAITING, DONE = "#a9b9e6", "#15803d"


def apply_style(root):
    root.configure(bg=BG)
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=BG, foreground=TEXT, font=("Segoe UI", 10),
                bordercolor=BORDER, lightcolor=CARD, darkcolor=BORDER)
    s.configure("TNotebook", background=BG, borderwidth=0)
    s.configure("TNotebook.Tab", padding=(18, 7), background=BG, foreground=MUTED)
    s.map("TNotebook.Tab", background=[("selected", CARD)],
          foreground=[("selected", ACCENT)])
    s.configure("Card.TFrame", background=CARD)
    for name, colour in (("Card.TLabel", TEXT), ("Muted.TLabel", MUTED),
                         ("Good.TLabel", OK), ("Bad.TLabel", BAD)):
        s.configure(name, background=CARD, foreground=colour)
    s.configure("Title.TLabel", background=CARD, font=("Segoe UI", 11, "bold"))
    s.configure("Card.TCheckbutton", background=CARD)
    s.map("Card.TCheckbutton", background=[("active", CARD)])
    s.configure("TButton", background="#f3f5f9", padding=(9, 5), relief="flat")
    s.map("TButton", background=[("disabled", "#f3f5f9"), ("active", "#e2e8f3")],
          foreground=[("disabled", "#a5acb8")])
    s.configure("Anchor.TButton", padding=(2, 1), width=3)
    s.configure("On.Anchor.TButton", background=ACCENT, foreground="white")
    s.map("On.Anchor.TButton", background=[("active", ACCENT_DARK)])
    s.configure("Accent.TButton", background=ACCENT, foreground="white",
                font=("Segoe UI", 11, "bold"), padding=(12, 9))
    s.map("Accent.TButton",
          background=[("disabled", "#b9c6e2"), ("active", ACCENT_DARK)],
          foreground=[("disabled", "white")])
    s.configure("Danger.TButton", background=BAD, foreground="white",
                font=("Segoe UI", 10, "bold"), padding=(10, 8))
    s.map("Danger.TButton", background=[("disabled", "#e6bcbc"), ("active", "#9b1414")],
          foreground=[("disabled", "white")])
    s.configure("Card.TRadiobutton", background=CARD)
    s.map("Card.TRadiobutton", background=[("active", CARD)])
    s.configure("Horizontal.TProgressbar", background=DONE, troughcolor=BG)


class BedView(tk.Canvas):
    """Scaled drawing of the bed and of the drawing area."""

    def __init__(self, parent, **kw):
        super().__init__(parent, bg=CARD, highlightthickness=1,
                         highlightbackground=BORDER, **kw)
        self.k, self.ox, self.oy = 1.0, 0.0, 0.0

    def to_screen(self, x, y):
        return self.ox + x * self.k, self.oy - y * self.k

    def rect(self, x0, y0, x1, y1, **kw):
        return self.create_rectangle(*self.to_screen(x0, y0), *self.to_screen(x1, y1), **kw)

    def draw_bed(self, c, sheet=False, around=None):
        """Show the whole bed, or only the sheet at the size of its corners.
        around: rectangle that must stay visible too."""
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        bx, by = c["plateau_x"], c["plateau_y"]
        area, measured = display_area(c)
        sheet = sheet and measured
        shown = [area if sheet else (min(0, area[0]), min(0, area[1]),
                                     max(bx, area[2]), max(by, area[3]))]
        if around:
            shown.append(around)
        x0, y0 = min(r[0] for r in shown), min(r[1] for r in shown)
        x1, y1 = max(r[2] for r in shown), max(r[3] for r in shown)
        pad = 30
        self.k = max(min((w - 2 * pad) / (x1 - x0), (h - 2 * pad) / (y1 - y0)), 0.01)
        self.ox = (w - (x1 - x0) * self.k) / 2 - x0 * self.k
        self.oy = (h + (y1 - y0) * self.k) / 2 + y0 * self.k

        if not sheet:
            self.rect(0, 0, bx, by, fill=BED, outline=GRID_STRONG)
        if measured:
            self.rect(*area, fill=PAPER, outline=ACCENT, width=2)
        step = 10 if self.k * 10 >= 6 else 50
        while self.k * step < 6:
            step *= 2
        # The grid starts at the corner of what is shown.
        gx, gy, gx1, gy1 = area if sheet else (0, 0, bx, by)
        for size, other, vertical in ((gx1 - gx, gy1 - gy, True), (gy1 - gy, gx1 - gx, False)):
            for n in range(1, math.ceil(size / step)):
                v = n * step
                a, b = ((v, 0), (v, other)) if vertical else ((0, v), (other, v))
                self.create_line(*self.to_screen(gx + a[0], gy + a[1]),
                                 *self.to_screen(gx + b[0], gy + b[1]),
                                 fill=GRID_STRONG if v % 50 == 0 else GRID)
        name = "sheet" if sheet else "bed"
        sx, sy = self.to_screen(gx, gy)
        self.create_text(sx, sy + 12, anchor="w", fill=MUTED, font=("Segoe UI", 8),
                         text="bottom-left corner" if sheet else "0,0 (front left)")
        self.create_text(self.to_screen(gx1, gy)[0], sy + 12, anchor="e", fill=MUTED,
                         text="%s %.4g x %.4g mm" % (name, gx1 - gx, gy1 - gy),
                         font=("Segoe UI", 8))
        return area, measured

    def draw_track(self, job, start, end, colour, tag):
        """Draw what the pen traces between two lines of a job."""
        def flush():
            if len(pts) > 1:
                self.create_line(*[v for q in pts for v in q], fill=colour,
                                 width=2, tags=(tag,))
        pts = []
        for i in range(max(start, 1), end):
            (x0, y0, z0), (x1, y1, z1) = job.track[i - 1], job.track[i]
            drawn = (None not in (x0, y0, z0) and (job.outline or (z0 <= 0 and z1 <= 0)))
            if not drawn:
                flush()
                pts = []
            elif (x0, y0) != (x1, y1):
                if not pts:
                    pts = [self.to_screen(x0, y0)]
                q = self.to_screen(x1, y1)
                if abs(q[0] - pts[-1][0]) + abs(q[1] - pts[-1][1]) >= 0.8 or i == end - 1:
                    pts.append(q)
        flush()


class ImageDialog(tk.Toplevel):
    """Choose how a picture becomes a drawing, with a live preview."""

    MODES = (("contours", "Outlines", "Logos, silhouettes, thick text"),
             ("centre", "Centre line", "Line drawings, handwriting"),
             ("hachures", "Hatching", "Photos, gradients"))

    def __init__(self, app, image, source):
        super().__init__(app.root, bg=BG)
        self.app, self.source = app, source
        self.title("Import an image")
        self.transient(app.root)
        z = app.zoom
        self.geometry("%dx%d" % (900 * z, 600 * z))
        self.gray = prepare_image(image)
        self.negative = invert(self.gray)
        area, _ = display_area(app.settings)
        self.size = ((area[2] - area[0]) * 0.9, (area[3] - area[1]) * 0.9)
        self.results = queue.Queue()
        self.working = self.again = False
        self.gcode = None

        side = ttk.Frame(self, style="Card.TFrame", padding=14)
        side.pack(side="left", fill="y", padx=10, pady=10)
        small = ImageOps.exif_transpose(image).convert("RGBA")
        small.thumbnail((int(230 * z), int(150 * z)))
        self.photo = ImageTk.PhotoImage(small, master=self)
        tk.Label(side, image=self.photo, bg=CARD).pack(pady=(0, 10))
        self.mode = tk.StringVar(value="contours")
        for value, name, hint in self.MODES:
            ttk.Radiobutton(side, text=name, value=value, variable=self.mode,
                            style="Card.TRadiobutton", command=self.update_trace).pack(anchor="w")
            ttk.Label(side, text=hint, style="Muted.TLabel").pack(anchor="w", padx=22)
        self.level = tk.DoubleVar(value=best_threshold(self.gray))
        self.spacing = tk.DoubleVar(value=1.5)
        self.captions = {}
        for var, low, high, key in ((self.level, 10, 245, "level"),
                                    (self.spacing, 0.6, 5, "spacing")):
            self.captions[key] = ttk.Label(side, style="Card.TLabel")
            self.captions[key].pack(anchor="w", pady=(10, 0))
            ttk.Scale(side, from_=low, to=high, variable=var,
                      command=lambda _v: self.update_trace()).pack(fill="x")
        self.inverted = tk.BooleanVar(value=False)
        ttk.Checkbutton(side, text="Invert (light drawing on dark)",
                        variable=self.inverted, style="Card.TCheckbutton",
                        command=self.swap).pack(anchor="w", pady=10)
        self.info = ttk.Label(side, style="Muted.TLabel", justify="left",
                              wraplength=int(250 * z))
        self.info.pack(anchor="w")
        ttk.Button(side, text="Cancel", command=self.destroy).pack(side="bottom", fill="x")
        self.btn_ok = ttk.Button(side, text="Add to the sheet", style="Accent.TButton",
                                 command=self.accept)
        self.btn_ok.pack(side="bottom", fill="x", pady=5)

        self.view = tk.Canvas(self, bg=PAPER, highlightthickness=1, highlightbackground=BORDER)
        self.view.pack(side="left", fill="both", expand=True, padx=(0, 10), pady=10)
        self.view.bind("<Configure>", lambda e: self.show())
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_trace()
        self.after(50, self.poll)
        self.grab_set()
        self.focus_set()

    def swap(self):
        gray = self.negative if self.inverted.get() else self.gray
        self.level.set(best_threshold(gray))
        self.update_trace()

    def update_trace(self):
        """Trace in the background; only the last request matters."""
        self.captions["level"].configure(text="Threshold (higher = more black): %d"
                                         % self.level.get())
        self.captions["spacing"].configure(text="Hatching gap: %.1f mm"
                                           % self.spacing.get())
        self.btn_ok.state(["disabled"])
        self.info.configure(text="Working…")
        if self.working:
            self.again = True
            return
        self.working, self.again = True, False
        gray = self.negative if self.inverted.get() else self.gray
        args = (gray, self.mode.get(), round(self.level.get()), self.spacing.get(), self.size)

        def run():
            try:
                self.results.put(trace_image(*args))
            except Exception as e:  # noqa: BLE001
                self.results.put((None, str(e)))
        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        try:
            gcode, count = self.results.get_nowait()
        except queue.Empty:
            pass
        else:
            self.working = False
            if self.again:
                self.update_trace()
            else:
                self.gcode = gcode if count and gcode else None
                self.show()
                if gcode is None:
                    self.info.configure(text="Error: %s" % count)
                elif not count:
                    self.info.configure(text="No line found: change the threshold.")
                else:
                    self.info.configure(text="%d paths%s" % (count, (
                        ". That is a lot: the drawing will take long." if count > 3000 else "")))
                    self.btn_ok.state(["!disabled"])
        self.after(50, self.poll)

    def show(self):
        cv = self.view
        cv.delete("all")
        if not self.gcode:
            return
        paths, _ = extract_paths(self.gcode, 0.1)
        k = min(self.size[0] / self.gray.width, self.size[1] / self.gray.height)
        w, h = self.gray.width * k, self.gray.height * k
        s = min((cv.winfo_width() - 30) / w, (cv.winfo_height() - 30) / h)
        x0, y0 = (cv.winfo_width() - w * s) / 2, (cv.winfo_height() + h * s) / 2
        for t in paths:
            cv.create_line(*[v for x, y in t for v in (x0 + x * s, y0 - y * s)], fill=INK)

    def accept(self):
        app = self.app
        app.run_job(app.image_job, self.source, self.gcode, dict(app.settings))
        self.destroy()


class Application:
    def __init__(self):
        self.settings = load_settings()
        if sys.platform.startswith("win"):
            try:  # sharp text on high resolution screens
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except (AttributeError, OSError):
                pass
        self.root = TkinterDnD.Tk() if DND_OK else tk.Tk()
        self.root.title("Pen Plotter - Ender 3")
        z = self.zoom = max(1.0, self.root.winfo_fpixels("1i") / 96)
        width = min(int(1120 * z), self.root.winfo_screenwidth() - 40)
        height = min(int(790 * z), self.root.winfo_screenheight() - 100)
        self.root.geometry("%dx%d+20+10" % (width, height))
        self.root.minsize(min(int(900 * z), width), min(int(660 * z), height))
        apply_style(self.root)

        self.messages = queue.Queue()
        self.last_folder = None
        self.drawings = []
        self.current = None
        self.busy = 0
        self.settings_error = None
        self.save_job = None
        self.redraw_job = None
        self.drag = None
        self.link = None            # PrinterLink while connected
        self.pstate = {}            # its last known state
        self.editing = None         # sheet being created or modified
        self.job = None             # job being drawn, or the last one
        self.job_done = 0           # lines already sent

        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=10)
        self.page_convert = ttk.Frame(self.tabs)
        self.page_printer = ttk.Frame(self.tabs)
        self.page_settings = ttk.Frame(self.tabs)
        self.tabs.add(self.page_convert, text="Convert")
        self.tabs.add(self.page_printer, text="Printer")
        self.tabs.add(self.page_settings, text="Settings")
        self.build_convert()
        self.build_printer()
        self.build_settings()
        if DND_OK:
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<Drop>>", self.on_drop)
        self.pasted = 0
        self.root.bind("<Control-v>", self.paste_image)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self.read_messages)
        self.refresh()

    # --- Convert tab ---
    def build_convert(self):
        p = self.page_convert
        p.columnconfigure(0, weight=1)
        p.rowconfigure(1, weight=1)

        top = ttk.Frame(p)
        top.grid(row=0, column=0, columnspan=2, sticky="we", pady=8)
        ttk.Button(top, text="Open…", command=self.choose).pack(side="left")
        ttk.Button(top, text="Paste an image", command=self.paste_image).pack(
            side="left", padx=(6, 0))
        self.file_box = ttk.Combobox(top, state="readonly", width=44)
        self.file_box.pack(side="left", padx=8)
        self.file_box.bind("<<ComboboxSelected>>", self.select_file)
        self.btn_remove = ttk.Button(top, text="Remove", command=self.remove_file)
        self.btn_remove.pack(side="left")
        self.show_travel = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Show pen-up travel", variable=self.show_travel,
                        command=self.refresh).pack(side="right")

        self.canvas = BedView(p, takefocus=True)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", lambda e: self.refresh())
        self.canvas.bind("<Button-1>", self.drag_start)
        self.canvas.bind("<B1-Motion>", self.drag_move)
        self.canvas.bind("<ButtonRelease-1>", self.drag_end)
        self.canvas.bind("<MouseWheel>", self.on_wheel)
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, 1), ("Down", 0, -1)):
            self.canvas.bind("<%s>" % key, lambda e, dx=dx, dy=dy: self.nudge(dx, dy))

        side = ttk.Frame(p, style="Card.TFrame", padding=14)
        side.grid(row=1, column=1, sticky="ns", padx=(10, 0))
        self.place_widgets = []

        ttk.Label(side, text="Position", style="Title.TLabel").pack(anchor="w")
        row = ttk.Frame(side, style="Card.TFrame")
        row.pack(fill="x", pady=(4, 10))
        pad = ttk.Frame(row, style="Card.TFrame")
        pad.pack(side="left")
        self.anchor_buttons = {}
        for r, ay in enumerate((1, 0, -1)):
            for col, ax in enumerate((-1, 0, 1)):
                b = ttk.Button(pad, text="↖↑↗←●→↙↓↘"[r * 3 + col], style="Anchor.TButton",
                               command=lambda a=(ax, ay): self.set_anchor(a))
                b.grid(row=r, column=col, padx=1, pady=1)
                self.anchor_buttons[(ax, ay)] = b
                self.place_widgets.append(b)
        self.place_vars, self.place_entries = {}, {}
        gaps = ttk.Frame(row, style="Card.TFrame")
        gaps.pack(side="left", padx=(14, 0))
        self.number_entry(gaps, 0, "left", "From left", "mm")
        self.number_entry(gaps, 1, "bottom", "From bottom", "mm")

        ttk.Label(side, text="Size", style="Title.TLabel").pack(anchor="w")
        sizes = ttk.Frame(side, style="Card.TFrame")
        sizes.pack(fill="x", pady=(4, 6))
        self.number_entry(sizes, 0, "width", "Width", "mm")
        self.number_entry(sizes, 1, "height", "Height", "mm")
        self.number_entry(sizes, 2, "scale", "Scale", "%")
        row = ttk.Frame(side, style="Card.TFrame")
        row.pack(fill="x")
        for text, cmd in (("Fill sheet", self.fill), ("100 %", self.original_size),
                          ("Rotate 90°", self.rotate)):
            b = ttk.Button(row, text=text, command=cmd)
            b.pack(side="left", padx=(0, 5))
            self.place_widgets.append(b)

        wrap = int(270 * self.zoom)
        self.size_info = ttk.Label(side, style="Muted.TLabel", wraplength=wrap, justify="left")
        self.size_info.pack(anchor="w", pady=(10, 0))
        self.status = ttk.Label(side, style="Good.TLabel", wraplength=wrap, justify="left")
        self.status.pack(anchor="w", pady=(8, 0))

        self.btn_convert = ttk.Button(side, text="Convert", style="Accent.TButton",
                                      command=self.convert_current)
        self.btn_all = ttk.Button(side, text="Convert all files", command=self.convert_all)
        self.btn_outline = ttk.Button(side, text="Outline test (pen up)",
                                      command=lambda: self.convert_current(outline=True))
        ttk.Button(side, text="Open output folder",
                   command=self.open_output).pack(side="bottom", fill="x")
        self.btn_outline.pack(side="bottom", fill="x", pady=5)
        self.btn_all.pack(side="bottom", fill="x")
        self.btn_convert.pack(side="bottom", fill="x", pady=(10, 5))

        self.log = tk.Text(p, height=6, state="disabled", wrap="word", relief="flat",
                           bg=CARD, fg=TEXT, font=("Consolas", 9), padx=10, pady=6)
        self.log.grid(row=2, column=0, columnspan=2, sticky="we", pady=(10, 0))
        self.colour_log(self.log)

    def colour_log(self, log):
        for tag, colour in (("ok", OK), ("error", BAD), ("info", TEXT), ("sent", MUTED)):
            log.tag_configure(tag, foreground=colour)

    def number_entry(self, parent, row, key, label, unit):
        var = tk.StringVar()
        ttk.Label(parent, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w")
        e = ttk.Entry(parent, textvariable=var, width=8, justify="right")
        e.grid(row=row, column=1, padx=6, pady=2)
        ttk.Label(parent, text=unit, style="Muted.TLabel").grid(row=row, column=2, sticky="w")
        e.bind("<Return>", lambda ev: self.number_changed(key))
        e.bind("<FocusOut>", lambda ev: self.number_changed(key))
        self.place_vars[key] = var
        self.place_entries[key] = e
        self.place_widgets.append(e)

    # --- Files ---
    def on_drop(self, event):
        self.tabs.select(self.page_convert)
        self.start(list(self.root.tk.splitlist(event.data)))

    def choose(self):
        files = filedialog.askopenfilenames(
            title="Choose a G-code file or an image",
            filetypes=[
                ("G-code and images", "*.gcode *.nc *.ngc *.txt "
                 + " ".join("*" + e for e in IMAGE_TYPES)), ("All files", "*.*")])
        if files:
            self.start(list(files))

    def start(self, files):
        images = [f for f in files if f.lower().endswith(IMAGE_TYPES)]
        others = [f for f in files if f not in images]
        if others:
            self.run_job(self.load_job, others, dict(self.settings))
        if images and self.image_ready():
            if len(images) > 1:
                self.write_log("One image at a time: only the first one is opened.", "error")
            try:
                with Image.open(images[0]) as image:
                    image.load()
                    self.import_image(image, images[0])
            except Exception as e:  # noqa: BLE001
                self.write_log("%s: unreadable image (%s)"
                               % (os.path.basename(images[0]), e), "error")

    def image_ready(self):
        if not IMAGE_OK:
            messagebox.showinfo("Images", "Missing library. Install it with:\npython -m pip "
                                          "install pillow")
        return IMAGE_OK

    def import_image(self, image, source):
        self.image_dialog = ImageDialog(self, image, source)

    def paste_image(self, event=None):
        """Ctrl+V or button: an image, or files copied in the explorer."""
        if event is not None and event.widget.winfo_class() in ("Entry", "TEntry", "Text"):
            return      # normal paste of a text
        if not self.image_ready():
            return
        try:
            content = ImageGrab.grabclipboard()
        except Exception:  # noqa: BLE001
            content = None
        self.tabs.select(self.page_convert)
        if isinstance(content, list):
            self.start(content)
        elif content is not None:
            self.pasted += 1
            folder = os.path.dirname(os.path.abspath(__file__))
            self.import_image(content, os.path.join(folder, "pasted_image_%d" % self.pasted))
        else:
            self.write_log("No image in the clipboard: copy an image first.",
                           "error")

    def image_job(self, source, gcode, c):
        try:
            self.messages.put(("loaded", make_drawing(source, gcode, c)))
        except Exception as e:  # noqa: BLE001
            self.messages.put(("log", "%s: %s" % (os.path.basename(source), e), "error"))

    def select_file(self, _event=None):
        self.current = self.drawings[self.file_box.current()]
        self.file_box.selection_clear()
        self.forget_job()
        self.refresh()

    def remove_file(self):
        if self.current:
            i = self.drawings.index(self.current)
            del self.drawings[i]
            self.current = self.drawings[min(i, len(self.drawings) - 1)] if self.drawings else None
            self.refresh()

    # --- Background jobs (they never touch the window directly) ---
    def run_job(self, job, *args):
        def run():
            try:
                job(*args)
            finally:
                self.messages.put(("done",))
        self.busy += 1
        self.update_buttons()
        threading.Thread(target=run, daemon=True).start()

    def load_job(self, files, c):
        for f in files:
            try:
                self.messages.put(("loaded", load_drawing(f, c)))
            except Exception as e:  # noqa: BLE001
                self.messages.put(("log", "%s: %s" % (os.path.basename(f), e), "error"))

    def convert_job(self, items, c, outline):
        for d, pl in items:
            name = os.path.basename(d.source)
            try:
                output, msgs = convert_drawing(d, pl, c, outline)
                self.messages.put(("folder", os.path.dirname(output)))
                self.messages.put(("log", "OK: %s" % output, "ok"))
                for m in msgs:
                    self.messages.put(("log", "    " + m, "info"))
            except Exception as e:  # noqa: BLE001
                self.messages.put(("log", "%s: %s" % (name, e), "error"))

    def read_messages(self):
        try:
            while True:
                kind, *data = self.messages.get_nowait()
                if kind == "log":
                    self.write_log(*data)
                elif kind == "folder":
                    self.last_folder = data[0]
                elif kind == "loaded":
                    self.add_drawing(data[0])
                elif kind == "done":
                    self.busy -= 1
                    self.update_buttons()
                else:
                    self.printer_event(kind, data[0])
        except queue.Empty:
            pass
        self.root.after(100, self.read_messages)

    def add_drawing(self, d):
        area, _ = display_area(self.settings)
        d.place = auto_place(d, area, self.settings["reduire"])
        same = [i for i, o in enumerate(self.drawings)
                if os.path.abspath(o.source) == os.path.abspath(d.source)]
        if same:
            self.drawings[same[0]] = d  # reopened: replace the old version
        else:
            self.drawings.append(d)
        self.current = d
        self.forget_job()
        name = os.path.basename(d.source)
        self.write_log("%s: %d paths, %.1f x %.1f mm"
                       % (name, len(d.paths), d.width, d.height), "info")
        if d.place.quarter:
            self.write_log("    Turned by 90° to fit the sheet.", "info")
        if d.place.scale < 1:
            self.write_log("    Shrunk to %.1f %% to fit the sheet."
                           % (d.place.scale * 100), "info")
        for w in d.warnings:
            self.write_log("    Warning: " + w, "error")
        self.refresh()

    def write_log(self, text, tag="info", log=None):
        log = log or self.log
        log.configure(state="normal")
        log.insert("end", text + "\n", tag)
        if int(log.index("end").split(".")[0]) > 5000:
            log.delete("1.0", "1001.0")     # keep the window light
        log.see("end")
        log.configure(state="disabled")

    def convert_current(self, outline=False):
        if self.current:
            self.convert_items([self.current], outline)

    def convert_all(self):
        self.convert_items(self.drawings, False)

    def convert_items(self, drawings, outline):
        self.commit_entry()
        if not self.settings_ok():
            return
        self.run_job(self.convert_job, [(d, replace(d.place)) for d in drawings],
                     dict(self.settings), outline)

    def settings_ok(self):
        self.apply_settings()  # do not wait for the automatic save
        if self.settings_error:
            messagebox.showerror("Settings", self.settings_error)
            self.tabs.select(self.page_settings)
        return not self.settings_error

    def open_output(self):
        folder = self.last_folder or self.settings["dossier_sortie"]
        if folder and os.path.isdir(folder):
            open_folder(folder)
        else:
            messagebox.showinfo("Folder", "No output folder yet.")

    # --- Placement ---
    def commit_entry(self):
        """Use a number still being typed (buttons do not take the focus)."""
        focused = self.root.focus_get()
        for key, e in self.place_entries.items():
            if e is focused:
                self.number_changed(key)

    def set_anchor(self, anchor):
        self.commit_entry()
        self.change_place(anchor=anchor)

    def change_place(self, **changes):
        """Change the placement of the current drawing and redraw."""
        if not self.current:
            return
        pl = replace(self.current.place, auto=False, **changes)
        pl.scale = min(max(pl.scale, 0.01), 50.0)
        apply_anchor(self.current, pl, display_area(self.settings)[0])
        self.current.place = pl
        self.forget_job()
        self.request_refresh()

    def forget_job(self):
        """Show the current drawing again instead of the finished job."""
        if not self.pstate.get("job"):
            self.job = None
            self.job_bar.configure(value=0)
            self.job_status.configure(text="")

    def fill(self):
        if self.current:
            area, _ = display_area(self.settings)
            self.change_place(scale=fill_scale(self.current, self.current.place.quarter, area),
                              anchor=(0, 0))

    def original_size(self):
        self.change_place(scale=1.0)

    def rotate(self):
        self.commit_entry()
        if self.current:
            self.change_place(quarter=(self.current.place.quarter + 1) % 4)

    def nudge(self, dx, dy):
        if self.current:
            pl = self.current.place
            self.change_place(x=pl.x + dx, y=pl.y + dy, anchor=None)

    def number_changed(self, key):
        d = self.current
        if not d:
            return
        text = self.place_vars[key].get()
        if text == self.place_text(key):
            return  # not edited: keep the exact value
        try:
            v = float(text.replace(",", "."))
            if not math.isfinite(v) or (key in ("width", "height", "scale") and v <= 0):
                raise ValueError
        except ValueError:
            self.refresh()  # put the previous value back
            return
        pl = d.place
        w, h = placed_size(d, pl)
        area, _ = display_area(self.settings)
        if key == "left":
            self.change_place(x=area[0] + v + w / 2, anchor=None)
        elif key == "bottom":
            self.change_place(y=area[1] + v + h / 2, anchor=None)
        elif key == "scale":
            self.change_place(scale=v / 100)
        else:
            old = w if key == "width" else h
            if old > 0:
                self.change_place(scale=pl.scale * v / old)

    def place_text(self, key):
        d = self.current
        if not d:
            return ""
        w, h = placed_size(d, d.place)
        area, _ = display_area(self.settings)
        v = {"left": d.place.x - w / 2 - area[0], "bottom": d.place.y - h / 2 - area[1],
             "width": w, "height": h, "scale": d.place.scale * 100}[key]
        return "%.1f" % (round(v, 1) + 0.0)  # + 0.0 avoids "-0.0"

    def drag_start(self, event):
        self.canvas.focus_set()
        if not self.drawings:
            self.choose()
        elif self.current:
            pl = self.current.place
            self.drag = (event.x, event.y, pl.x, pl.y)

    def drag_move(self, event):
        if not self.drag or not self.current:
            return
        x0, y0, px, py = self.drag
        k = self.canvas.k
        if self.current.place.auto and abs(event.x - x0) + abs(event.y - y0) < 4:
            return  # a simple click must not move anything
        area, _ = display_area(self.settings)
        x, y = px + (event.x - x0) / k, py - (event.y - y0) / k
        mx, my = (area[0] + area[2]) / 2, (area[1] + area[3]) / 2
        if abs(x - mx) * k < 6:  # snap to the middle
            x = mx
        if abs(y - my) * k < 6:
            y = my
        old = self.current.place
        self.canvas.move("drawing", (x - old.x) * k, -(y - old.y) * k)
        self.current.place = replace(old, x=x, y=y, auto=False,
                                     anchor=(0, 0) if (x, y) == (mx, my) else None)
        self.update_panel()

    def drag_end(self, _event):
        if self.drag:
            self.drag = None
            self.forget_job()
            self.refresh()

    def on_wheel(self, event):
        if self.current:
            self.change_place(scale=self.current.place.scale * 1.03 ** (event.delta / 120))

    # --- Preview ---
    def request_refresh(self):
        if self.redraw_job is None:
            self.redraw_job = self.root.after(15, self.refresh)

    def refresh(self):
        if self.redraw_job is not None:
            self.root.after_cancel(self.redraw_job)
            self.redraw_job = None
        cv = self.canvas
        d = self.current
        around = None
        if d:
            area, _ = display_area(self.settings)
            w, h = placed_size(d, d.place)
            if w > area[2] - area[0] + 0.01 or h > area[3] - area[1] + 0.01:
                around = (d.place.x - w / 2, d.place.y - h / 2,
                          d.place.x + w / 2, d.place.y + h / 2)
        _, measured = cv.draw_bed(self.settings, sheet=True, around=around)
        if d:
            self.draw_paths(d)
        else:
            text = ("Drop a G-code file or an image here,\npaste an image (Ctrl+V)\nor click to "
                    "choose a file" if DND_OK
                    else "Click here to choose a G-code file or an image,\nor paste an image "
                         "(Ctrl+V)\n(drag and drop: pip install tkinterdnd2)")
            cv.create_text(cv.winfo_width() / 2, cv.winfo_height() / 2, text=text,
                           justify="center", fill=MUTED, font=("Segoe UI", 14))
        if not measured:
            cv.create_text(cv.winfo_width() / 2, 13, fill=BAD, font=("Segoe UI", 9, "bold"),
                           text="No sheet: whole bed shown. Create a sheet in the Printer tab.")
        names = [os.path.basename(o.source) for o in self.drawings]
        self.file_box.configure(values=names)
        if d:
            self.file_box.current(self.drawings.index(d))
        else:
            self.file_box.set("")
        self.update_panel()
        self.draw_printer()

    def draw_paths(self, d, cv=None):
        cv = cv or self.canvas
        placed = transform(d.paths, d, d.place)
        if self.show_travel.get() and cv is self.canvas:
            for a, b in zip(placed, placed[1:]):
                cv.create_line(*cv.to_screen(*a[-1]), *cv.to_screen(*b[0]),
                               fill=TRAVEL, tags=("drawing",))
        for t in placed:
            pts = [cv.to_screen(*t[0])]
            for p in t[1:-1]:
                q = cv.to_screen(*p)
                if abs(q[0] - pts[-1][0]) + abs(q[1] - pts[-1][1]) >= 0.8:
                    pts.append(q)  # skip details smaller than a pixel
            pts.append(cv.to_screen(*t[-1]))
            cv.create_line(*[v for q in pts for v in q], fill=INK,
                           width=1.4 * self.zoom, tags=("drawing", "ink"))
        w, h = placed_size(d, d.place)
        x, y = d.place.x, d.place.y
        cv.rect(x - w / 2, y - h / 2, x + w / 2, y + h / 2, outline="#8aa4e0",
                dash=(3, 3), tags=("drawing", "frame"))

    def update_panel(self):
        d = self.current
        for key, var in self.place_vars.items():
            var.set(self.place_text(key))
        for anchor, b in self.anchor_buttons.items():
            on = d is not None and d.place.anchor == anchor
            b.configure(style="On.Anchor.TButton" if on else "Anchor.TButton")
        area, measured = display_area(self.settings)
        aw, ah = area[2] - area[0], area[3] - area[1]
        info = "Sheet %s: %.1f x %.1f mm" % (
            '"%s"' % self.settings["feuille"] if measured else "", aw, ah)
        if not d:
            self.size_info.configure(text=info)
            self.status.configure(text="")
            self.update_buttons()
            return

        pl = d.place
        best = fill_scale(d, pl.quarter, area)
        w, h = placed_size(d, replace(pl, scale=best))
        info += "\nLargest size: %.1f x %.1f mm (%.0f %%)" % (w, h, best * 100)
        turned = fill_scale(d, pl.quarter + 1, area)
        if turned > best * 1.02:
            info += "\nRotated 90°: up to %.0f %%" % (turned * 100)
        secs = estimate(d.drawn * pl.scale, d.travel * pl.scale, len(d.paths), self.settings)
        info += "\n%d paths, at least %s" % (len(d.paths), format_time(secs))
        self.size_info.configure(text=info)

        inside = is_inside(d, pl, area)
        if not inside:
            w, h = placed_size(d, pl)
            big = w > aw + 0.01 or h > ah + 0.01
            text = ("Too large for the sheet: click Fill sheet or reduce the size." if big
                    else "Sticks out of the sheet: move it back inside.")
        elif not measured:
            text = "Create a sheet in the Printer tab before converting."
        else:
            text = "Ready to convert."
        good = inside and measured
        self.status.configure(text=text, style="Good.TLabel" if good else "Bad.TLabel")
        self.canvas.itemconfigure("ink", fill=INK if inside else BAD)
        self.canvas.itemconfigure("frame", outline="#8aa4e0" if inside else BAD)
        self.update_buttons()

    def update_buttons(self):
        area, measured = display_area(self.settings)
        d = self.current
        ready = (measured and not self.busy and d is not None
                 and is_inside(d, d.place, area))

        def state(b, on):
            b.state(["!disabled" if on else "disabled"])
        state(self.btn_convert, ready)
        state(self.btn_outline, ready)
        state(self.btn_all, measured and not self.busy and len(self.drawings) > 1)
        state(self.btn_remove, d is not None)
        for b in self.place_widgets:
            state(b, d is not None)
        self.update_printer()

    # --- Printer tab ---
    def build_printer(self):
        p = self.page_printer
        p.columnconfigure(1, weight=1)
        p.rowconfigure(0, weight=1)
        wrap = int(300 * self.zoom)
        left = ttk.Frame(p, style="Card.TFrame", padding=14)
        left.grid(row=0, column=0, sticky="ns", pady=(8, 0))

        def title(text):
            ttk.Label(left, text=text, style="Title.TLabel").pack(anchor="w", pady=(0, 3))

        def card_row(gap=10):
            row = ttk.Frame(left, style="Card.TFrame")
            row.pack(fill="x", pady=(0, gap))
            return row

        title("1. Connection")
        row = card_row(4)
        self.port_box = ttk.Combobox(row, width=26, state="readonly")
        self.port_box.pack(side="left")
        self.btn_ports = ttk.Button(row, text="↻", width=3, command=self.list_ports)
        self.btn_ports.pack(side="left", padx=4)
        row = card_row(4)
        self.speed_box = ttk.Combobox(row, width=9, state="readonly", values=("115200", "250000"))
        self.speed_box.current(0)
        self.speed_box.pack(side="left")
        self.btn_connect = ttk.Button(row, text="Connect", command=self.toggle_link)
        self.btn_connect.pack(side="left", padx=4)
        self.printer_info = ttk.Label(left, style="Muted.TLabel", wraplength=wrap, justify="left")
        self.printer_info.pack(anchor="w", pady=(0, 10))

        title("2. Auto home and moves")
        row = card_row(4)
        self.jog_step = tk.StringVar(value="1")
        ttk.Label(row, text="Step (mm)", style="Card.TLabel").pack(side="left")
        for s in ("0.1", "1", "10", "50"):
            ttk.Radiobutton(row, text=s, value=s, variable=self.jog_step,
                            style="Card.TRadiobutton").pack(side="left", padx=4)
        row = card_row(4)
        self.manual_widgets = []

        def button(parent, text, command, **kw):
            b = ttk.Button(parent, text=text, command=command, **kw)
            self.manual_widgets.append(b)
            return b
        pad = ttk.Frame(row, style="Card.TFrame")
        pad.pack(side="left")
        for text, r, col, axis, sign in (("Y+", 0, 1, "Y", 1), ("X-", 1, 0, "X", -1),
                                         ("X+", 1, 2, "X", 1), ("Y-", 2, 1, "Y", -1),
                                         ("Z+", 0, 4, "Z", 1), ("Z-", 2, 4, "Z", -1)):
            button(pad, text, lambda a=axis, s=sign: self.jog(a, s), width=7).grid(
                row=r, column=col, padx=1, pady=1)
        button(pad, "Home", lambda: self.printer_do("home", self.settings), width=7).grid(
            row=1, column=1, padx=1, pady=1)
        pad.columnconfigure(3, minsize=int(18 * self.zoom))
        title("3. Sheet")
        self.sheet_box = ttk.Combobox(left, state="readonly")
        self.sheet_box.pack(fill="x", pady=(0, 4))
        self.sheet_box.bind("<<ComboboxSelected>>", self.pick_sheet)
        row = card_row(4)
        self.btn_new = ttk.Button(row, text="New", command=self.new_sheet)
        self.btn_edit = ttk.Button(row, text="Edit", command=self.edit_sheet)
        self.btn_delete = ttk.Button(row, text="Delete", command=self.delete_sheet)
        for b in (self.btn_new, self.btn_edit, self.btn_delete):
            b.pack(side="left", expand=True, fill="x", padx=(0, 4))
        self.corner_info = ttk.Label(left, style="Muted.TLabel", wraplength=wrap, justify="left")
        self.corner_info.pack(anchor="w")
        # Only shown while a sheet is being created or modified.
        self.edit_frame = ttk.Frame(left, style="Card.TFrame")
        row = ttk.Frame(self.edit_frame, style="Card.TFrame")
        row.pack(fill="x", pady=(4, 4))
        self.corner_buttons = []
        for prefix, text in (("coin_bg", "Bottom-left here"), ("coin_hd", "Top-right here")):
            b = ttk.Button(row, text=text, command=lambda q=prefix: self.printer_do(
                "corner", q, self.editing.get("plus_bas")))
            b.pack(side="left", expand=True, fill="x", padx=(0, 4))
            self.corner_buttons.append(b)
        row = ttk.Frame(self.edit_frame, style="Card.TFrame")
        row.pack(fill="x")
        self.btn_save_sheet = ttk.Button(row, text="Save", style="Accent.TButton",
                                         command=self.save_sheet)
        self.btn_save_sheet.pack(side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(row, text="Cancel", command=self.cancel_sheet).pack(
            side="left", expand=True, fill="x", padx=(0, 4))

        self.btn_emergency = ttk.Button(left, text="EMERGENCY STOP", style="Danger.TButton",
                                        command=self.emergency)
        self.btn_emergency.pack(side="bottom", fill="x", pady=(8, 0))

        right = ttk.Frame(p, style="Card.TFrame", padding=14)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0), pady=(8, 0))
        self.job_info = ttk.Label(right, style="Title.TLabel")
        self.job_info.pack(anchor="w")
        bar = ttk.Frame(right, style="Card.TFrame")
        bar.pack(side="bottom", fill="x")
        self.btn_draw = ttk.Button(bar, text="Draw", style="Accent.TButton",
                                   command=lambda: self.start_job(False))
        self.btn_test = ttk.Button(bar, text="Outline test (pen up)",
                                   command=lambda: self.start_job(True))
        self.btn_pause = ttk.Button(bar, text="Pause", command=self.toggle_pause)
        self.btn_stop = ttk.Button(bar, text="Stop", command=self.stop_job)
        for b in (self.btn_draw, self.btn_test, self.btn_pause, self.btn_stop):
            b.pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Copy sent G-code", command=self.copy_log).pack(side="right")
        row = ttk.Frame(right, style="Card.TFrame")
        row.pack(side="bottom", fill="x", pady=(0, 10))
        ttk.Label(row, text="Speed", style="Title.TLabel").pack(side="left")
        ttk.Label(row, text="slow", style="Muted.TLabel").pack(side="left", padx=(12, 4))
        self.speed_scale = ttk.Scale(row, from_=0, to=len(SPEEDS) - 1, command=self.pick_speed)
        self.speed_scale.pack(side="left", fill="x", expand=True)
        ttk.Label(row, text="insane", style="Muted.TLabel").pack(side="left", padx=4)
        self.speed_info = ttk.Label(row, style="Card.TLabel", width=26, anchor="e")
        self.speed_info.pack(side="left", padx=(8, 0))
        self.job_status = ttk.Label(right, style="Muted.TLabel")
        self.job_status.pack(side="bottom", anchor="w", pady=(2, 8))
        self.job_bar = ttk.Progressbar(right, maximum=100)
        self.job_bar.pack(side="bottom", fill="x", pady=(8, 0))
        self.printer_view = BedView(right, width=200, height=200)
        self.printer_view.pack(fill="both", expand=True, pady=(6, 0))
        self.printer_view.bind("<Configure>", lambda e: self.draw_printer())

        self.printer_log = tk.Text(p, height=5, state="disabled", wrap="word", relief="flat",
                                   bg=CARD, fg=TEXT, font=("Consolas", 9), padx=10, pady=6)
        self.printer_log.grid(row=1, column=0, columnspan=2, sticky="we", pady=(10, 0))
        self.colour_log(self.printer_log)
        self.ports = []
        self.list_ports()

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.printer_log.get("1.0", "end"))

    def list_ports(self):
        if not SERIAL_OK:
            return
        # The USB chips of the Ender 3 boards are listed first.
        self.ports = sorted(list_ports.comports(), key=lambda q: (
            not re.search("CH340|USB|CP210|FTDI", q.description or "", re.I), q.device))
        self.port_box.configure(values=[
            q.device if q.device in (q.description or "") and len(q.description) < 5
            else "%s  %s" % (q.device, q.description) for q in self.ports])
        if self.ports:
            self.port_box.current(0)
        else:
            self.port_box.set("")
        self.update_printer()

    def toggle_link(self):
        if self.link:
            self.link.close()
            return
        i = self.port_box.current()
        if i < 0:
            return
        device, speed = self.ports[i].device, int(self.speed_box.get())
        self.connect(lambda: serial.Serial(device, speed, timeout=0.1, write_timeout=5))

    def connect(self, open_port):
        self.pstate = {}
        self.job = None
        self.link = PrinterLink(open_port, lambda kind, data: self.messages.put((kind, data)))
        self.draw_printer()
        self.update_printer()

    def printer_event(self, kind, data):
        if kind == "plog":
            self.write_log(*data, log=self.printer_log)
        elif kind == "pstate":
            self.pstate = data
            self.draw_head()
        elif kind == "pprogress":
            self.show_progress(*data)
        elif kind == "pcorner":
            prefix, x, y, here, z = data
            if self.editing:
                before = self.editing.get("plus_bas")
                self.editing["z_fin_course"] = self.editing["plus_bas"] = z
                self.corner_vars[prefix].set("X:%.2f Y:%.2f" % (x, y))
                self.write_log("Corner read: X%.2f Y%.2f, pen %.2f mm above the endstop." % (x, y, abs(here)), "ok", self.printer_log)
                if before is not None and abs(before - here) > 0.3:
                    self.write_log("The two corners are not at the same height (%.2f mm apart): "
                                   "the lowest one is kept for Z=0."
                                   % abs(before - here), "error", self.printer_log)
        elif kind == "pjob":
            self.job, self.job_done = data, 0
            self.job_bar.configure(value=0)
            self.job_status.configure(text="Starting…")
            self.draw_printer()
            if self.link:
                self.link.start_job(data, dict(self.settings))
                self.pstate = dict(self.pstate, job="run")
        elif kind == "pclosed":
            self.link = None
            if self.pstate.get("job"):
                self.job_status.configure(text="Interrupted. The pen may still be on the paper.")
            self.pstate = {}
            self.write_log(data or "Disconnected.", "error" if data else "info",
                           self.printer_log)
            self.draw_printer()
        self.update_printer()

    # --- Speed ---
    def speed_level(self):
        """Index of the level that matches the settings, or None."""
        now = tuple(self.settings[k] for k in SPEED_KEYS)
        return next((i for i, s in enumerate(SPEEDS) if s[1:] == now), None)

    def pick_speed(self, value):
        level = round(float(value))
        if level != self.speed_level():
            for key, v in zip(SPEED_KEYS, SPEEDS[level][1:]):
                self.vars[key].set("%g" % v)
            self.apply_settings()
            if self.link and self.pstate.get("job"):
                self.link.change_speed(dict(self.settings))
        self.show_speed()

    def show_speed(self):
        level = self.speed_level()
        if level is not None and self.speed_scale.get() != level:
            self.speed_scale.configure(value=level)
        self.speed_info.configure(text="%s: %.0f mm/s" % (
            "Custom" if level is None else SPEEDS[level][0],
            self.settings["vitesse_dessin"] / 60))

    # --- Sheets ---
    def pick_sheet(self, _event=None):
        self.sheet_box.selection_clear()
        self.change_sheet(find_sheet(self.settings, self.sheet_box.get()))

    def change_sheet(self, sheet):
        """Use a sheet everywhere: display, placement, printer, file."""
        before = display_area(self.settings)
        use_sheet(self.settings, sheet)
        if not save_settings(self.settings):
            self.write_log("The settings file could not be written.", "error",
                           self.printer_log)
        if self.link:
            self.link.do(self.link.change_sheet, self.settings["z_fin_course"])
        self.show_corners()
        self.area_changed(before)

    def new_sheet(self):
        name = simpledialog.askstring("New sheet", "Name of the sheet:",
                                      parent=self.root)
        name = (name or "").strip()[:40]
        if not name:
            return
        if find_sheet(self.settings, name):
            messagebox.showerror("New sheet", '"%s" already exists. Choose another name, '
                                                     "or use Edit." % name)
            return
        self.editing = {"nom": name, "nouvelle": True, "z_fin_course": 0.0}
        for var in self.corner_vars.values():
            var.set("")
        self.sheet_mode()

    def edit_sheet(self):
        sheet = find_sheet(self.settings, self.settings["feuille"])
        if sheet:
            self.editing = dict(sheet, nouvelle=False)
            self.sheet_mode()

    def save_sheet(self):
        """Keep the two corners read or typed for the sheet being edited."""
        sheet = {"nom": self.editing["nom"], "z_fin_course": self.editing["z_fin_course"]}
        try:
            for prefix, label in CORNERS:
                try:
                    x, y = parse_corner(self.corner_vars[prefix].get())
                except ValueError:
                    raise ValueError("%s: not set yet." % label) from None
                sheet[prefix + "_x"], sheet[prefix + "_y"] = x, y
            usable_area(sheet)
        except ValueError as e:
            messagebox.showerror("Sheet", str(e))
            return
        old = find_sheet(self.settings, sheet["nom"])
        sheets = [sheet if s is old else s for s in self.settings["feuilles"]]
        self.settings["feuilles"] = sheets if old else sheets + [sheet]
        self.editing = None
        self.change_sheet(sheet)
        self.sheet_mode()
        self.write_log('Sheet "%s" saved.' % sheet["nom"], "ok", self.printer_log)

    def cancel_sheet(self):
        self.editing = None
        self.change_sheet(find_sheet(self.settings, self.settings["feuille"]))
        self.sheet_mode()

    def delete_sheet(self):
        sheet = find_sheet(self.settings, self.settings["feuille"])
        if sheet and messagebox.askyesno("Delete", 'Delete the sheet "%s"?'
                                         % sheet["nom"]):
            self.settings["feuilles"] = [s for s in self.settings["feuilles"] if s is not sheet]
            self.change_sheet((self.settings["feuilles"] or [None])[0])

    def show_corners(self):
        for prefix, _ in CORNERS:
            x, y = self.settings[prefix + "_x"], self.settings[prefix + "_y"]
            self.corner_vars[prefix].set("" if x is None else "X:%.2f Y:%.2f" % (x, y))

    def sheet_mode(self):
        """Show or hide what is needed to define the corners."""
        if self.editing:
            self.edit_frame.pack(fill="x", after=self.corner_info)
        else:
            self.edit_frame.pack_forget()
        for e in self.corner_entries:
            e.state(["!disabled" if self.editing else "disabled"])
        self.update_printer()

    def printer_do(self, name, *args):
        if self.link and (name == "corner" or self.settings_ok()):
            args = [dict(a) if a is self.settings else a for a in args]
            self.link.do(getattr(self.link, name), *args)

    def jog(self, axis, sign):
        self.printer_do("jog", axis, sign * float(self.jog_step.get()), self.settings)

    def emergency(self):
        if self.link:
            self.link.emergency()

    def start_job(self, outline):
        d = self.current
        if not self.link or not d or not self.settings_ok():
            return
        name = self.settings["feuille"]
        text = ('Chosen sheet: "%s".\n\n' % name) + (
                "The pen goes around the drawing, %g mm above the paper.\n\nStart?"
                % self.settings["z_contour"] if outline else
                "Check that the sheet is in place and that nothing blocks the bed.\nKeep the "
                "power switch within reach.\n\nStart drawing?")
        if messagebox.askyesno("Start", text):
            self.run_job(self.build_job, d, replace(d.place), dict(self.settings), outline)

    def build_job(self, d, pl, c, outline):
        try:
            job = Job(make_gcode(d, pl, c, outline, home=False)[0], os.path.basename(d.source), outline)
            job.check_limits(c)
            self.messages.put(("pjob", job))
        except Exception as e:  # noqa: BLE001
            self.messages.put(("plog", (str(e), "error")))

    def toggle_pause(self):
        if self.link:
            if self.link.pausing.is_set():
                self.link.pausing.clear()
            else:
                self.link.pausing.set()
                self.job_status.configure(text="Pausing: finishing the moves already sent…")
            self.update_printer()

    def stop_job(self):
        if self.link:
            self.link.stop()
            self.job_status.configure(text="Stopping: finishing the moves already sent…")

    def show_progress(self, done, elapsed):
        job = self.job
        if not job:
            return
        self.printer_view.draw_track(job, self.job_done, done, DONE, "progress")
        self.job_done = done
        share = job.times[done - 1] / job.times[-1] if job.times[-1] else 1
        text = "%.0f %%, %s elapsed" % (share * 100, format_time(elapsed))
        if 0.03 < share < 1:
            text += ", about %s left" % format_time(elapsed * (1 - share) / share)
        self.job_bar.configure(value=share * 100)
        self.job_status.configure(text=text)
        self.draw_head(job.track[done - 1])

    def draw_printer(self):
        cv = self.printer_view
        cv.draw_bed(self.settings)
        if self.job:
            cv.draw_track(self.job, 0, len(self.job.track), WAITING, "job")
            cv.draw_track(self.job, 0, self.job_done, DONE, "progress")
        elif self.current:
            self.draw_paths(self.current, cv)
        self.draw_head()

    def draw_head(self, pos=None):
        """Show where the pen is."""
        cv = self.printer_view
        cv.delete("head")
        pos = pos or self.pstate.get("pos")
        if pos and None not in pos and self.pstate.get("homed"):
            x, y = cv.to_screen(pos[0], pos[1])
            r = 6 * self.zoom
            cv.create_oval(x - r, y - r, x + r, y + r, outline=BAD, width=2, tags=("head",))
            cv.create_line(x - r, y, x + r, y, fill=BAD, tags=("head",))
            cv.create_line(x, y - r, x, y + r, fill=BAD, tags=("head",))

    def update_printer(self):
        self.show_speed()
        s, d = self.pstate, self.current
        ready, job = bool(s.get("ready")), s.get("job")
        area, measured = display_area(self.settings)
        fits = d is not None and is_inside(d, d.place, area)

        def state(b, on):
            b.state(["!disabled" if on else "disabled"])
        if not SERIAL_OK:
            info, style = "Missing library: python -m pip install pyserial", "Bad.TLabel"
        elif self.link and not ready:
            info, style = "Connecting… (up to 15 s)", "Muted.TLabel"
        elif not ready:
            info = ("Not connected. Close Pronterface first." if self.ports else
                    "No port found. Plug in and turn on the printer, then ↻.")
            style = "Muted.TLabel"
        elif not s["homed"]:
            info, style = "Connected. Click Home.", "Good.TLabel"
        else:
            info, style = "Ready. X%.1f Y%.1f Z%.1f" % s["pos"], "Good.TLabel"
        self.printer_info.configure(text=info, style=style)

        self.btn_connect.configure(text="Disconnect" if self.link else "Connect")
        state(self.btn_connect, not job and (ready or (not self.link and bool(self.ports))))
        for b in (self.btn_ports, self.port_box, self.speed_box):
            state(b, not self.link and SERIAL_OK)
        for b in self.manual_widgets:
            state(b, ready and not job)
        for b in self.corner_buttons:
            state(b, ready and not job and s["homed"] and self.editing)
        names = [q["nom"] for q in self.settings["feuilles"]]
        self.sheet_box.configure(values=names)
        self.sheet_box.set(self.editing["nom"] if self.editing else self.settings["feuille"])
        free = not job and not self.editing
        state(self.sheet_box, free and bool(names))
        state(self.btn_new, free)
        state(self.btn_edit, free and measured)
        state(self.btn_delete, free and measured)
        go = (ready and not job and not self.busy and measured and fits and not self.editing
              and s["homed"])
        state(self.btn_draw, go)
        state(self.btn_test, go)
        state(self.btn_pause, bool(job))
        state(self.btn_stop, bool(job))
        state(self.btn_emergency, self.link is not None)
        self.btn_pause.configure(
            text="Resume" if self.link and job and self.link.pausing.is_set() else "Pause")
        if job == "pause":
            self.job_status.configure(text="Paused, pen up. Do not move the paper.")

        if job:
            text = "Drawing: " + self.job.name if self.job else ""
        elif not d:
            text = "Open a drawing in the Convert tab"
        else:
            text = "%s, %.1f x %.1f mm" % (os.path.basename(d.source), *placed_size(d, d.place))
            if not measured:
                text += " (create a sheet first)"
            elif not fits:
                text += " (does not fit the sheet)"
        self.job_info.configure(text=text)
        if self.editing:
            done = [label for prefix, label in CORNERS if self.corner_vars[prefix].get().strip()]
            text = ('%s "%s": put the pen on the paper at each corner, then click. The lowest '
                    "height becomes Z=0.\nSet: %s"
                    % ("New sheet" if self.editing["nouvelle"] else "Edit",
                       self.editing["nom"], ", ".join(done).lower() or "nothing"))
        elif measured:
            text = ("%.1f x %.1f mm\nZ=0: %.2f mm above the endstop"
                    % (area[2] - area[0], area[3] - area[1],
                       abs(self.settings["z_fin_course"])))
        else:
            text = "No sheet yet: click New."
        self.corner_info.configure(text=text)

    # --- Settings tab ---
    def build_settings(self):
        p = self.page_settings
        p.columnconfigure(1, weight=1)
        p.rowconfigure(0, weight=1)
        left = ttk.Frame(p, style="Card.TFrame", padding=14)
        left.grid(row=0, column=0, sticky="ns", pady=(8, 0))
        right = ttk.Frame(p, style="Card.TFrame", padding=14)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0), pady=(8, 0))

        self.vars, self.corner_vars, self.corner_entries = {}, {}, []
        ttk.Label(left, text="Settings", style="Title.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        for r, (key, label, hint, _) in enumerate(FIELDS, 1):
            var = self.vars[key] = tk.StringVar(value="%g" % self.settings[key])
            ttk.Label(left, text=label, style="Card.TLabel").grid(row=r, column=0, sticky="w")
            ttk.Entry(left, textvariable=var, width=9, justify="right").grid(
                row=r, column=1, padx=8, pady=3)
            ttk.Label(left, text=hint, style="Muted.TLabel", font=("Segoe UI", 9)).grid(
                row=r, column=2, sticky="w")
        r = len(FIELDS) + 1
        self.var_shrink = tk.BooleanVar(value=self.settings["reduire"])
        ttk.Checkbutton(left, text="Shrink automatically if the drawing is too large",
                        variable=self.var_shrink, style="Card.TCheckbutton").grid(
            row=r, column=0, columnspan=3, sticky="w", pady=8)
        ttk.Label(left, text="Output folder (empty = same folder as the source file)",
                  style="Card.TLabel").grid(row=r + 1, column=0, columnspan=3, sticky="w")
        row = ttk.Frame(left, style="Card.TFrame")
        row.grid(row=r + 2, column=0, columnspan=3, sticky="we", pady=4)
        self.var_folder = tk.StringVar(value=self.settings["dossier_sortie"])
        ttk.Entry(row, textvariable=self.var_folder).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse…", command=self.choose_folder).pack(side="left", padx=(6, 0))
        ttk.Button(left, text="Reset to defaults", command=self.reset).grid(
            row=r + 3, column=0, sticky="w", pady=(10, 0))
        self.save_info = ttk.Label(left, style="Muted.TLabel", justify="left",
                                   text="Changes are saved automatically.",
                                   wraplength=int(420 * self.zoom))
        self.save_info.grid(row=r + 4, column=0, columnspan=3, sticky="w", pady=(8, 0))

        ttk.Label(right, text="Sheet",
                  style="Title.TLabel").pack(anchor="w")
        steps = ("Sheets are created and chosen in the Printer tab, step 3.\nWhile creating one, "
                 "you can also type the corners here, for example X:30 Y:27.")
        ttk.Label(right, text=steps, justify="left", style="Muted.TLabel").pack(
            anchor="w", pady=6)
        form = ttk.Frame(right, style="Card.TFrame")
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        for i, (prefix, label) in enumerate(CORNERS):
            var = self.corner_vars[prefix] = tk.StringVar()
            var.trace_add("write", lambda *_: self.editing and self.update_printer())
            ttk.Label(form, text=label, style="Card.TLabel").grid(row=i, column=0, sticky="w")
            e = ttk.Entry(form, textvariable=var)
            e.grid(row=i, column=1, sticky="we", padx=8, pady=3)
            e.state(["disabled"])
            self.corner_entries.append(e)
        self.show_corners()
        self.area_info = ttk.Label(right, style="Muted.TLabel")
        self.area_info.pack(anchor="w", pady=6)
        self.area_view = BedView(right, height=200, width=200)
        self.area_view.pack(fill="both", expand=True)
        self.area_view.bind("<Configure>", lambda e: self.show_area())

        for var in (*self.vars.values(), self.var_shrink, self.var_folder):
            var.trace_add("write", self.settings_edited)

    def settings_edited(self, *_):
        if self.save_job is not None:
            self.root.after_cancel(self.save_job)
        self.save_job = self.root.after(400, self.apply_settings)

    def read_form(self):
        new = {"dossier_sortie": self.var_folder.get().strip(),
               "reduire": bool(self.var_shrink.get())}
        for key, _, _, _ in FIELDS:
            new[key] = check_number(key, self.vars[key].get())
        return new

    def apply_settings(self):
        """Check, use and save what is typed in the Settings tab."""
        if self.save_job is None:
            return
        self.root.after_cancel(self.save_job)
        self.save_job = None
        try:
            new = self.read_form()
        except ValueError as e:
            self.settings_error = str(e)
            self.save_info.configure(text="Not saved. " + str(e), style="Bad.TLabel")
            return
        self.settings_error = None
        before = display_area(self.settings)
        self.settings.update(new)
        if save_settings(self.settings):
            self.save_info.configure(text="Saved.", style="Good.TLabel")
        else:
            self.save_info.configure(text="In use, but the settings file could not be written.",
                                     style="Bad.TLabel")
        self.area_changed(before)

    def area_changed(self, before):
        """Place the drawings again if the area is not the same, and redraw."""
        area, measured = display_area(self.settings)
        if (area, measured) != before:
            for d in self.drawings:
                if d.place.auto:
                    d.place = auto_place(d, area, self.settings["reduire"])
                else:
                    apply_anchor(d, d.place, area)
        self.show_area()
        self.refresh()

    def show_area(self):
        area, measured = self.area_view.draw_bed(self.settings)
        if measured:
            w, h = area[2] - area[0], area[3] - area[1]
            text = ('"%s": %.1f x %.1f mm. Use this as page size in Inkscape.'
                    % (self.settings["feuille"], w, h))
            self.area_view.create_text(
                *self.area_view.to_screen((area[0] + area[2]) / 2, (area[1] + area[3]) / 2),
                text="%.1f x %.1f mm" % (w, h), fill=ACCENT, font=("Segoe UI", 12, "bold"))
        else:
            text = "No sheet chosen."
        self.area_info.configure(text=text)

    def choose_folder(self):
        d = filedialog.askdirectory(title="Output folder")
        if d:
            self.var_folder.set(d)

    def reset(self):
        # The saved sheets are kept on purpose.
        self.var_folder.set(DEFAULTS["dossier_sortie"])
        self.var_shrink.set(DEFAULTS["reduire"])
        for key, _, _, _ in FIELDS:
            self.vars[key].set("%g" % DEFAULTS[key])

    def close(self):
        if self.pstate.get("job") and not messagebox.askyesno(
                "Quit", "A drawing is in progress. Stop it and quit?"):
            return
        self.apply_settings()
        if self.link:   # lift the pen and give the printer back its limits
            self.link.close()
            self.link.thread.join(15)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    Application().run()
