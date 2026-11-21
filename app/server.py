"""Logo badge web GUI: upload a logo, pick colours/size/holder, download OrcaSlicer 3MFs.

uvicorn server:app --host 0.0.0.0 --port 8080      (DATA_DIR defaults to /data, or ./data when that's missing)
"""
import base64
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

import trimesh
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

import badge
import insert

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DATA_DIR") or ("/data" if Path("/data").is_dir() else HERE / "data"))
JOBS = DATA / "jobs"
HOLDERS = HERE / "holders"
JOBS.mkdir(parents=True, exist_ok=True)
KEEP_DAYS = 14
MAX_UPLOAD = 25 * 1024 * 1024

app = FastAPI(title="Logo badge")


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
    im = badge.load_image((d / meta["image"]).read_bytes(), meta["image"])
    return meta, badge.analyze(im, k, fill_holes)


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
    return {"job": job, "name": meta["name"], "palette": [{"hex": c, "share": round(s, 4)} for c, s in an.palette],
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
    if not all(re.fullmatch(r"#[0-9a-fA-F]{6}", f) for f in r.filaments):
        raise HTTPException(400, "colours must be #rrggbb")
    meta, an = _analysis(d, r.k or None, r.fill_holes)
    if len(r.filaments) != len(an.palette):
        raise HTTPException(400, "colour list doesn't match the analysis; analyze again")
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


# ---------------------------------------------------------------- model mode (insert only)

def _model_path(d: Path):
    return next((p for p in (d / "model-upload.stl", d / "model-upload.3mf") if p.exists()), None)


@app.post("/api/jobs/{job}/model")
async def upload_model(job: str, file: UploadFile = File(...)):
    d = _job(job)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in (".stl", ".3mf"):
        raise HTTPException(400, "the model must be an STL or a 3MF")
    data = await file.read()
    if len(data) > MAX_UPLOAD * 4:
        raise HTTPException(413, "model too big (100 MB max)")
    for old in (d / "model-upload.stl", d / "model-upload.3mf"):
        old.unlink(missing_ok=True)
    p = d / f"model-upload{ext}"
    p.write_bytes(data)
    try:
        m = insert.load_model(p)
        fs = insert.faces(m)
    except ValueError as e:
        p.unlink(missing_ok=True)
        raise HTTPException(400, str(e))
    except Exception as e:
        p.unlink(missing_ok=True)
        raise HTTPException(400, f"couldn't read that model: {e}")
    return {"name": Path(file.filename).stem, "size": [round(float(v), 1) for v in m.extents],
            "watertight": bool(m.is_watertight), "faces": insert.faces_json(fs), "default": insert.default_face(fs)}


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
    if not all(hx(f) for f in [*r.filaments, *r.heights, r.relief_colour]):
        raise HTTPException(400, "colours must be #rrggbb")
    meta, an = _analysis(d, r.k or None, r.fill_holes)
    if len(r.filaments) != len(an.palette):
        raise HTTPException(400, "colour list doesn't match the analysis; analyze again")
    model = None
    if r.use_model:
        mp = _model_path(d)
        if mp is None:
            raise HTTPException(400, "upload a model first (or switch the model off)")
        model = insert.load_model(mp)
    out = d / "out"
    shutil.rmtree(out, ignore_errors=True)
    opt = insert.InsertOptions(
        width=r.width, filaments=r.filaments, backing=r.backing, mode=r.mode, height=r.height,
        heights={k.lower(): v for k, v in r.heights.items()}, min_h=r.min_h, max_h=r.max_h, invert=r.invert, layer=r.layer,
        relief_colour=r.relief_colour, clearance=r.clearance, clearance_on=r.clearance_on, pocket_depth=r.pocket_depth,
        face_id=r.face, dx=r.dx, dy=r.dy, rot=r.rot, export_pocket=r.export_pocket)
    try:
        return insert.build(an, opt, model, out, _slug(r.name or meta["name"]))
    except ValueError as e:
        raise HTTPException(400, str(e))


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
