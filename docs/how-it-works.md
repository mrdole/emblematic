# How Emblematic works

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
   and `settings-petg.json`. They were captured on 2026-11-20 from OrcaSlicer 2.5 with an Elegoo Centauri Carbon running OpenCentauri COSMOS
   (no printer address, no keys). For your own printer: slice any multi-colour STL in OrcaSlicer, export it as a 3MF and copy
   `Metadata/project_settings.config` out of it (one file per filament count).

Holder library: `app/holders/*.stl` (not in git). Add holders by dropping a flat-bottomed STL in there (the file name is
the menu name), or upload one in the GUI. In Docker, mount a folder on `/app/holders`.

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
- **Model library:** step 3's *Model* menu lists saved models (`$DATA_DIR/models`, kept across restarts) and the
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
inlaid 23 mm wide, 0.6 mm deep, in the ESP32 blank lid's outer face, grey lid + black/blue/white:
all parts watertight, sliced in OrcaSlicer: 21 min 5.4 g, colour tool changes only in the first layers. Turn/scale/lay-flat, face
picking by triangle, the 5-filament refusal, insert mode on a scaled model and the old `face` id requests all work.

### Depth modes
| Mode | What | Prints | Use for |
|---|---|---|---|
| **A. Single depth** (default) | one insert height (2.0 mm). Colours only in the 0.6 mm face, backing colour behind | **face down, mirrored**; turn it over into the pocket | flat-colour logos |
| **B. Depth per colour** | one height per filament (default backing 1.6, others 2.4): stepped relief. Each colour is the top 0.6 mm of its step, on the backing | **face up, not mirrored** | flat-colour logos where parts should stand proud |
| **C. Greyscale heightmap** | brightness sets the height between lowest (0.8) and tallest (3.0), one filament. "Dark is tall" inverts it. Brightness is stretched to the 1st..99th percentile found inside the logo; grid cell 0.2 mm | **face up, not mirrored** | photos and shaded art |

Mode C writes the chosen layer height (default 0.10 mm) into the 3MF, so Orca shows the process as modified. Use 0.08 to
0.12 mm: at 0.20 the slopes show stair-steps, and thin layers take 2 to 3 times as long. It warns under 8 height steps.
A flat-colour logo in mode C only gives a few plateaus (the page says so). When slicing from the OrcaSlicer CLI with a process preset, set `layer_height` there too.

All inserts: **PLA, textured PEI, 0.20 mm Standard** (Centauri Carbon presets), flat on the plate, no supports. Filament 1 is the backing.
