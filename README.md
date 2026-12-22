# Emblematic

**Turn a logo into a print-ready multi-colour 3D print.** Upload a PNG, JPG, WebP or SVG, map its colours to up to 4
filaments, and download an OrcaSlicer 3MF. Each colour is already its own part on its own filament, and the presets are
filled in.

A small self-hosted web app (FastAPI, potrace, manifold3d, three.js).

## What it makes
- **Badge + holder:** a press-in badge (prints face down, so only the first 0.6 mm is multi-colour) and a holder with a
  matching logo-shaped pocket, 0.15 mm clearance per side.
- **Insert for your own model:** load an STL or 3MF, then click a flat face in the 3D view and drag the logo where you want
  it. You get the insert only, with three depth modes:
  - single depth
  - stepped depth per colour
  - greyscale heightmap for photos
  
  An optional negative-part 3MF cuts the matching pocket in OrcaSlicer.
- **Inlay into the model:** the logo colours sunk 0.6 mm into the model's face, flush, as one multi-colour 3MF.
- **Name tag** (`/tag`) for a bag, shelf or drawer: strap hole, a printed QR code, the name and a logo or icon on one flat
  plate. Every part can have its own filament slot. Or the same as a **wire-shelf clip**: a 6 in clip with the QR, name
  and logo flush in its front and pinch jaws on the back that push onto the shelf's front wire (wire size is a setting);
  it prints face down with no supports.

  ![Example wire-shelf clip: front, back with the pinch hooks, one hook from the end](app/static/examples/wire-clip.png)
- SVGs with flat colours keep their exact shapes (pixel art stays square). Any colour can be left out: the background
  colour drops away, and an inner colour becomes a hole.
- It warns about thin walls, logos too close to an edge, or parts bigger than the bed.

The details are in [docs/how-it-works.md](docs/how-it-works.md).

## Run it
With Docker (image built by GitHub Actions from `main`):
```bash
docker run -d --name emblematic -p 8080:8080 -v emblematic-data:/data ghcr.io/mrdole/emblematic:latest
```
Then open http://localhost:8080/. Uploads and outputs are kept in `/data` and deleted after 14 days. Saved models go in
`/data/models`. To add holders, mount a folder of flat-bottomed STLs on `/app/holders`.

From source: see [docs/development.md](docs/development.md).

**There is no login.** Run it on your own network, or put it behind an authenticating reverse proxy before exposing it.

## Printer presets
The 3MF project settings in `app/templates/` come from an **Elegoo Centauri Carbon** (0.4 mm nozzle, 4-colour CANVAS unit,
OpenCentauri COSMOS firmware, OrcaSlicer 2.5). With another printer, open the 3MF in OrcaSlicer and switch the printer and
filament presets: the geometry and the per-filament parts stay the same. To make it native for your printer, replace the
templates (see *How it works*, step 3).

## Status
Early (0.1.0, see [CHANGELOG.md](CHANGELOG.md)). Used on one printer so far. Issues and pull requests are welcome.

## Licence
MIT, see [LICENSE](LICENSE). three.js (vendored in `app/static/three/`) is MIT too.
