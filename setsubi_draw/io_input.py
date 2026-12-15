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
WALL_LAYER_HINTS = ["WALL", "壁", "A-WALL", "躯体", "KABE", "柱", "COL", "間仕切", "MAJIKIRI"]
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
        blobs_main = blobs
        if blobs.geom_type == "MultiPolygon":
            main = max(blobs.geoms, key=lambda g: g.area)
            blobs_main = main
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


def load_jww(path: str, wall_layers: list[str] | None = None) -> Plan:
    """Jw_cad（.jww）を読み込む。座標は用紙mm×レイヤグループ縮尺で実寸[mm]にする。

    レイヤ名（例: 壁・躯体線・厨房間仕切り）で壁を判別し、名前のないレイヤは「グループ-レイヤ」番号
    （例: "0-9"）で wall_layers に指定できる。
    """
    from . import jww_reader as jr
    doc = jr.read(path)

    def lname(e):
        g = getattr(e, "topgroup", e.group)
        return doc.layer_names.get((g, e.layer)) or ""

    def lid(e):
        return f"{getattr(e, 'topgroup', e.group):X}-{e.layer:X}"

    if wall_layers:
        is_wall = lambda e: lid(e) in wall_layers or lname(e) in wall_layers
    else:
        is_wall = lambda e: _match(lname(e), WALL_LAYER_HINTS + ["パネル"]) and not _match(lname(e), FIRE_LAYER_HINTS) \
            and not _match(lname(e), BEAM_LAYER_HINTS)
    # 室名専用レイヤ（「各室名」「文字（部屋名称）」等）があれば、室名はそのレイヤの文字だけから取る
    name_layers = {k for k, n in doc.layer_names.items() if n and ("室名" in n or "部屋名" in n)}
    used_name_layers = {(getattr(e, "topgroup", e.group), e.layer) for e in jr.entities_mm(doc)
                        if e.kind == "text" and (getattr(e, "topgroup", e.group), e.layer) in name_layers} \
        if name_layers else set()
    other_texts = []
    walls, texts, fixtures, fire, beams, raw = [], [], [], [], [], []
    for e in jr.entities_mm(doc):
        if e.kind in ("text", "dimtext"):
            if e.kind == "text" and e.text.strip():
                t = Text(e.data[0], e.data[1], e.text.strip())
                g = (getattr(e, "topgroup", e.group), e.layer)
                (texts if not used_name_layers or g in used_name_layers else other_texts).append(t)
            continue
        if e.kind != "line":
            continue
        ls = LineString([e.data[:2], e.data[2:4]])
        if ls.length < 1:
            continue
        n = lname(e)
        if _match(n, FIRE_LAYER_HINTS):
            fire.append(ls)
        elif _match(n, BEAM_LAYER_HINTS):
            beams.append(ls)
        elif is_wall(e):
            walls.append(ls)
    walls_by_layer = bool(walls)
    if not walls and not wall_layers:
        # レイヤ名がない図面: 通り芯・図枠のような「図面全体に渡る長い線」が主のレイヤを除き、残りを壁候補とする
        from collections import defaultdict
        by = defaultdict(list)
        for e in jr.entities_mm(doc):
            if e.kind == "line" and e.style not in (5, 6, 7, 8):   # 一点鎖線・二点鎖線（通り芯・中心線）を除く
                ls = LineString([e.data[:2], e.data[2:4]])
                if ls.length >= 1:
                    by[lid(e)].append(ls)
        allx = [c[0] for v in by.values() for l in v for c in l.coords]
        ally = [c[1] for v in by.values() for l in v for c in l.coords]
        import numpy as np
        span = max(np.percentile(allx, 98) - np.percentile(allx, 2),
                   np.percentile(ally, 98) - np.percentile(ally, 2)) if allx else 0
        for k, v in by.items():
            walls.extend(l for l in v if l.length <= 0.8 * span)   # 図枠・通り芯のような長い線を除く
    # 建物本体の抽出: 壁線のかたまりのうち最大のものだけを残す（図枠・表題欄・凡例を除外）
    blobs_main = None
    if walls:
        from shapely.ops import unary_union
        blobs = unary_union([w.buffer(1500) for w in walls])
        if blobs.geom_type == "MultiPolygon":
            main = max(blobs.geoms, key=lambda g: g.area)
            walls = [w for w in walls if main.contains(w)]
            box_ = main.buffer(3000)
            fire = [w for w in fire if box_.intersects(w)]
            beams = [w for w in beams if box_.intersects(w)]
    # ブロック名による器具（例: 大便器・洗面器）
    for e in doc.entities:
        if e.kind == "block" and e.data[5] in doc.blocks:
            name = doc.blocks[e.data[5]][0]
            kind = classify_fixture(name)
            if kind:
                k = doc.scales[e.group] if 0 <= e.group < 16 else 1.0
                fixtures.append(FixtureInsert(kind, e.data[0] * k, e.data[1] * k, name))
    for tx in texts + other_texts:
        kind = classify_fixture(tx.text, is_text=True)
        if kind and len(tx.text) <= 6:
            fixtures.append(FixtureInsert(kind, tx.x, tx.y, "text:" + tx.text))
    # 壁レイヤ以外に描かれた壁（例: 作図用レイヤに残った間仕切り）: 2本線の長い水平・垂直線だけを拾う
    aux = []
    if walls_by_layer:
        skip = ["機器", "什器", "備品", "寸法", "通り芯", "図面枠", "外構", "道路", "境界", "文字", "設備", "排気", "消火"]
        cand = []
        for e in jr.entities_mm(doc):
            if e.kind != "line" or e.style in (5, 6, 7, 8) or is_wall(e) or _match(lname(e), skip):
                continue
            x1, y1, x2, y2 = e.data[:4]
            L = math.hypot(x2 - x1, y2 - y1)
            if L >= 3000 and min(abs(x1 - x2), abs(y1 - y2)) < 0.01 * L:
                cand.append(LineString([(x1, y1), (x2, y2)]))
        if cand and walls:
            from shapely.strtree import STRtree
            tr = STRtree(cand)
            for i, c in enumerate(cand):
                for j in tr.query(c.buffer(300)):
                    o = cand[j]
                    if j != i and 50 < o.distance(c) <= 300 and o.hausdorff_distance(c) < 600:
                        aux.append(c)
                        break
            if blobs_main is not None:
                aux = [a for a in aux if blobs_main.contains(a)]
    plan = Plan(walls=walls, texts=texts, fixtures=fixtures, source_path=path, source_type="jww",
                fire_lines=fire, beam_lines=beams)
    plan.other_texts = other_texts
    plan.has_name_layer = bool(used_name_layers)
    plan.walls_by_layer = walls_by_layer
    plan.aux_walls = aux
    try:
        plan.grid = jr.grid_labels(doc)
    except Exception:
        plan.grid = {"x": {}, "y": {}}
    plan.jww_layers = {f"{g:X}-{l:X}": n for (g, l), n in doc.layer_names.items() if n}
    return plan


def translate(plan: Plan, dx: float, dy: float) -> Plan:
    """図面全体を平行移動する（階ごとの原点合わせ）。"""
    from shapely.affinity import translate as tr
    for name in ("walls", "fire_lines", "beam_lines", "raw_lines", "smoke_lines"):
        v = getattr(plan, name, None)
        if v:
            setattr(plan, name, [tr(l, dx, dy) for l in v])
    for t in plan.texts + getattr(plan, "other_texts", []):
        t.x += dx
        t.y += dy
    for f in plan.fixtures:
        f.x += dx
        f.y += dy
    g = getattr(plan, "grid", None)
    if g:
        plan.grid = {"x": {k: v + dx for k, v in g["x"].items()}, "y": {k: v + dy for k, v in g["y"].items()}}
    return plan


def grid_offset(ref: dict, g: dict):
    """2つの図面の通り芯符号を突き合わせ、g を ref に重ねる移動量 (dx, dy, 一致した符号数) を返す。"""
    import statistics
    dxs = [ref["x"][k] - g["x"][k] for k in g.get("x", {}) if k in ref.get("x", {})]
    dys = [ref["y"][k] - g["y"][k] for k in g.get("y", {}) if k in ref.get("y", {})]
    if not dxs or not dys:
        return None
    return statistics.median(dxs), statistics.median(dys), len(dxs) + len(dys)


def load(path: str, **kw) -> Plan:
    ext = Path(path).suffix.lower()
    if ext == ".jww":
        return load_jww(path, kw.get("wall_layers"))
    if ext == ".dxf":
        return load_dxf(path, kw.get("wall_layers"))
    if ext == ".pdf":
        return load_pdf(path, kw.get("scale", 100.0), kw.get("page", 0), kw.get("min_width", 0.0),
                        kw.get("wall_color"), kw.get("wall_min_width"))
    if ext == ".dwg":
        raise ValueError("DWGは直接読めません。CAD側でDXFに書き出すか、ODA File Converter で変換してください。")
    raise ValueError(f"未対応の形式: {ext}")
