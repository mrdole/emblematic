"""Model mode: an insert (the logo) sized and placed on an imported model. The model is never changed.

  faces():  the model's flat faces (coplanar triangles grouped), each with a 2D outline in its own (u, v) frame
            as seen from outside the model
  build():  the insert only, as an OrcaSlicer 3MF, in one of three depth modes:
              a  single depth    one height; face-down, mirrored, multi-colour face + backing (the badge scheme)
              b  per colour      one height per filament = stepped relief; face up, each colour on top of the backing
              c  heightmap       brightness -> height, one filament; face up
            plus, optionally, the pocket shape (SVG, STL in model coordinates, and the model with the pocket as an
            OrcaSlicer negative part). OrcaSlicer cuts the pocket; nothing here does.
"""
from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import shapely
import trimesh
from manifold3d import Manifold, Mesh
from PIL import Image
from scipy import ndimage
from shapely import affinity
from shapely.geometry import Point, Polygon

import badge
from badge import J, _extrude, _polys, _to_trimesh

BED = 256 - 2 * 5          # usable bed side with a 5 mm margin
EDGE = 1.2                 # wall wanted between the pocket and the edge of the face, mm
FLOOR = 0.6                # model wanted under the pocket, mm
MAX_FACES = 8


# ---------------------------------------------------------------- model + faces

def load_model(path: Path) -> trimesh.Trimesh:
    m = trimesh.load(path, file_type=path.suffix.lstrip(".").lower(), force="mesh")
    if not isinstance(m, trimesh.Trimesh) or len(m.faces) == 0:
        raise ValueError("no mesh found in that file")
    m.merge_vertices()
    m.update_faces(m.unique_faces())          # some 3MFs list the same part twice
    if len(m.faces) > 1_500_000:
        raise ValueError("model has more than 1.5 million triangles: simplify it first")
    return m


def _frame(n):
    """(u, v) on a face with normal n, as seen from outside: u right, v up, u x v = n."""
    n = n / np.linalg.norm(n)
    if abs(n[2]) > 0.98:
        u = np.array([1.0, 0, 0]) if n[2] > 0 else np.array([-1.0, 0, 0])
        v = np.cross(n, u)
    else:
        v = np.array([0, 0, 1.0]) - n * n[2]
        v /= np.linalg.norm(v)
        u = np.cross(v, n)
    return u / np.linalg.norm(u), v / np.linalg.norm(v)


@dataclass
class Face:
    id: int
    kind: str                 # top / bottom / side / angled
    normal: np.ndarray
    origin: np.ndarray        # point on the plane; (0, 0) of the face frame
    u: np.ndarray
    v: np.ndarray
    poly: shapely.Geometry    # in (u, v) mm
    area: float
    centre: tuple = (0.0, 0.0)   # where the biggest circle fits
    inradius: float = 0.0

    def matrix(self):
        m = np.eye(4)
        m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = self.u, self.v, self.normal, self.origin
        return m


def faces(mesh: trimesh.Trimesh) -> list[Face]:
    """Flat faces, biggest first: every set of triangles that share a plane (they needn't touch)."""
    n, a = mesh.face_normals, mesh.area_faces
    ok = (a > 1e-9) & np.isfinite(n).all(1)
    d = np.einsum("ij,ij->i", n, mesh.triangles_center)
    key = np.round(np.column_stack([n * 200, d * 20])).astype(np.int64)    # 0.3 deg, 0.05 mm
    key[~ok] = np.iinfo(np.int64).min
    _, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.ravel()
    area = np.bincount(inv, weights=np.where(ok, a, 0))
    out = []
    for g in np.argsort(-area)[:MAX_FACES * 3]:
        if area[g] < 25 or len(out) >= MAX_FACES:
            break
        idx = np.flatnonzero((inv == g) & ok)
        nn = n[idx].mean(0)
        nn /= np.linalg.norm(nn)
        u, v = _frame(nn)
        tri = mesh.triangles[idx]
        origin = nn * d[idx].mean()
        uv = np.stack([(tri - origin) @ u, (tri - origin) @ v], -1)
        poly = shapely.unary_union(shapely.polygons(uv)).buffer(0.01).buffer(-0.01)
        ps = _polys(poly)
        if not ps:
            continue
        big = max(ps, key=lambda p: p.area)
        ic = shapely.maximum_inscribed_circle(big)                 # line: centre -> nearest boundary point
        (cx, cy), r = ic.coords[0], ic.length
        if r < 3:
            continue
        kind = "top" if nn[2] > 0.98 else "bottom" if nn[2] < -0.98 else "side" if abs(nn[2]) < 0.05 else "angled"
        if (mesh.vertices @ nn).max() > d[idx].mean() + 0.05 and kind == "top":
            kind = "inner floor"           # faces up, but the model goes on above it (the inside of a tray)
        out.append(Face(len(out), kind, nn, origin, u, v, poly, float(area[g]), (float(cx), float(cy)), float(r)))
    if not out:
        raise ValueError("no flat face of 25 mm² or more on this model: the insert needs a flat spot")
    return out


def default_face(fs: list[Face]) -> int:
    """The top face when it is roomy (half the room of the roomiest), else the roomiest flat face."""
    best = max(fs, key=lambda f: f.inradius)
    tops = [f for f in fs if f.kind == "top" and f.inradius >= 0.5 * best.inradius]
    return (max(tops, key=lambda f: f.inradius) if tops else best).id


def svg_path(g, flip_y=True) -> str:
    d = []
    for p in _polys(g):
        for ring in [p.exterior, *p.interiors]:
            c = np.asarray(ring.coords)
            d.append("M" + " L".join(f"{x:.2f},{(-y if flip_y else y):.2f}" for x, y in c) + "Z")
    return " ".join(d)


def faces_json(fs: list[Face]) -> list[dict]:
    out = []
    for f in fs:
        x0, y0, x1, y1 = f.poly.bounds
        out.append({"id": f.id, "kind": f.kind, "z": round(float(f.origin[2]), 1), "area": round(f.area), "inradius": round(f.inradius, 2),
                    "centre": [round(f.centre[0], 2), round(f.centre[1], 2)],
                    "normal": [round(float(v), 3) for v in f.normal],
                    "bbox": [round(x0, 2), round(-y1, 2), round(x1 - x0, 2), round(y1 - y0, 2)],   # svg: x, y, w, h
                    "path": svg_path(f.poly.simplify(0.02))})
    return out


def logo_box(an: badge.Analysis) -> dict:
    """Where the logo sits in the analysed image, as fractions of its width/height, for the placement preview:
    bounding box of the outline and the centre of its bounding circle (what build() centres on)."""
    H, W = an.sil.shape
    ys, xs = np.nonzero(an.sil)
    edge = an.sil & ~ndimage.binary_erosion(an.sil)
    ey, ex = np.nonzero(edge)
    step = max(1, len(ex) // 4000)
    c = shapely.minimum_bounding_circle(shapely.MultiPoint(np.column_stack([ex, ey])[::step])).centroid
    return {"x0": xs.min() / W, "x1": (xs.max() + 1) / W, "y0": ys.min() / H, "y1": (ys.max() + 1) / H,
            "cx": c.x / W, "cy": c.y / H}


def grey_png(an: badge.Analysis, invert: bool) -> bytes:
    import io
    v = _brightness(an, invert)
    out = np.zeros(v.shape + (4,), np.uint8)
    out[..., :3] = (v * 255).astype(np.uint8)[..., None]
    out[..., 3] = an.sil * 255
    im = Image.fromarray(out, "RGBA")
    im.thumbnail((600, 600))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


# ---------------------------------------------------------------- heightmap

def _brightness(an: badge.Analysis, invert: bool) -> np.ndarray:
    """0..1 per pixel, stretched to the range found inside the logo; 1 = tallest."""
    lum = (an.rgb[..., :3].astype(np.float32) @ np.array([0.2126, 0.7152, 0.0722], np.float32)) / 255
    lo, hi = np.percentile(lum[an.sil], [1, 99])
    v = np.clip((lum - lo) / max(hi - lo, 1e-3), 0, 1)
    return 1 - v if invert else v


def heightfield(z: np.ndarray, cell: float, x0: float, y0: float) -> Manifold:
    """Watertight solid under a height grid: z[j, i] is the height at (x0 + i*cell, y0 + j*cell); floor at 0."""
    ny, nx = z.shape
    ii, jj = np.meshgrid(np.arange(nx), np.arange(ny))
    top = np.column_stack([x0 + ii.ravel() * cell, y0 + jj.ravel() * cell, z.ravel()])
    idx = np.arange(nx * ny).reshape(ny, nx)
    a, b, c, d = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel(), idx[1:, 1:].ravel(), idx[1:, :-1].ravel()
    tris = [np.column_stack([a, b, c]), np.column_stack([a, c, d])]
    ring = np.concatenate([idx[0, :-1], idx[:-1, -1], idx[-1, :0:-1], idx[:0:-1, 0]])      # anticlockwise from above
    base = top[ring].copy()
    base[:, 2] = 0
    k = len(ring)
    bi = nx * ny + np.arange(k)
    centre = nx * ny + k
    nxt = np.roll(np.arange(k), -1)
    tris.append(np.column_stack([ring, bi, bi[nxt]]))                 # walls
    tris.append(np.column_stack([ring, bi[nxt], ring[nxt]]))
    tris.append(np.column_stack([np.full(k, centre), bi[nxt], bi]))   # floor, facing down
    verts = np.vstack([top, base, [[x0 + (nx - 1) * cell / 2, y0 + (ny - 1) * cell / 2, 0]]])
    return Manifold(Mesh(vert_properties=verts.astype(np.float32), tri_verts=np.vstack(tris).astype(np.uint32)))


# ---------------------------------------------------------------- build

@dataclass
class InsertOptions:
    width: float = 40.0
    filaments: list = None
    backing: str | None = None
    mode: str = "a"                   # a single depth, b per colour, c heightmap
    height: float = 2.0               # a: insert height
    face: float = 0.6                 # a, b: multi-colour layers
    heights: dict = field(default_factory=dict)    # b: {filament hex: height}
    min_h: float = 0.8                # c: height at the darkest point
    max_h: float = 3.0                # c: height at the brightest point
    invert: bool = False              # c: dark = tall
    layer: float = 0.10               # c: layer height written into the 3MF
    relief_colour: str = "#ffffff"    # c: filament colour
    clearance: float = 0.15           # gap per side between insert and pocket
    clearance_on: str = "insert"      # "insert": the insert is made smaller, the pocket is the exact outline;
    #                                   "pocket": the insert is the exact outline, the pocket shape is made bigger
    pocket_depth: float = 2.0
    face_id: int | None = None
    dx: float = 0.0                   # offset from the face's centre, in the face's (right, up), mm
    dy: float = 0.0
    rot: float = 0.0                  # degrees, anticlockwise as you look at the face
    export_pocket: bool = True
    min_feature: float = 0.45


def build(an: badge.Analysis, opt: InsertOptions, model: trimesh.Trimesh | None, outdir: Path, name: str = "logo") -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    warnings, notes = [], []
    if opt.mode not in "abc" or len(opt.mode) != 1:
        raise ValueError("depth mode must be a, b or c")
    fil, order, backing = badge.resolve_filaments(an, opt.filaments, opt.backing)
    if opt.mode == "c":                    # one filament: the whole logo is one region
        fil, order, backing = [opt.relief_colour.lower()] * len(an.palette), [opt.relief_colour.lower()], opt.relief_colour.lower()
    inset = opt.clearance if opt.clearance_on == "insert" else 0.0
    exact, sil, regions, used, fil_order = badge.partition(an, fil, order, backing, opt.width, False, opt.min_feature,
                                                           inset=inset, warnings=warnings)
    pocket = exact if opt.clearance_on == "insert" else exact.buffer(opt.clearance, **J)
    w, h = sil.bounds[2] - sil.bounds[0], sil.bounds[3] - sil.bounds[1]
    if max(w, h) > BED:
        raise ValueError(f"the insert is {w:.0f} x {h:.0f} mm: the bed takes {BED} mm (256 with a 5 mm margin)")
    mirror = opt.mode == "a"               # printed face down: built as seen, then turned over (180 deg about Y)

    parts, top = [], 0.0
    if opt.mode in "ab":
        # a is b with every height the same. Each colour is the top `face` mm of its column; the backing is
        # everything below, built as stacked slabs of 2D unions so there are no internal walls or slivers.
        hs = {f: float(opt.height if opt.mode == "a" else opt.heights.get(f, opt.height)) for f in fil_order}
        top = max(hs.values())
        base = {f: (hs[f] if f == backing else max(0.0, hs[f] - opt.face)) for f in fil_order}
        solid, prev = Manifold(), 0.0
        for L in sorted(set(base.values())):
            if L - prev < 1e-6:
                continue
            g = shapely.unary_union([regions[f] for f in fil_order if base[f] >= L - 1e-9])
            g = g.buffer(0.03, **J).buffer(-0.06, **J).buffer(0.03, **J).intersection(sil)
            solid += _extrude(g, prev, L)
            prev = L
        for f in fil_order:
            parts.append((f, solid if f == backing else _extrude(regions[f], base[f], hs[f])))
        if mirror:
            parts = [(f, m.rotate((0, 180, 0)).translate((0, 0, top))) for f, m in parts]
            if opt.face >= opt.height and len(fil_order) > 1:
                warnings.append("the insert is no taller than the colour face: every layer swaps filament")
        else:
            notes.append("heights: " + ", ".join(f"{f} {hs[f]:.2f} mm" for f in fil_order))
            if top - min(hs.values()) < 0.19 and len(fil_order) > 1:
                warnings.append("all colours have (nearly) the same height: that is the single-depth mode, printed face up")
    else:
        if opt.max_h <= opt.min_h:
            raise ValueError("heightmap: the tallest height must be more than the lowest")
        top = opt.max_h
        v = _brightness(an, opt.invert)
        v = np.where(an.sil, v, 0)
        # fill outside the logo with the nearest inside value so the rim isn't dragged down by the background
        _, (iy, ix) = ndimage.distance_transform_edt(~an.sil, return_indices=True)
        v = v[iy, ix]
        H, W = an.sil.shape
        ys, xs = np.nonzero(an.sil)
        px = opt.width / (xs.max() + 1 - xs.min())                      # mm per pixel (close to the traced scale)
        cell = max(0.2, max(w, h) / 500)
        v = ndimage.gaussian_filter(v, max(1.0, 0.5 * cell / px))
        x0, y0, x1, y1 = exact.bounds
        nx, ny = int(np.ceil((x1 - x0 + 2) / cell)) + 1, int(np.ceil((y1 - y0 + 2) / cell)) + 1
        gx, gy = x0 - 1 + np.arange(nx) * cell, y0 - 1 + np.arange(ny) * cell
        # mm (y up, centred like the outline) -> pixel: the outline's bbox maps onto the mask's bbox
        col = xs.min() + (gx - x0) / (x1 - x0) * (xs.max() + 1 - xs.min())
        row = (ys.max() + 1) - (gy - y0) / (y1 - y0) * (ys.max() + 1 - ys.min())
        z = ndimage.map_coordinates(v, np.meshgrid(row, col, indexing="ij"), order=1, mode="nearest")
        z = opt.min_h + (opt.max_h - opt.min_h) * np.clip(z, 0, 1)
        m = heightfield(z, cell, gx[0], gy[0]) ^ _extrude(sil, -1, opt.max_h + 1)
        parts.append((fil_order[0], m))
        levels = (opt.max_h - opt.min_h) / opt.layer
        notes.append(f"relief {opt.min_h:.2f} to {opt.max_h:.2f} mm = {levels:.0f} height steps at {opt.layer:.2f} mm layers")
        if levels < 8:
            warnings.append(f"only {levels:.0f} height steps at {opt.layer:.2f} mm layers: the relief will look terraced. "
                            "Raise the tallest height or use thinner layers (0.08 to 0.12 mm)")
        if opt.layer > 0.125:
            warnings.append(f"{opt.layer:.2f} mm layers will show stair-stepping on the relief; 0.08 to 0.12 mm looks smooth "
                            "but takes 2 to 3 times as long as 0.20")
        if len(an.palette) <= 3:
            notes.append("this looks like a flat-colour logo: the heightmap gives it only a few plateaus. "
                         "Single depth or per-colour depth suits it better")

    tparts = []
    for i, (f, m) in enumerate(parts):
        # booleans leave vertices a few um apart; merged on export they make edges shared by 4 faces. Weld at 2 um.
        tm = _to_trimesh(m.set_tolerance(0.002).simplify(0.002))
        if len(tm.faces) == 0:
            warnings.append(f"part {f} came out empty")
            continue
        if not tm.is_watertight:
            warnings.append(f"part {f} is not watertight")
        tparts.append((f"{name} {f}", tm, i + 1))
        tm.export(outdir / f"{name}-insert-{i + 1}-{f.lstrip('#')}.stl")
    if not tparts:
        raise ValueError("the insert came out empty")
    settings = badge.settings_for("pla", fil_order)
    if opt.mode == "c":
        settings["layer_height"] = f"{opt.layer:g}"
    badge.write_3mf(outdir / f"{name}-insert.3mf", f"{name} insert", tparts, settings)

    result = {"mode": opt.mode, "insert_size": [round(w, 1), round(h, 1), round(top, 2)], "filaments": fil_order,
              "mirrored": mirror, "warnings": warnings, "notes": notes, "pocket_depth": opt.pocket_depth}
    if opt.mode == "a" and opt.height > opt.pocket_depth + 1e-6:
        notes.append(f"the insert ({opt.height:.2f} mm) is taller than the pocket ({opt.pocket_depth:.2f} mm): "
                     f"it will stand {opt.height - opt.pocket_depth:.2f} mm proud")

    # ---- placement on the model: warnings, preview, optional pocket shape. The model itself is not changed.
    (outdir / f"{name}-pocket.svg").write_text(pocket_svg(pocket))
    face_poly, placed = None, None
    if model is not None:
        fs = faces(model)
        fc = next((f for f in fs if f.id == opt.face_id), None) or fs[default_face(fs)]
        px, py = fc.centre[0] + opt.dx, fc.centre[1] + opt.dy
        place = lambda g: affinity.translate(affinity.rotate(g, opt.rot, origin=(0, 0)), px, py)
        placed, face_poly = place(pocket), fc.poly
        result["face"] = {"id": fc.id, "kind": fc.kind}
        if not face_poly.buffer(1e-6).contains(placed):
            over = placed.difference(face_poly).area
            warnings.append(f"the logo hangs over the edge of this face ({over:.0f} mm² outside it): move it or make it smaller")
        else:
            gap = placed.distance(face_poly.boundary)
            result["edge_gap"] = round(gap, 2)
            if gap < EDGE:
                warnings.append(f"the logo comes within {gap:.1f} mm of the edge of the face; leave {EDGE} mm or the wall "
                                "around the pocket will be too thin to print")
        thick = _thickness(model, fc, placed)
        if thick is not None:
            result["model_thickness"] = round(thick, 2)
            if thick < opt.pocket_depth + FLOOR:
                warnings.append(f"the model is only {thick:.1f} mm thick under the logo: a {opt.pocket_depth:.1f} mm pocket "
                                + ("breaks through" if thick <= opt.pocket_depth else
                                   f"leaves a {thick - opt.pocket_depth:.1f} mm floor") + f" (want {FLOOR} mm or more)")
        if opt.export_pocket:
            neg = _to_trimesh(_extrude(placed, -opt.pocket_depth, 0.2))
            neg.apply_transform(fc.matrix())
            neg.export(outdir / f"{name}-pocket-on-model.stl")
            mm = model.copy()
            shift = [-(mm.bounds[0][0] + mm.bounds[1][0]) / 2, -(mm.bounds[0][1] + mm.bounds[1][1]) / 2, -mm.bounds[0][2]]
            mm.apply_translation(shift)
            neg2 = neg.copy()
            neg2.apply_translation(shift)
            if len(mm.faces) <= 400_000:
                badge.write_3mf(outdir / f"{name}-model-with-pocket.3mf", f"{name} model with pocket",
                                [(f"{name} model", mm, 1), (f"{name} pocket (negative part)", neg2, 1, "negative_part")],
                                badge.settings_for("petg", ["#000000"]))
            else:
                notes.append("the model is too big to repack as a 3MF here; load the pocket STL as a negative part instead")

    view = {f: (place(g) if model is not None else g) for f, g in regions.items()}
    result["preview_svg"] = preview_svg(view, face_poly, placed if model is not None else pocket)
    (outdir / "preview.svg").write_text(result["preview_svg"])
    with zipfile.ZipFile(outdir / f"{name}-all.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(outdir.iterdir()):
            if p.suffix in (".3mf", ".stl", ".svg") and p.name != "preview.svg":
                z.write(p, p.name)
    result["files"] = sorted(p.name for p in outdir.iterdir() if p.suffix in (".3mf", ".stl", ".zip") or p.name.endswith("-pocket.svg"))
    (outdir / "result.json").write_text(json.dumps({k: v for k, v in result.items() if k != "preview_svg"}, indent=1))
    return result


def _thickness(model, fc: Face, placed) -> float | None:
    """Least amount of model behind the face under the pocket outline (rays straight in from the face)."""
    x0, y0, x1, y1 = placed.bounds
    n = 14
    pts = [(x, y) for x in np.linspace(x0, x1, n) for y in np.linspace(y0, y1, n)]
    pts = [p for p in pts if placed.contains(Point(p)) and fc.poly.contains(Point(p))]
    if not pts:
        return None
    pts = np.asarray(pts)
    o = fc.origin + pts[:, :1] * fc.u + pts[:, 1:] * fc.v - fc.normal * 0.02
    try:
        loc, ray, _ = model.ray.intersects_location(o, np.tile(-fc.normal, (len(o), 1)), multiple_hits=False)
    except Exception:
        return None
    if len(loc) == 0:
        return None
    return float(np.linalg.norm(loc - o[ray], axis=1).min() + 0.02)


def pocket_svg(pocket) -> str:
    """The pocket outline at true size (mm), as you look at the face, for OrcaSlicer's SVG tool or Inkscape."""
    x0, y0, x1, y1 = pocket.bounds
    w, h = x1 - x0, y1 - y0
    g = affinity.translate(pocket, -x0, -y1)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.3f}mm" height="{h:.3f}mm" viewBox="0 0 {w:.3f} {h:.3f}">'
            f'<path d="{svg_path(g)}" fill="#000" fill-rule="evenodd"/></svg>')


def preview_svg(regions: dict, face_poly, pocket) -> str:
    """The insert in place, as you look at the face (not mirrored). Model face in grey, pocket outline dashed."""
    allg = shapely.unary_union(list(regions.values()) + [pocket])
    x0, y0, x1, y1 = (face_poly if face_poly is not None else allg).bounds
    ax0, ay0, ax1, ay1 = allg.bounds
    x0, y0, x1, y1 = min(x0, ax0) - 2, min(y0, ay0) - 2, max(x1, ax1) + 2, max(y1, ay1) + 2
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0:.2f} {-y1:.2f} {x1 - x0:.2f} {y1 - y0:.2f}">']
    if face_poly is not None:
        out.append(f'<path d="{svg_path(face_poly.simplify(0.02))}" fill="#4a4d55" fill-rule="evenodd"/>')
    for f, g in regions.items():
        out.append(f'<path d="{svg_path(g)}" fill="{f}" fill-rule="evenodd" stroke="#0004" stroke-width="0.05"/>')
    out.append(f'<path d="{svg_path(pocket)}" fill="none" stroke="#ff3b30" stroke-width="0.25" stroke-dasharray="1 0.8"/>')
    out.append("</svg>")
    return "".join(out)
