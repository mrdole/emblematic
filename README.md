# logo-badge: web GUI for multi-colour logo badges

**http://logo-badge.apps.lan/** (or http://apps.lan:8102/), on the apps host (CT 220, `~/Projects/home-network/tools/apps/`).
Upload a logo (PNG/JPG/WebP/SVG), map its colours to up to 4 PLA filaments, pick a size and a holder, and download:
- `<name>-badge.3mf`: one object, one part per colour, each on its own filament, with presets (COSMOS AFC, PLA, 0.20 mm Standard, textured PEI) and colours filled in. It prints **face down and mirrored**: only the first 0.6 mm is multi-colour, and the rest is the backing colour.
- `<name>-holder.3mf`: the holder with a logo-outline pocket (+0.15 mm/side, 2 mm deep) in the bottom, PETG tuned.
- The STLs and a zip of everything.

It is the same scheme as the hand-made BP/OU badges in `../mason-jar-storage` (add_logo.py, add_ou_logo.py), made general.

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
cp "../mason-jar-storage/out/Mason jar storage pocket - solid bottom.stl" app/holders/mason-jar-pocket.stl
cp "../mason-jar-storage/out/Mason jar storage tall - solid bottom.stl" app/holders/mason-jar-tall.stl
```
Add more holders by dropping a flat-bottomed STL in there (the file name is the menu name), or upload one in the GUI.

## Run / deploy
```bash
deploy-app app logo-badge                        # from this folder: rsync + docker build on CT 220 (~1 min)
deploy-app logs logo-badge
cd app && DATA_DIR=/tmp/lb uv run --with-requirements requirements.txt uvicorn server:app --port 8099   # local
```
Jobs (uploads + outputs) live in `/data/jobs` on the CT (`/srv/apps/logo-badge/data`) and are deleted after 14 days.
LAN only, no login.

## Checked 2026-11-20
BP (4 colours found, mapped to 3) and OU (2) logos: watertight parts, previews read correctly from below,
and the badge 3MF from the deployed app slices with `bin/slice` (BP 15.7 min, 5.0 g). Not printed yet.
