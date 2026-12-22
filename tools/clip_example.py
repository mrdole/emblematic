"""Example picture of the wire-shelf clip for the tag page: app/static/examples/wire-clip.png.
Built by the app's own code (tag.clip_plan + tag.build), so it shows what the page makes; drawn with OpenSCAD (needs it
installed; the app itself doesn't). Two views: the front as it hangs on the shelf, and the back with the pinch hooks and
a 4.7 mm wire through them.

  cd app && uv run --with-requirements requirements.txt python ../tools/clip_example.py
"""
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageChops, ImageDraw, ImageFont

sys.path.insert(0, ".")
import tag  # noqa: E402

SLOTS = [{"colour": c, "material": "PLA", "name": "", "grams": None, "preset": ""}
         for c in ("#f2d317", "#1f3fd1", "#dd2222", "#ffffff")]
OUT = Path(__file__).resolve().parents[1] / "app" / "static" / "examples" / "wire-clip.png"
VIEWS = [("Front, as it hangs: QR code, name and icon flush in the face", "0,4,0,82,0,0,230"),
         ("Back: three pinch hooks", "0,4,0,62,0,160,230"),
         ("One hook from the end: the jaws close round the front wire", "0,6,0,90,0,90,150")]


def parts(path):
    x = zipfile.ZipFile(path).read("3D/Objects/parts.model").decode()
    for ob in re.findall(r"<object .*?</object>", x, re.S):
        v = np.array(re.findall(r'x="([-\d.]+)" y="([-\d.]+)" z="([-\d.]+)"', ob), float)
        t = np.array(re.findall(r'v1="(\d+)" v2="(\d+)" v3="(\d+)"', ob), int)
        yield v, t


def main():
    opt = tag.TagOptions("Rolling", "Shelf 1", "HTTP://BINS.LAN:8782/F1", "shelves", size=11, base=2, letters=4, qr_light=4,
                         shape="clip")
    p = tag.clip_plan(opt, SLOTS)
    R = p["wire"] / 2
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        tag.build(p, SLOTS, "example clip", td / "clip.3mf")
        scad = []
        for i, ((v, t), part) in enumerate(zip(parts(td / "clip.3mf"), p["parts"])):
            # print frame (face down, bed y = -front y, z = depth) -> on the shelf: x along, y = depth back, z up
            trimesh.Trimesh(np.c_[v[:, 0], v[:, 2], -v[:, 1]], t).export(td / f"{i}.stl")
            scad.append(f'color("{SLOTS[part[4] - 1]["colour"]}") import("{td}/{i}.stl");')
        # the wire: jaw inside is R + 0.15 below the jaw top, R behind the plate
        scad.append(f'color("#a0a4a8") translate([0, {tag.CLIP_T + R}, {tag.CLIP_H / 2 - tag.JAW_T - R - 0.15}]) '
                    f'rotate([0, 90, 0]) cylinder(r={R}, h=175, center=true, $fn=40);')
        (td / "v.scad").write_text("\n".join(scad))
        pics = []
        for i, (_, cam) in enumerate(VIEWS):
            subprocess.run(["openscad", "-q", "-o", str(td / f"{i}.png"), "--render", "--imgsize=1400,700", "--colorscheme=Tomorrow", f"--camera={cam}", "--projection=" + ("o" if i == 2 else "p"),
                            str(td / "v.scad")], check=True)
            im = Image.open(td / f"{i}.png").convert("RGB")
            bg = Image.new("RGB", im.size, im.getpixel((0, 0)))
            x0, y0, x1, y1 = ImageChops.difference(im, bg).getbbox()
            im = im.crop((max(0, x0 - 30), max(0, y0 - 30), min(im.width, x1 + 30), min(im.height, y1 + 30)))
            pics.append(im.resize((im.width * 2, im.height * 2), Image.LANCZOS) if i == 2 else im)   # the end view is small
    w = max(im.width for im in pics)
    sheet = Image.new("RGB", (w, sum(im.height + 50 for im in pics)), pics[0].getpixel((0, 0)))
    d = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype(str(tag.FONT_DIR / "RussoOne-Regular.ttf"), 30)
    except OSError:
        font = ImageFont.load_default()
    y = 0
    for (title, _), im in zip(VIEWS, pics):
        d.text((24, y + 10), title, fill="#333", font=font)
        sheet.paste(im, ((w - im.width) // 2, y + 50))
        y += im.height + 50
    OUT.parent.mkdir(exist_ok=True)
    sheet.resize((w // 2, sheet.height // 2), Image.LANCZOS).save(OUT, optimize=True)
    print(OUT)


if __name__ == "__main__":
    main()
