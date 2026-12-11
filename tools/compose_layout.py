"""
Compose the Live Simulation floor plan from a Layout Studio layout.

    python3 tools/compose_layout.py [layout.json]
        reads  assets/floorplan/layout.json      (default; the props and where they go)
        writes assets/floorplan/background.png   bare walls + floors, then every prop
               assets/floorplan/foreground.png   left empty (nothing draws over people)

The bare walls and floors come from tools/build_floorplan.py (build(bare=True)), the same
base the layout was made on. Props are drawn in the file's order, so later items sit on top.
x, y is a prop's top-left corner in world pixels; scale resizes it with nearest-neighbour so
pixels stay square.

A fresh export from Layout Studio can be used directly: assets given as data: URLs are read
from the file, and ./simulation-art/ paths are looked up by name (see resolve()).
"""
import base64
import io
import json
import re
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_floorplan as B  # noqa: E402

ROOT = B.ROOT
DEFAULT = ROOT / "assets" / "floorplan" / "layout.json"


def resolve(asset):
    src = asset["src"]
    if src.startswith("data:"):
        return Image.open(io.BytesIO(base64.b64decode(src.split(",", 1)[1]))).convert("RGBA")
    name = asset.get("source") or asset["name"]
    if name == "Reception desk":
        return Image.open(ROOT / "assets/furniture/reception_desk.png").convert("RGBA")
    if name.startswith(("pixel-assets/", "characters/", "furniture/", "indicators/")):
        return Image.open(ROOT / "assets" / name).convert("RGBA")
    # "Ready-to-place props": the named props build_floorplan.py cuts (Alchemy Big -> alchemy_big)
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    for k, im in B.P.items():
        if re.sub(r"[^a-z0-9]", "", k.lower()) == key:
            return im
    raise SystemExit(f"can't find art for {name!r}: export the layout with embedded images")


def main(path):
    lay = json.loads(Path(path).read_text())
    assert (lay["width"], lay["height"]) == (B.W, B.H), "layout is not the world size"
    assets = {a["id"]: a for a in lay["assets"]}
    cache = {}
    bg, fg = B.build(bare=True)
    for it in lay["items"]:
        a = assets[it["asset"]]
        if a["id"] not in cache:
            cache[a["id"]] = resolve(a)
        im = cache[a["id"]]
        s = it.get("scale", 1)
        if s != 1:
            im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.NEAREST)
        x, y = round(it["x"]), round(it["y"])
        layer = Image.new("RGBA", bg.size)
        layer.paste(im, (x, y))
        bg.alpha_composite(layer)
    bg.save(B.OUT_BG)
    fg.save(B.OUT_FG)
    print(f"wrote {B.OUT_BG.relative_to(ROOT)} ({len(lay['items'])} props), "
          f"{B.OUT_FG.relative_to(ROOT)} (empty)")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
