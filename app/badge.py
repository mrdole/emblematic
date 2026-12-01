"""Logo -> multi-colour press-in badge + holder with a matching pocket.

Pipeline (same scheme as projects/mason-jar-storage/add_logo.py and add_ou_logo.py):
  analyze(): image -> background removed -> silhouette (enclosed holes filled) -> k colour clusters
  build():   clusters -> filaments -> potrace each -> partition the silhouette with no gaps/overlaps ->
             badge parts (colour face FACE mm, backing to THICK mm), mirrored for face-down printing ->
             pocket (outline + clearance, DEPTH deep) cut into the bottom of a holder STL ->
             OrcaSlicer 3MFs (badge: one object, one part per filament; holder: PETG) + STLs + preview SVG.
"""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import shapely
import trimesh
from manifold3d import CrossSection, FillRule, Manifold, Mesh
from PIL import Image
from scipy import ndimage
from shapely import affinity
from shapely.geometry import Polygon
from shapely.geometry.polygon import orient

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "templates"
J = dict(join_style="mitre", mitre_limit=4)
WORK_PX = 1600          # longest side the image is resampled to before tracing


# ---------------------------------------------------------------- image analysis

def load_image(data: bytes, filename: str = "") -> Image.Image:
    if filename.lower().endswith(".svg") or data[:200].lstrip().startswith((b"<?xml", b"<svg")):
        import cairosvg
        data = cairosvg.svg2png(bytestring=data, output_width=WORK_PX)
    im = Image.open(io.BytesIO(data))
    im = im.convert("RGBA")
    s = WORK_PX / max(im.size)
    return im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)


def _border_touching(mask):
    lab, n = ndimage.label(mask)
    edge = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    return np.isin(lab, edge[edge > 0])


def _kmeans(x, k, iters=25, seed=0):
    rng = np.random.default_rng(seed)
    c = x[rng.choice(len(x), k, replace=False)].astype(float)
    for _ in range(iters):
        d = ((x[:, None, :] - c[None]) ** 2).sum(-1)
        lab = d.argmin(1)
        for j in range(k):
            if (lab == j).any():
                c[j] = x[lab == j].mean(0)
    return c


@dataclass
class Analysis:
    rgb: np.ndarray            # H x W x 3 uint8
    sil: np.ndarray            # H x W bool (logo incl. filled holes)
    labels: np.ndarray         # H x W int (-1 outside)
    palette: list              # [(hex, fraction)]
    warnings: list = field(default_factory=list)
    vector: list | None = None  # SVG input: exact shapes per palette entry, in pixel units of `labels`, y up (like potrace)


# ---------------------------------------------------------------- SVG: exact shapes, no tracing

def _ring_points(sub) -> np.ndarray:
    """Points along one svgelements subpath: straight segments exactly, curves sampled."""
    import svgelements as se
    pts = []
    for seg in sub:
        if isinstance(seg, se.Move):
            pts.append((seg.end.x, seg.end.y))
        elif isinstance(seg, (se.Line, se.Close)):
            if seg.end is not None:
                pts.append((seg.end.x, seg.end.y))
        else:
            n = max(8, min(64, int(seg.length(error=1e-3) / 0.5) + 1)) if hasattr(seg, "length") else 16
            for t in np.linspace(0, 1, n)[1:]:
                p = seg.point(t)
                pts.append((p.x, p.y))
    return np.asarray(pts, float)


def svg_shapes(data: bytes) -> tuple[list, list]:
    """Filled shapes of an SVG, painted in order (later shapes cover earlier ones).
    -> ([(hex, shapely geometry in SVG user units, y down)], warnings). Raises ValueError when the SVG uses something
    that has no exact flat colour (gradients, patterns, images, see-through fills): the caller then rasterises."""
    import svgelements as se
    svg = se.SVG.parse(io.BytesIO(data), reify=True)
    painted, warnings = [], []
    for el in svg.elements():
        if isinstance(el, se.Image):
            raise ValueError("SVG contains a bitmap image")
        if not isinstance(el, se.Shape) or not el.values.get("visibility", "visible") == "visible":
            continue
        if isinstance(el, (se.Text,)):
            raise ValueError("SVG contains text (convert it to paths)")
        path = se.Path(el)
        if len(path) == 0:
            continue
        fill, stroke = el.fill, el.stroke
        sw = float(el.stroke_width or 0) if stroke is not None and stroke.value is not None else 0
        for colour, kind in ((fill, "fill"), (stroke, "stroke")):
            if colour is None or colour.value is None or (kind == "stroke" and sw <= 0):
                continue
            if not isinstance(colour, se.Color):
                raise ValueError("SVG uses a gradient or pattern")
            if colour.alpha < 250 or float(el.values.get("opacity", 1) or 1) < 0.98:
                raise ValueError("SVG has see-through colours")
            rings = [_ring_points(s) for s in path.as_subpaths()]
            if kind == "fill":
                polys = [Polygon(r).buffer(0) for r in rings if len(r) >= 3]
                g = shapely.GeometryCollection()
                for p in polys:     # even-odd: a subpath inside another cuts a hole
                    g = g.symmetric_difference(p)
            else:
                g = shapely.unary_union([shapely.LineString(r).buffer(sw / 2, cap_style="flat", join_style="mitre")
                                         for r in rings if len(r) >= 2])
            if not g.is_empty and g.area > 0:
                painted.append(("#%02x%02x%02x" % (colour.red, colour.green, colour.blue), g))
    if not painted:
        raise ValueError("no filled shapes in the SVG")
    # later shapes cover earlier ones; then one geometry per colour
    out, above = [], shapely.GeometryCollection()
    for hx, g in reversed(painted):
        vis = g.difference(above)
        above = above.union(g)
        if not vis.is_empty:
            out.append((hx, vis))
    per = {}
    for hx, g in out:
        per[hx] = per.get(hx, shapely.GeometryCollection()).union(g)
    return list(per.items()), warnings


def analyze_vector(shapes: list, fill_holes: bool = True) -> Analysis:
    """Analysis straight from SVG shapes: exact colours, exact outlines (pixel art keeps its square corners).
    The raster parts (labels, preview) are drawn from the same shapes at WORK_PX."""
    from PIL import ImageDraw
    allg = shapely.unary_union([g for _, g in shapes])
    x0, y0, x1, y1 = allg.bounds
    s = (WORK_PX - 20) / max(x1 - x0, y1 - y0)
    W, H = int(np.ceil((x1 - x0) * s)) + 20, int(np.ceil((y1 - y0) * s)) + 20
    # SVG user units (y down) -> raster pixels (y down) -> potrace-style pixels (y up)
    to_px = lambda g: affinity.affine_transform(g, [s, 0, 0, s, 10 - x0 * s, 10 - y0 * s])
    to_up = lambda g: affinity.affine_transform(g, [1, 0, 0, -1, 0, H])
    tot = allg.area
    shapes = sorted(shapes, key=lambda t: -t[1].area)
    shapes = [(hx, g) for hx, g in shapes if g.area / tot > 1e-5]
    labels = np.full((H, W), -1)
    for j, (hx, g) in enumerate(shapes):
        im = Image.new("L", (W, H), 0)
        dr = ImageDraw.Draw(im)
        for p in _polys(to_px(g)):
            dr.polygon([tuple(c) for c in p.exterior.coords], fill=255)
            for r in p.interiors:
                dr.polygon([tuple(c) for c in r.coords], fill=0)
        labels[np.asarray(im) > 127] = j
    sil = labels >= 0
    if fill_holes:
        filled = ndimage.binary_fill_holes(sil)
        holes = filled & ~sil
        if holes.any():   # a hole inside the logo gets the colour around it (nearest labelled pixel)
            _, (iy, ix) = ndimage.distance_transform_edt(~sil, return_indices=True)
            labels[holes] = labels[iy[holes], ix[holes]]
        sil = filled
    rgb = np.full((H, W, 3), 255, np.uint8)
    for j, (hx, _) in enumerate(shapes):
        rgb[labels == j] = [int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)]
    palette = [(hx, float((labels == j).sum() / max(1, sil.sum()))) for j, (hx, _) in enumerate(shapes)]
    vector = [to_up(to_px(g)) for _, g in shapes]
    if fill_holes:
        outer = shapely.unary_union([Polygon(p.exterior) for p in _polys(shapely.unary_union(vector))])
        holes = outer.difference(shapely.unary_union(vector))
        if not holes.is_empty and holes.area > 1e-6:   # give each hole to the colour it touches most
            for h in _polys(holes):
                j = max(range(len(vector)), key=lambda j: vector[j].buffer(0.5).intersection(h.boundary).length)
                vector[j] = vector[j].union(h)
    warnings = []
    if len(palette) > 4:
        warnings.append(f"{len(palette)} colours found; CANVAS has 4 lanes, so map some to the same filament")
    return Analysis(rgb, sil, labels, palette, warnings, vector)


def analyze(im: Image.Image, k: int | None = None, fill_holes: bool = True) -> Analysis:
    a = np.asarray(im)
    rgb, alpha = a[..., :3].astype(np.int32), a[..., 3]
    warnings = []
    transparent = (alpha < 128).mean() > 0.01
    if transparent:
        bg = alpha < 128
        rgb = np.where(bg[..., None], 255, rgb)          # see-through holes count as white
    else:
        border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
        bgc = np.median(border, 0)
        bg = np.abs(rgb - bgc).sum(-1) < 60
    outside = _border_touching(bg)
    sil = ~outside
    if fill_holes:
        sil = ndimage.binary_fill_holes(sil)
    else:
        sil &= ~bg
    sil = ndimage.binary_opening(sil, iterations=2)
    if sil.mean() < 0.01:
        raise ValueError("couldn't find a logo: the image looks empty or all background")

    px = rgb[sil]
    sample = px[np.random.default_rng(0).choice(len(px), min(len(px), 40000), replace=False)]
    if k is None:   # auto: up to 6 clusters, merge close ones, drop tiny ones
        c = _kmeans(sample, min(6, len(np.unique(sample, axis=0))))
        keep = []
        for ci in c:
            if all(np.abs(ci - kj).sum() > 90 for kj in keep):
                keep.append(ci)
        c = np.array(keep)
        d = ((sample[:, None, :] - c[None]) ** 2).sum(-1).argmin(1)
        share = np.bincount(d, minlength=len(c)) / len(d)
        c = c[share >= 0.02]          # anti-aliasing blends between two colours are small clusters
    else:
        c = _kmeans(sample, max(1, min(k, 6)))
    d = ((px[:, None, :] - c[None]) ** 2).sum(-1)
    lab = np.full(sil.shape, -1)
    lab[sil] = d.argmin(1)
    # smooth anti-aliasing fringes: per-label blurred masks, argmax
    blur = np.stack([ndimage.gaussian_filter((lab == j).astype(np.float32), 2.0) for j in range(len(c))])
    lab = np.where(sil, blur.argmax(0), -1)
    frac = np.array([(lab == j).sum() for j in range(len(c))], float) / sil.sum()
    order = [j for j in np.argsort(-frac) if frac[j] > 0.003]
    remap = {old: new for new, old in enumerate(order)}
    lab2 = np.full(lab.shape, -1)
    for old, new in remap.items():
        lab2[lab == old] = new
    # anything in a dropped (tiny) cluster goes to the nearest kept colour
    lost = sil & (lab2 < 0)
    if lost.any():
        cc = c[order]
        lab2[lost] = ((rgb[lost][:, None, :] - cc[None]) ** 2).sum(-1).argmin(1)
    palette = [("#%02x%02x%02x" % tuple(int(v) for v in np.clip(c[j], 0, 255)), float(frac[j])) for j in order]
    if len(palette) > 4:
        warnings.append(f"{len(palette)} colours found; CANVAS has 4 lanes, so map some to the same filament")
    return Analysis(rgb.astype(np.uint8), sil, lab2, palette, warnings)   # rgb: see-through pixels are white


def drop_colours(an: Analysis, filaments: list | None) -> tuple[Analysis, list | None]:
    """Leave out the palette colours whose filament is "none": their area is not printed (it is cut out of the
    logo, not filled). -> (analysis without them, filament list without them)."""
    if not filaments or "none" not in [f.lower() for f in filaments]:
        return an, filaments
    keep = [j for j, f in enumerate(filaments) if f.lower() != "none"]
    if not keep:
        raise ValueError("every colour is left out: keep at least one")
    remap = np.full(len(an.palette) + 1, -1)      # index -1 (outside) stays -1 through remap[-1]
    remap[keep] = np.arange(len(keep))
    labels = remap[an.labels]
    sil = an.sil & (labels >= 0)
    if not sil.any():
        raise ValueError("nothing is left of the logo once those colours are left out")
    rgb = an.rgb.copy()
    rgb[~sil] = 255
    tot = sil.sum()
    palette = [(an.palette[j][0], float((labels == i).sum() / tot)) for i, j in enumerate(keep)]
    vector = [an.vector[j] for j in keep] if an.vector is not None else None
    dropped = len(an.palette) - len(keep)
    warnings = [w for w in an.warnings if "CANVAS has 4 lanes" not in w]
    warnings.append(f"{dropped} colour{'s' if dropped > 1 else ''} left out (not printed)")
    return Analysis(rgb, sil, labels, palette, warnings, vector), [filaments[j] for j in keep]


def preview_png(an: Analysis, colours: list[str] | None = None) -> bytes:
    cols = colours or [h for h, _ in an.palette]
    out = np.zeros(an.labels.shape + (4,), np.uint8)
    for j, h in enumerate(cols):
        out[an.labels == j] = [int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16), 255]
    im = Image.fromarray(out, "RGBA")
    im.thumbnail((600, 600))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


# ---------------------------------------------------------------- tracing

def _trace(mask: np.ndarray, tmp: Path) -> shapely.Geometry:
    """potrace a bool mask; returns shapely geometry in pixel units, y up (row 0 at the top -> y = H)."""
    Image.fromarray((~mask).astype(np.uint8) * 255).convert("1").save(tmp / "m.pbm")
    subprocess.run(["potrace", "-b", "geojson", "-t", "8", "-a", "1.0", "-O", "0.3", "-o", str(tmp / "m.json"),
                    str(tmp / "m.pbm")], check=True, capture_output=True)
    g = shapely.GeometryCollection()
    polys = []
    for f in json.load(open(tmp / "m.json"))["features"]:
        geom = f["geometry"]
        for p in ([geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]):
            polys.append(Polygon(p[0], p[1:]).buffer(0))
    if polys:
        g = shapely.unary_union(polys)
    return g


def _polys(g):
    g = g.buffer(0)
    if g.is_empty:
        return []
    return [g] if g.geom_type == "Polygon" else [p for p in getattr(g, "geoms", []) if p.geom_type == "Polygon"]


def _extrude(g, z0, z1):
    rings = []
    # shrink 10 um: separates regions that touch at a single point (they'd make non-manifold edges)
    for p in _polys(g.buffer(-0.01, **J)):
        p = orient(p, 1.0)
        rings.append(np.asarray(p.exterior.coords)[:-1])
        rings += [np.asarray(i.coords)[:-1] for i in p.interiors]
    if not rings:
        return Manifold()
    return CrossSection(rings, FillRule.EvenOdd).extrude(z1 - z0).translate((0, 0, z0))


def _to_trimesh(m: Manifold) -> trimesh.Trimesh:
    o = m.to_mesh()
    return trimesh.Trimesh(o.vert_properties[:, :3], o.tri_verts)


def _to_manifold(t: trimesh.Trimesh) -> Manifold:
    return Manifold(Mesh(vert_properties=np.asarray(t.vertices, np.float32), tri_verts=np.asarray(t.faces, np.uint32)))


# ---------------------------------------------------------------- 3MF

_NS = ('xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
       'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
       'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p"')


def write_3mf(path: Path, title: str, parts: list, settings: dict):
    """parts = [(name, trimesh, filament_no[, subtype])] -> one object with one part each (subtype defaults to
    normal_part; negative_part is subtracted by OrcaSlicer when it slices). settings = project_settings."""
    U = lambda: str(uuid.uuid4())

    def mesh_xml(oid, m):
        v = "\n".join(f'<vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>' for x, y, z in m.vertices)
        t = "\n".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in m.faces)
        return f'<object id="{oid}" p:UUID="{U()}" type="model"><mesh><vertices>\n{v}\n</vertices><triangles>\n{t}\n</triangles></mesh></object>'

    oid = len(parts) + 1
    sub = (f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" {_NS}>\n'
           '<metadata name="BambuStudio:3mfVersion">1</metadata>\n<resources>\n'
           + "\n".join(mesh_xml(i + 1, p[1]) for i, p in enumerate(parts)) + "\n</resources>\n</model>\n")
    comps = "\n".join(f'<component p:path="/3D/Objects/parts.model" objectid="{i + 1}" p:UUID="{U()}" '
                      'transform="1 0 0 0 1 0 0 0 1 0 0 0"/>' for i in range(len(parts)))
    main = (f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" {_NS}>\n'
            '<metadata name="Application">BambuStudio-02.08.01.55</metadata>\n'
            '<metadata name="OrcaSlicer">2.5.1</metadata>\n<metadata name="BambuStudio:3mfVersion">1</metadata>\n'
            f'<metadata name="Title">{title}</metadata>\n'
            f'<resources><object id="{oid}" p:UUID="{U()}" type="model"><components>\n{comps}\n</components></object></resources>\n'
            f'<build p:UUID="{U()}"><item objectid="{oid}" p:UUID="{U()}" transform="1 0 0 0 1 0 0 0 1 128 128 0" printable="1"/></build>\n'
            '</model>\n')
    parts = [(*p, "normal_part")[:4] for p in parts]      # optional 4th item: subtype (negative_part, ...)
    pxml = "\n".join(f'<part id="{i + 1}" subtype="{st}"><metadata key="name" value="{n}"/>'
                     '<metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>'
                     f'<metadata key="extruder" value="{e}"/></part>' for i, (n, _, e, st) in enumerate(parts))
    cfg = (f'<?xml version="1.0" encoding="UTF-8"?>\n<config>\n<object id="{oid}"><metadata key="name" value="{title}"/>'
           f'<metadata key="extruder" value="{parts[0][2]}"/>\n{pxml}\n</object>\n'
           '<plate><metadata key="plater_id" value="1"/><metadata key="plater_name" value=""/>'
           f'<metadata key="locked" value="false"/><model_instance><metadata key="object_id" value="{oid}"/>'
           '<metadata key="instance_id" value="0"/></model_instance></plate>\n</config>\n')
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
          '<Default Extension="config" ContentType="text/xml"/></Types>')
    rel = lambda t: ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     f'<Relationship Target="{t}" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rel("/3D/3dmodel.model"))
        z.writestr("3D/3dmodel.model", main)
        z.writestr("3D/_rels/3dmodel.model.rels", rel("/3D/Objects/parts.model"))
        z.writestr("3D/Objects/parts.model", sub)
        z.writestr("Metadata/model_settings.config", cfg)
        z.writestr("Metadata/project_settings.config", json.dumps(settings, indent=4))


def settings_for(kind: str, colours: list[str]) -> dict:
    name = "settings-petg.json" if kind == "petg" else f"settings-pla-{len(colours)}.json"
    s = json.load(open(TEMPLATES / name))
    s["filament_colour"] = [c.upper() for c in colours]
    return s


# ---------------------------------------------------------------- build

@dataclass
class BuildOptions:
    width: float = 56.0           # badge width, mm
    filaments: list = None        # per palette cluster: filament hex colour (same hex = same filament)
    backing: str | None = None    # filament hex for the backing layers (default: the biggest colour)
    thickness: float = 1.8        # badge thickness
    face: float = 0.6             # multi-colour face layers
    depth: float = 2.0            # pocket depth
    clearance: float = 0.15       # pocket gap per side
    min_feature: float = 0.45     # colour regions thinner than this (mm) are merged into their neighbours
    mirror: bool = True           # badge printed face down, pushed straight in


def resolve_filaments(an: Analysis, filaments, backing):
    """-> (fil per palette cluster, unique filaments biggest first, backing)."""
    fil = [f.lower() for f in (filaments or [h for h, _ in an.palette])]
    order = []
    for f in fil:
        if f not in order:
            order.append(f)
    if len(order) > 4:
        raise ValueError("more than 4 filaments: map some colours to the same filament")
    backing = (backing or order[0]).lower()
    if backing not in order:
        backing = order[0]
    return fil, order, backing


def partition(an: Analysis, fil, order, backing, width, mirror, min_feature, inset=0.0, warnings=None):
    """Trace the logo and split it into one region per filament with no gaps or overlaps, in mm, centred on the
    centre of its bounding circle. inset > 0 shrinks the outline by that much per side before splitting.
    -> (exact outline, outline used (shrunk), {filament: region}, everything that isn't backing, filament order)."""
    warnings = warnings if warnings is not None else []
    if an.vector is not None:   # SVG: the exact shapes, nothing traced
        sil = shapely.unary_union(an.vector)
        traced = {f: shapely.unary_union([an.vector[j] for j, g in enumerate(fil) if g == f]) for f in order if f != backing}
    else:
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            sil = _trace(an.sil, tmp)
            masks = {f: np.isin(an.labels, [j for j, g in enumerate(fil) if g == f]) for f in order}
            traced = {f: _trace(m, tmp) for f, m in masks.items() if f != backing}

    x0, y0, x1, y1 = sil.bounds
    s = width / (x1 - x0)
    mx = -s if mirror else s

    def fix(g):  # potrace geojson is in px, y up from the bottom -> mm, mirrored in x when asked
        return affinity.scale(g, mx, s, origin=(0, 0))

    sil = fix(sil)
    traced = {f: fix(g) for f, g in traced.items()}
    c = shapely.minimum_bounding_circle(sil).centroid
    sil = affinity.translate(sil, -c.x, -c.y)
    traced = {f: affinity.translate(g, -c.x, -c.y) for f, g in traced.items()}
    exact = sil
    if inset > 0:
        sil = sil.buffer(-inset, **J)
        if sil.is_empty:
            raise ValueError("nothing is left of the logo after the gap is taken off: make it bigger or the gap smaller")

    # partition: smaller colours first, each clipped to what's left; the backing colour takes the rest
    regions, used = {}, shapely.GeometryCollection()
    e = min_feature / 2
    for f in sorted(traced, key=lambda f: traced[f].area):
        g = traced[f].intersection(sil).difference(used)
        g = g.buffer(-e, **J).buffer(e, **J).intersection(sil).difference(used)
        if g.area < 0.5:
            warnings.append(f"colour {f} disappeared at this size (too small); make the badge bigger")
            continue
        regions[f] = g
        used = used.union(g)
    regions[backing] = sil.difference(used)
    fil_order = [backing] + [f for f in order if f in regions and f != backing]
    return exact, sil, regions, used, fil_order


def build(an: Analysis, opt: BuildOptions, holder: trimesh.Trimesh | None, outdir: Path, name: str = "logo") -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    warnings = []
    fil, order, backing = resolve_filaments(an, opt.filaments, opt.backing)
    _, sil, regions, used, fil_order = partition(an, fil, order, backing, opt.width, opt.mirror, opt.min_feature,
                                                 warnings=warnings)

    parts = []
    for i, f in enumerate(fil_order):
        if f == backing:   # one solid minus the other colours' face (grown 10 um: no pinch points)
            m = _extrude(sil, 0, opt.thickness) - _extrude(used.buffer(0.02, **J), -1, opt.face)
        else:
            m = _extrude(regions[f], 0, opt.face)
        tm = _to_trimesh(m)
        if not tm.is_watertight:
            warnings.append(f"part {f} is not watertight")
        parts.append((f"{name} {f}", tm, i + 1))
        tm.export(outdir / f"{name}-badge-{i + 1}-{f.lstrip('#')}.stl")
    write_3mf(outdir / f"{name}-badge.3mf", f"{name} badge", parts, settings_for("pla", fil_order))

    result = {"badge_size": [round(sil.bounds[2] - sil.bounds[0], 1), round(sil.bounds[3] - sil.bounds[1], 1)],
              "filaments": fil_order, "warnings": warnings, "files": []}

    # holder pocket
    foot = None
    if holder is not None:
        h = holder.copy()
        h.apply_translation([0, 0, -h.bounds[0][2]])
        sec = h.section(plane_origin=[0, 0, 0.2], plane_normal=[0, 0, 1])
        if sec is None:
            warnings.append("holder has no flat bottom at z=0; no pocket cut")
        else:
            pl, _ = sec.to_2D(to_2D=np.eye(4))
            foot = max(pl.polygons_full, key=lambda p: p.area)
            fc = shapely.maximum_inscribed_circle(foot).coords[0] if hasattr(shapely, "maximum_inscribed_circle") \
                else (foot.centroid.x, foot.centroid.y)
            hole = affinity.translate(sil.buffer(opt.clearance, **J), fc[0], fc[1])
            if not foot.buffer(-0.8).contains(hole):
                warnings.append("logo is too big for the holder's bottom (needs ~0.8 mm wall all round): make it smaller")
            above = h.section(plane_origin=[0, 0, opt.depth + 0.4], plane_normal=[0, 0, 1])
            if above is None or not shapely.unary_union(above.to_2D(to_2D=np.eye(4))[0].polygons_full).buffer(0.01).contains(hole):
                warnings.append(f"the holder isn't solid {opt.depth + 0.4:.1f} mm up over the whole pocket: the pocket would break through")
            body = _to_manifold(h) - _extrude(hole, -1, opt.depth)
            ht = _to_trimesh(body)
            ht.export(outdir / f"{name}-holder.stl")
            write_3mf(outdir / f"{name}-holder.3mf", f"{name} holder", [(f"{name} holder", ht, 1)],
                      settings_for("petg", ["#000000"]))
            foot = affinity.translate(foot, -fc[0], -fc[1])
            result["holder_size"] = [round(v, 1) for v in ht.extents]

    result["preview_svg"] = preview_svg(regions, foot, opt.mirror)
    (outdir / "preview.svg").write_text(result["preview_svg"])
    with zipfile.ZipFile(outdir / f"{name}-all.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(outdir.iterdir()):
            if p.suffix in (".3mf", ".stl", ".svg"):
                z.write(p, p.name)
    result["files"] = sorted(p.name for p in outdir.iterdir() if p.suffix in (".3mf", ".stl", ".zip"))
    (outdir / "result.json").write_text(json.dumps({k: v for k, v in result.items() if k != "preview_svg"}, indent=1))
    return result


def preview_svg(regions: dict, foot, mirrored: bool) -> str:
    """The finished underside as seen from below (un-mirrored), holder footprint in grey."""
    sx = -1 if mirrored else 1

    def path(g):
        d = []
        for p in _polys(g):
            for ring in [p.exterior, *p.interiors]:
                c = np.asarray(ring.coords)
                d.append("M" + " L".join(f"{sx * x:.2f},{-y:.2f}" for x, y in c) + "Z")
        return " ".join(d)

    allg = shapely.unary_union([g for g in regions.values()] + ([foot] if foot is not None else []))
    x0, y0, x1, y1 = allg.bounds
    r = max(abs(x0), abs(x1), abs(y0), abs(y1)) + 2
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-r} {-r} {2 * r} {2 * r}">']
    if foot is not None:
        out.append(f'<path d="{path(foot)}" fill="#3a3a3a" fill-rule="evenodd"/>')
    for f, g in regions.items():
        out.append(f'<path d="{path(g)}" fill="{f}" fill-rule="evenodd" stroke="#0004" stroke-width="0.05"/>')
    out.append("</svg>")
    return "".join(out)
