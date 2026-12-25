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


STD_SCALES = (20, 30, 50, 100, 150, 200, 250, 300, 400, 500, 600, 800, 1000, 1200, 1500)


def guess_pdf_scale(path: str, page: int = 0, min_votes: int = 5):
    """PDF の寸法文字（数字）とその下の寸法線の長さから縮尺の分母を推定する。

    伊勢崎（2026-12-17）: 縮尺の記載がない A3 の平面計画図を 1/400 と仮定したら実は 1/600 で、
    室の大きさ・配管長が 2/3 になっていた。数字 v[mm] と、その数字の真下（文字高の 0〜2.5 倍）にある
    水平線の長さ L[pt] から v / (L×25.4/72) を求め、標準縮尺に 5% 以内で合うものの多数決をとる。
    返り値 (縮尺 or None, 票数, 総票数)。
    """
    import pymupdf
    from collections import Counter
    pg = pymupdf.open(path)[page]
    segs = []
    for d in pg.get_drawings():
        for it in d["items"]:
            if it[0] == "l":
                a, b = it[1], it[2]
                if abs(a.y - b.y) < 0.3 and abs(a.x - b.x) > 3:
                    segs.append((min(a.x, b.x), max(a.x, b.x), (a.y + b.y) / 2))
    segs.sort(key=lambda s: s[2])
    import bisect
    ys = [s[2] for s in segs]
    votes = Counter(); total = 0
    for w in pg.get_text("words"):
        t = w[4].replace(",", "").replace("，", "")
        if not t.isdigit() or not (300 <= int(t) <= 100000):
            continue
        x0, y0, x1, y1 = w[:4]
        h = y1 - y0; cx = (x0 + x1) / 2
        if h <= 0 or (x1 - x0) < h:          # 縦書き（回転した寸法）は使わない
            continue
        lo = bisect.bisect_left(ys, y1 - 0.2 * h); hi = bisect.bisect_right(ys, y1 + 2.5 * h)
        best = None
        for sx0, sx1, sy in segs[lo:hi]:
            if sx0 <= cx <= sx1 and sx1 - sx0 > (x1 - x0):
                if best is None or sy < best[2]:
                    best = (sx0, sx1, sy)
        if not best:
            continue
        total += 1
        sc = int(t) / ((best[1] - best[0]) * 25.4 / 72)
        for s in STD_SCALES:
            if abs(sc / s - 1) < 0.05:
                votes[s] += 1
                break
    if not votes:
        return None, 0, total
    s, n = votes.most_common(1)[0]
    return (s if n >= min_votes else None), n, total



def load_pdf(path: str, scale: float | str = 100.0, page: int = 0, min_width: float = 0.0,
             wall_color: tuple | None = None, wall_min_width: float | None = None) -> Plan:
    """ベクターPDFを読み込む。scale=縮尺の分母（1/100なら100）。"auto" なら寸法文字から推定（guess_pdf_scale）。

    - ページの回転を反映して、図面の見た目どおりの向きで取り込む
    - 線の色で分類する: 黒=壁・柱（既定）、赤=防火区画、緑=防煙区画、その他=背景（家具・什器等）
      ※色分けのない図面では、線幅 min_width 以上をすべて壁として扱う
    - 図枠・表題欄は、建物本体から離れた線のかたまりとして自動除外する
    スキャン画像のPDFはベクター線を持たないため対象外。
    """
    import pymupdf
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    if scale in ("auto", None, 0):
        g, n, tot = guess_pdf_scale(path, page)
        if not g:
            raise ValueError("PDFの縮尺を寸法文字から推定できませんでした。scale を指定してください。")
        scale = float(g)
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


_NAME_TAIL = re.compile(r"^(作業室|冷蔵庫|冷凍庫|室|庫|置場|[(（][^()（）]{1,3}[)）])$")


def follow_leaders(texts, lines, near=1500.0, min_len=1000.0):
    """引出し線の付いた室名を、引出し線の先端（室内）に移す。

    lines: 室名レイヤの線分。端点でつながる線分を1本の引出し線にまとめ、片方の端が文字の近く
    （near 以内）にあれば、もう一方の端へ文字を移す。
    """
    if not lines:
        return texts
    segs = [list(l.coords) for l in lines]
    # 端点でつながる線分をまとめる
    parent = list(range(len(segs)))
    def f(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    pts = [(i, p) for i, sg in enumerate(segs) for p in (sg[0], sg[-1])]
    for a in range(len(pts)):
        for b in range(a + 1, len(pts)):
            if pts[a][0] != pts[b][0] and math.dist(pts[a][1], pts[b][1]) < 30:
                parent[f(pts[a][0])] = f(pts[b][0])
    groups = {}
    for i in range(len(segs)):
        groups.setdefault(f(i), []).append(i)
    chains = []
    for ids in groups.values():
        ends = {}
        for i in ids:
            for p in (segs[i][0], segs[i][-1]):
                k = (round(p[0] / 30), round(p[1] / 30))
                ends.setdefault(k, [0, p])[0] += 1
        free = [p for n, p in ends.values() if n == 1]
        if len(free) == 2 and math.dist(*free) >= min_len:
            chains.append((free[0], free[1], [segs[i] for i in ids]))
    # 引出し線ごとに持ち主の文字を決める: 端の水平線（下線）の上に乗っている文字、なければ端点のごく近くの文字
    moved = {}
    for a, b, segs_c in chains:
        best = None
        for p, q in ((a, b), (b, a)):
            under = [sg for sg in segs_c if (math.dist(sg[0], p) < 30 or math.dist(sg[-1], p) < 30)
                     and abs(sg[0][1] - sg[-1][1]) < 1]
            for k, t in enumerate(texts):
                if under:
                    # 下線（または上線）と文字の横範囲が重なる文字。文字幅は 1字≒450mm で見積もる
                    sg = under[0]
                    x0, x1 = sorted((sg[0][0], sg[-1][0]))
                    tw = 450 * len(t.text)
                    ov = min(x1, t.x + tw) - max(x0, t.x)
                    ok = abs(t.y - sg[0][1]) <= 700 and ov > 0.3 * min(x1 - x0, tw)
                    d = abs(t.y - sg[0][1]) + abs(t.x - x0) * 0.1 if ok else None
                else:
                    d = math.dist((t.x, t.y), p)
                    d = d if d <= 400 else None
                if d is not None and math.dist((t.x, t.y), q) > min_len / 2 and (best is None or d < best[0]):
                    best = (d, k, q)
        if best and (best[1] not in moved or moved[best[1]][0] > best[0]):
            moved[best[1]] = (best[0], best[2])
    out = []
    for k, t in enumerate(texts):
        if k in moved:
            q = moved[k][1]
            out.append(Text(q[0], q[1], t.text))
        else:
            out.append(t)
    return out


def merge_split_names(texts, line_gap=1500.0, side_gap=3500.0):
    """2行・2つに分けて書かれた室名（「精肉」/「冷蔵庫」、「客用ﾄｲﾚ」 「(男)」）を1つの文字にまとめる。"""
    import unicodedata
    used = set()
    out = []
    for i, a in enumerate(texts):
        if i in used:
            continue
        ta = unicodedata.normalize("NFKC", a.text)
        # 英字だけの短い文字（AW・SD・WD 等の建具記号）は室名の頭にしない
        # （草津矢橋: 「鮮魚」/「作業室」の間にあった建具記号 AW が「作業室」と結合し「AW作業室」になっていた）
        if len(ta) > 8 or re.search(r"[0-9=:]", ta) or _NAME_TAIL.match(ta) or re.fullmatch(r"[A-Za-z]{1,4}", ta) \
                or re.search(r"区画|天井|段差|壁|積|なし|あり|仕上|参照", ta):
            out.append(a)
            continue
        best = None
        for j, b in enumerate(texts):
            if j == i or j in used:
                continue
            tb = unicodedata.normalize("NFKC", b.text)
            if not _NAME_TAIL.match(tb):
                continue
            below = abs(b.x - a.x) <= line_gap and 0 < a.y - b.y <= line_gap
            beside = abs(b.y - a.y) <= 300 and 0 < b.x - a.x <= side_gap and tb[0] in "(（"
            if below or beside:
                d = math.hypot(b.x - a.x, b.y - a.y)
                if best is None or d < best[0]:
                    best = (d, j)
        if best:
            b = texts[best[1]]
            used.add(best[1])
            out.append(Text((a.x + b.x) / 2, (a.y + b.y) / 2, a.text + b.text))
        else:
            out.append(a)
    gone = {id(texts[j]) for j in used}
    return [t for t in out if id(t) not in gone]


def _drop_leaders(walls, texts, tol=20.0, near=1200.0, max_seg=4):
    """壁レイヤに混ざった引出し線（文字から室へ斜めに引いた線）を除く。

    両端が他の線につながらない短い線のつながり（最大4本）で、一端が文字の近くにあり、
    斜めの線を含むものを引出し線とみなす。壁の角（2本がつながる点）は両端がつながっているので消えない。
    """
    from collections import defaultdict
    if not walls or not texts:
        return walls
    key = lambda p: (round(p[0] / tol), round(p[1] / tol))
    def nbrs(k):
        return [(k[0] + i, k[1] + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]
    at = defaultdict(list)
    for i, w in enumerate(walls):
        for p in (w.coords[0], w.coords[-1]):
            at[key(p)].append(i)
    def deg(p, skip):
        return len({j for k in nbrs(key(p)) for j in at.get(k, []) if j != skip})
    tp = [(t.x, t.y) for t in texts]
    def near_text(p):
        return any(abs(p[0] - x) < near * 3 and abs(p[1] - y) < near for x, y in tp)
    def diag(w):
        (x1, y1), (x2, y2) = w.coords[0], w.coords[-1]
        return abs(x1 - x2) > 100 and abs(y1 - y2) > 100
    drop = set()
    for i, w in enumerate(walls):
        if i in drop:
            continue
        for end in (w.coords[0], w.coords[-1]):
            if deg(end, i) or not near_text(end):
                continue
            chain, cur, p = [i], i, (w.coords[-1] if end == w.coords[0] else w.coords[0])
            ok = False
            while len(chain) <= max_seg:
                nx = {j for k in nbrs(key(p)) for j in at.get(k, []) if j != cur and j not in chain}
                if not nx:
                    ok = True          # 自由端で終わる
                    break
                if len(nx) > 1:
                    break              # 分岐（壁につながる）
                cur = nx.pop(); chain.append(cur)
                c = walls[cur].coords
                p = c[-1] if key(c[0]) in nbrs(key(p)) else c[0]
            if ok and any(diag(walls[j]) for j in chain):
                drop.update(chain)
                break
    return [w for i, w in enumerate(walls) if i not in drop]


def load_jww(path: str, wall_layers: list[str] | None = None, name_layers: list[str] | None = None,
             fire_layers: list[str] | None = None) -> Plan:
    """Jw_cad（.jww）を読み込む。座標は用紙mm×レイヤグループ縮尺で実寸[mm]にする。

    レイヤ名（例: 壁・躯体線・厨房間仕切り）で壁を判別し、名前のないレイヤは「グループ-レイヤ」番号
    （例: "0-9"）で wall_layers に指定できる。
    """
    from . import jww_reader as jr
    doc = jr.read(path)

    def lname(e):
        g = getattr(e, "topgroup", e.group)
        n = doc.layer_names.get((g, e.layer)) or ""
        return "" if not n.strip(" *＊") else n     # 「*」だけの名前は名前なし扱い（赤穂細野: 什器レイヤ E-0 が「*」）

    def lid(e):
        return f"{getattr(e, 'topgroup', e.group):X}-{e.layer:X}"

    # "A-8:ortho" = そのレイヤは水平・垂直の線だけを壁にする（プレファブ冷蔵庫の斜線ハッチを除く）
    ortho_layers = {w.split(":")[0] for w in (wall_layers or []) if w.endswith(":ortho")}
    # "2-1:solid" = そのレイヤは点線・鎖線でも壁にする（郡山八山田 A-101: プレハブ冷蔵庫の外形が点線種で描かれている）
    solid_layers = {w.split(":")[0] for w in (wall_layers or []) if w.endswith(":solid")}
    if wall_layers:
        wall_layers = [w.split(":")[0] for w in wall_layers]

        def is_wall(e):
            if lid(e) in ortho_layers and e.kind == "line":
                x1, y1, x2, y2 = e.data[:4]
                if min(abs(x1 - x2), abs(y1 - y2)) > 0.01 * max(abs(x1 - x2), abs(y1 - y2), 1):
                    return False
            return lid(e) in wall_layers or lname(e) in wall_layers
    else:
        is_wall = lambda e: _match(lname(e), WALL_LAYER_HINTS + ["パネル"]) and not _match(lname(e), FIRE_LAYER_HINTS) \
            and not _match(lname(e), BEAM_LAYER_HINTS)
    # 室名専用レイヤ（「各室名」「文字（部屋名称）」等）があれば、室名はそのレイヤの文字だけから取る
    if name_layers:   # 番号指定（例: "2-6"）
        name_layers = {k for k in {(e_g, e_l) for e_g in range(16) for e_l in range(16)}
                       if f"{k[0]:X}-{k[1]:X}" in name_layers}
    else:
        name_layers = {k for k, n in doc.layer_names.items() if n and ("室名" in n or "部屋名" in n)}
    used_name_layers = {(getattr(e, "topgroup", e.group), e.layer) for e in jr.entities_mm(doc)
                        if e.kind == "text" and (getattr(e, "topgroup", e.group), e.layer) in name_layers} \
        if name_layers else set()
    other_texts = []
    walls, texts, fixtures, fire, beams, raw = [], [], [], [], [], []
    dashed, leaders = [], []
    # 図枠・表題欄（縮尺1/1のレイヤグループ）の注記は、実寸に直すと建物の中に重なる
    # （郡山八山田 A-101: 図枠の「□ポーチ 屋内的使用なし」が売場の中に来て売場名になった）。
    # 建物の縮尺（1/1 以外のグループ）がある図面では、1/1 グループの文字を室名に使わない。
    plan_scaled = any(s > 1 for s in doc.scales)

    def frame_text(e):
        g = getattr(e, "topgroup", e.group)
        return plan_scaled and 0 <= g < len(doc.scales) and doc.scales[g] <= 1

    for e in jr.entities_mm(doc):
        if e.kind in ("text", "dimtext"):
            if e.kind == "text" and e.text.strip():
                if frame_text(e):
                    continue
                t = Text(e.data[0], e.data[1], e.text.strip())
                g = (getattr(e, "topgroup", e.group), e.layer)
                (texts if not used_name_layers or g in used_name_layers else other_texts).append(t)
            continue
        if e.kind != "line":
            continue
        ls = LineString([e.data[:2], e.data[2:4]])
        if ls.length < 1:
            continue
        if used_name_layers and (getattr(e, "topgroup", e.group), e.layer) in used_name_layers and not is_wall(e):
            leaders.append(ls)       # 室名レイヤの線 = 引出し線
            continue
        n = lname(e)
        if ((fire_layers and lid(e) in fire_layers) or _match(n, FIRE_LAYER_HINTS)) and "-" + lid(e) not in (fire_layers or ()):
            fire.append(ls)
        elif _match(n, BEAM_LAYER_HINTS):
            beams.append(ls)
        elif is_wall(e):
            # 点線・鎖線（庇・隠れ線・通り芯）は室の区切りにせず、建物外形の補助にだけ使う
            (dashed if 2 <= e.style <= 8 and lid(e) not in solid_layers else walls).append(ls)
    walls = _drop_leaders(walls, texts + other_texts)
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
            # 名前のないレイヤ（什器・ゴンドラ等の可能性）は使わない
            if e.kind != "line" or e.style in (5, 6, 7, 8) or is_wall(e) or not lname(e) or _match(lname(e), skip):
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
    texts = follow_leaders(texts, leaders)
    texts = merge_split_names(texts)
    plan = Plan(walls=walls, texts=texts, fixtures=fixtures, source_path=path, source_type="jww",
                fire_lines=fire, beam_lines=beams)
    plan.other_texts = other_texts
    plan.has_name_layer = bool(used_name_layers)
    plan.walls_by_layer = walls_by_layer
    plan.aux_walls = aux
    if blobs_main is not None or walls:
        from shapely.ops import unary_union as _uu
        body = _uu([w.buffer(1500) for w in walls]) if walls else None
        plan.outline_lines = [d for d in dashed if body is None or body.intersects(d)]
    plan.grid_lines = _grid_lines(doc, lid, plan)
    plan.column_marks = _column_marks(doc, lid)
    try:
        plan.grid = jr.grid_labels(doc)
    except Exception:
        plan.grid = {"x": {}, "y": {}}
    plan.jww_layers = {f"{g:X}-{l:X}": n for (g, l), n in doc.layer_names.items() if n}
    return plan


def _column_marks(doc, lid):
    """平面図の柱の四角（一辺 400〜750mm の線が、同じ位置に何本もそろう）の中心 (xs, ys)。同じ値が3つ以上ある所だけ返す。"""
    from . import jww_reader as jr
    from collections import Counter, defaultdict
    by = defaultdict(lambda: (defaultdict(set), defaultdict(set)))
    for e in jr.entities_mm(doc):
        if e.kind != "line":
            continue
        x1, y1, x2, y2 = e.data[:4]
        dx, dy = abs(x1 - x2), abs(y1 - y2)
        k = lid(e)
        if dx < 1 and 400 <= dy <= 750:
            by[k][0][round((y1 + y2) / 2)].add((round(x1), round(dy)))
        elif dy < 1 and 400 <= dx <= 750:
            by[k][1][round((x1 + x2) / 2)].add((round(y1), round(dx)))
    best = ([], [])
    for vs, hs in by.values():
        # 左右の辺の中点が、上下の辺の中点と重なる正方形だけを柱とみる
        cx, cy = Counter(), Counter()
        for y, s in vs.items():
            s = sorted(s)
            for i, (xa, h) in enumerate(s):
                for xb, h2 in s[i + 1:]:
                    if h2 == h and abs(xb - xa - h) <= 30 and any(abs(c - (xa + xb) / 2) <= 2 for c in hs):
                        cx[round((xa + xb) / 2)] += 1
                        cy[y] += 1
        got = ([x for x, n in cx.items() if n >= 3], [y for y, n in cy.items() if n >= 3])
        if len(got[0]) + len(got[1]) > len(best[0]) + len(best[1]):
            best = got
    return best


def column_shift(plan, grid):
    """建物条件 grid_lines と、図面の柱の中心のずれ {"x": mm, "y": mm}。半分以上の通りが同じ向きに 100〜1000mm ずれているときだけ返す。"""
    out = {}
    for k, cs in zip("xy", getattr(plan, "column_marks", None) or ([], [])):
        d = sorted(g - min(cs, key=lambda c: abs(c - g)) for g in grid[k]) if len(cs) >= 3 else []
        d = [v for v in d if abs(v) <= 1000]
        if len(d) >= 3:
            m = d[len(d) // 2]
            if abs(m) >= 100 and sum(abs(v - m) <= 50 for v in d) >= len(d) / 2:
                out[k] = m
    return out


def _grid_lines(doc, lid, plan):
    """通り芯（柱の中心線）: 建物の幅の半分以上ある水平・垂直の破線・一点鎖線。最も多く持つレイヤのものを使う。
    戻り値 (xs, ys) 昇順。読めなければ None。"""
    from . import jww_reader as jr
    from collections import defaultdict
    ws = list(plan.walls)
    if not ws:
        return None
    xs0 = [c[0] for w in ws for c in w.coords]; ys0 = [c[1] for w in ws for c in w.coords]
    W, H = max(xs0) - min(xs0), max(ys0) - min(ys0)
    by = defaultdict(lambda: ([], []))
    for e in jr.entities_mm(doc):
        if e.kind != "line" or not (2 <= e.style <= 8):
            continue
        x1, y1, x2, y2 = e.data[:4]
        if abs(x1 - x2) < 1 and abs(y1 - y2) >= 0.5 * H and min(xs0) - 500 <= x1 <= max(xs0) + 500:
            by[lid(e)][0].append(x1)
        elif abs(y1 - y2) < 1 and abs(x1 - x2) >= 0.5 * W and min(ys0) - 500 <= y1 <= max(ys0) + 500:
            by[lid(e)][1].append(y1)
    if not by:
        return None
    k = max(by, key=lambda k: min(len(set(round(v) for v in by[k][0])), len(set(round(v) for v in by[k][1]))))

    def uniq(v):
        out = []
        for a in sorted(v):
            if not out or a - out[-1] > 300:
                out.append(a)
        return out
    xs, ys = uniq(by[k][0]), uniq(by[k][1])
    return (xs, ys) if len(xs) >= 3 and len(ys) >= 3 else None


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
    gl = getattr(plan, "grid_lines", None)
    if gl:
        plan.grid_lines = ([x + dx for x in gl[0]], [y + dy for y in gl[1]])
    cm = getattr(plan, "column_marks", None)
    if cm:
        plan.column_marks = ([x + dx for x in cm[0]], [y + dy for y in cm[1]])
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
    if ext in (".jww", ".jwc"):
        return load_jww(path, kw.get("wall_layers"), kw.get("name_layers"), kw.get("fire_layers"))
    if ext == ".dxf":
        return load_dxf(path, kw.get("wall_layers"))
    if ext == ".pdf":
        return load_pdf(path, kw.get("scale", 100.0), kw.get("page", 0), kw.get("min_width", 0.0),
                        kw.get("wall_color"), kw.get("wall_min_width"))
    if ext == ".dwg":
        raise ValueError("DWGは直接読めません。CAD側でDXFに書き出すか、ODA File Converter で変換してください。")
    raise ValueError(f"未対応の形式: {ext}")
