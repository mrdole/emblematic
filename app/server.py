"""Emblematic (was logo-badge) web GUI: upload a logo, pick colours/size/holder, download OrcaSlicer 3MFs.

uvicorn server:app --host 0.0.0.0 --port 8080      (DATA_DIR defaults to /data, or ./data when that's missing)
"""
import base64
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

import trimesh
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import badge
import insert
import tag

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DATA_DIR") or ("/data" if Path("/data").is_dir() else HERE / "data"))
JOBS = DATA / "jobs"
HOLDERS = HERE / "holders"
JOBS.mkdir(parents=True, exist_ok=True)
KEEP_DAYS = 14
MAX_UPLOAD = 25 * 1024 * 1024

app = FastAPI(title="Emblematic")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
app.mount("/fonts", StaticFiles(directory=HERE / "fonts"), name="fonts")


def _job(job: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{12}", job):
        raise HTTPException(404, "no such job")
    d = JOBS / job
    if not d.is_dir():
        raise HTTPException(404, "job expired; upload the logo again")
    return d


def _cleanup():
    cut = time.time() - KEEP_DAYS * 86400
    for d in JOBS.iterdir():
        if d.is_dir() and d.stat().st_mtime < cut:
            shutil.rmtree(d, ignore_errors=True)


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", Path(name).stem.lower()).strip("-")
    return (s or "logo")[:30]


def _analysis(d: Path, k: int | None, fill_holes: bool):
    meta = json.loads((d / "meta.json").read_text())
    data = (d / meta["image"]).read_bytes()
    if k is None and meta["image"].endswith(".svg"):    # Auto colours on an SVG: its exact shapes, no tracing
        try:
            shapes, _ = badge.svg_shapes(data)
            return meta, badge.analyze_vector(shapes, fill_holes)
        except Exception as e:
            an = badge.analyze(badge.load_image(data, meta["image"]), k, fill_holes)
            an.warnings.insert(0, f"SVG traced as a picture ({e})")
            return meta, an
    im = badge.load_image(data, meta["image"])
    return meta, badge.analyze(im, k, fill_holes)


def _leave_out(an, filaments):
    try:
        return badge.drop_colours(an, filaments)
    except ValueError as e:
        raise HTTPException(400, str(e))


def _holders():
    return sorted(p.stem for p in HOLDERS.glob("*.stl"))


@app.get("/", response_class=HTMLResponse)
def index():
    return (HERE / "static" / "index.html").read_text()


@app.get("/api/holders")
def holders():
    return {"holders": _holders()}


@app.post("/api/analyze")
async def analyze(file: UploadFile | None = File(None), job: str = Form(""), k: int = Form(0),
                  fill_holes: bool = Form(True)):
    _cleanup()
    if file is not None and file.filename:
        data = await file.read()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "image too big (25 MB max)")
        job = uuid.uuid4().hex[:12]
        d = JOBS / job
        d.mkdir()
        ext = Path(file.filename).suffix.lower() or ".png"
        (d / f"source{ext}").write_bytes(data)
        (d / "meta.json").write_text(json.dumps({"image": f"source{ext}", "name": _slug(file.filename)}))
    d = _job(job)
    try:
        meta, an = _analysis(d, k or None, fill_holes)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # unreadable image
        raise HTTPException(400, f"couldn't read that image: {e}")
    png = badge.preview_png(an)
    h, w = an.sil.shape
    b64 = lambda data: "data:image/png;base64," + base64.b64encode(data).decode()
    return {"job": job, "name": meta["name"], "vector": an.vector is not None, "palette": [{"hex": c, "share": round(s, 4)} for c, s in an.palette],
            "warnings": an.warnings, "aspect": round(h / w, 4), "preview": b64(png),
            "box": {k: round(float(v), 5) for k, v in insert.logo_box(an).items()},
            "grey": b64(insert.grey_png(an, False)), "grey_inv": b64(insert.grey_png(an, True))}


@app.post("/api/jobs/{job}/holder")
async def upload_holder(job: str, file: UploadFile = File(...)):
    d = _job(job)
    data = await file.read()
    if len(data) > MAX_UPLOAD * 2:
        raise HTTPException(413, "STL too big (50 MB max)")
    (d / "holder-upload.stl").write_bytes(data)
    try:
        m = trimesh.load(d / "holder-upload.stl", file_type="stl")
    except Exception as e:
        raise HTTPException(400, f"couldn't read that STL: {e}")
    return {"size": [round(v, 1) for v in m.extents], "watertight": bool(m.is_watertight)}


class BuildReq(BaseModel):
    job: str
    k: int = 0
    fill_holes: bool = True
    filaments: list[str]
    backing: str | None = None
    width: float = 56
    holder: str = "none"          # a library name, "upload", or "none"
    clearance: float = 0.15
    depth: float = 2.0
    thickness: float = 1.8
    name: str | None = None


@app.post("/api/build")
def build(r: BuildReq):
    d = _job(r.job)
    for v, lo, hi, what in ((r.width, 10, 240, "width"), (r.clearance, 0, 1, "clearance"), (r.depth, 0.6, 10, "depth"),
                            (r.thickness, 0.8, 10, "thickness")):
        if not lo <= v <= hi:
            raise HTTPException(400, f"{what} must be between {lo} and {hi}")
    if not all(re.fullmatch(r"#[0-9a-fA-F]{6}|none", f) for f in r.filaments):
        raise HTTPException(400, "colours must be #rrggbb (or none to leave one out)")
    meta, an = _analysis(d, r.k or None, r.fill_holes)
    if len(r.filaments) != len(an.palette):
        raise HTTPException(400, "colour list doesn't match the analysis; analyze again")
    an, r.filaments = _leave_out(an, r.filaments)
    holder = None
    if r.holder == "upload":
        if not (d / "holder-upload.stl").exists():
            raise HTTPException(400, "upload a holder STL first")
        holder = trimesh.load(d / "holder-upload.stl", file_type="stl")
    elif r.holder != "none":
        if r.holder not in _holders():
            raise HTTPException(400, "unknown holder")
        holder = trimesh.load(HOLDERS / f"{r.holder}.stl")
    out = d / "out"
    shutil.rmtree(out, ignore_errors=True)
    name = _slug(r.name or meta["name"])
    opt = badge.BuildOptions(width=r.width, filaments=r.filaments, backing=r.backing, thickness=r.thickness,
                             depth=r.depth, clearance=r.clearance)
    if holder is not None and r.thickness > r.depth:
        raise HTTPException(400, "badge thickness must not be more than the pocket depth (it would stick out)")
    try:
        res = badge.build(an, opt, holder, out, name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    res["holder_size"] = [float(v) for v in res.get("holder_size", [])]
    return res


# ---------------------------------------------------------------- model mode (insert or inlay)
# The job keeps the original model (model-upload.stl|3mf) and how it is set up (model.json: name, scale, rot 3x3).
# Every step works on the placed model: insert.place_model() of the original, or the original itself when untouched.

LIB = DATA / "models"
LIB.mkdir(parents=True, exist_ok=True)
MODEL_EXT = (".stl", ".3mf")


def _model_path(d: Path):
    return next((p for p in (d / "model-upload.stl", d / "model-upload.3mf") if p.exists()), None)


def _model_state(d: Path) -> dict:
    p = d / "model.json"
    st = json.loads(p.read_text()) if p.exists() else {}
    st.setdefault("scale", 1.0)
    st.setdefault("rot", [[1, 0, 0], [0, 1, 0], [0, 0, 1]])
    st.setdefault("name", "model")
    return st


def _touched(st) -> bool:
    import numpy as np
    return abs(st["scale"] - 1) > 1e-9 or not np.allclose(st["rot"], np.eye(3))


def _model(d: Path):
    mp = _model_path(d)
    if mp is None:
        raise HTTPException(400, "pick or upload a model first")
    st = _model_state(d)
    m = insert.load_model(mp)
    return (insert.place_model(m, st["scale"], st["rot"]) if _touched(st) else m), st


def _model_info(d: Path) -> dict:
    m, st = _model(d)
    fs = insert.faces(m)
    return {"name": st["name"], "size": [round(float(v), 1) for v in m.extents], "watertight": bool(m.is_watertight),
            "faces": insert.faces_json(fs), "default": insert.default_face(fs), "scale": st["scale"],
            "transformed": _touched(st), "triangles": int(len(m.faces)), "v": int(time.time() * 1000)}


def _library():
    out = [{"id": f"lib/{p.name}", "name": p.stem, "kind": "library"} for p in sorted(LIB.iterdir()) if p.suffix.lower() in MODEL_EXT]
    out += [{"id": f"holder/{p.name}", "name": p.stem, "kind": "holder"} for p in sorted(HOLDERS.glob("*.stl"))]
    return out


def _set_model(d: Path, src: Path, name: str):
    for old in (d / "model-upload.stl", d / "model-upload.3mf", d / "model.json", d / "model-view.stl"):
        old.unlink(missing_ok=True)
    p = d / f"model-upload{src.suffix.lower()}"
    shutil.copyfile(src, p)
    (d / "model.json").write_text(json.dumps({"name": name, "scale": 1.0, "rot": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}))
    try:
        return _model_info(d)
    except ValueError as e:
        p.unlink(missing_ok=True)
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        p.unlink(missing_ok=True)
        raise HTTPException(400, f"couldn't read that model: {e}")


@app.get("/api/models")
def models():
    return {"models": _library()}


@app.post("/api/jobs/{job}/model")
async def upload_model(job: str, file: UploadFile = File(...), save: bool = Form(False), lib_name: str = Form("")):
    d = _job(job)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in MODEL_EXT:
        raise HTTPException(400, "the model must be an STL or a 3MF")
    data = await file.read()
    if len(data) > MAX_UPLOAD * 4:
        raise HTTPException(413, "model too big (100 MB max)")
    tmp = d / f"incoming{ext}"
    tmp.write_bytes(data)
    name = Path(file.filename).stem
    info = _set_model(d, tmp, name)
    if save:     # only after it loaded and has a flat face
        slug = re.sub(r"[^A-Za-z0-9 ._-]+", "", lib_name or name).strip(" .")[:60] or "model"
        shutil.copyfile(tmp, LIB / f"{slug}{ext}")
        info["saved"] = slug
    tmp.unlink(missing_ok=True)
    return info


class LibReq(BaseModel):
    id: str


@app.post("/api/jobs/{job}/model/library")
def pick_library(job: str, r: LibReq):
    d = _job(job)
    item = next((m for m in _library() if m["id"] == r.id), None)
    if item is None:
        raise HTTPException(404, "no such model in the library")
    src = (LIB if item["kind"] == "library" else HOLDERS) / r.id.split("/", 1)[1]
    return _set_model(d, src, item["name"])


class TransformReq(BaseModel):
    scale: float | None = None          # absolute, 1 = as uploaded
    turn_axis: str | None = None        # x / y / z: turn by turn_deg
    turn_deg: float = 90
    lay_key: str | None = None          # put this face on the bed
    reset: bool = False


@app.post("/api/jobs/{job}/model/transform")
def transform(job: str, r: TransformReq):
    d = _job(job)
    st = _model_state(d)
    if r.reset:
        st["scale"], st["rot"] = 1.0, [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    if r.scale is not None:
        if not 0.05 <= r.scale <= 20:
            raise HTTPException(400, "scale must be between 5 % and 2000 %")
        st["scale"] = r.scale
    if r.turn_axis:
        if r.turn_axis not in ("x", "y", "z") or not -360 <= r.turn_deg <= 360:
            raise HTTPException(400, "turn: axis x, y or z, up to 360 degrees")
        st["rot"] = insert.turn(st["rot"], r.turn_axis, r.turn_deg).tolist()
    if r.lay_key:
        m, _ = _model(d)
        try:
            f = insert.face_at(m, key=r.lay_key)
        except ValueError as e:
            raise HTTPException(400, str(e))
        st["rot"] = insert.lay_flat(st["rot"], f.normal).tolist()
    (d / "model.json").write_text(json.dumps(st))
    (d / "model-view.stl").unlink(missing_ok=True)
    try:
        return _model_info(d)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/jobs/{job}/model.stl")
def model_stl(job: str):
    """The placed model for the 3D view. Triangle order is the same as the server's, so a clicked triangle index
    names the face (face_at)."""
    d = _job(job)
    p = d / "model-view.stl"
    if not p.exists():
        m, _ = _model(d)
        m.export(p)
    return FileResponse(p, media_type="model/stl", headers={"Cache-Control": "no-store"})


class FaceReq(BaseModel):
    tri: int


@app.post("/api/jobs/{job}/face_at")
def pick_face(job: str, r: FaceReq):
    m, _ = _model(_job(job))
    try:
        f = insert.face_at(m, tri=r.tri)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return insert.faces_json([f])[0]


class InsertReq(BaseModel):
    job: str
    k: int = 0
    fill_holes: bool = True
    filaments: list[str]
    backing: str | None = None
    width: float = 40
    mode: str = "a"
    height: float = 2.0
    heights: dict[str, float] = {}
    min_h: float = 0.8
    max_h: float = 3.0
    invert: bool = False
    layer: float = 0.10
    relief_colour: str = "#ffffff"
    clearance: float = 0.15
    clearance_on: str = "insert"
    pocket_depth: float = 2.0
    use_model: bool = True
    face: int | None = None
    face_key: str | None = None
    output: str = "insert"        # insert, or inlay (the colours sunk into the model itself)
    inlay_depth: float = 0.6
    model_colour: str = "#8a8d91"
    dx: float = 0
    dy: float = 0
    rot: float = 0
    export_pocket: bool = True
    name: str | None = None


@app.post("/api/insert")
def build_insert(r: InsertReq):
    d = _job(r.job)
    hx = lambda c: bool(re.fullmatch(r"#[0-9a-fA-F]{6}", c))
    checks = [(r.width, 8, insert.BED, "width"), (r.clearance, 0, 1, "gap"), (r.pocket_depth, 0.2, 20, "pocket depth"),
              (r.height, 0.4, 20, "insert height"), (r.min_h, 0.4, 20, "lowest height"), (r.max_h, 0.6, 20, "tallest height"),
              (r.layer, 0.04, 0.32, "layer height"), (r.rot, -360, 360, "rotation")]
    checks += [(v, 0.4, 20, f"height of {c}") for c, v in r.heights.items()]
    for v, lo, hi, what in checks:
        if not lo <= v <= hi:
            raise HTTPException(400, f"{what} must be between {lo} and {hi}")
    if r.mode not in ("a", "b", "c") or r.clearance_on not in ("insert", "pocket"):
        raise HTTPException(400, "unknown depth mode or gap side")
    if r.output not in ("insert", "inlay"):
        raise HTTPException(400, "output must be insert or inlay")
    if not all(hx(f) for f in [*r.heights, r.relief_colour, r.model_colour]) or not all(f == "none" or hx(f) for f in r.filaments):
        raise HTTPException(400, "colours must be #rrggbb (or none to leave one out)")
    meta, an = _analysis(d, r.k or None, r.fill_holes)
    if len(r.filaments) != len(an.palette):
        raise HTTPException(400, "colour list doesn't match the analysis; analyze again")
    an, r.filaments = _leave_out(an, r.filaments)
    model = None
    if r.use_model or r.output == "inlay":
        if _model_path(d) is None:
            raise HTTPException(400, "pick or upload a model first" + ("" if r.output == "inlay" else " (or switch the model off)"))
        model, st = _model(d)
    out = d / "out"
    shutil.rmtree(out, ignore_errors=True)
    opt = insert.InsertOptions(
        width=r.width, filaments=r.filaments, backing=r.backing, mode=r.mode, height=r.height,
        heights={k.lower(): v for k, v in r.heights.items()}, min_h=r.min_h, max_h=r.max_h, invert=r.invert, layer=r.layer,
        relief_colour=r.relief_colour, clearance=r.clearance, clearance_on=r.clearance_on, pocket_depth=r.pocket_depth,
        face_id=r.face, face_key=r.face_key, dx=r.dx, dy=r.dy, rot=r.rot, export_pocket=r.export_pocket,
        inlay_depth=r.inlay_depth, model_colour=r.model_colour, export_model=model is not None and _touched(st))
    try:
        if r.output == "inlay":
            return insert.build_inlay(an, opt, model, out, _slug(r.name or meta["name"]))
        return insert.build(an, opt, model, out, _slug(r.name or meta["name"]))
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---------------------------------------------------------------- icon library (optional): pictures from another server
# ICON_LIBRARY_URL answers GET /api/library (packs [{id, name}]), ?pack=<id> or ?q=<words> (pictures [{id, name}]) and
# /library/thumb?id=<id>&px=<size> (PNG). Only that server is asked; the browser never names a host.

def _library_get(path: str, **q):
    base = os.environ.get("ICON_LIBRARY_URL", "").rstrip("/")
    if not base:
        return None
    try:
        with urllib.request.urlopen(f"{base}{path}?{urllib.parse.urlencode(q)}", timeout=10) as r:
            return r.read(MAX_UPLOAD)
    except urllib.error.HTTPError as e:
        raise HTTPException(404 if e.code == 404 else 502, "the icon library doesn't have that")
    except OSError:
        raise HTTPException(502, "the icon library didn't answer")


@app.get("/api/library")
def library(pack: str = "", q: str = ""):
    data = _library_get("/api/library", **({"pack": pack} if pack else {"q": q} if q else {}))
    items = json.loads(data) if data else []
    if pack or q:
        return items
    return [p for p in items if json.loads(_library_get("/api/library", pack=p["id"]) or "[]")]     # no empty packs


@lru_cache(maxsize=3000)
def _picture(id: str, px: int):
    return _library_get("/library/thumb", id=id, px=px)


@app.get("/api/library/picture")
def library_picture(id: str, px: int = 64):
    data = _picture(id, max(16, min(1024, px)))
    if not data:
        raise HTTPException(404, "this server has no icon library")
    return Response(data, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


# ---------------------------------------------------------------- tags (tag.py): name + QR + logo on a plate

@app.get("/tag", response_class=HTMLResponse)
def tag_page():
    return (HERE / "static" / "tag.html").read_text()


@app.post("/tag")
async def tag_from_elsewhere(name: str = Form(""), qr: str = Form(""), icon: str = Form(""), ref: str = Form(""),
                             shape: str = Form(""), logo: UploadFile | None = File(None)):
    """Another web page's form can open the tag page filled in: name, qr (the link), icon (a Material icon name) or a
    logo picture, ref (its own id for the thing; it goes in the file name) and shape (plate or clip)."""
    _cleanup()
    job = uuid.uuid4().hex[:12]
    d = JOBS / job
    d.mkdir()
    fill = {"name": name[:80], "qr": qr[:300], "icon": icon[:60] if icon in tag.icons() else "", "ref": ref[:20], "logo": False,
            "shape": shape if shape in ("plate", "clip") else "plate"}
    if logo is not None and logo.filename:
        data = await logo.read()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "logo too big (25 MB max)")
        _save_logo(d, logo.filename, data)
        fill["logo"] = bool(data)
    (d / "tag.json").write_text(json.dumps(fill))
    return RedirectResponse(f"/tag?job={job}", status_code=303)


def _save_logo(d: Path, filename: str, data: bytes):
    ext = Path(filename).suffix.lower()
    ext = ext if re.fullmatch(r"\.[a-z0-9]{1,5}", ext) else ".png"
    (d / f"source{ext}").write_bytes(data)
    (d / "meta.json").write_text(json.dumps({"image": f"source{ext}", "name": _slug(filename)}))


@app.get("/api/tag/options")
def tag_options():
    return {**tag.slots(), "fonts": list(tag.FONTS), "sizes": {k: asdict(v) for k, v in tag.SIZES.items()}, "icons": sorted(tag.icons())}


@app.get("/api/tag/fill/{job}")
def tag_fill(job: str):
    p = _job(job) / "tag.json"
    return json.loads(p.read_text()) if p.exists() else {}


@lru_cache(maxsize=16)
def _tag_logo(d: Path):
    """The job's logo, analysed once: the preview asks for it again on every change. (A new logo is a new job.)"""
    data = (d / json.loads((d / "meta.json").read_text())["image"]).read_bytes()
    return tag.pixel_art(data) or _analysis(d, None, False)[1]


@app.post("/api/tag/logo")
async def tag_logo(file: UploadFile = File(...)):
    _cleanup()
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "picture too big (25 MB max)")
    d = JOBS / uuid.uuid4().hex[:12]
    d.mkdir()
    _save_logo(d, file.filename or "logo.png", data)
    return {"job": d.name}


class Slot(BaseModel):
    colour: str
    material: str = "PLA"
    name: str = ""
    grams: float | None = None
    preset: str = ""


class TagReq(BaseModel):
    job: str = ""                     # holds the logo; "" = no logo
    logo: bool = True
    name: str
    name2: str = ""
    qr: str = ""
    icon: str = ""
    ref: str = ""
    font: str = "Titan One"
    size: float = 16
    logo_size: float = 24
    hole: bool = True
    base: int = 3
    letters: int = 4
    outline_slot: int = 2
    qr_light: int = 4
    qr_dark: int = 2
    logo_map: list[int | str] = []
    shape: str = "plate"              # plate | clip (wire-shelf clip, tag.clip_plan)
    wire: float = 4.7
    tag_size: str = "L"               # plate: S | M | L (tag.SIZES)
    slots: list[Slot]
    make: bool = False                # also write the 3MF


@app.post("/api/tag")
def make_tag(r: TagReq):
    if len(r.slots) != 4 or not all(re.fullmatch(r"#[0-9a-fA-F]{6}", s.colour) for s in r.slots):
        raise HTTPException(400, "four filament colours (#rrggbb) are needed")
    if r.font not in tag.FONTS:
        raise HTTPException(400, "unknown font")
    if r.shape not in ("plate", "clip"):
        raise HTTPException(400, "the shape is plate or clip")
    if r.tag_size not in tag.SIZES:
        raise HTTPException(400, "the size is S, M or L")
    for v, lo, hi, what in ((r.size, 6, 40, "letter height"), (r.logo_size, 8, 80, "logo size")):
        if not lo <= v <= hi:
            raise HTTPException(400, f"{what} must be between {lo} and {hi} mm")
    if not all(n in (1, 2, 3, 4) for n in (r.base, r.letters, r.outline_slot, r.qr_light, r.qr_dark)) or \
            not all(str(n) in ("1", "2", "3", "4", "none") for n in r.logo_map):
        raise HTTPException(400, "slots are 1 to 4")
    if len(r.name) > 80 or len(r.name2) > 80 or len(r.qr) > 300:
        raise HTTPException(400, "that text is too long")
    an = None
    d = _job(r.job) if r.job else None
    if d is not None and r.logo and (d / "meta.json").exists():
        try:
            an = _tag_logo(d)
        except Exception as e:
            raise HTTPException(400, f"couldn't read that logo: {e}")
    slots = [s.model_dump() for s in r.slots]
    opt = tag.TagOptions(r.name, r.name2, r.qr.strip(), r.icon.strip(), r.font, r.size, r.logo_size, hole=r.hole, base=r.base,
                         letters=r.letters, outline_slot=r.outline_slot, qr_light=r.qr_light, qr_dark=r.qr_dark, logo=r.logo_map,
                         shape=r.shape, wire=r.wire, tag_size=r.tag_size, outline=tag.SIZES[r.tag_size].outline)
    try:
        p = tag.clip_plan(opt, slots, an) if r.shape == "clip" else tag.plan(opt, slots, an)
        res = {"svg": tag.preview_svg(p, slots), "size": [round(p["w"]), round(p["h"]), p.get("depth", tag.Z_TOP)], "warnings": p["warnings"],
               "palette": [h for h, _ in an.palette] if an else [], "logo_map": p["logo"]}
        if r.make:
            if d is None:
                _cleanup()
                d = JOBS / uuid.uuid4().hex[:12]
                d.mkdir()
            out = d / "out"
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir()
            title = " ".join(f"{r.name} {r.name2}".split())
            ref = re.sub(r"[^A-Za-z0-9]+", "", r.ref)
            kind = "clip" if r.shape == "clip" else "tag" if r.tag_size == "L" else f"tag-{r.tag_size}"
            f = f"{ref + '-' if ref else ''}{re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:40] or 'tag'}-{kind}.3mf"
            tag.build(p, slots, f"{title} {kind}", out / f)
            res.update(job=d.name, file=f)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return res


@app.get("/api/jobs/{job}/files/{fname}")
def download(job: str, fname: str):
    d = _job(job) / "out"
    p = (d / fname).resolve()
    if p.parent != d.resolve() or not p.is_file():
        raise HTTPException(404, "no such file")
    return FileResponse(p, filename=fname)


@app.get("/healthz")
def health():
    return Response("ok")
