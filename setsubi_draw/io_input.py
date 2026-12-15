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


def load_pdf(path: str, scale: float = 100.0, page: int = 0, min_width: float = 0.0) -> Plan:
    """ベクターPDFを読み込む。scale=縮尺の分母（1/100なら100）。

    スキャン画像のPDFはベクター線を持たないため対象外（要: CAD化またはベクター化）。
    """
    import pymupdf

    doc = pymupdf.open(path)
    pg = doc[page]
    pt2mm = 25.4 / 72.0 * scale
    H = pg.rect.height
    walls, texts, raw = [], [], []

    def tr(p):
        return (p.x * pt2mm, (H - p.y) * pt2mm)

    for d in pg.get_drawings():
        w = d.get("width") or 0
        for it in d["items"]:
            segs = []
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
                raw.append(ls)
                if w >= min_width:
                    walls.append(ls)
    if not raw and pg.get_images():
        raise ValueError("このPDFはスキャン画像でベクター線がありません。CADデータ(DXF)かベクターPDFを指定してください。")

    for b in pg.get_text("words"):
        x0, y0, x1, y1, word = b[:5]
        texts.append(Text((x0 + x1) / 2 * pt2mm, (H - (y0 + y1) / 2) * pt2mm, word))

    fixtures = []
    for tx in texts:
        kind = classify_fixture(tx.text, is_text=True)
        if kind and len(tx.text) <= 6:
            fixtures.append(FixtureInsert(kind, tx.x, tx.y, "text:" + tx.text))
    return Plan(walls=walls, texts=texts, fixtures=fixtures, source_path=path,
                source_type="pdf", raw_lines=raw)


def load(path: str, **kw) -> Plan:
    ext = Path(path).suffix.lower()
    if ext == ".dxf":
        return load_dxf(path, kw.get("wall_layers"))
    if ext == ".pdf":
        return load_pdf(path, kw.get("scale", 100.0), kw.get("page", 0), kw.get("min_width", 0.0))
    if ext == ".dwg":
        raise ValueError("DWGは直接読めません。CAD側でDXFに書き出すか、ODA File Converter で変換してください。")
    raise ValueError(f"未対応の形式: {ext}")
