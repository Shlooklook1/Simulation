"""
Build the Live Simulation floor plan from the collected tile packs in assets/pixel-assets.

    The live map is now laid out by hand in Layout Studio and composed by
    tools/compose_layout.py, which uses build(bare=True) from here as its base.
    Running this file directly still writes the older auto-furnished version:

    python3 tools/build_floorplan.py
        -> assets/floorplan/background.png        everything under the characters
        -> assets/floorplan/foreground.png        chandeliers (drawn over characters)
        -> assets/furniture/reception_desk.png    depth-sorted with the characters

Everything is composed from existing pack art at its own pixel size (1 art pixel = 1 world
pixel), so it stays crisp. The procedural parts are only light and shade: wall shading,
drop shadows under furniture and warm light pools, all as translucent overlays.

Positions come from viewer/config/layout.js (copied below as plain numbers): if you move
a room there, move it here too and re-run. Every choice is a line in a table so it can be
changed without touching the helpers. Styled after assets/pixel-assets/reference.png.

Packs used (check each licence before sharing publicly):
    P_P_FREE_RPG_TILESET                light stone wall rims, decor
    Pixel Crawler - Free Pack           back walls, floors, most furniture and props
    atlas_16x / TopDownHouse / Modern tiles_Free / 2D Pixel Dungeon / Pixel Art Top Down
                                        extra props (books, clocks, rugs, statues...)
"""
import math
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
PA = ROOT / "assets" / "pixel-assets"
OUT_BG = ROOT / "assets" / "floorplan" / "background.png"
OUT_FG = ROOT / "assets" / "floorplan" / "foreground.png"
OUT_DESK = ROOT / "assets" / "furniture" / "reception_desk.png"

W, H = 960, 576
PCE = "Pixel Crawler - Free Pack/Environment/"


def load(rel):
    return Image.open(PA / rel).convert("RGBA")


SHEETS = {
    "A": load("atlas_16x.png"),
    "TF": load("TopDownHouse_FurnitureState1.png"),
    "TF2": load("TopDownHouse_FurnitureState2.png"),
    "TW": load("TopDownHouse_FloorsAndWalls.png"),
    "TS": load("TopDownHouse_SmallItems.png"),
    "LZ": load("Modern tiles_Free/Interiors_free/16x16/Interiors_free_16x16.png"),
    "CP": load("Pixel Art Top Down - Basic v1.2.3/Texture/TX Props.png"),
    "PP": load("P_P_FREE_RPG_TILESET/Dungeon_24x24.png"),
    "PPD": load("P_P_FREE_RPG_TILESET/decor.png"),
    "IP": load(PCE + "Structures/Buildings/Interior/Interior_Props_01.png"),
    "IW": load(PCE + "Structures/Buildings/Interior/Interior_Walls_01.png"),
    "BP": load(PCE + "Structures/Buildings/Props.png"),
    "FU": load(PCE + "Props/Static/Furniture.png"),
    "DT": load(PCE + "Tilesets/Dungeon_Tiles.png"),
    "DP": load(PCE + "Props/Static/Dungeon_Props.png"),
    "ES": load(PCE + "Props/Static/Esoteric.png"),
    "RO": load(PCE + "Props/Static/Rocks.png"),
    "RE": load(PCE + "Props/Static/Resources.png"),
    "VE": load(PCE + "Props/Static/Vegetation.png"),
    "TO": load(PCE + "Props/Static/Tools.png"),
    "AL2": load(PCE + "Structures/Stations/Alchemy/Alchemy_Table_02-Sheet.png"),
    "AL3": load(PCE + "Structures/Stations/Alchemy/Alchemy_Table_03-Sheet.png"),
    "AN": load(PCE + "Structures/Stations/Anvil/Anvil.png"),
    "WB": load(PCE + "Structures/Stations/Workbench/Workbench.png"),
    "FN": load(PCE + "Structures/Stations/Furnace/Iron_02-Sheet.png"),
    "TORCH": load("2D Pixel Dungeon Asset Pack/items and trap_animation/torch/torch_1.png"),
    "STORCH": load("2D Pixel Dungeon Asset Pack/items and trap_animation/torch/side_torch_1.png"),
    "CSTICK": load("2D Pixel Dungeon Asset Pack/items and trap_animation/torch/candlestick_1_1.png"),
    "CSTICK2": load("2D Pixel Dungeon Asset Pack/items and trap_animation/torch/candlestick_2_1.png"),
    "COIN": load("2D Pixel Dungeon Asset Pack/items and trap_animation/coin/coin_1.png"),
}


# ---------------------------------------------------------------- helpers
def trim(im):
    box = im.getbbox()
    return im.crop(box) if box else im


def px(sheet, x, y, w, h):
    """A sprite cut from a sheet by pixel rect, trimmed to its pixels."""
    return trim(SHEETS[sheet].crop((x, y, x + w, y + h)))


def comp(sheet, x, y, reach=2, box=None):
    """The sprite whose pixels include (x, y): flood fill over opaque pixels (gaps up to
    `reach` px are bridged), other sprites' pixels masked out. box limits the search."""
    im = SHEETS[sheet]
    a = im.getchannel("A").load()
    bx0, by0, bx1, by1 = box or (0, 0, im.width, im.height)
    if not a[x, y]:      # seed on a transparent pixel: use the nearest opaque one
        near = [(abs(dx) + abs(dy), x + dx, y + dy) for dy in range(-8, 9) for dx in range(-8, 9)
                if bx0 <= x + dx < bx1 and by0 <= y + dy < by1 and a[x + dx, y + dy]]
        assert near, (sheet, x, y)
        _, x, y = min(near)
    seen, stack = {(x, y)}, [(x, y)]
    while stack:
        cx, cy = stack.pop()
        for dy in range(-reach, reach + 1):
            for dx in range(-reach, reach + 1):
                nx, ny = cx + dx, cy + dy
                if bx0 <= nx < bx1 and by0 <= ny < by1 and (nx, ny) not in seen and a[nx, ny]:
                    seen.add((nx, ny)); stack.append((nx, ny))
    xs = [p[0] for p in seen]; ys = [p[1] for p in seen]
    x0, y0 = min(xs), min(ys)
    out = Image.new("RGBA", (max(xs) - x0 + 1, max(ys) - y0 + 1))
    src = im.load(); o = out.load()
    for (px_, py_) in seen:
        o[px_ - x0, py_ - y0] = src[px_, py_]
    return out


def tile(sheet, tx, ty, tw=1, th=1, ts=16):
    return trim(SHEETS[sheet].crop((tx * ts, ty * ts, (tx + tw) * ts, (ty + th) * ts)))


def grade(im, mul):
    """Multiply RGB: darkens / tints the brighter packs toward the reference's mood."""
    r, g, b, a = im.split()
    ch = [c.point(lambda v, m=m: min(255, int(v * m))) for c, m in zip((r, g, b), mul)]
    return Image.merge("RGBA", (*ch, a))


def flip(im):
    return im.transpose(Image.FLIP_LEFT_RIGHT)


def fill(canvas, rect, t, origin=None):
    """Tile an image over rect, aligned to origin (defaults to the rect's corner)."""
    x, y, w, h = rect
    if w <= 0 or h <= 0:
        return
    ox, oy = origin or (x, y)
    tw, th = t.size
    region = Image.new("RGBA", (w, h))
    for yy in range(-((y - oy) % th), h, th):
        for xx in range(-((x - ox) % tw), w, tw):
            region.paste(t, (xx, yy))
    canvas.alpha_composite(region, (x, y))


def blocks(sheet, x, y, w, h, size=32, step=16, mul=(1, 1, 1)):
    """All fully opaque size x size blocks inside a floor patch: variants for varied()."""
    out = []
    for by in range(y, y + h - size + 1, step):
        for bx in range(x, x + w - size + 1, step):
            b = SHEETS[sheet].crop((bx, by, bx + size, by + size))
            if b.getchannel("A").getextrema()[0] == 255:
                out.append(grade(b, mul))
    assert out, (sheet, x, y, w, h)
    return out


def varied(canvas, rect, variants, seed):
    """Floor made of randomly chosen blocks: no visible repeat."""
    x, y, w, h = rect
    rnd = random.Random(seed)
    s = variants[0].width
    region = Image.new("RGBA", (w, h))
    for yy in range(0, h, s):
        for xx in range(0, w, s):
            region.paste(rnd.choice(variants), (xx, yy))
    canvas.alpha_composite(region, (x, y))


def drop_shadow(canvas, cx, by, w):
    """A soft dark ellipse at a prop's base (drawn before the prop)."""
    sh = Image.new("RGBA", (w + 8, 10))
    ImageDraw.Draw(sh).ellipse((0, 0, w + 7, 9), fill=(10, 5, 10, 90))
    canvas.alpha_composite(sh, (int(cx - (w + 8) / 2), int(by - 6)))


def put(canvas, im, at, shadow=False):
    """Place a sprite with its bottom centre on `at` (its feet)."""
    x, y = at
    if shadow:
        drop_shadow(canvas, x, y, im.width)
    canvas.alpha_composite(im, (int(x - im.width // 2), int(y - im.height)))


def rug9(src, w, h, b):
    """Resize a rug to w x h by 9-slice: corners kept, edges and middle tiled."""
    sw, sh = src.size
    out = Image.new("RGBA", (w, h))
    boxes = {
        "tl": (0, 0, b, b), "t": (b, 0, sw - b, b), "tr": (sw - b, 0, sw, b),
        "l": (0, b, b, sh - b), "c": (b, b, sw - b, sh - b), "r": (sw - b, b, sw, sh - b),
        "bl": (0, sh - b, b, sh), "b": (b, sh - b, sw - b, sh), "br": (sw - b, sh - b, sw, sh),
    }
    p = {k: src.crop(v) for k, v in boxes.items()}
    fill(out, (b, b, w - 2 * b, h - 2 * b), p["c"])
    fill(out, (b, 0, w - 2 * b, b), p["t"]); fill(out, (b, h - b, w - 2 * b, b), p["b"])
    fill(out, (0, b, b, h - 2 * b), p["l"]); fill(out, (w - b, b, b, h - 2 * b), p["r"])
    out.paste(p["tl"], (0, 0)); out.paste(p["tr"], (w - b, 0))
    out.paste(p["bl"], (0, h - b)); out.paste(p["br"], (w - b, h - b))
    return out


# ---------------------------------------------------------------- the layout (layout.js)
ROOMS = {
    "bank":    dict(rect=(24, 24, 288, 192), door=(168, 216), side="b"),
    "mansion": dict(rect=(336, 24, 288, 192), door=(480, 216), side="b"),
    "prison":  dict(rect=(648, 24, 288, 192), door=(792, 216), side="b"),
    "lab":     dict(rect=(432, 312, 240, 240), door=(552, 312), side="t"),
    "gauss":   dict(rect=(696, 312, 240, 240), door=(816, 312), side="t"),
}
CORRIDOR = (24, 216, 912, 96)
LOBBY = (24, 312, 384, 240)
LOBBY_OPENING = (180, 252)
ENTRANCE_X = 312
STAFF_Y = 264
DOOR_HALF = 16

# ---------------------------------------------------------------- walls
# P_P light stone rim, 10 px, cut from its room template (Dungeon_24x24.png).
_PP = SHEETS["PP"]
RIM = 10
R_ = {
    "top": _PP.crop((100, 24, 101, 34)),         # highlight on its lower (room) side
    "bot": _PP.crop((100, 120, 101, 130)),       # highlight on its upper side
    "bot_face": _PP.crop((100, 120, 101, 140)),  # + the wall's dark front face below
    "left": _PP.crop((62, 100, 72, 101)),
    "right": _PP.crop((264, 100, 274, 101)),
    "tl": _PP.crop((62, 24, 72, 34)), "tr": _PP.crop((264, 24, 274, 34)),
    "bl": _PP.crop((62, 120, 72, 130)), "br": _PP.crop((264, 120, 274, 130)),
}


def _segments(a0, a1, gaps):
    segs, cur = [], a0
    for a, b in sorted(gaps):
        segs.append((cur, a)); cur = b
    segs.append((cur, a1))
    return [(a, b) for a, b in segs if b > a]


def hrim(canvas, x0, x1, y, kind="top", gaps=()):
    piece = R_[kind]
    for a, b in _segments(x0, x1, gaps):
        fill(canvas, (a, y, b - a, piece.height), piece)


def vrim(canvas, x, y0, y1, side, gaps=()):
    for a, b in _segments(y0, y1, gaps):
        fill(canvas, (x, a, RIM, b - a), R_[side])


# Back-wall faces seen from the front, cut from Pixel Crawler's interior walls
# (P_P's pale brick for Gauss). A horizontally repeating slice each.
FACES = {   # sheet, x, y, w, h, grade
    "plaster": ("IW", 512, 95, 16, 49, (1.0, 0.92, 0.90)),
    "stone":   ("IW", 128, 95, 16, 49, (1.0, 1.0, 1.04)),
    "posts":   ("IW", 192, 95, 64, 49, (1.0, 1.0, 1.0)),    # stone between wooden posts
    "wood":    ("IW", 400, 95, 48, 49, (1.0, 0.94, 0.92)),
    "brick":   ("PP", 80, 34, 48, 38, (0.70, 0.74, 0.98)),
}


def wall_face(canvas, x, y, w, kind, gaps=()):
    s, fx, fy, fw, fh, g = FACES[kind]
    t = grade(SHEETS[s].crop((fx, fy, fx + fw, fy + fh)), g)
    layer = Image.new("RGBA", (W, H))
    fill(layer, (x, y, w, fh), t)
    for a, b in gaps:
        layer.paste(Image.new("RGBA", (b - a, fh)), (a, y))
    canvas.alpha_composite(layer)
    return fh


# ---------------------------------------------------------------- floors
FLOORS = {   # random 32 x 32 blocks cut from a floor patch, graded
    "bank":     lambda: blocks("IW", 80, 576, 64, 64, mul=(0.86, 0.86, 0.92)),     # grey slabs
    "mansion":  lambda: blocks("IW", 160, 576, 64, 64, mul=(0.92, 0.80, 0.74)),    # herringbone
    "prison":   lambda: blocks("IW", 80, 576, 64, 64, mul=(0.70, 0.80, 0.64)),     # mossy slabs
    "lab":      lambda: blocks("IW", 80, 576, 64, 64, mul=(0.78, 0.86, 0.92)),     # cool slabs
    "gauss":    lambda: blocks("PP", 96, 84, 160, 32, mul=(0.62, 0.74, 1.15)),     # blue stone
    "corridor": lambda: blocks("IW", 16, 576, 48, 64, mul=(0.94, 0.84, 0.80)),     # planks
    "lobby":    lambda: [grade(SHEETS["TW"].crop((80, 80, 112, 112)), (0.94, 0.80, 0.80))],
    "outside":  lambda: blocks("PP", 96, 84, 160, 32, mul=(0.42, 0.36, 0.44)),
}
ROOM_FACE = {"bank": "stone", "mansion": "wood", "prison": "stone", "lab": "posts",
             "gauss": "brick"}


# ---------------------------------------------------------------- props
def load_props():
    S = SHEETS
    return {
        # --- Pixel Crawler interior props
        "round_table":  comp("IP", 100, 36, 1),
        "chandelier":   comp("IP", 222, 80),
        "chandelier2":  comp("IP", 255, 80, 1, box=(238, 56, 276, 100)),
        "chand_shadow": comp("IP", 255, 140, 2, box=(238, 100, 276, 160)),
        "barrel":       px("IP", 224, 128, 16, 24),
        "buckets":      px("IP", 128, 128, 32, 24),
        "window":       px("IP", 224, 160, 48, 32),
        "hearth":       comp("IP", 410, 120, 1, box=(384, 92, 448, 144)),
        "trophy_wolf":  comp("IP", 560, 30),
        "trophy_bear":  comp("IP", 592, 30),
        "sword":        comp("IP", 112, 262, 1, box=(96, 256, 142, 272)),
        "scroll":       px("IP", 96, 272, 32, 16),
        "shield":       comp("IP", 144, 284, 1, box=(128, 272, 160, 298)),
        "board_dark":   px("IP", 192, 256, 32, 32),
        "board_menu":   px("IP", 224, 256, 48, 32),
        "bench_long":   px("IP", 128, 304, 80, 32),
        "painting_pc":  px("IP", 80, 320, 32, 32),
        "plant_pink":   px("IP", 16, 352, 16, 32),
        "plant_a":      px("IP", 32, 352, 16, 32),
        "plant_b":      px("IP", 48, 352, 16, 32),
        "plant_c":      px("IP", 64, 352, 16, 32),
        "rug_dark":     px("IP", 384, 336, 48, 48),
        "rug_brown":    comp("IP", 480, 340, 1, box=(432, 300, 510, 384)),
        "bottles":      [px("IP", 512 + 16 * i, 288, 16, 16) for i in range(6)],
        "jewels":       [px("IP", 544 + 16 * i, 336, 16, 16) for i in range(4)],
        # --- Pixel Crawler other sheets
        "display_gold": px("FU", 32, 48, 64, 32),
        "display_big":  px("FU", 32, 80, 64, 32),
        "cage":         comp("FU", 744, 184, 1, box=(734, 164, 752, 200)),
        "chain":        comp("FU", 772, 184, 1),
        "barrel_pc":    px("FU", 720, 64, 16, 32),
        "pillar_pc":    px("IW", 480, 144, 16, 56),
        "bars":         px("DT", 144, 64, 16, 32),
        "gate":         px("DT", 32, 104, 32, 56),
        "lamp_blue":    px("DT", 64, 288, 16, 16),
        "banner_r":     px("DP", 64, 64, 16, 32),
        "banner_b":     px("DP", 80, 64, 16, 32),
        "bench_iron":   px("DP", 16, 80, 48, 16),
        "flask_big":    comp("ES", 8, 26, 1, box=(0, 16, 16, 32)), "flask_green": comp("ES", 8, 42, 1, box=(0, 32, 16, 48)),
        "flask_s":      comp("ES", 24, 26), "flask_t": comp("ES", 40, 26),
        "specimens":    px("ES", 0, 84, 64, 30),
        "potion_crate": comp("ES", 96, 24, 1),
        "book_open":    comp("ES", 10, 166, 1, box=(0, 156, 30, 176)),
        "crystals":     px("RO", 144, 272, 64, 32),
        "rock_big":     comp("RO", 112, 40, 1, box=(96, 16, 144, 64)),
        "rocks_small":  px("RO", 96, 64, 48, 16),
        "coin":         px("RE", 96, 16, 16, 16),
        "ingots":       px("RE", 64, 16, 32, 32),
        "keys_pc":      px("RE", 96, 32, 16, 16),
        "alchemy_big":  px("AL3", 0, 0, 80, 80),
        "lab_bench":    px("AN", 176, 120, 96, 40),
        "furnace":      px("FN", 0, 0, 48, 64),
        "fern_pc":      px("VE", 96, 192, 32, 32),
        "reeds":        px("VE", 128, 208, 32, 32),
        "flowers_pink": px("VE", 192, 160, 64, 32),
        "bush":         comp("VE", 20, 30, 1, box=(0, 0, 44, 64)),
        "mushrooms":    px("VE", 0, 320, 96, 32),
        "dead_branch":  px("VE", 160, 288, 64, 48),
        # --- P_P decor
        "pp_chest":     comp("PPD", 36, 12, 1, box=(24, 0, 56, 24)),
        "pp_barrel":    comp("PPD", 36, 40, 1, box=(24, 24, 48, 54)),
        "pp_pillar":    px("PPD", 144, 0, 24, 48),
        "pp_banner_b":  px("PPD", 144, 48, 24, 24),
        "pp_gem":       px("PPD", 96, 24, 24, 24),
        "pp_sign":      comp("PPD", 84, 34, 1, box=(72, 24, 96, 56)),
        # --- 2D Pixel Dungeon
        "torch":        trim(S["TORCH"]),
        "side_torch":   trim(S["STORCH"]),
        "candlestick":  trim(S["CSTICK"]),
        "candlestick2": trim(S["CSTICK2"]),
        "coin_d":       trim(S["COIN"]),
        # --- atlas / TopDownHouse / LimeZu / Cainos
        "safe":         tile("A", 8, 12, 1, 2),
        "safe2":        tile("A", 9, 12, 1, 2),
        "chest":        tile("A", 23, 0),
        "crate":        tile("A", 19, 0),
        "painting":     tile("A", 10, 12, 2, 2),
        "map_frame":    tile("A", 10, 10, 1, 2),
        "cauldron_hot": tile("A", 6, 13),
        "books":        tile("A", 21, 2, 2, 2),
        "clock_wall":   tile("A", 28, 13, 1, 2),
        "fern":         tile("A", 16, 13, 1, 2),
        "monitor":      tile("A", 19, 1),
        "desk":         tile("A", 24, 9, 2, 2),
        "desk_papers":  tile("A", 26, 11, 2, 2),
        "bookshelf":    tile("TF", 2, 4, 3, 3),
        "bookshelf_dk": tile("TF", 6, 4, 3, 3),
        "gclock":       tile("TF", 4, 7, 2, 3),
        "floorlamp":    tile("TF", 6, 7, 1, 3),
        "armchair":     tile("TF", 9, 10, 2, 2),
        "sofa":         tile("TF", 1, 10, 4, 2),
        "side_table":   tile("TF", 0, 7, 2, 3),
        "lamp_table":   tile("TF", 0, 16),
        "rug_diamond":  tile("TF", 10, 4, 3, 3),
        "globe":        tile("LZ", 12, 66, 1, 2),
        "potion_shelf": tile("LZ", 10, 68, 2, 2),
        "potion_shelf2": tile("LZ", 12, 68, 2, 2),
        "rug_redgold":  tile("LZ", 7, 15, 4, 3),
        "palm":         tile("LZ", 13, 44, 2, 2),
        "plant_tree":   tile("LZ", 10, 44, 2, 2),
        "statue":       tile("CP", 14, 0, 1, 3, 32),
        "rune_circle":  tile("CP", 11, 8, 4, 3, 32),
        "small_items":  [tile("TS", i, j) for (i, j) in ((0, 2), (1, 2), (2, 2), (0, 3))],
    }


P = load_props()
P["chand_shadow"].putalpha(P["chand_shadow"].getchannel("A").point(lambda v: v * 30 // 100))
SOFA = grade(px("TF", 88, 160, 48, 32), (0.86, 0.50, 0.50))   # front-facing sofa, deep red        # deep red, like the reference's couches


# ---------------------------------------------------------------- light
LIGHTS = []     # (x, y, radius, (r, g, b), strength)


def light(x, y, r=40, color=(255, 170, 90), k=0.30):
    LIGHTS.append((x, y, r, color, k))


def apply_light(img):
    """Warm pools around light sources: additive, in 4 hard-edged rings (pixel-art style)."""
    glow = Image.new("RGB", (W, H))
    gp = glow.load()
    for (lx, ly, r, col, k) in LIGHTS:
        for yy in range(max(0, ly - r), min(H, ly + r + 1)):
            for xx in range(max(0, lx - r), min(W, lx + r + 1)):
                d = math.hypot(xx - lx, (yy - ly) * 1.25) / r
                if d >= 1:
                    continue
                f = math.ceil((1 - d) * 4) / 4 * k
                p = gp[xx, yy]
                gp[xx, yy] = tuple(min(255, int(p[i] + col[i] * f)) for i in range(3))
    base = img.convert("RGB")
    lit = ImageChops.add(base, ImageChops.multiply(glow, base))       # brighten what is lit
    lit = ImageChops.add(lit, glow.point(lambda v: v // 3))           # plus a little colour
    out = lit.convert("RGBA")
    out.putalpha(img.getchannel("A"))
    return out


def shade_rect(canvas, rect, top=12, side=6, bottom=0, k=110):
    """Darken a floor toward its walls: a stepped inner shadow (3 bands)."""
    x, y, w, h = rect
    sh = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(sh)
    for i in range(3):
        col = (12, 6, 14, k // 3)
        tt, ss, bb = top * (i + 1) // 3, side * (i + 1) // 3, bottom * (i + 1) // 3
        if tt:
            d.rectangle((0, 0, w, tt - 1), fill=col)
        if ss:
            d.rectangle((0, 0, ss - 1, h), fill=col); d.rectangle((w - ss, 0, w, h), fill=col)
        if bb:
            d.rectangle((0, h - bb, w, h), fill=col)
    canvas.alpha_composite(sh, (x, y))


# ---------------------------------------------------------------- build
def build(bare=False):
    """bare=True: walls and floors only, no props, shadows or light (the base that
    tools/compose_layout.py places a Layout Studio layout on)."""
    bg = Image.new("RGBA", (W, H))
    varied(bg, (0, 0, W, H), FLOORS["outside"](), 1)

    for i, (key, R) in enumerate(ROOMS.items()):
        varied(bg, R["rect"], FLOORS[key](), 10 + i)
    varied(bg, CORRIDOR, FLOORS["corridor"](), 20)
    varied(bg, LOBBY, FLOORS["lobby"](), 21)

    # back walls. Top rooms: under their own top rim. Lab, Gauss, reception: under the
    # corridor's south rim (y 312..322), with their doorway cut out.
    floor_y = {}
    for key, R in ROOMS.items():
        x, y, w, h = R["rect"]
        gaps = [] if R["side"] == "b" else [(R["door"][0] - DOOR_HALF, R["door"][0] + DOOR_HALF)]
        floor_y[key] = y + RIM + wall_face(bg, x + RIM, y + RIM, w - 2 * RIM, ROOM_FACE[key], gaps)
    lx, ly, lw, lh = LOBBY
    floor_y["lobby"] = ly + RIM + wall_face(bg, lx + RIM, ly + RIM, lw - 2 * RIM, "plaster",
                                            [LOBBY_OPENING])

    # shade along the walls
    for key, R in ROOMS.items():
        x, y, w, h = R["rect"]
        fy = floor_y[key]
        shade_rect(bg, (x + RIM, fy, w - 2 * RIM, y + h - fy - RIM))
    shade_rect(bg, (CORRIDOR[0] + RIM, 226, CORRIDOR[2] - 2 * RIM, 86), top=8, bottom=4)
    shade_rect(bg, (lx + RIM, floor_y["lobby"], lw - 2 * RIM, ly + lh - RIM - floor_y["lobby"]))

    # rims
    top_doors = [(R["door"][0] - DOOR_HALF, R["door"][0] + DOOR_HALF)
                 for R in ROOMS.values() if R["side"] == "b"]
    for key, R in ROOMS.items():
        x, y, w, h = R["rect"]
        vrim(bg, x, y, y + h, "left"); vrim(bg, x + w - RIM, y, y + h, "right")
        if R["side"] == "b":
            hrim(bg, x, x + w, y, "top")
            bg.alpha_composite(R_["tl"], (x, y)); bg.alpha_composite(R_["tr"], (x + w - RIM, y))
        else:
            hrim(bg, x, x + w, y + h - RIM, "bot")
            bg.alpha_composite(R_["bl"], (x, y + h - RIM))
            bg.alpha_composite(R_["br"], (x + w - RIM, y + h - RIM))
    hrim(bg, 24, 936, 206, "bot_face", top_doors)          # top rooms | corridor
    vrim(bg, 24, 206, 322, "left", [(STAFF_Y - DOOR_HALF, STAFF_Y + DOOR_HALF)])
    vrim(bg, 926, 206, 322, "right")
    hrim(bg, 24, 408, 312, "bot", [LOBBY_OPENING])          # corridor | lower rooms
    for key in ("lab", "gauss"):
        x, _, w, _ = ROOMS[key]["rect"]; dx = ROOMS[key]["door"][0]
        hrim(bg, x, x + w, 312, "bot", [(dx - DOOR_HALF, dx + DOOR_HALF)])
    vrim(bg, lx, ly, ly + lh, "left"); vrim(bg, lx + lw - RIM, ly, ly + lh, "right")
    hrim(bg, lx, lx + lw, ly + lh - RIM, "bot", [(ENTRANCE_X - DOOR_HALF, ENTRANCE_X + DOOR_HALF)])
    bg.alpha_composite(R_["bl"], (lx, ly + lh - RIM))
    bg.alpha_composite(R_["br"], (lx + lw - RIM, ly + lh - RIM))
    for a, b in top_doors:                                  # door jambs
        bg.alpha_composite(R_["br"], (a - RIM, 206)); bg.alpha_composite(R_["bl"], (b, 206))

    # the floor continues through every doorway
    for R in ROOMS.values():
        if R["side"] == "b":
            dx = R["door"][0]
            varied(bg, (dx - DOOR_HALF, 206, 2 * DOOR_HALF, 20), FLOORS["corridor"](), dx)
    varied(bg, (ENTRANCE_X - DOOR_HALF, 542, 2 * DOOR_HALF, 34), FLOORS["lobby"](), 5)
    varied(bg, (24, STAFF_Y - DOOR_HALF, RIM, 2 * DOOR_HALF), FLOORS["corridor"](), 6)
    for key in ("lab", "gauss"):
        dx = ROOMS[key]["door"][0]
        varied(bg, (dx - DOOR_HALF, 312, 2 * DOOR_HALF, floor_y[key] - 312), FLOORS[key](), dx)
    varied(bg, (LOBBY_OPENING[0], 312, LOBBY_OPENING[1] - LOBBY_OPENING[0],
                floor_y["lobby"] - 312), FLOORS["lobby"](), 7)

    fg = Image.new("RGBA", (W, H))
    if bare:
        return bg, fg
    furnish(bg, fg)
    return apply_light(bg), fg


def furnish(bg, fg):
    """Props, room by room. Each block lists the character spots (layout.js) it keeps
    clear: tall things stand against walls, only flat things (rugs) lie where people stand."""
    sh = dict(shadow=True)

    # ================= Bank Robbers: the vault (floor from y 83) =================
    # group (168,126) hint (210,126) prep (78,162) node (168,180)
    put(bg, rug9(P["rug_redgold"], 112, 64, 10), (168, 160))
    put(bg, P["painting"], (168, 66))
    put(bg, P["display_gold"], (66, 100), **sh)
    put(bg, P["safe"], (114, 96), **sh); put(bg, P["safe2"], (130, 96), **sh)
    put(bg, P["display_big"], (262, 100), **sh)
    put(bg, P["pp_chest"], (206, 98), **sh)
    put(bg, P["pp_chest"], (284, 200), **sh); put(bg, P["chest"], (254, 202), **sh)
    put(bg, P["crate"], (292, 152), **sh); put(bg, P["crate"], (292, 136), **sh)
    put(bg, P["ingots"], (52, 202), **sh); put(bg, P["coin"], (74, 198)); put(bg, P["coin_d"], (84, 204))
    put(bg, P["desk_papers"], (246, 166), **sh)                         # the heist blueprints
    put(bg, P["keys_pc"], (44, 136)); put(bg, P["jewels"][0], (104, 124))
    put(bg, P["jewels"][2], (232, 136))
    for x in (46, 290):
        put(bg, P["side_torch"], (x, 70)); light(x, 64, 34)
    put(bg, P["shield"], (108, 70)); put(bg, P["sword"], (226, 64))
    put(bg, P["safe"], (44, 170), **sh); put(bg, P["pp_barrel"], (110, 204), **sh)
    put(bg, P["jewels"][1], (130, 196)); put(bg, P["coin"], (60, 150)); put(bg, P["coin_d"], (270, 120))

    # ================= Mansion Mystery: the library =================
    # group (480,126) hint (522,126) prep (390,162) node (480,180)
    put(bg, rug9(P["rug_brown"], 112, 70, 12), (480, 170))
    put(bg, P["bookshelf"], (370, 96), **sh); put(bg, P["bookshelf_dk"], (418, 94), **sh)
    put(bg, P["hearth"], (480, 98), **sh); light(480, 86, 46, (255, 140, 60), 0.34)
    put(bg, P["gclock"], (528, 96), **sh)
    put(bg, P["bookshelf"], (580, 96), **sh)
    put(bg, P["trophy_bear"], (548, 70))
    put(bg, P["armchair"], (436, 128), **sh); put(bg, flip(P["armchair"]), (568, 128), **sh)
    put(bg, P["round_table"], (600, 160), **sh); put(bg, P["globe"], (600, 136))
    put(bg, P["candlestick2"], (358, 150)); light(358, 140, 30)
    put(bg, P["side_table"], (356, 208), **sh); put(bg, P["book_open"], (356, 180))
    put(bg, P["floorlamp"], (612, 210), **sh); light(612, 170, 34)
    put(bg, P["books"], (430, 206)); put(bg, P["plant_pink"], (532, 210), **sh)
    put(bg, P["small_items"][0], (404, 206)); put(bg, P["scroll"], (560, 204))

    # ================= Crocodile Prison: overgrown cells =================
    # group (792,126) hint (834,126) prep (702,162) node (792,180)
    for x in list(range(696, 760, 16)) + list(range(808, 872, 16)):
        put(bg, P["bars"], (x + 8, 92))                                 # cell bars
    put(bg, P["gate"], (792, 92))
    put(bg, P["bush"], (686, 136), **sh); put(bg, P["bush"], (900, 136), **sh)
    put(bg, P["reeds"], (670, 206)); put(bg, P["fern_pc"], (746, 206))
    put(bg, P["flowers_pink"], (868, 206)); put(bg, P["mushrooms"], (716, 206))
    put(bg, P["rock_big"], (912, 200), **sh)
    put(bg, P["cage"], (742, 134), **sh); put(bg, P["chain"], (716, 150))
    put(bg, P["barrel_pc"], (884, 160), **sh); put(bg, P["buckets"], (856, 170), **sh)
    put(bg, P["bench_iron"], (718, 176), **sh)
    for x in (684, 900):
        put(bg, P["torch"], (x, 80)); light(x, 72, 36)

    # ================= Secret Lab (door on top, floor from y 371) =================
    # group (552,456) hint (594,456) prep (474,402) node (552,354)
    put(bg, grade(rug9(P["rug_diamond"], 96, 72, 8), (0.62, 0.74, 0.92)), (552, 500))
    put(bg, P["lab_bench"], (480, 400), **sh)
    put(bg, P["potion_shelf"], (614, 380), **sh); put(bg, P["potion_shelf2"], (648, 380), **sh)
    put(bg, P["furnace"], (648, 446), **sh); light(648, 428, 38, (255, 120, 50), 0.34)
    put(bg, P["alchemy_big"], (612, 540), **sh); light(612, 500, 40, (140, 255, 140), 0.22)
    put(bg, P["specimens"], (484, 540), **sh)
    put(bg, P["flask_big"], (448, 478)); put(bg, P["flask_green"], (460, 480)); put(bg, P["flask_s"], (470, 476)); put(bg, P["potion_crate"], (452, 440), **sh)
    for i, b in enumerate(P["bottles"][:5]):
        put(bg, b, (524 + i * 9, 540))
    put(bg, P["board_dark"], (514, 366)); put(bg, P["map_frame"], (590, 364))

    # ================= Gauss's Curse (door on top) =================
    # group (816,456) hint (858,456) prep (738,402) node (816,354)
    put(bg, P["rune_circle"], (816, 500)); light(816, 460, 60, (90, 150, 255), 0.30)
    put(bg, P["statue"], (774, 404), **sh); put(bg, P["statue"], (858, 404), **sh)
    put(bg, P["crystals"], (728, 396)); put(bg, flip(P["crystals"]), (904, 396))
    light(728, 384, 34, (120, 180, 255), 0.30); light(904, 384, 34, (120, 180, 255), 0.30)
    put(bg, P["lamp_blue"], (912, 540)); light(912, 530, 38, (90, 140, 255), 0.36)
    put(bg, P["crystals"], (868, 540)); put(bg, P["pp_gem"], (720, 470))
    put(bg, P["pp_pillar"], (716, 540), **sh)
    for cx, cy in ((758, 436), (874, 436), (758, 508), (874, 508)):
        put(bg, P["candlestick"], (cx, cy)); light(cx, cy - 8, 22, (255, 190, 110), 0.28)
    put(bg, P["pp_banner_b"], (740, 360)); put(bg, P["pp_banner_b"], (892, 360))

    # ================= Corridor =================
    # nodes along y 264; briefing spots y 252 (top rooms) and y 294 (lab, Gauss)
    for R in ROOMS.values():
        if R["side"] == "b":
            for sx in (R["door"][0] - 26, R["door"][0] + 26):
                put(bg, P["side_torch"], (sx, 240)); light(sx, 236, 30)
    for dx in (552, 816):
        for sx in (dx - 26, dx + 26):
            put(bg, P["candlestick2"], (sx, 308)); light(sx, 300, 26)
    put(bg, P["bench_long"], (420, 250), **sh); put(bg, P["bench_long"], (740, 250), **sh)
    put(bg, P["plant_tree"], (908, 252), **sh); put(bg, P["palm"], (908, 308), **sh)
    put(bg, P["pp_barrel"], (52, 308), **sh); put(bg, P["plant_a"], (400, 308), **sh)
    put(bg, P["banner_r"], (240, 236)); put(bg, P["banner_b"], (720, 236))
    put(bg, P["pp_sign"], (46, 246), **sh)                              # staff door
    for x in (300, 650):                                                # chandeliers overhead
        put(bg, P["chand_shadow"], (x, 300))
        put(fg, P["chandelier2"], (x, 250)); light(x, 262, 52, (255, 180, 110), 0.22)

    # ================= Reception (floor from y 371) =================
    # seats x 66/126/186, y 384..528; desk 252..396 x 375..396 (separate sprite: operators
    # stand behind it at y 369); entrance x 312
    put(bg, grade(rug9(P["rug_redgold"], 190, 168, 10), (0.72, 0.62, 0.62)), (126, 544))           # waiting-area carpet
    put(bg, rug9(P["rug_diamond"], 96, 64, 8), (316, 500))
    put(bg, rug9(P["rug_dark"], 32, 34, 8), (312, 576))                 # entrance mat
    for x in (66, 126):                    # front row: sofas, under the wall art; the
        put(bg, SOFA, (x, 402), **sh)      # third seat (186) is left open: it faces the opening
    for x in (96, 156):
        put(bg, P["round_table"], (x, 460), **sh)                       # tables between rows
    put(bg, P["plant_c"], (38, 540), **sh); put(bg, P["plant_b"], (236, 540), **sh)
    put(bg, P["palm"], (390, 540), **sh); put(bg, P["plant_pink"], (392, 470), **sh)
    put(bg, P["floorlamp"], (284, 548), **sh); put(bg, P["floorlamp"], (340, 548), **sh)
    light(284, 508, 34); light(340, 508, 34)
    put(bg, P["board_menu"], (112, 362)); put(bg, P["painting_pc"], (60, 364))
    put(bg, P["clock_wall"], (330, 360)); put(bg, P["window"], (380, 364))
    for x in (172, 260):
        put(bg, P["pillar_pc"], (x, 371))
    put(bg, P["chand_shadow"], (330, 470))
    put(fg, P["chandelier2"], (330, 430)); light(330, 440, 60, (255, 180, 110), 0.20)

    # outside the entrance
    put(bg, P["fern"], (276, 576)); put(bg, P["fern"], (348, 576))


def build_desk():
    """Reception counter: depth-sorted with the characters (operators stand behind it).
    Its bottom centre goes on layout.js furniture `at`."""
    piece = P["desk"]
    w = 144
    desk = Image.new("RGBA", (w, piece.height + 8))
    x = 0
    while x < w:
        desk.alpha_composite(piece, (min(x, w - piece.width), 8))
        x += piece.width
    desk.alpha_composite(P["monitor"], (30, 2))
    desk.alpha_composite(P["monitor"], (96, 2))
    desk.alpha_composite(P["lamp_table"], (8, 0))
    desk.alpha_composite(P["book_open"], (56, 8))
    return trim(desk)


if __name__ == "__main__":
    OUT_BG.parent.mkdir(parents=True, exist_ok=True)
    OUT_DESK.parent.mkdir(parents=True, exist_ok=True)
    bg, fg = build()
    bg.save(OUT_BG)
    fg.save(OUT_FG)
    d = build_desk()
    d.save(OUT_DESK)
    print(f"wrote {OUT_BG.relative_to(ROOT)}, {OUT_FG.relative_to(ROOT)}, "
          f"{OUT_DESK.relative_to(ROOT)} {d.size}")
