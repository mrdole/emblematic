"""Name tags for bags, shelves and drawers: strap hole | printed QR code | name (1-2 lines) | logo or icon, on one
rounded plate that prints flat with no supports.

shape "clip" (clip_plan): the same QR | name | logo set flush into the front of a 6 in clip that pushes onto the front
wire of a wire shelf, printed face down. Its pinch hooks are two jaws that stand straight up off the back (no supports);
from 3d-printing projects/wire-shelf-label/text_clip.scad, fit-tested on a 4.7 mm wire 2026-12-21.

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
from shapely.geometry.polygon import orient

import badge

HERE = Path(__file__).resolve().parent
FONT_DIR = HERE / "fonts"
FONTS = {"Titan One": "TitanOne-Regular.ttf", "Squada One": "SquadaOne-Regular.ttf", "Bebas Neue": "BebasNeue-Regular.ttf",
         "Black Ops One": "BlackOpsOne-Regular.ttf", "Russo One": "RussoOne-Regular.ttf", "Pacifico": "Pacifico.ttf"}
BED = 240                                  # longest tag (256 mm bed less a margin)
QM, QUIET = 1.2, 2                         # QR dot size (3 nozzle widths), light border in dots


@dataclass(frozen=True)
class Size:
    """A flat tag's size. letters, logo (one line), and logo2 (two lines) are what the page fills in.
    With a QR code the code sets the height: its square + EDGE above and below; name and logo shrink to fit."""
    qm: float         # QR dot
    grow: float       # plate past the letters
    corner: float     # plate corners
    hole: float       # strap hole
    wall: float       # plastic round the hole
    letters: float
    letters2: float   # two lines
    logo: float
    logo2: float
    outline: float


# S has 0.8 mm dots: on a 0.4 mm nozzle test print 0.7 was the smallest a phone read (2026-12-22)
SIZES = {"S": Size(0.8, 2, 4, 5, 4, 10, 7, 15, 18, 0.8),
         "M": Size(1.0, 2.5, 5, 6, 4.5, 13, 8.5, 20, 23, 1.0),
         "L": Size(QM, 3, 6, 6, 5, 16, 10, 24, 27, 1.2)}
EDGE = 1                                   # plate above and below the QR square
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
    shape: str = "plate"            # plate | clip (wire-shelf clip)
    wire: float = 4.7               # clip: front wire diameter, mm
    tag_size: str = "L"             # plate: S | M | L (SIZES)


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
    warnings, z = [], SIZES[opt.tag_size]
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
    code, qhalf, room = None, 0, 1e9
    if opt.qr:
        q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=0)
        q.add_data(opt.qr)
        q.make(fit=True)
        code = q.get_matrix()
        qhalf = (len(code) + 2 * QUIET) * z.qm / 2 + EDGE
        room = qhalf - opt.outline - 0.8            # letters and logo stay inside this (half height)
        k = room / max(-text.bounds[1], text.bounds[3])
        if k < 1:
            text = affinity.scale(text, k, k, origin=(0, 0))
            warnings.append(f"letters made {opt.size * k:.1f} mm to fit the QR code's height")
    tx0, ty0, tx1, ty1 = text.bounds
    g = z.grow + opt.outline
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
        k = 2 * room / (y1 - y0)
        if k < 1:
            regions = {s: affinity.scale(v, k, k, origin=(0, 0)) for s, v in regions.items()}
            x0, y0, x1, y1 = (v * k for v in (x0, y0, x1, y1))
            warnings.append(f"logo made {max(x1 - x0, y1 - y0):.0f} mm to fit the QR code's height")
        regions = {k: affinity.translate(v, tx1 + 5 - x0, -(y0 + y1) / 2) for k, v in regions.items()}
        right = tx1 + 5 + x1 - x0
        half = max(half, (y1 - y0) / 2 + g)
    logo = shapely.unary_union(list(regions.values())) if regions else EMPTY

    # QR code and strap hole, left of the name
    left, pad, dots = tx0 - g, EMPTY, EMPTY
    if code:
        m = code
        n = len(m)
        side = (n + 2 * QUIET) * z.qm
        cx = left - 3.5 - side / 2
        pad = _round_rect(cx - side / 2, -side / 2, cx + side / 2, side / 2, 1)
        x0, y0 = cx - n * z.qm / 2, n * z.qm / 2
        dots = shapely.unary_union([box(x0 + c * z.qm, y0 - (r + 1) * z.qm, x0 + (c + 1) * z.qm, y0 - r * z.qm)
                                    for r, row in enumerate(m) for c, on in enumerate(row) if on])
        left = cx - side / 2 - 3
        if n > 25:
            warnings.append("the QR text is long, so the code is big: a shorter link prints and scans better")
        if _lum(slot_list[opt.qr_light - 1]["colour"]) - _lum(slot_list[opt.qr_dark - 1]["colour"]) < 90:
            warnings.append("the QR dots must be much darker than the square behind them, or phones won't read the code")
    elif opt.hole:
        left += 1
    if opt.hole:
        hx = left - z.hole / 2
        left = hx - z.hole / 2 - z.wall
        half = max(half, z.hole / 2 + z.wall)
    if code:
        half = qhalf
    base = _round_rect(left, -half, right + g, half, z.corner)
    if opt.hole:
        base = base.difference(Point(hx, 0).buffer(z.hole / 2, quad_segs=16))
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
    if p.get("clip"):
        return _build_clip(p, slot_list, title, path)
    parts = []
    for name, shape, z0, z1, slot in p["parts"]:
        m = badge._to_trimesh(badge._extrude(shape, z0, z1))
        if not len(m.faces):
            continue
        if not m.is_watertight:
            raise ValueError(f"the {name} didn't close as a solid; try another size or font")
        parts.append((name, m, slot))
    badge.write_3mf(path, html.escape(title), parts, project_settings(slot_list))


# ---------------------------------------------------------------- wire-shelf clip

CLIP_L, CLIP_H, CLIP_T = 152.4, 32, 3.2     # 6 in front, plate thickness
INLAY = 0.8                                 # flush letters: 4 layers, so the clip colour doesn't show through
HOOK_N, HOOK_W, HOOK_IN = 3, 8, 22          # between the deck wires, like the first printed clips
JAW_T, CHAM, GUSSET = 1.8, 1.2, 2.0


def _pinch_profile(wire):
    """Side view of one hook: x = depth back from the front face, y = height on the clip (0 = bottom).
    Two jaws hug the wire, turn in at 45 deg past its middle and open again at the tips (the lead-in when pushed on).
    Every face is 45 deg or steeper, so it prints with the face on the plate and no supports."""
    R = wire / 2
    a, opening = R + 0.15, wire * 0.85
    zc = CLIP_H - JAW_T - a                              # wire centre
    y0 = CLIP_T + R + R * 2 ** 0.5 - a + 0.1             # jaws turn in, clear of the seated wire
    y1 = y0 + a - opening / 2                            # narrowest point
    y2 = y1 + (a + JAW_T - opening / 2)                  # tip
    T = CLIP_T
    jaw = [(T - 0.5, a + JAW_T), (y2, a + JAW_T), (y1, opening / 2), (y0, a), (T + CHAM, a), (T - 0.5, a - CHAM - 0.5)]
    shapes = [Polygon([(x, zc + s * z) for x, z in jaw]) for s in (1, -1)]
    g0 = zc - a - JAW_T - GUSSET
    shapes.append(Polygon([(T - 0.5, g0), (T + GUSSET, g0 + GUSSET), (T - 0.5, g0 + GUSSET)]))   # no corner on the plate's back face
    return shapely.unary_union(shapes)


def clip_plan(opt: TagOptions, slot_list, an: badge.Analysis | None = None) -> dict:
    """Front view, x 0..CLIP_L, y 0..CLIP_H (y up), then centred. -> plan() dict with clip=True; the first part is
    the clip's face, the rest are the inlays (slot != the clip's own)."""
    warnings = []
    if not 3 <= opt.wire <= 8:
        raise ValueError("the wire must be 3 to 8 mm thick")
    lines = [t for t in (" ".join(opt.name.split()), " ".join(opt.name2.split())) if t]
    if not lines:
        raise ValueError("give the clip a name")
    file = FONTS[opt.font]
    L, H = CLIP_L, CLIP_H

    # QR code, left: light square in its own slot, the dots are the clip showing through
    left, pad, dots = 3, EMPTY, EMPTY
    if opt.qr:
        q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=0)
        q.add_data(opt.qr)
        q.make(fit=True)
        m = q.get_matrix()
        n = len(m)
        side = (n + 2 * QUIET) * QM
        if side > H - 2:
            raise ValueError("that QR text is too long for the clip's 32 mm: use a short link in capitals (HTTP://BINS.LAN:8782/A3)")
        pad = _round_rect(1, (H - side) / 2, 1 + side, (H + side) / 2, 1)
        x0, y0 = 1 + side / 2 - n * QM / 2, H / 2 + n * QM / 2
        dots = shapely.unary_union([box(x0 + c * QM - 0.01, y0 - (r + 1) * QM - 0.01, x0 + (c + 1) * QM + 0.01, y0 - r * QM + 0.01)
                                    for r, row in enumerate(m) for c, on in enumerate(row) if on]).buffer(-0.04, **badge.J)
        left = 1 + side + 2.5
        if _lum(slot_list[opt.qr_light - 1]["colour"]) - _lum(slot_list[opt.base - 1]["colour"]) < 90:
            warnings.append("the QR dots are the clip's colour: the QR square must be much lighter, or phones won't read the code")

    # logo or icon, right
    regions, logo_map, right = {}, [], L - 3
    big = min(opt.logo_size, H - 4)
    if an is not None:
        logo_map = opt.logo if len(opt.logo) == len(an.palette) else logo_slots(an.palette, opt, slot_list)
        an, fil = badge.drop_colours(an, [str(x) for x in logo_map])
        fil = [str(x) for x in fil]
        r, c = np.nonzero(an.sil)
        w, h = np.ptp(c) + 1, np.ptp(r) + 1
        order = list(dict.fromkeys(fil))
        notes = []
        _, _, regions, _, _ = badge.partition(an, fil, order, order[0], big * min(1, w / h), False, 0.4, warnings=notes)
        if notes:
            warnings.append("some logo details are too small to print at this size")
        regions = {int(k): v for k, v in regions.items() if not v.is_empty}
    elif opt.icon:
        if opt.icon not in icons():
            raise ValueError(f"there is no icon called {opt.icon}")
        shape, _, _ = text_shape(chr(int(icons()[opt.icon], 16)), "MaterialIcons-Regular.ttf", 20)
        a, b, c, d = shape.bounds
        k = big / max(c - a, d - b)
        regions = {opt.letters: affinity.scale(shape, k, k)}
    if regions:
        x0, y0, x1, y1 = shapely.unary_union(list(regions.values())).bounds
        k = min(1, big / max(x1 - x0, y1 - y0))
        regions = {s: affinity.translate(affinity.scale(v, k, k, origin=(x0, y0)), L - 4 - (x1 - x0) * k - x0, H / 2 - (y0 + (y1 - y0) * k / 2))
                   for s, v in regions.items()}
        right = shapely.unary_union(list(regions.values())).bounds[0] - 2.5

    # name, centred between them: one or two lines, centred on the capitals' height
    shaped = [text_shape(t, file, opt.size) for t in lines]
    missing = sorted(set().union(*(m for _, _, m in shaped)))
    if missing:
        warnings.append(f"{opt.font} has no {' '.join(missing)}: it prints as a box, pick another font")
    if any(g.is_empty for g, _, _ in shaped):
        raise ValueError("nothing in that name can be printed")
    cap = text_shape("S", file, opt.size)[0].bounds
    capmid = (cap[1] + cap[3]) / 2
    lead = opt.size * 1.42
    ys = [H / 2 + lead / 2 + 0.5, H / 2 - lead / 2 + 0.5] if len(lines) == 2 else [H / 2]
    tx = (left + right) / 2
    text = shapely.unary_union([affinity.translate(g, tx - adv / 2, y - capmid) for (g, adv, _), y in zip(shaped, ys)])
    a, b, c, d = text.bounds
    if a < left or c > right:
        raise ValueError(f"the name is {c - a:.0f} mm long and the clip has room for {right - left:.0f}: use smaller letters or two lines")
    if b < 1 or d > H - 1:
        raise ValueError("the name is too tall for the 32 mm clip: use smaller letters")

    inlays = [("QR square", pad.difference(dots), opt.qr_light), ("letters", text, opt.letters)]
    inlays += [(f"logo {i + 1}", v, k) for i, (k, v) in enumerate(regions.items())]
    inlays = [x for x in inlays if not x[1].is_empty and x[2] != opt.base]
    face = box(0, 0, L, H)
    parts = [("clip", face, 0, CLIP_T, opt.base)] + [(nm, g, 0, INLAY, k) for nm, g, k in inlays]
    used = sorted({p[4] for p in parts})
    for n in used:
        s = slot_list[n - 1]
        if not s["material"]:
            warnings.append(f"slot {n} is empty")
        elif s.get("grams") is not None and s["grams"] < 60:
            warnings.append(f"slot {n} has only {s['grams']} g left (a clip takes about 13 g)")
    if len({slot_list[n - 1]["material"].upper().rstrip("+") for n in used if slot_list[n - 1]["material"]}) > 1:
        warnings.append("this mixes materials that may not stick to each other: pick slots with the same kind of filament")
    parts = [(nm, affinity.translate(g, -L / 2, -H / 2), z0, z1, k) for nm, g, z0, z1, k in parts]
    return {"parts": parts, "w": L, "h": H, "depth": round(_pinch_profile(opt.wire).bounds[2], 1),
            "warnings": warnings, "logo": logo_map, "clip": True, "wire": opt.wire}


def _build_clip(p: dict, slot_list, title: str, path: Path):
    """Face down on the plate: the front face at z 0, the hooks standing up. Bed y = -(front y), so it reads right
    from the front."""
    from manifold3d import CrossSection, Manifold
    flip = lambda g: affinity.scale(g, 1, -1, origin=(0, 0))
    (_, face, _, _, base), *inlays = p["parts"]
    x0, y0, x1, y1 = face.bounds                 # exact, not _extrude's shrunk outline: the jaw tops sit flush with its edge
    body = Manifold.cube((x1 - x0, y1 - y0, CLIP_T)).translate((x0, y0, 0))
    # the two jaws and the gusset are separate outlines, joined by the plate
    hook = CrossSection([np.asarray(orient(q, 1.0).exterior.coords)[:-1] for q in badge._polys(_pinch_profile(p["wire"]))]).extrude(HOOK_W)
    for i in range(HOOK_N):
        x = HOOK_IN + i * (CLIP_L - 2 * HOOK_IN) / (HOOK_N - 1) - CLIP_L / 2 - HOOK_W / 2
        # (depth, height, along) -> (x along, y = H/2 - height, z = depth): a turn, no mirror
        body += hook.transform(np.array([[0, 0, 1, x], [0, -1, 0, CLIP_H / 2], [1, 0, 0, 0]], float))
    parts = []
    for name, shape, _, _, slot in inlays:
        g = flip(shape)
        body -= badge._extrude(g.buffer(0.02, **badge.J), -1, INLAY)
        parts.append((name, badge._to_trimesh(badge._extrude(g, 0, INLAY)), slot))
    parts.insert(0, ("clip", badge._to_trimesh(body), base))
    for name, m, _ in parts:
        if not m.is_watertight:
            raise ValueError(f"the {name} didn't close as a solid; try another size or font")
    badge.write_3mf(path, html.escape(title), parts, project_settings(slot_list))
