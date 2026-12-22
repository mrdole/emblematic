# Development notes

## Run locally
```bash
cd app && DATA_DIR=/tmp/emblematic-data uv run --with-requirements requirements.txt uvicorn server:app --port 8099
```
Needs `potrace` and `libcairo2` on the system (see `app/Dockerfile`). VS Code tasks: *serve: local*, *check: page script
parses*, *check: model mode*.

## Deploy (author's home server)
`deploy-app app emblematic` rsyncs `app/` to a small Docker host and builds it there; `deploy-app logs emblematic` shows the log.
Anyone else: use the container image (README).

`./check-model-mode [URL]` runs two test logos on a holder in modes A, B and C through the web API and slices every insert with
the OrcaSlicer CLI wrapper from the author's printing workspace (`PRINTING_ROOT`); files land in `out/model-mode/` (gitignored).

## Test results, 2026-11-20
Logo 1 (4 colours found, mapped to 3) and logo 2 (2) logos: watertight parts, previews read correctly from below,
and the badge 3MF from the deployed app slices with the OrcaSlicer CLI (BP 15.7 min, 5.0 g). Not printed yet.

Model mode, same day, against the deployed app (bottom face of a jar-lid holder, 50 mm wide, gap on the insert):
| Logo | A single 2.0 mm | B 1.6 / 2.4 mm | C heightmap 0.8..3.0 mm at 0.10 |
|---|---|---|---|
| Logo 1 (3 filaments) | 14 min, 4.2 g | 12 min, 3.9 g | 16 min, 3.7 g |
| Logo 2 (2 filaments) | 12 min, 4.6 g | 8 min, 4.2 g | 11 min, 2.9 g |

All parts watertight, no warnings, model reported 5.08 mm thick. The model-with-pocket 3MF slices too (21.3 g against 21.7 g
for the plain holder, so the negative part is applied). The page was checked in a browser on the local server (placement
drag view, all three modes, both warnings). Not printed yet, and not opened in the OrcaSlicer GUI: whether "Add negative
part > Load" keeps the STL's position is untested, the model-with-pocket 3MF is the sure way.

## Name tags (`app/tag.py`, `/tag`)
- `SPOOLMAN_URL=http://host:7912` (environment) makes the slots follow Spoolman: spools whose location is `Slot 1`..`Slot 4`.
  Preset per slot: spool extra field `tuned_preset`, else `<vendor> <material> @ECC`, else `Elegoo <material> @ECC`, from
  `templates/filaments.json` (resolved OrcaSlicer filament presets). Without it the page starts with four default colours.
- `ICON_LIBRARY_URL=http://host:port` (environment) adds an icon library to all three modes. That server answers
  `GET /api/library` (packs `[{id, name}]`), `?pack=<id>` / `?q=<words>` (pictures `[{id, name}]`) and
  `/library/thumb?id=<id>&px=<size>` (PNG). Without it: uploads, plus the bundled Material icons on the tag page.
- Another web page opens it filled in with a normal multipart form: `POST /tag` with `name`, `qr`, `icon` (Material icon name)
  or `logo` (picture file), and `ref` (goes in the file name).
- Upper-case links (`HTTP://HOST/1`) give a smaller QR code. Dots are 1.2 mm (large), 1.0 (medium) or 0.8
  (small; 0.7 was the smallest a phone read on a 0.4 mm nozzle test print): `SIZES` in `tag.py`. Codes were read back with zbarimg.
