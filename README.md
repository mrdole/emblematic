# Emblematic: multi-colour logo badges and inserts for 3D printing

Upload a logo, get a print-ready multi-colour OrcaSlicer 3MF. A web app (FastAPI + three.js).

**Live (LAN): http://emblematic.apps.lan/** (or http://apps.lan:8105/), on the apps host (CT 220, `~/Projects/home-network/tools/apps/`).
Was **logo-badge** inside `~/Projects/3d-printing/projects/logo-badge` until 2026-12-01 (history kept here);
the old deploy http://logo-badge.apps.lan/ (:8102) still runs until it's removed.

Upload a logo (PNG/JPG/WebP/SVG), map its colours to up to 4 PLA filaments, pick a size and a holder, and download:
- `<name>-badge.3mf`: one object, one part per colour, each on its own filament, with presets (COSMOS AFC, PLA, 0.20 mm Standard, textured PEI) and colours filled in. It prints **face down and mirrored**: only the first 0.6 mm is multi-colour, and the rest is the backing colour.
- `<name>-holder.3mf`: the holder with a logo-outline pocket (+0.15 mm/side, 2 mm deep) in the bottom, PETG tuned.
- The STLs and a zip of everything.

The page has two modes (tabs at the top): **Badge + holder** (above) and **Insert for a model** (below, since 2026-11-20).

It is the same scheme as the hand-made BP/OU badges in `~/Projects/3d-printing/projects/mason-jar-storage` (add_logo.py, add_ou_logo.py), made general.

## How it works (`app/badge.py`)
1. **Analyze:** the image is resampled to 1600 px. The background is found (transparency, or the border colour flooded
   from the edges). Enclosed holes are filled (option). Colours are found by k-means: auto mode merges close
   colours and drops <2 % anti-alias blends. Fringes are smoothed per colour.
2. **Build:** each filament's mask is traced with potrace (geojson). The silhouette is partitioned with no gaps:
   small colours first, then the backing colour takes the rest. Slivers under 0.45 mm are merged into neighbours.
   The partition is scaled, mirrored and centred, then extruded with manifold3d. The pocket is cut at the centre of the
   holder's bottom footprint (maximum inscribed circle). It warns when the logo is <0.8 mm from the edge or the holder
   isn't solid above the pocket.
3. **3MF:** the server can't run OrcaSlicer, so the project settings come from `app/templates/settings-pla-{1..4}.json`
   and `settings-petg.json`. They were captured from `bin/slice` output on 2026-11-20 and contain the printer's LAN IP
   only, no keys. Re-capture them after a preset change: slice any STL with `bin/slice -f PLA ×N -c ...` and copy
   `Metadata/project_settings.config` out of the `.gcode.3mf`.

Holder library: `app/holders/*.stl` (gitignored copies of `../mason-jar-storage/out/* - solid bottom.stl`):
```bash
cp "$HOME/Projects/3d-printing/projects/mason-jar-storage/out/Mason jar storage pocket - solid bottom.stl" app/holders/mason-jar-pocket.stl
cp "$HOME/Projects/3d-printing/projects/mason-jar-storage/out/Mason jar storage tall - solid bottom.stl" app/holders/mason-jar-tall.stl
```
Add more holders by dropping a flat-bottomed STL in there (the file name is the menu name), or upload one in the GUI.

## Model mode: an insert for your own model (`app/insert.py`)
OrcaSlicer has no plugin API, so this lives here and not in the slicer. Upload a logo and a model (STL or 3MF). The app
exports **the insert only**, as a 3MF with filaments and presets set. **The model is never changed**: you cut the pocket in
OrcaSlicer (negative part). The model is used to pick a flat face, to place and size the logo (drag it in the face view, or
type right / up / turn / width), and to check the fit.

- **Faces:** every set of coplanar triangles of 25 mm² or more with room for a 6 mm circle, biggest first (top, bottom,
  side, angled, "inside floor" = faces up with model above it). Default: the top face when it is roomy, else the roomiest
  flat face; the logo starts at the centre of the biggest circle that fits.
- **Warnings:** the logo hangs over the face or comes within 1.2 mm of its edge; the model is thinner than
  pocket depth + 0.6 mm under the logo (rays cast straight in from the face); the insert is over 246 mm (256 bed, 5 mm margin).
- **Gap (default 0.15 mm per side)**, with a switch for which way it goes:
  - *taken from the insert* (default): the insert is 0.15 mm smaller all round, the pocket is the exact logo outline.
  - *taken from the pocket*: the insert is the exact logo size, the exported pocket shape is 0.15 mm bigger all round.
- **Optional pocket shape** (checkbox, secondary): `<name>-pocket.svg` (outline at true size, as you look at the face),
  `<name>-pocket-on-model.stl` (the pocket solid in the model's coordinates, 0.2 mm proud of the face so the cut is clean) and
  `<name>-model-with-pocket.3mf` (your model plus that solid as an OrcaSlicer **negative part**, PETG preset; Orca does the cut
  when it slices). In Orca: right-click the model > Add negative part > Load, or open the 3MF.

### Model library, 3D view, inlay (since 2026-12-01)
- **Model library:** step 3's *Model* menu lists saved models (`/data/models` on the CT, kept across deploys) and the
  holders. Tick *Save it in the model library* when uploading to add one. Remove one by deleting its file there.
- **3D view** (three.js 0.187, vendored in `app/static/three/`, no CDN): orbit/zoom/pan; **click any flat spot** to put the logo
  there (the clicked triangle's index goes to `POST /api/jobs/{job}/face_at`, which returns that plane's face, even a small
  one not in the top-8 list); **drag the logo** across its face. The numbers (right/up/turn/width) stay the truth; the
  flat face view is still under *Flat view of the face*.
- **Model set-up:** turn 90° about X/Y/Z, *Lay this face on the bed*, scale %, reset (`POST .../model/transform`). The job keeps
  the original file plus `model.json` (scale, 3×3 rotation); every step uses the placed model (`insert.place_model`: turned,
  scaled, lowest point z 0, centred). An untouched model is used as uploaded. Faces are named by a plane key (`k<nx>_<ny>_<nz>_<d>`),
  which changes when the model is turned or scaled, so the page re-picks a face after each change. Builds with a changed model
  also export `<name>-model-placed.stl`.
- **Output: Inlay into the model** (`insert.build_inlay`): the model with each logo colour sunk `inlay_depth` (0.6 mm) into the
  face, flush. One 3MF object: the model on filament 1 (*Model filament* colour), the logo colours on 2..4 (each part = model ∩
  the colour's prism, the body = model − all prisms, manifold3d). A logo colour equal to the model filament isn't cut. Needs a
  watertight model; model + logo colours ≤ 4. On the bottom face the colours are the first layers (best); on a side every layer
  swaps filament (it says so).
- **SVG logos with Auto colours use the exact shapes** (`badge.svg_shapes` + `analyze_vector`, svgelements): fill colours as
  they are, painted order, strokes as outlines, no potrace, no smoothing, so pixel art keeps square corners. Gradients,
  see-through fills, text or embedded bitmaps fall back to tracing (the page says so). Picking a colour count traces as before.

Checked 2026-12-01 against a local server (API only; the page in a browser not yet): Win95 Bluetooth icon
(`../esp32-case/art/`) inlaid 23 mm wide, 0.6 mm deep, in the ESP32 blank lid's outer face, grey lid + black/blue/white:
all parts watertight, `bin/slice` 21 min 5.4 g, colour tool changes only in the first layers. Turn/scale/lay-flat, face
picking by triangle, the 5-filament refusal, insert mode on a scaled model and the old `face` id requests all work.

### Depth modes
| Mode | What | Prints | Use for |
|---|---|---|---|
| **A. Single depth** (default) | one insert height (2.0 mm). Colours only in the 0.6 mm face, backing colour behind | **face down, mirrored**; turn it over into the pocket | flat-colour logos |
| **B. Depth per colour** | one height per filament (default backing 1.6, others 2.4): stepped relief. Each colour is the top 0.6 mm of its step, on the backing | **face up, not mirrored** | flat-colour logos where parts should stand proud |
| **C. Greyscale heightmap** | brightness sets the height between lowest (0.8) and tallest (3.0), one filament. "Dark is tall" inverts it. Brightness is stretched to the 1st..99th percentile found inside the logo; grid cell 0.2 mm | **face up, not mirrored** | photos and shaded art |

Mode C writes the chosen layer height (default 0.10 mm) into the 3MF, so Orca shows the process as modified. Use 0.08 to
0.12 mm: at 0.20 the slopes show stair-steps, and thin layers take 2 to 3 times as long. It warns under 8 height steps.
A flat-colour logo in mode C only gives a few plateaus (the page says so). `bin/slice` loads its own process preset, so pass
`-s layer_height=0.1` there.

All inserts: **PLA, textured PEI, COSMOS AFC, 0.20 mm Standard**, flat on the plate, no supports. Filament 1 is the backing.

## Run / deploy
```bash
deploy-app app emblematic                        # from this folder: rsync + docker build on CT 220 (~1 min)
deploy-app logs emblematic
cd app && DATA_DIR=/tmp/lb uv run --with-requirements requirements.txt uvicorn server:app --port 8099   # local
```
Jobs (uploads + outputs) live in `/data/jobs` on the CT (`/srv/apps/emblematic/data`) and are deleted after 14 days.
LAN only, no login.

`./check-model-mode [URL]` (VS Code task "check: model mode"; needs `~/Projects/3d-printing` for `bin/slice` and the test logos, or `PRINTING_ROOT=`) runs BP and OU on the Mason jar holder in modes
A, B and C through the web API and slices every insert with `bin/slice`; files land in `out/model-mode/` (gitignored).

## Checked 2026-11-20
BP (4 colours found, mapped to 3) and OU (2) logos: watertight parts, previews read correctly from below,
and the badge 3MF from the deployed app slices with `bin/slice` (BP 15.7 min, 5.0 g). Not printed yet.

Model mode, same day, against the deployed app (bottom face of the Mason jar pocket holder, 50 mm wide, gap on the insert):
| Logo | A single 2.0 mm | B 1.6 / 2.4 mm | C heightmap 0.8..3.0 mm at 0.10 |
|---|---|---|---|
| BP (3 filaments) | 14 min, 4.2 g | 12 min, 3.9 g | 16 min, 3.7 g |
| OU (2 filaments) | 12 min, 4.6 g | 8 min, 4.2 g | 11 min, 2.9 g |

All parts watertight, no warnings, model reported 5.08 mm thick. The model-with-pocket 3MF slices too (21.3 g against 21.7 g
for the plain holder, so the negative part is applied). The page was checked in a browser on the local server (placement
drag view, all three modes, both warnings). Not printed yet, and not opened in the OrcaSlicer GUI: whether "Add negative
part > Load" keeps the STL's position is untested, the model-with-pocket 3MF is the sure way.

## Releasing it
Versions and changes: `CHANGELOG.md`. What still ties it to revan's setup, to clear before a public release:
- `app/templates/*.json` are OrcaSlicer project settings captured from the COSMOS (OpenCentauri) Centauri Carbon
  preset and hold the printer's LAN IP: blank the host fields, or ship them as "Centauri Carbon + COSMOS" presets with a
  note on how to capture your own.
- `app/holders/` is empty in git (holders are revan's Mason jar models); ship at least one generic holder or none.
- No login and LAN-only: fine for a self-hosted Docker app, say so in the README; jobs expire after 14 days.
- No licence picked yet (three.js in `app/static/three/` is MIT, its LICENSE is included).
- `check-model-mode` uses `~/Projects/3d-printing` test logos; a release needs its own sample logo + model in `examples/`.
