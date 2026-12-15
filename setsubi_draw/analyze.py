"""平面図の解析: 壁線 → 室ポリゴン、室名 → 用途、器具 → 室への割当て。"""
from __future__ import annotations
import re
from collections import Counter

from shapely.geometry import Point, Polygon, LineString
from shapely.ops import unary_union

from .model import Plan, Room
from . import rules


def classify_use(name: str) -> str:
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


def _is_name(t: str) -> bool:
    """室名になり得る文字列か（寸法値・記号・英数字の羅列を除く）"""
    return bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", t)) and len(t) <= 15


REPEATABLE_USES = {"ps", "ds", "eps", "toilet", "stair", "storage"}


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
            if r.use != "unknown" or (r.name and r.area_m2 < 50):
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


def detect_rooms(plan: Plan, wall_half: float = 60.0, gap_close: float = 150.0,
                 min_room_m2: float = 0.5, outline_close: float = 3000.0,
                 default_use: tuple | None = None, door_max: float = 2100.0) -> Plan:
    """壁線から室を抽出する。扉開口は小口/端点の対応で閉じ、窓など外壁の開口は
    建物外形（大きなクロージング）で閉じる。"""
    if not plan.walls:
        raise ValueError("壁線が見つかりません。--wall-layers で壁レイヤを指定してください。")
    plan.walls = _drop_islands(plan.walls)
    bridges = _bridge_openings(plan.walls, max_gap=door_max)
    lines = plan.walls + bridges + list(plan.fire_lines)   # 防火区画線も壁として扱う
    wall_u = unary_union([w.buffer(wall_half, cap_style=2) for w in lines])
    walls_c = wall_u.buffer(gap_close, join_style=2).buffer(-gap_close, join_style=2)
    walls_c = unary_union([wall_u, walls_c])
    # 外形: PDFでは外壁が壁以外の色で描かれることがあるため、背景線も含めて外形を求める
    env_src = wall_u if not plan.raw_lines else unary_union(
        [wall_u] + [l.buffer(wall_half) for l in plan.raw_lines])
    env = env_src.buffer(outline_close, join_style=2).buffer(-outline_close, join_style=2)
    if env.geom_type == "MultiPolygon":
        env = max(env.geoms, key=lambda g: g.area)
    env = Polygon(env.exterior)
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
    for r in rooms:
        inside = [tx.text for tx in plan.texts if r.poly.contains(Point(tx.x, tx.y))
                  and _norm_label(tx.text) not in signs]
        known = [(t, classify_use(t)) for t in inside if classify_use(t) != "unknown"]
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
        else:
            names = [t for t in inside if _is_name(t)]
            r.name = names[0] if names else ""
    rooms = _merge_islands(rooms, wall_half)
    # 名前のない大きな室は建物の主用途（例: 物販店舗なら売場）とみなす
    if default_use:
        for r in rooms:
            if r.use == "unknown" and not r.name and r.area_m2 >= 100:
                r.name, r.use = default_use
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
