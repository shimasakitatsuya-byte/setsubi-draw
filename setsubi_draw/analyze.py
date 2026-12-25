"""平面図の解析: 壁線 → 室ポリゴン、室名 → 用途、器具 → 室への割当て。"""
from __future__ import annotations
import math
import re
from collections import Counter

from shapely.geometry import Point, Polygon, LineString
from shapely.ops import unary_union

from .model import Plan, Room
from . import rules


def classify_use(name: str) -> str:
    import unicodedata
    name = unicodedata.normalize("NFKC", name or "")      # 半角カナ（ﾄｲﾚ・ﾀﾞﾝﾎﾞｰﾙ）をそろえる
    # 「トイレ前通路」「便所前廊下」等: 末尾が通路・廊下なら通路（便所として器具を置かない。宮田）
    if re.search(r"(通路|廊下)\d*$", name.strip()):
        return "corridor"
    # 「荷受けステージ」の「ステージ」を舞台・集会と読まない（名古屋秋葉）
    if re.search(r"荷受|荷捌|荷さばき", name):
        return "outdoor"
    # 室名が「搬入口」だけの室（月寒 A-11 61m2）は、壁とシャッターで囲まれた屋内の荷受け。外に開いた荷捌きとは分ける
    if name.strip() == "搬入口":
        return "storage"
    for use in rules.USE_ORDER:
        for kw in rules.ROOM_USES[use]:
            if kw in name:
                # "PS" が "EPS" に誤マッチしないよう、短い英字キーワードは厳密寄りに判定
                if use == "ps" and "EPS" in name:
                    continue
                return use
    return "unknown"


def _bridge_openings(walls, min_gap=500.0, max_gap=2100.0, max_thk=400.0):
    """扉・開口部を閉じる線分を追加する。

    (1) 壁の小口（短い線分）同士が平行・同一直線上に向かい合う場合、壁面を延長してつなぐ
    (2) 小口のない端点（どの線にもつながらない端点）同士が同一直線上で向かい合う場合につなぐ
    """
    import math
    from collections import Counter
    key = lambda p: (round(p[0]), round(p[1]))
    deg = Counter()
    for w in walls:
        for p in (w.coords[0], w.coords[-1]):
            deg[key(p)] += 1
    caps, free = [], []
    for w in walls:
        (x1, y1), (x2, y2) = w.coords[0], w.coords[-1]
        L = w.length
        if L <= max_thk and deg[key((x1, y1))] > 1 and deg[key((x2, y2))] > 1:
            caps.append(((x1, y1), (x2, y2)))
        for p, q in (((x1, y1), (x2, y2)), ((x2, y2), (x1, y1))):
            if deg[key(p)] == 1 and L > max_thk:
                u = ((p[0] - q[0]) / L, (p[1] - q[1]) / L)   # 端点から外向き
                free.append((p, u))
    add = []
    # (1) 小口ペア
    used = set()
    for i, (a1, a2) in enumerate(caps):
        m1 = ((a1[0] + a2[0]) / 2, (a1[1] + a2[1]) / 2)
        c1 = (a2[0] - a1[0], a2[1] - a1[1])
        best = None
        for j, (b1, b2) in enumerate(caps):
            if j <= i or j in used:
                continue
            m2 = ((b1[0] + b2[0]) / 2, (b1[1] + b2[1]) / 2)
            d = math.dist(m1, m2)
            if not (min_gap <= d <= max_gap):
                continue
            c2 = (b2[0] - b1[0], b2[1] - b1[1])
            v = (m2[0] - m1[0], m2[1] - m1[1])
            par = abs(c1[0] * c2[1] - c1[1] * c2[0]) < 1e-3 * (math.hypot(*c1) * math.hypot(*c2) + 1)
            perp = abs(c1[0] * v[0] + c1[1] * v[1]) < 0.02 * math.hypot(*c1) * d
            if par and perp and (best is None or d < best[0]):
                best = (d, j, b1, b2)
        if best:
            _, j, b1, b2 = best
            used.add(j)
            # 対応する端点を結ぶ（近い方同士）
            if math.dist(a1, b1) + math.dist(a2, b2) <= math.dist(a1, b2) + math.dist(a2, b1):
                add += [LineString([a1, b1]), LineString([a2, b2])]
            else:
                add += [LineString([a1, b2]), LineString([a2, b1])]
    # (2) 自由端点ペア
    for i, (p, u) in enumerate(free):
        best = None
        for j, (q, w) in enumerate(free):
            if j == i:
                continue
            v = (q[0] - p[0], q[1] - p[1])
            d = math.hypot(*v)
            if not (min_gap <= d <= max_gap):
                continue
            if (v[0] * u[0] + v[1] * u[1]) / d > 0.995 and (w[0] * u[0] + w[1] * u[1]) < -0.995:
                if best is None or d < best[0]:
                    best = (d, q)
        if best:
            add.append(LineString([p, best[1]]))
    return add


def _drop_islands(walls, link=300.0, keep_ratio=0.02):
    """壁ネットワークから孤立した線のかたまり（売場の天井表示・什器の外形など）を除く。

    最大の壁ネットワーク（外壁と、それにつながる間仕切り）と、それに近接するものだけを残す。
    """
    if len(walls) < 50:
        return walls
    from shapely.strtree import STRtree
    u = unary_union([w.buffer(link) for w in walls])
    if u.geom_type != "MultiPolygon":
        return walls
    comps = sorted(u.geoms, key=lambda g: -g.area)
    main = comps[0]
    keep = [main] + [g for g in comps[1:] if g.area > main.area * keep_ratio and not
                     any(Polygon(main.exterior).contains(g) for _ in [0]) ]
    k = unary_union(keep)
    return [w for w in walls if k.contains(w)]


def _is_panel_label(t: str) -> bool:
    """分電盤・動力盤の記号（例: Ｌｰ店舗2, Ｍｰ精肉, Ｐ1売場ｴｱｺﾝ）。室名ではない（郡山八山田 A-101）"""
    return bool(re.match(r"[ＬＭＰLMP][ＰP]?[0-9０-９]*\s*[ｰ\-－‐ー]|[ＰP][0-9０-９]+", t.strip()))


_NOTE_PAT = re.compile(r"埋設|塗装|同等品|貼り|貼$|[ＦF][ＬL]\s*[+＋]?\s*[0-9０-９]|下端|作業台|電源|配線|撤去|新設|調整|合わせ|要確認|参照"
                       # 改訂履歴の注記（例:【210910】厨房レイアウト確定、…ピット掘り込み範囲変更。ドリームホープ館 A-16）
                       r"|[【\[]\s*[0-9]{6}|確定|変更$"
                       r"|^[0-9]+\s*[(（]排水[)）]$"       # 排水管径の記入（例: 100(排水)）
                       # 家具・什器の名前（例: 中量ラック、12人用ロッカー、引き違い書庫。ドリームホープ館 A-16）
                       r"|ラック$|ロッカー|書庫$|テーブル$|机$|ハンガー$|^ゴンドラ")


def _is_note(t: str) -> bool:
    """仕上げ・電気・器具の注記（例: 作業室壁面埋設ＦＬ900, U.P塗装, 厨房向、作業台上置, 汚垂石：…同等品）。
    室名の語（作業室・厨房）を含んでも室名ではない（グロッサリア館 A-10-2）"""
    import unicodedata
    return bool(_NOTE_PAT.search(unicodedata.normalize("NFKC", t)))


def _is_name(t: str) -> bool:
    """室名になり得る文字列か（寸法値・記号・英数字の羅列を除く）"""
    if re.fullmatch(r"[\d.,]+\s*(坪|ｍ\^u2|m\^u2|㎡|m2|ｍ2)", t.strip()):   # 面積の表記（例: 3.3坪）
        return False
    if re.search(r"(防火|防煙)区画|区画壁|延焼|境界線", t):     # 区画・境界の注記は室名ではない
        return False
    if _is_panel_label(t) or _is_note(t):
        return False
    return bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", t)) and len(t) <= 15


REPEATABLE_USES = {"ps", "ds", "eps", "toilet", "stair", "storage", "corridor"}


def _norm_label(t: str) -> str:
    return re.sub(r"[＜<].*?[＞>]|\s", "", t)


def _merge_islands(rooms, wall_half):
    """名前のない室で、周囲がただ一つの室に囲まれているもの（天井表示・什器の外形で
    区切られただけの領域）を、囲んでいる室に統合する。"""
    changed = True
    while changed:
        changed = False
        for r in sorted(rooms, key=lambda r: r.area_m2):
            # 名前なし、または用途不明の広い領域（棚・ゴンドラの外形で囲まれた売場の一部）
            if r.use != "unknown" or (r.name and r.area_m2 < 50) or _corridor_shape(r.poly):
                continue
            ring = r.poly.buffer(wall_half * 2 + 400, join_style=2).difference(r.poly.buffer(wall_half * 2))
            nb = [o for o in rooms if o is not r and o.poly.intersects(ring)]
            nb = [o for o in nb if o.poly.intersection(ring).area > ring.area * 0.05]
            if len(nb) == 1:
                o = nb[0]
                o.poly = unary_union([o.poly, r.poly.buffer(wall_half * 2 + 100, join_style=2)])
                if o.poly.geom_type == "MultiPolygon":
                    o.poly = max(o.poly.geoms, key=lambda g: g.area)
                rooms.remove(r)
                changed = True
                break
    return rooms


def _split_region(poly, walls, labels, wall_half, max_ext=12000.0, aux=(), gap_max=4500.0):
    """複数の室名を含む領域を、途中で終わっている壁（扉脇・袖壁）を延長して分割する。

    labels: [(Point, 室名)]。aux: 壁レイヤ以外にある壁らしい線（2本線の長い直線）で、これも区切りに使う。
    戻り値: [(Polygon, [室名…])]
    室名のない小片は、隣接する通路（なければ境界の長い隣）に統合する。
    """
    import math
    from shapely.strtree import STRtree
    aux = [a for a in aux if a.intersects(poly)]
    near = [w for w in list(walls) + aux if w.intersects(poly.buffer(500))]
    if not near:
        return [(poly, [t for _, t in labels])]
    tree = STRtree(near)
    zone = poly.buffer(wall_half * 3)
    exts = []
    def _paired(w):
        # 壁は2本線（壁厚分離れた平行線）で描かれる。扉の軌跡・建具の線（1本線）は延長しない
        (x1, y1), (x2, y2) = w.coords[0], w.coords[-1]
        L = w.length
        ux, uy = (x2 - x1) / L, (y2 - y1) / L
        for i in tree.query(w.buffer(450)):
            o = near[i]
            if o is w or o.length < 300:
                continue
            (a1, b1), (a2, b2) = o.coords[0], o.coords[-1]
            vx, vy = (a2 - a1) / o.length, (b2 - b1) / o.length
            if abs(ux * vy - uy * vx) < 0.02 and 50 < o.distance(w) < 450:
                return True
        return False

    for w in near:
        cs = list(w.coords)
        if w.length < 300:
            continue
        (x1, y1), (x2, y2) = cs[0], cs[-1]
        axis = min(abs(x1 - x2), abs(y1 - y2)) < 0.02 * w.length
        if not (_paired(w) or (axis and w.length >= 1500)):   # 1本線の壁は水平・垂直で長いものだけ
            continue
        for p, q in ((cs[-1], cs[-2]), (cs[0], cs[1])):
            P = Point(p)
            if not zone.contains(P):
                continue
            def _blocks(o):
                # 小口（壁厚の短い線）や、端点が途中に当たる短い袖壁・柱型（≦1.6m）だけにつながる端は開口の縁
                if o.length <= 400:
                    return False
                if o.length <= 1600 and min(Point(o.coords[0]).distance(P), Point(o.coords[-1]).distance(P)) > 200:
                    return False
                return True
            # 一直線の壁の途切れ（扉・引戸の開口、幅4.5m以下）: 同じ線上の先にある壁端までつなぐ
            L0 = math.dist(p, q)
            d0 = ((p[0] - q[0]) / L0, (p[1] - q[1]) / L0)
            gap = None
            for i in tree.query(LineString([p, (p[0] + d0[0] * gap_max, p[1] + d0[1] * gap_max)]).buffer(40)):
                o = near[i]
                if o is w or o.length < 300:
                    continue
                for e in (o.coords[0], o.coords[-1]):
                    vx, vy = e[0] - p[0], e[1] - p[1]
                    along = vx * d0[0] + vy * d0[1]
                    off = abs(vx * d0[1] - vy * d0[0])
                    oo = o.coords[-1] if e == o.coords[0] else o.coords[0]
                    # 同じ線上の壁（平行）か、開口の向こうの直交する壁の端（L字の開口）
                    cr = abs((oo[0] - e[0]) * d0[1] - (oo[1] - e[1]) * d0[0])
                    par = cr < 0.02 * o.length or cr > 0.98 * o.length
                    if 300 < along <= gap_max and off < 80 and par and (gap is None or along < gap[0]):
                        gap = (along, e)
            if gap:
                exts.append(LineString([p, gap[1]]))
            touching = [near[i] for i in tree.query(P.buffer(30)) if near[i] is not w and near[i].distance(P) < 30
                        and _blocks(near[i])]
            if touching:
                continue        # 他の壁につながっている端点は延長しない
            L = math.dist(p, w.coords[0] if p == cs[-1] else w.coords[-1])
            if L < 300:
                continue        # 扉記号の小さな線・目地は延長しない
            L = math.dist(p, q)
            d = ((p[0] - q[0]) / L, (p[1] - q[1]) / L)
            far = (p[0] + d[0] * max_ext, p[1] + d[1] * max_ext)
            ray = LineString([p, far])
            best = None
            for i in tree.query(ray):
                o = near[i]
                if o is w or o.length < 300:     # 扉記号の小さな線では止めない
                    continue
                x = ray.intersection(o)
                if x.is_empty:
                    continue
                dist = P.distance(x)
                if dist > 30 and (best is None or dist < best):
                    best = dist
            if best is None:
                continue
            exts.append(LineString([p, (p[0] + d[0] * best, p[1] + d[1] * best)]))
    exts += aux
    if not exts:
        return [(poly, [t for _, t in labels])]
    cut = unary_union([e.buffer(wall_half, cap_style=2) for e in exts])
    rest = poly.difference(cut)
    pieces = [g for g in (rest.geoms if rest.geom_type == "MultiPolygon" else [rest]) if g.area > 3e5]
    items = [[g, [t for pt, t in labels if g.contains(pt)]] for g in pieces]
    # 室名のない小片を統合
    changed = True
    while changed:
        changed = False
        for it in sorted(items, key=lambda it: it[0].area):
            if it[1] or _corridor_shape(it[0]):     # 細長い名前のない部分（通路）は独立した室として残す
                continue
            ring = it[0].buffer(wall_half * 2 + 50)
            nb = [o for o in items if o is not it and o[0].intersects(ring)]
            if not nb:
                continue
            cor = [o for o in nb if any(classify_use(t) == "corridor" for t in o[1])]
            tgt = max(cor or nb, key=lambda o: o[0].intersection(ring).area)
            u = unary_union([tgt[0], it[0], ring.intersection(poly).intersection(
                tgt[0].buffer(wall_half * 2 + 50))])
            u = u.buffer(wall_half + 5, join_style=2).buffer(-(wall_half + 5), join_style=2).intersection(poly)
            u = _largest_poly(u)
            if u is None:
                continue
            tgt[0] = u
            items.remove(it)
            changed = True
            break
    return [(g, t) for g, t in items]


def _merge_toilet_anterooms(rooms, gap=280.0, min_share=900.0, max_m2=10.0):
    """便所のブース前・入口の前室が、間仕切り（ライニング・袖壁）で別の小さな領域に分かれた場合に便所へ戻す。

    名前のない10m2未満の領域で、便所と壁1枚（gap以内）を挟んで min_share 以上接するものを、
    最も長く接する便所に統合する。
    """
    toilets = [r for r in rooms if r.use == "toilet"]
    if not toilets:
        return rooms
    out = []
    for r in rooms:
        if r.use == "unknown" and not r.name and r.area_m2 < max_m2:
            best, blen = None, 0.0
            for t in toilets:
                ln = t.poly.boundary.intersection(r.poly.buffer(gap, join_style=2)).length   # 接する長さ
                if ln > blen:
                    best, blen = t, ln
            if best is not None and blen >= min_share:
                g = unary_union([best.poly.buffer(gap / 2 + 10, join_style=2), r.poly.buffer(gap / 2 + 10, join_style=2)])
                g = g.buffer(-(gap / 2 + 10), join_style=2)
                if g.geom_type == "MultiPolygon":
                    g = max(g.geoms, key=lambda x: x.area)
                best.poly = g
                best.merged_names = list(getattr(best, "merged_names", [])) + ["(便所前室)"]
                continue
        out.append(r)
    return out


def _mean_width(g):
    xy = list(g.minimum_rotated_rectangle.exterior.coords)
    e1, e2 = math.dist(xy[0], xy[1]), math.dist(xy[1], xy[2])
    return g.area / max(e1, e2, 1.0)


def _corridor_shape(g, max_w=4000.0, ratio=5.0, min_m2=20.0):
    """幅 max_w 以下で長さが幅の ratio 倍以上の細長い形（通路）か。"""
    if g.area < min_m2 * 1e6:
        return False
    xy = list(g.minimum_rotated_rectangle.exterior.coords)
    e1, e2 = math.dist(xy[0], xy[1]), math.dist(xy[1], xy[2])
    w = g.area / max(e1, e2)          # 平均幅（L字・凸凹があっても過大にならない）
    return w <= max_w and max(e1, e2) >= ratio * w


def _largest_poly(g):
    """任意のジオメトリから最大のポリゴンを取り出す（なければ None）。"""
    if g is None or g.is_empty:
        return None
    if g.geom_type == "Polygon":
        return g
    ps = [p for p in getattr(g, "geoms", []) if p.geom_type in ("Polygon", "MultiPolygon")]
    ps = [q for p in ps for q in (p.geoms if p.geom_type == "MultiPolygon" else [p])]
    return max(ps, key=lambda p: p.area) if ps else None


def _add_enclosed(env, src, wall_half):
    """壁線で閉じた領域が外形の外に残ることがある（外壁の線が1本だけの所でクロージングの形が崩れる）。
    壁で囲まれて外につながらない 1m2 超の領域は建物の内部なので外形に加える。"""
    from shapely.geometry import box as _box
    bb = _box(*src.bounds).buffer(1000)
    free = bb.difference(src)
    enc = [g for g in getattr(free, "geoms", [free])
           if g.area > 1e6 and g.distance(bb.exterior) > 1 and g.intersects(env.buffer(3000)) and not env.contains(g)]
    if not enc:
        return env
    u = unary_union([env] + [g.buffer(wall_half * 2) for g in enc])
    if u.geom_type == "MultiPolygon":
        u = max(u.geoms, key=lambda g: g.area)
    return Polygon(u.exterior)


def rooms_from_polys(plan: Plan, specs) -> Plan:
    """建物条件 room_polys で室を置き換える。外形は室の和（壁厚ぶんの隙間は閉じる）。"""
    rooms = []
    for s in specs:
        g = Polygon([tuple(map(float, q)) for q in s["poly"]]).buffer(0)
        if g.is_empty or g.geom_type != "Polygon":
            raise ValueError(f"room_polys の形が正しくありません: {s.get('name')}")
        rooms.append(Room(id=len(rooms), poly=g, name=s["name"], use=s.get("use") or classify_use(s["name"])))
    for i, a in enumerate(rooms):
        for b in rooms[i + 1:]:
            if a.poly.intersection(b.poly).area > 0.2e6:
                raise ValueError(f"room_polys の室が重なっています: {a.name} / {b.name}")
    out = unary_union([r.poly.buffer(200, join_style=2) for r in rooms])
    if out.geom_type != "Polygon":
        raise ValueError("room_polys の室が離れています（1棟分の室だけを指定してください）")
    plan.outline = Polygon(out.exterior)
    plan.rooms = rooms
    for f in plan.fixtures:
        r = next((r for r in rooms if r.poly.buffer(120).contains(Point(f.x, f.y))), None)
        if r:
            r.fixtures.append(f)
    return plan


def detect_rooms(plan: Plan, wall_half: float = 60.0, gap_close: float = 150.0,
                 min_room_m2: float = 0.5, outline_close: float = 3000.0,
                 default_use: tuple | None = None, door_max: float = 2100.0,
                 split_merged: bool | None = None) -> Plan:
    """壁線から室を抽出する。扉開口は小口/端点の対応で閉じ、窓など外壁の開口は
    建物外形（大きなクロージング）で閉じる。"""
    if not plan.walls:
        raise ValueError("壁線が見つかりません。--wall-layers で壁レイヤを指定してください。")
    if not getattr(plan, "walls_by_layer", False):   # 壁レイヤが明示された図面では独立した間仕切り（冷蔵庫パネル等）も壁
        plan.walls = _drop_islands(plan.walls)
    bridges = _bridge_openings(plan.walls, max_gap=door_max)
    lines = plan.walls + bridges + list(plan.fire_lines)   # 防火区画線も壁として扱う
    wall_u = unary_union([w.buffer(wall_half, cap_style=2) for w in lines])
    walls_c = wall_u.buffer(gap_close, join_style=2).buffer(-gap_close, join_style=2)
    walls_c = unary_union([wall_u, walls_c])
    # 外形: PDFでは外壁が壁以外の色で描かれることがあるため、背景線も含めて外形を求める
    extra = list(plan.raw_lines) + list(getattr(plan, "outline_lines", []))   # 庇・ガラス面の点線も外形に使う
    env_src = wall_u if not extra else unary_union([wall_u] + [l.buffer(wall_half) for l in extra])
    env = env_src.buffer(outline_close, join_style=2).buffer(-outline_close, join_style=2)
    if env.geom_type == "MultiPolygon":
        env = max(env.geoms, key=lambda g: g.area)
    env = Polygon(env.exterior)
    env = _add_enclosed(env, env_src, wall_half)
    # 壁線だけで閉じた外形（庇・軒先の点線を含まない）: これより外の領域は庇下・軒下
    env_w = None
    if extra:
        ew = wall_u.buffer(outline_close, join_style=2).buffer(-outline_close, join_style=2)
        if ew.geom_type == "MultiPolygon":
            ew = max(ew.geoms, key=lambda g: g.area)
        env_w = _add_enclosed(Polygon(ew.exterior), wall_u, wall_half)
    space = env.difference(walls_c)
    polys = list(space.geoms) if space.geom_type == "MultiPolygon" else [space]
    rooms = []
    for p in polys:
        if p.area / 1e6 < min_room_m2:
            continue
        # 極端に細長いもの（壁の間の隙間）は除外
        if p.area / (p.length / 2) < 400:
            continue
        rooms.append(Room(id=len(rooms), poly=p))

    # 建物外形
    plan.outline = unary_union([walls_c] + [r.poly for r in rooms]).buffer(1).buffer(-1)
    if plan.outline.geom_type == "MultiPolygon":
        plan.outline = max(plan.outline.geoms, key=lambda g: g.area)
    plan.outline = type(plan.outline)(plan.outline.exterior)  # 中庭等の穴は無視

    # 室名: 室内の文字のうち用途判定できたものを優先
    # 同じ文字が3回以上ある場合は売場の部門表示・什器の記号（例: 精肉, 惣菜, 特）とみなし室名にしない
    # （PS・便所・階段など、複数あって当然の室は除く）
    cnt = Counter(_norm_label(tx.text) for tx in plan.texts)
    signs = {k for k, n in cnt.items() if n >= 3 and classify_use(k) not in REPEATABLE_USES}
    # 壁の欠落で複数の室（例: 通路と冷蔵庫）がつながった領域を、途中で終わる壁の延長で分割する
    if split_merged is None:
        split_merged = default_use is None      # CAD図面（室名文字が信頼できる）では分割する
    if split_merged:
        labs = [(Point(tx.x, tx.y), tx.text) for tx in plan.texts
                if _is_name(tx.text) and _norm_label(tx.text) not in signs and classify_use(tx.text) != "unknown"]
        out = []
        for r in rooms:
            inl = [(pt, t) for pt, t in labs if r.poly.contains(pt)]
            nl = len({t for _, t in inl})
            if r.area_m2 >= 50 and (nl >= 2 or (nl == 1 and r.area_m2 <= 500 and r.poly.area < 0.8 * r.poly.convex_hull.area)):
                for g, _ in _split_region(r.poly, lines, inl, wall_half,
                                            aux=getattr(plan, "aux_walls", [])):
                    out.append(Room(id=0, poly=g))
            else:
                out.append(r)
        rooms = out
    for r in rooms:
        inside = [tx.text for tx in plan.texts if r.poly.contains(Point(tx.x, tx.y))
                  and _norm_label(tx.text) not in signs]
        # 用途の分かる室名が複数ある場合は、室の中心に近いものを優先（端の小部屋の室名が紛れ込むことがある）
        cpt = r.poly.representative_point()
        inside_xy = sorted([tx for tx in plan.texts if r.poly.contains(Point(tx.x, tx.y))
                            and _norm_label(tx.text) not in signs],
                           key=lambda tx: (not getattr(tx, "hint", False), (tx.x - cpt.x) ** 2 + (tx.y - cpt.y) ** 2))
        known = [(tx.text, classify_use(tx.text)) for tx in inside_xy
                 if classify_use(tx.text) != "unknown" and not _is_panel_label(tx.text) and not _is_note(tx.text)]
        # 「PS仮配置」等の注記: シャフト類の名前は小さい室（≦20m2）にだけ付ける
        known = [(t, u) for t, u in known if not (u in ("ps", "ds", "eps") and r.area_m2 > 20)]
        inside = [t for t in inside if not (classify_use(t) in ("ps", "ds", "eps") and r.area_m2 > 20)]
        for t in inside:   # 天井高の記入（例: "CH=2,700" "CH2700"）
            m = re.search(r"CH\s*[=＝:]?\s*([\d,]{3,6})", t.upper())
            if m:
                r.ceiling_h = float(m.group(1).replace(",", "")) / 1000
        names_in = {t for t in inside if _is_name(t)}
        if default_use and r.area_m2 >= 500 and len(names_in) >= 3:
            # 壁の欠落で複数の室がつながった領域: 建物の主用途とし、含まれる室名を記録
            r.name, r.use = default_use
            r.merged_names = sorted(names_in)
            continue
        if known:
            r.name, r.use = known[0]
            # 「男子」「女子」が室名と別の文字で書かれた便所（宮田 A-12: 男子／トイレ）: 男女を室名に付ける
            #   室名の文字から 1.5m 以内の「男子」「女子」だけを使う（隣の便房の境に書かれた「女子」を拾わない）
            if r.use == "toilet" and not re.search(r"[男女]", r.name):
                t0 = next((tx for tx in inside_xy if tx.text == r.name), None)
                sx = None
                if t0 is not None:
                    sx = next((_norm_label(tx.text) for tx in plan.texts
                               if re.fullmatch(r"(男|女)(子|性)?(用)?", _norm_label(tx.text))
                               and math.hypot(tx.x - t0.x, tx.y - t0.y) <= 1500), None)
                if sx:
                    r.name = sx + r.name
        else:
            names = [t for t in inside if _is_name(t)]
            r.name = names[0] if names else ""
    rooms = _merge_islands(rooms, wall_half)
    rooms = _merge_toilet_anterooms(rooms)
    # 飲食店の調理室（ガス・フードあり）: 「調理室」で室内に「フード」の記載があれば火気使用室（厨房）とする。
    # TRIAL の作業室（電気・フードなし）は従来どおり作業室（グロッサリア館 A-10-2: 洋食・ベーカリー・ジェラート調理室に SUSフード）
    import unicodedata as _ud
    for r in rooms:
        r.hood_count = sum(1 for tx in plan.texts if _ud.normalize("NFKC", tx.text).strip() in ("フード", "排気フード")
                           and r.poly.contains(Point(tx.x, tx.y)))
        if r.use == "workroom" and "調理" in (r.name or "") and r.hood_count:
            r.use = "kitchen"
    # プレファブ冷蔵庫・冷凍庫の内部の区切り（棚・パネル割り）: 名前のない小さな領域で冷蔵庫に接するものは冷蔵庫の一部
    changed = True
    while changed:          # 区切りが連なる場合があるので、冷蔵庫から順に広げる
        changed = False
        colds = [r for r in rooms if r.use == "cold"]
        for r in rooms:
            if r.use == "unknown" and not r.name and r.area_m2 < 6 and colds:
                near = max(colds, key=lambda c: c.poly.boundary.intersection(r.poly.buffer(300, join_style=2)).length)
                if near.poly.boundary.intersection(r.poly.buffer(300, join_style=2)).length >= 600:
                    r.name, r.use = near.name, "cold"
                    changed = True
    # 外壁の外側（庇・軒の点線の内側）で室名のない領域は「庇下」: 外気に開放され床面積に算入しない部分
    if env_w is not None:
        for r in rooms:
            q = r.poly.representative_point()
            if not r.name and r.use == "unknown" and not env_w.buffer(-100).contains(q):
                r.name, r.use = "庇下", "eave"
    # 幅1.2m未満の細長い名前のない領域は人が使う室ではない:
    #   外周に接する → 外壁の外側（庇・軒下・室外機置場等の帯）、内部 → フカシ壁・二重壁の間の空間
    #   （条例の補助通路でも1.2m以上のため、通路とはみなさない）
    ol = getattr(plan, "outline", None)
    for r in rooms:
        if r.use == "unknown" and not r.name and _mean_width(r.poly) < 1200 and r.area_m2 >= 3:
            if ol is not None and r.poly.buffer(300).intersects(ol.exterior):
                r.name, r.use = "外壁外側の帯（庇下等）", "eave"
            else:
                r.name, r.use = "壁内空間", "void"
    # 名前のない大きな室は建物の主用途（例: 物販店舗なら売場）とみなす
    for r in rooms:
        if r.use == "unknown" and _corridor_shape(r.poly):
            r.name, r.use = "通路", "corridor"     # 細長い名前のない室（幅4m以下・長さが幅の5倍以上）
        elif default_use and r.use == "unknown" and not r.name and r.area_m2 >= 100:
            r.name, r.use = default_use
    # 結合・縮小の結果が面のない図形（GeometryCollection 等）になった室は、最大の面だけ残す（鳥取大杙）
    keep = []
    for r in rooms:
        if r.poly.geom_type != "Polygon":
            polys = [g for g in getattr(r.poly, "geoms", []) if g.geom_type == "Polygon" and g.area > 0]
            polys += [p_ for g in getattr(r.poly, "geoms", []) if g.geom_type == "MultiPolygon" for p_ in g.geoms]
            if not polys:
                continue
            r.poly = max(polys, key=lambda g: g.area)
        keep.append(r)
    rooms = keep
    # 室名の補足（建物条件 label_hints）は最後に必ず当てる: 壁の欠落で結合した室や什器名（例: 売場の「惣菜」）より優先（GR大野城）
    for r in rooms:
        hs = [tx for tx in plan.texts if getattr(tx, "hint", False) and r.poly.contains(Point(tx.x, tx.y))]
        if hs and classify_use(hs[0].text) != "unknown":
            r.name, r.use = hs[0].text, classify_use(hs[0].text)
    for i, r in enumerate(rooms):
        r.id = i
    # 器具
    for f in plan.fixtures:
        pt = Point(f.x, f.y)
        for r in rooms:
            if r.poly.buffer(wall_half * 2).contains(pt):
                r.fixtures.append(f)
                break
    plan.rooms = rooms
    return plan
