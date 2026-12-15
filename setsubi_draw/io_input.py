"""建築平面図の読込（DXF / ベクターPDF）。座標はすべて mm に正規化する。"""
from __future__ import annotations
import math
import re
from pathlib import Path

from shapely.geometry import LineString

from .model import Plan, Text, FixtureInsert
from . import rules

FIRE_LAYER_HINTS = ["防火区画", "区画", "FIRE", "FP-", "A-FIRE"]
BEAM_LAYER_HINTS = ["梁", "BEAM", "S-BEAM"]
WALL_LAYER_HINTS = ["WALL", "壁", "A-WALL", "躯体", "KABE", "柱", "COL"]
IGNORE_LAYER_HINTS = ["DIM", "寸法", "通り芯", "GRID", "TEXT", "文字", "家具", "FURN", "HATCH"]
DXF_UNIT_TO_MM = {0: 1.0, 1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0}


def _is_room_name(text: str) -> bool:
    return any(kw in text for kws in rules.ROOM_USES.values() for kw in kws)


def classify_fixture(name: str, is_text: bool = False) -> str | None:
    if is_text and _is_room_name(name):
        return None
    s = name.upper()
    for key in rules.FIXTURE_KEY_ORDER:
        for kw in rules.FIXTURE_KEYWORDS[key]:
            if kw.upper() in s:
                return key
    return None


def _match(layer: str, hints) -> bool:
    return any(h.upper() in layer.upper() for h in hints)


def _is_wall_layer(layer: str, wall_layers: list[str] | None) -> bool:
    L = layer.upper()
    if _match(layer, FIRE_LAYER_HINTS) or _match(layer, BEAM_LAYER_HINTS):
        return False
    if wall_layers:
        return any(w.upper() == L or re.fullmatch(w, layer) for w in wall_layers)
    if any(h.upper() in L for h in IGNORE_LAYER_HINTS):
        return False
    return True


def load_dxf(path: str, wall_layers: list[str] | None = None) -> Plan:
    import ezdxf
    from ezdxf import path as ezpath

    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    k = DXF_UNIT_TO_MM.get(doc.header.get("$INSUNITS", 4), 1.0)

    # 壁らしいレイヤが存在するなら、そのレイヤのみを壁として扱う
    layers = {e.dxf.layer for e in msp}
    if not wall_layers:
        hinted = [l for l in layers if _match(l, WALL_LAYER_HINTS) and not _match(l, FIRE_LAYER_HINTS)
                  and not _match(l, BEAM_LAYER_HINTS)]
        if hinted:
            wall_layers = hinted

    walls, texts, fixtures, fire_lines, beam_lines = [], [], [], [], []

    def segs_of(e):
        try:
            p = ezpath.make_path(e)
            pts = [(v.x * k, v.y * k) for v in p.flattening(10)]
        except Exception:
            return []
        return [LineString([a, b]) for a, b in zip(pts, pts[1:]) if math.dist(a, b) > 1]

    def add_entity(e, xf=None):
        t = e.dxftype()
        if t in ("TEXT", "MTEXT"):
            ins = e.dxf.insert
            txt = e.plain_text() if t == "MTEXT" else e.dxf.text
            texts.append(Text(ins.x * k, ins.y * k, txt.strip()))
            return
        if t == "INSERT":
            kind = classify_fixture(e.dxf.name)
            if kind:
                fixtures.append(FixtureInsert(kind, e.dxf.insert.x * k, e.dxf.insert.y * k, e.dxf.name))
                return
            # ブロック内の壁・文字も展開
            for ve in e.virtual_entities():
                add_entity(ve)
            return
        if t in ("LINE", "LWPOLYLINE", "POLYLINE") and _match(e.dxf.layer, FIRE_LAYER_HINTS):
            fire_lines.extend(segs_of(e))
            return
        if t in ("LINE", "LWPOLYLINE", "POLYLINE") and _match(e.dxf.layer, BEAM_LAYER_HINTS):
            beam_lines.extend(segs_of(e))
            return
        if t in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC"):
            if not _is_wall_layer(e.dxf.layer, wall_layers):
                return
            if t == "ARC":   # 扉の開き勝手は壁ではない
                return
            walls.extend(segs_of(e))

    for e in msp:
        add_entity(e)

    # 文字による器具指定（例: "WC", "洗面器"）も器具として拾う
    for tx in texts:
        kind = classify_fixture(tx.text, is_text=True)
        if kind and len(tx.text) <= 6:
            fixtures.append(FixtureInsert(kind, tx.x, tx.y, "text:" + tx.text))

    return Plan(walls=walls, texts=texts, fixtures=fixtures, source_path=path, source_type="dxf",
                fire_lines=fire_lines, beam_lines=beam_lines)


def _color_key(d):
    return tuple(round(v, 2) for v in (d.get("color") or ()))


def load_pdf(path: str, scale: float = 100.0, page: int = 0, min_width: float = 0.0,
             wall_color: tuple | None = None, wall_min_width: float | None = None) -> Plan:
    """ベクターPDFを読み込む。scale=縮尺の分母（1/100なら100）。

    - ページの回転を反映して、図面の見た目どおりの向きで取り込む
    - 線の色で分類する: 黒=壁・柱（既定）、赤=防火区画、緑=防煙区画、その他=背景（家具・什器等）
      ※色分けのない図面では、線幅 min_width 以上をすべて壁として扱う
    - 図枠・表題欄は、建物本体から離れた線のかたまりとして自動除外する
    スキャン画像のPDFはベクター線を持たないため対象外。
    """
    import pymupdf
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    doc = pymupdf.open(path)
    pg = doc[page]
    pt2mm = 25.4 / 72.0 * scale
    M = pg.rotation_matrix
    H = pg.rect.height
    drawings = pg.get_drawings()
    if not drawings and pg.get_images():
        raise ValueError("このPDFはスキャン画像でベクター線がありません。CADデータ(DXF)かベクターPDFを指定してください。")

    def tr(p):
        q = pymupdf.Point(p) * M
        return (q.x * pt2mm, (H - q.y) * pt2mm)

    colors = {}
    for d in drawings:
        colors[_color_key(d)] = colors.get(_color_key(d), 0) + 1
    colored = len(colors) > 1
    BLACK, RED, GREEN = (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)
    wc = tuple(wall_color) if wall_color else BLACK
    wmin = wall_min_width if wall_min_width is not None else (0.3 if colored else min_width)
    pw, ph = pg.rect.width * pt2mm, pg.rect.height * pt2mm

    walls, raw, fire, smoke = [], [], [], []
    for d in drawings:
        w = d.get("width") or 0
        ck = _color_key(d)
        segs = []
        for it in d["items"]:
            if it[0] == "l":
                segs.append((it[1], it[2]))
            elif it[0] == "re":
                r = it[1]
                c = [r.tl, r.tr, r.br, r.bl, r.tl]
                segs += list(zip(c, c[1:]))
            elif it[0] == "qu":
                q = it[1]
                c = [q.ul, q.ur, q.lr, q.ll, q.ul]
                segs += list(zip(c, c[1:]))
        for a, b in segs:
            ls = LineString([tr(a), tr(b)])
            if ls.length < 1:
                continue
            # 図枠（用紙幅の6割を超える線）は除外
            if ls.length > 0.6 * min(pw, ph):
                continue
            if colored and ck == RED:
                fire.append(ls)
            elif colored and ck == GREEN:
                smoke.append(ls)
            elif (not colored or ck == wc) and w >= wmin:
                walls.append(ls)
            elif w >= 0.3 or not colored:
                raw.append(ls)

    # 建物本体の抽出: 壁線を 1.5m 太らせて連結したかたまりのうち、最大のものだけを残す
    if walls:
        blobs = unary_union([w.buffer(1500) for w in walls])
        if blobs.geom_type == "MultiPolygon":
            main = max(blobs.geoms, key=lambda g: g.area)
            walls = [w for w in walls if main.contains(w)]
            box_ = main.buffer(3000)
            raw = [w for w in raw if box_.intersects(w)]
            fire = [w for w in fire if box_.intersects(w)]
            smoke = [w for w in smoke if box_.intersects(w)]

    texts = []
    for b in pg.get_text("words"):
        x0, y0, x1, y1, word = b[:5]
        x, y = tr(((x0 + x1) / 2, (y0 + y1) / 2))
        texts.append(Text(x, y, word))

    fixtures = []
    for tx in texts:
        kind = classify_fixture(tx.text, is_text=True)
        if kind and len(tx.text) <= 6:
            fixtures.append(FixtureInsert(kind, tx.x, tx.y, "text:" + tx.text))
    plan = Plan(walls=walls + [], texts=texts, fixtures=fixtures, source_path=path,
                source_type="pdf", raw_lines=raw + walls, fire_lines=fire)
    plan.smoke_lines = smoke
    return plan


def load(path: str, **kw) -> Plan:
    ext = Path(path).suffix.lower()
    if ext == ".dxf":
        return load_dxf(path, kw.get("wall_layers"))
    if ext == ".pdf":
        return load_pdf(path, kw.get("scale", 100.0), kw.get("page", 0), kw.get("min_width", 0.0),
                        kw.get("wall_color"), kw.get("wall_min_width"))
    if ext == ".dwg":
        raise ValueError("DWGは直接読めません。CAD側でDXFに書き出すか、ODA File Converter で変換してください。")
    raise ValueError(f"未対応の形式: {ext}")
