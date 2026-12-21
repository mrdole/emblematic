"""Name tags for bags, shelves and drawers: strap hole | printed QR code | name (1-2 lines) | logo or icon, on one
rounded plate that prints flat with no supports.

Layers: plate 0-3 mm; QR square + dots inlaid flush 3-4; outline round letters and logo 3-4; letters + logo 3-5.
Every part names its own filament slot (1-4). plan() makes the 2D regions (mm, y up), build() the 3MF.
Slots can come from Spoolman (SPOOLMAN_URL): the spools whose location is "Slot 1".."Slot 4", with the OrcaSlicer
filament preset that goes with each (templates/filaments.json).
"""
from __future__ import annotations

import html
import io
import json
import os
import re
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import qrcode
import shapely
import uharfbuzz as hb
from PIL import Image
from shapely import affinity
from shapely.geometry import Point, Polygon, box

import badge

HERE = Path(__file__).resolve().parent
FONT_DIR = HERE / "fonts"
FONTS = {"Titan One": "TitanOne-Regular.ttf", "Squada One": "SquadaOne-Regular.ttf", "Bebas Neue": "BebasNeue-Regular.ttf",
         "Black Ops One": "BlackOpsOne-Regular.ttf", "Russo One": "RussoOne-Regular.ttf", "Pacifico": "Pacifico.ttf"}
BED = 240                                  # longest tag (256 mm bed less a margin)
GROW, CORNER, HOLE, WALL = 3, 6, 6, 5      # plate past the letters, plate corners, strap hole, plastic round it
QM, QUIET = 1.2, 2                         # QR dot size (3 nozzle widths), light border in dots
Z_BASE, Z_FLAT, Z_TOP = 3, 4, 5
EMPTY = shapely.GeometryCollection()
FALLBACK = [{"colour": c, "material": "PLA", "name": "", "grams": None, "preset": ""} for c in ("#1b1b1b", "#0000ff", "#ff0000", "#ffffff")]


# ---------------------------------------------------------------- text

class _Pen:
    """Glyph outlines as point rings (curves sampled)."""
    def __init__(self):
        self.rings, self.p = [], None

    def moveTo(self, p):
        self.rings.append([p])
        self.p = p

    def lineTo(self, p):
        self.rings[-1].append(p)
        self.p = p

    def _curve(self, pts, n=10):
        c = np.asarray([self.p, *pts], float)
        for t in np.linspace(0, 1, n + 1)[1:]:
            q = c
            while len(q) > 1:
                q = q[:-1] * (1 - t) + q[1:] * t
            self.rings[-1].append(tuple(q[0]))
        self.p = tuple(pts[-1])

    def curveTo(self, *pts):
        self._curve(pts)

    def qCurveTo(self, *pts):
        for i, c in enumerate(pts[:-1]):        # implied on-curve points between off-curve ones
            end = pts[-1] if i == len(pts) - 2 else ((c[0] + pts[i + 1][0]) / 2, (c[1] + pts[i + 1][1]) / 2)
            self._curve([c, end])

    def closePath(self):
        pass

    endPath = closePath


@lru_cache
def _font(file):
    face = hb.Face(hb.Blob.from_file_path(str(FONT_DIR / file)))
    return hb.Font(face), face.upem


@lru_cache(maxsize=4000)
def _glyph(file, gid):
    font, _ = _font(file)
    pen = _Pen()
    font.draw_glyph_with_pen(gid, pen)
    polys = [Polygon(r) for r in pen.rings if len(r) >= 3]
    if not polys:
        return EMPTY
    sign = lambda p: p.exterior.is_ccw
    outer = sign(max(polys, key=lambda p: p.area))
    add = shapely.unary_union([p.buffer(0) for p in polys if sign(p) == outer])
    cut = shapely.unary_union([p.buffer(0) for p in polys if sign(p) != outer])
    return add.difference(cut)


def text_shape(s, file, size):
    """-> (shape with the pen's start at x 0 and baseline at y 0, advance width in mm, characters the font lacks)."""
    font, upem = _font(file)
    buf = hb.Buffer()
    buf.add_str(s)
    buf.guess_segment_properties()
    hb.shape(font, buf)
    k = size * 100 / 72 / upem                  # the size people know from OpenSCAD: about the height of a capital
    out, x, missing = [], 0, set()
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
        if info.codepoint == 0:
            missing.add(s[info.cluster])
        g = _glyph(file, info.codepoint)
        if not g.is_empty:
            out.append(affinity.translate(g, x + pos.x_offset, pos.y_offset))
        x += pos.x_advance
    return affinity.scale(shapely.unary_union(out) if out else EMPTY, k, k, origin=(0, 0)), x * k, missing


@lru_cache
def icons() -> dict:
    return dict(ln.split() for ln in (FONT_DIR / "MaterialIcons-Regular.codepoints").read_text().splitlines() if ln.strip())


def pixel_art(data: bytes) -> badge.Analysis | None:
    """A small see-through icon (up to 64 px, or such an icon blown up in whole pixels) as exact squares, or None.
    Tracing would round its pixels off."""
    try:
        a = np.asarray(Image.open(io.BytesIO(data)).convert("RGBA"))
    except OSError:
        return None
    solid = a[..., 3] > 127
    if solid.all() or not solid.any():
        return None
    r, c = np.nonzero(solid)
    a = a[r.min():r.max() + 1, c.min():c.max() + 1]
    h, w = a.shape[:2]
    for k in range(min(h, w), 1, -1):
        if h % k == 0 and w % k == 0 and (a == a[::k, ::k].repeat(k, 0).repeat(k, 1)).all():
            a = a[::k, ::k]
            break
    if max(a.shape[:2]) > 64:
        return None
    solid = a[..., 3] > 127
    px = a[solid][:, :3].astype(int)
    c = badge._kmeans(px, min(4, len(np.unique(px, axis=0))))
    near = ((px[:, None, :] - c[None]) ** 2).sum(-1).argmin(1)
    ys, xs = np.nonzero(solid)
    return badge.analyze_vector([("#%02x%02x%02x" % tuple(int(v) for v in c[j]),
                                  shapely.unary_union([box(x, y, x + 1, y + 1) for x, y in zip(xs[near == j], ys[near == j])]))
                                 for j in range(len(c)) if (near == j).any()], False)


# ---------------------------------------------------------------- filament slots

@lru_cache
def presets() -> dict:
    p = HERE / "templates" / "filaments.json"
    return json.loads(p.read_text()) if p.exists() else {}


def slots() -> dict:
    """{slots: [4 x {colour, material, name, grams, preset}], source, note}. An empty slot has material ""."""
    url = os.environ.get("SPOOLMAN_URL", "").rstrip("/")
    if not url:
        return {"slots": FALLBACK, "source": "default", "note": "Set the four colours to the filament you have loaded."}
    try:
        spools = json.load(urllib.request.urlopen(f"{url}/api/v1/spool", timeout=5))
    except (OSError, ValueError):
        return {"slots": FALLBACK, "source": "default", "note": "Spoolman didn't answer: check the four colours yourself."}
    out = [{"colour": "#808080", "material": "", "name": "empty", "grams": None, "preset": ""} for _ in range(4)]
    for s in spools:
        m = re.fullmatch(r"Slot ([1-4])", s.get("location") or "")
        if not m or s.get("archived"):
            continue
        f = s["filament"]
        vendor, mat = (f.get("vendor") or {}).get("name") or "", f.get("material") or "PLA"
        try:
            tuned = json.loads((f.get("extra") or {}).get("tuned_preset") or "null")
        except ValueError:
            tuned = None
        tries = [tuned, f"{vendor} {mat} @ECC", f"Elegoo {mat} @ECC"]
        out[int(m[1]) - 1] = {
            "colour": "#" + (f.get("color_hex") or "808080").lower()[:6], "material": mat,
            "name": " ".join(x for x in (vendor, mat) if x), "grams": round(s.get("remaining_weight") or 0),
            "preset": next((p for p in tries if p and p in presets()), "")}
    return {"slots": out, "source": "spoolman", "note": ""}


def project_settings(slot_list) -> dict:
    """OrcaSlicer project settings with each slot's own filament preset (temperatures, flow...) and colour."""
    s = badge.settings_for("pla", [x["colour"] for x in slot_list])
    for i, x in enumerate(slot_list):
        p = presets().get(x.get("preset") or "")
        if not p:
            continue
        for k, v in p.items():
            if isinstance(s.get(k), list) and len(s[k]) == 4 and v != "":
                s[k][i] = v
        s["filament_settings_id"][i] = x["preset"]
    s["filament_colour"] = [x["colour"].upper() for x in slot_list]
    s["flush_multiplier"] = ["1.0"]
    return s


# ---------------------------------------------------------------- the tag

@dataclass
class TagOptions:
    name: str
    name2: str = ""
    qr: str = ""
    icon: str = ""                  # a Material icon name; ignored when there's a logo
    font: str = "Titan One"
    size: float = 16
    logo_size: float = 24           # longest side, mm
    outline: float = 1.2
    hole: bool = True
    base: int = 3                   # filament slots, 1-4
    letters: int = 4
    outline_slot: int = 2
    qr_light: int = 4
    qr_dark: int = 2
    logo: list = field(default_factory=list)      # a slot per logo colour, "none" = leave out; [] = choose for me


def _rgb(h):
    return np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], float)


def _lum(h):
    return float(_rgb(h) @ [0.299, 0.587, 0.114])


def logo_slots(palette, opt: TagOptions, slot_list) -> list:
    """The slot each logo colour goes to by itself: one colour = like the letters; else the nearest of the filaments
    the tag uses anyway (letters, outline), so the logo adds no filament changes."""
    if len(palette) == 1:
        return [opt.letters]
    use = list(dict.fromkeys([opt.letters, opt.outline_slot]))
    out = [min(use, key=lambda n: abs(_lum(slot_list[n - 1]["colour"]) - _lum(h))) for h, _ in palette]
    return out if opt.letters in out else [opt.letters] * len(out)     # all dark: a silhouette reads better


def _round_rect(x0, y0, x1, y1, r):
    return box(x0 + r, y0 + r, x1 - r, y1 - r).buffer(r, quad_segs=16)


def plan(opt: TagOptions, slot_list, an: badge.Analysis | None = None) -> dict:
    """-> {parts: [(name, shape, z0, z1, slot)], w, h, warnings, logo}"""
    warnings = []
    lines = [t for t in (" ".join(opt.name.split()), " ".join(opt.name2.split())) if t]
    if not lines:
        raise ValueError("give the tag a name")
    file = FONTS[opt.font]
    shaped = [text_shape(t, file, opt.size) for t in lines]
    missing = sorted(set().union(*(m for _, _, m in shaped)))
    if missing:
        warnings.append(f"{opt.font} has no {' '.join(missing)}: it prints as a box, pick another font")
    if any(g.is_empty for g, _, _ in shaped):
        raise ValueError("nothing in that name can be printed")
    ys = [opt.size * 0.65, -opt.size * 0.65] if len(lines) == 2 else [0]
    text = shapely.unary_union([affinity.translate(g, -adv / 2, y - (g.bounds[1] + g.bounds[3]) / 2)
                                for (g, adv, _), y in zip(shaped, ys)])
    tx0, ty0, tx1, ty1 = text.bounds
    g = GROW + opt.outline
    half = max(-ty0, ty1) + g

    # logo or icon, right of the name
    regions, logo_map = {}, []
    if an is not None:
        logo_map = opt.logo if len(opt.logo) == len(an.palette) else logo_slots(an.palette, opt, slot_list)
        an, fil = badge.drop_colours(an, [str(x) for x in logo_map])
        fil = [str(x) for x in fil]
        r, c = np.nonzero(an.sil)
        w, h = np.ptp(c) + 1, np.ptp(r) + 1
        order = list(dict.fromkeys(fil))
        lw = opt.logo_size * min(1, w / h)
        notes = []
        _, _, regions, _, _ = badge.partition(an, fil, order, order[0], lw, False, 0.4, warnings=notes)
        if notes:
            warnings.append("some logo details are too small to print at this size")
        regions = {int(k): v for k, v in regions.items() if not v.is_empty}
    elif opt.icon:
        if opt.icon not in icons():
            raise ValueError(f"there is no icon called {opt.icon}")
        shape, _, _ = text_shape(chr(int(icons()[opt.icon], 16)), "MaterialIcons-Regular.ttf", 20)
        a, b, c, d = shape.bounds
        k = opt.logo_size / max(c - a, d - b)
        regions = {opt.letters: affinity.scale(shape, k, k)}
    right = tx1
    if regions:
        x0, y0, x1, y1 = shapely.unary_union(list(regions.values())).bounds
        regions = {k: affinity.translate(v, tx1 + 5 - x0, -(y0 + y1) / 2) for k, v in regions.items()}
        right = tx1 + 5 + x1 - x0
        half = max(half, (y1 - y0) / 2 + g)
    logo = shapely.unary_union(list(regions.values())) if regions else EMPTY

    # QR code and strap hole, left of the name
    left, pad, dots = tx0 - g, EMPTY, EMPTY
    if opt.qr:
        q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=0)
        q.add_data(opt.qr)
        q.make(fit=True)
        m = q.get_matrix()
        n = len(m)
        side = (n + 2 * QUIET) * QM
        cx = left - 3.5 - side / 2
        pad = _round_rect(cx - side / 2, -side / 2, cx + side / 2, side / 2, 1)
        x0, y0 = cx - n * QM / 2, n * QM / 2
        dots = shapely.unary_union([box(x0 + c * QM, y0 - (r + 1) * QM, x0 + (c + 1) * QM, y0 - r * QM)
                                    for r, row in enumerate(m) for c, on in enumerate(row) if on])
        half = max(half, side / 2 + 2.5)
        left = cx - side / 2 - 3
        if n > 25:
            warnings.append("the QR text is long, so the code is big: a shorter link prints and scans better")
        if _lum(slot_list[opt.qr_light - 1]["colour"]) - _lum(slot_list[opt.qr_dark - 1]["colour"]) < 90:
            warnings.append("the QR dots must be much darker than the square behind them, or phones won't read the code")
    elif opt.hole:
        left += 1
    if opt.hole:
        hx = left - HOLE / 2
        left = hx - HOLE / 2 - WALL
        half = max(half, HOLE / 2 + WALL)
    base = _round_rect(left, -half, right + g, half, CORNER)
    if opt.hole:
        base = base.difference(Point(hx, 0).buffer(HOLE / 2, quad_segs=16))
    w, h = right + g - left, 2 * half
    if w > BED:
        raise ValueError(f"this tag would be {w:.0f} mm long and the limit is {BED}: use two lines or smaller letters")

    inked = text.union(logo)
    ring = inked.buffer(opt.outline).difference(inked) if opt.outline else EMPTY
    parts = [("plate", base, 0, Z_BASE, opt.base), ("QR square", pad.difference(dots), Z_BASE, Z_FLAT, opt.qr_light),
             ("QR dots", dots, Z_BASE, Z_FLAT, opt.qr_dark), ("outline", ring, Z_BASE, Z_FLAT, opt.outline_slot),
             ("letters", text, Z_BASE, Z_TOP, opt.letters)]
    # logo colours stand as tall as the letters; the outline's colour stays low, so it reads as a drawn line
    parts += [(f"logo {i + 1}", v, Z_BASE, Z_FLAT if k == opt.outline_slot and len(regions) > 1 else Z_TOP, k)
              for i, (k, v) in enumerate(regions.items())]
    parts = [p for p in parts if not p[1].is_empty]
    used = sorted({p[4] for p in parts})
    for n in used:
        s = slot_list[n - 1]
        if not s["material"]:
            warnings.append(f"slot {n} is empty")
        elif s.get("grams") is not None and s["grams"] < 25:
            warnings.append(f"slot {n} has only {s['grams']} g left")
    if len({slot_list[n - 1]["material"].upper().rstrip("+") for n in used if slot_list[n - 1]["material"]}) > 1:
        warnings.append("this mixes materials that may not stick to each other: pick slots with the same kind of filament")
    cx = (left + right + g) / 2
    parts = [(n, affinity.translate(s, -cx, 0), a, b, k) for n, s, a, b, k in parts]
    return {"parts": parts, "w": w, "h": h, "warnings": warnings, "logo": logo_map}


def preview_svg(p: dict, slot_list) -> str:
    def path(g):
        d = []
        for q in badge._polys(g):
            for ring in [q.exterior, *q.interiors]:
                d.append("M" + " L".join(f"{x:.2f},{-y:.2f}" for x, y in ring.coords) + "Z")
        return " ".join(d)
    w, h = p["w"] + 4, p["h"] + 4
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-w / 2:.1f} {-h / 2:.1f} {w:.1f} {h:.1f}">'
            + "".join(f'<path d="{path(s)}" fill="{slot_list[k - 1]["colour"]}" fill-rule="evenodd"/>' for _, s, _, _, k in p["parts"])
            + "</svg>")


def build(p: dict, slot_list, title: str, path: Path):
    parts = []
    for name, shape, z0, z1, slot in p["parts"]:
        m = badge._to_trimesh(badge._extrude(shape, z0, z1))
        if not len(m.faces):
            continue
        if not m.is_watertight:
            raise ValueError(f"the {name} didn't close as a solid; try another size or font")
        parts.append((name, m, slot))
    badge.write_3mf(path, html.escape(title), parts, project_settings(slot_list))
