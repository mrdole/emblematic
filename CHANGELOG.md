# Changelog

## Unreleased (0.1.0)
- Icon library picker (`ICON_LIBRARY_URL`): browse packs or search, in every mode; Material icons as pictures on the tag page.
- **Name tags** (`/tag`): strap hole, printed QR code, name on one or two lines, logo or icon; every part has its own filament
  slot. Slots can come from Spoolman, each with its own OrcaSlicer preset. Another page can open it filled in (`POST /tag`).
- Renamed from logo-badge to **Emblematic**; own public repo with MIT licence, container image on ghcr.io (2026-12-01).
- 3D model mode: model library, three.js placement (turn, scale, lay flat), logo inlaid into the model as a 3MF.
- Exact SVG shapes; "don't use this colour" (drop a colour from an SVG/image: background gone, inner colour = hole).
- Badge + holder mode (2026-11-20) and "Insert for a model" with depth modes A/B/C (2026-11-20).
