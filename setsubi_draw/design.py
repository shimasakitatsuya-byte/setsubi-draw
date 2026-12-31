"""室ごとの設計値算定（法規・基準）と末端機器の配置。"""
from __future__ import annotations
import math
from . import owner_std, store_air
import re
from dataclasses import dataclass, field

from shapely.geometry import Point
from shapely.ops import nearest_points, unary_union

from .model import Plan, Room, Terminal
from . import rules

MOP_ROOM_NEAR = 5000      # 客用トイレ男子からこの距離 [mm] 以内の掃除用具庫に掃除流しが描かれていれば、男子便所には足さない


@dataclass
class Options:
    building: str = "fireproof"       # 耐火建築物: fireproof / other
    sprinkler: bool = True            # スプリンクラー設置対象か（消防法施行令12条の判定は設計者）
    vent_n3: bool = False             # 法28条3項の特殊建築物＝劇場・集会場等（令20条の2 N≦3）
    shop_n: float = rules.SHOP_N_DEFAULT      # 物販の売場の1人あたり面積 [m2/人]
    shop_window_vent: bool = False    # 売場に換気上有効な開口（床面積の1/20以上）がある
    sushi_hood_m3h: float = 0.0       # 寿司作業室のフード排気（図面にある店だけ）
    sp_radius: float = 0.0            # 1のヘッドまでの水平距離 [m]（rules.sp_distance。0=標準型の値）
    kitchen_kw: float = 20.0          # 厨房の火気使用器具 燃料消費量 [kW]
    hood_coef: int = rules.FIRE_ROOM_COEF
    ceiling_h: float = 2.7            # 天井高 [m]
    shop_ceiling_h: float = 0.0       # 売場の平均天井高 [m]（仕上表にない場合。A-07 平均天井高算定表など）
    hot_water: bool = True            # 中央式給湯を作図するか
    drain_for_ac: bool = True         # 空調ドレン管を作図するか
    hydrant: bool = False             # 屋内消火栓を作図するか
    hydrant_type: str = "1"           # 1号 / 2号
    smoke: bool = False               # 機械排煙を作図するか
    ventilation: bool = True
    air_conditioning: bool = True
    sp_scope: tuple | None = None     # 条例等でSPヘッドを設ける室用途を限定する場合（None=全域）
    sp_aux: bool = False              # ヘッドを設けない部分に補助散水栓を設ける
    sp_loading: bool = True           # 荷受けステージ・トラックヤードにSPヘッドを設ける（屋内的用途）
    cold_region: bool = False         # 寒冷地（プレファブ冷蔵庫にもSP）
    owner: str = ""                   # 施主標準（"trial"。owner_std.py）
    kitchen_fuel: str = "gas"         # gas / electric
    ac_assumed: bool = False          # ac_units は図面の記載でなく仮の位置（建物条件 ac_units_note）
    vent_units: list = field(default_factory=list)   # 図面の換気扇（建物条件 vent_units）
    ac_units: list = field(default_factory=list)     # 図面の空調機（建物条件 ac_units）
    aux_points: list = field(default_factory=list)   # 図面の補助散水栓
    sp_exclude: tuple = ()             # 図面で「スプリンクラー設置なし」の室
    sp_exclude_basis: str = ""
    sp_points: list = field(default_factory=list)    # 図面のスプリンクラーのヘッド（建物条件 sp_points。sp_points_fixed のときだけ）
    sp_drawn_pitch: float = 0.0                      # 図面のヘッドのふつうの間隔 [mm]（参考の sp_points から。0=不明）
    store_inlets: bool = False        # 作業室・惣菜の外気を倉庫の給気口から取る（建物条件 store_inlets）
    store_transfer: bool = True       # 倉庫（100m2以上）の換気扇・送風機を置く（TRIAL標準。おいらせの答えにはない）
    law: bool = False                 # 法令順守版（建物条件 drawing_mode。modes.py）
    warm: bool = False                # TRIAL の温暖地の大きい店（owner_std.is_warm_large）
    cold_six: bool = False            # 上のうち、売場の排気扇を2台にまとめない店（owner_std.is_cold_six_fans）
    design_date: str = ""             # 意匠図のいちばん新しい日付（建物条件 design_date）
    cold_early: bool = False          # TRIAL の寒冷地の大きい店で、意匠図が2019年まで（owner_std.is_cold_early）
    cold_large: bool = False          # TRIAL の寒冷地の大きい店
    kyushu: bool = False              # TRIAL の九州の大きい店（owner_std.is_kyushu）
    hyogo: bool = False               # TRIAL の兵庫県の大きい店（owner_std.is_hyogo）
    kinki: bool = False               # TRIAL の近畿の大きい店（owner_std.is_kinki）
    chugoku: bool = False             # TRIAL の中国地方の大きい店（owner_std.is_chugoku）
    tokai: bool = False               # TRIAL の愛知・三重（古い店は岐阜も）の大きい店（owner_std.is_tokai）
    small: int = 0                    # TRIAL の小型店（延べ 3,000m2 未満）の値の組（owner_std.small_tier）。0 = 小型店でない
    store_rules: bool = True          # 物販店舗（TRIAL等）の売場の実績値を使う（売場に換気扇なし・25kWツイン）

    @classmethod
    def from_conditions(cls, c, judg):
        b = "fireproof" if c.structure == "fireproof" else "other"
        return cls(building=b, sprinkler=judg["SP"].required, vent_n3=c.vent_n3,
                   shop_n=c.shop_area_per_person, shop_window_vent=c.shop_window_vent, sushi_hood_m3h=c.sushi_hood_m3h, sp_radius=rules.sp_distance(c.structure, c.hs_sprinkler, c.sp_radius),
                   kitchen_kw=c.kitchen_kw, hood_coef=c.hood_coef, ceiling_h=c.ceiling_h,
                   shop_ceiling_h=getattr(c, "shop_ceiling_h", 0.0),
                   hot_water=judg["HW"].required and getattr(c, "hot_water", "auto") != "local", hydrant=judg["FH"].required, smoke=judg["SE"].required,
                   ventilation=judg["VENT"].required, air_conditioning=judg["AC"].required,
                   sp_scope=_sp_rule(c, "scope_uses"), sp_aux=bool(_sp_rule(c, "aux_hydrant")),
                   sp_loading=getattr(c, "sp_loading", True), cold_region=getattr(c, "cold_region", False),
                   owner=(getattr(c, "owner_standard", "") or "").lower(),
                   kitchen_fuel=(getattr(c, "kitchen_fuel", "gas") or "gas").lower(),
                   vent_units=list(getattr(c, "vent_units", None) or []), ac_units=list(getattr(c, "ac_units", None) or []), ac_assumed=bool(getattr(c, "ac_units_note", "")),
                   aux_points=list(getattr(c, "aux_points", None) or []),
                   sp_exclude=tuple(getattr(c, "sp_exclude", None) or ()), sp_exclude_basis=getattr(c, "sp_exclude_basis", ""),
                   sp_points=[tuple(p[:2]) for p in getattr(c, "sp_points", None) or []] if getattr(c, "sp_points_fixed", False) else [],
                   sp_drawn_pitch=_drawn_pitch(getattr(c, "sp_points", None) or []),
                   law=getattr(c, "drawing_mode", "") == "law",
                   warm=owner_std.is_warm_large(c), kinki=owner_std.is_kinki(c), hyogo=owner_std.is_hyogo(c), chugoku=owner_std.is_chugoku(c), tokai=owner_std.is_tokai(c), kyushu=owner_std.is_kyushu(c), cold_early=owner_std.is_cold_early(c), design_date=str(getattr(c, "design_date", "") or ""), cold_six=owner_std.is_cold_six_fans(c), cold_large=owner_std.is_cold_large(c),
                   small=owner_std.small_tier(c.total_area) if owner_std.is_trial(c) else 0,
                   store_transfer=c.store_transfer if getattr(c, "store_transfer", None) is not None else
                   not ((getattr(c, "cold_region", False) or (owner_std.is_trial(c) and owner_std.is_small(c.total_area))) and any(v.get("wall") for v in getattr(c, "vent_units", None) or [])),
                   store_inlets=bool(getattr(c, "store_inlets", None)),
                   store_rules=(getattr(c, "owner_standard", "") or "").lower() == "trial" or c.fire_use == "4")


def _sp_rule(c, key):
    """local_rules のSP行から設置範囲などの付帯条件を取り出す。"""
    for r in c.local_rules:
        if r.get("key") == "SP" and r.get(key):
            v = r[key]
            if isinstance(v, str):
                v = tuple(x.strip() for x in re.split(r"[,、\s]+", v) if x.strip())
            v = tuple(v) if isinstance(v, (list, tuple)) else v
            if key == "scope_uses" and isinstance(v, tuple) and "shop" not in v \
                    and re.search(r"売場[^。]*(スプリンクラ|ＳＰ|SP)", r.get("basis", "")):
                # 根拠に「売場内天井設備の優先は①スプリンクラー」等とあれば売場もヘッドの設置範囲（草津矢橋の答え合わせ:
                # 売場を外したため 139 個 ⇔ 竣工図 約490 個。売場・通路を加えて 480 個）★
                v = v + tuple(u for u in ("shop", "corridor") if u not in v)
            return v
    return None


@dataclass
class RoomDesign:
    room: Room
    vent_req_m3h: float = 0.0
    vent_basis: str = ""
    persons: float = 0.0              # 換気の計算に使った在室人数 A/N
    exhaust_m3h: float = 0.0
    exhaust_basis: str = ""
    cooling_kw: float = 0.0
    indoor_units: list = field(default_factory=list)
    ac_kind: str = ""                 # 室内機の形（壁掛・スポット。空なら天井カセット）
    sp_heads: int = 0
    shop_fans: int = 0                # 売場の壁付給気ファンの台数（ダクトなし）
    shop_fan_m3h: float = 0.0
    pass_m3h: float = 0.0             # 売場・通路からのパスで補う風量（TRIAL標準）
    transfer: tuple | None = None     # 売場から送風機で送る (台数, 1台の風量)（倉庫。TRIAL標準）
    smoke_m3min: float = 0.0
    warnings: list = field(default_factory=list)


def _grid_points(room: Room, n: int, inset: float = 0.0):
    """室内に n 点を格子状に配置する（矩形近似）。"""
    minx, miny, maxx, maxy = room.poly.bounds
    w, h = maxx - minx, maxy - miny
    cols = max(1, round(math.sqrt(n * w / max(h, 1))))
    rows = math.ceil(n / cols)
    pts = []
    for i in range(rows):
        for j in range(cols):
            if len(pts) >= n:
                break
            x = minx + w * (j + 0.5) / cols
            y = miny + h * (i + 0.5) / rows
            p = Point(x, y)
            if not room.poly.buffer(-inset).contains(p):
                p = room.poly.representative_point()
            pts.append((p.x, p.y))
    return pts


def _sprinkler_points(room: Room, r_mm: float):
    """正方形配置（間隔 r√2）で並べ、未警戒部分が残れば追加する。"""
    s = r_mm * math.sqrt(2) * 0.98
    minx, miny, maxx, maxy = room.poly.bounds
    nx = max(1, math.ceil((maxx - minx) / s))
    ny = max(1, math.ceil((maxy - miny) / s))
    dx, dy = (maxx - minx) / nx, (maxy - miny) / ny
    pts = []
    for i in range(nx):
        for j in range(ny):
            p = Point(minx + dx * (i + .5), miny + dy * (j + .5))
            if room.poly.buffer(r_mm * 0.3).contains(p):
                if not room.poly.contains(p):          # L字形の室: 角の外へ出た点は室の中（壁から0.5m）へ寄せる（東水巻 倉庫）
                    q = room.poly.buffer(-500)
                    if q.is_empty:
                        q = room.poly
                    p = nearest_points(q, p)[0]
                    if any(math.dist((p.x, p.y), o) < 500 for o in pts):
                        continue
                pts.append((p.x, p.y))
    return _fill_sp(room, r_mm, pts)


def _fill_sp(room, r_mm, pts):
    """未警戒部分が残れば、その中心にヘッドを追加する。"""
    for _ in range(80):
        cover = unary_union([Point(p).buffer(r_mm, 32) for p in pts]) if pts else Point(0, 0).buffer(0)
        # 幅 0.4m 未満の細い残り（壁厚・室の輪郭のずれ）は警戒の対象外（壁の線上にヘッドを置かない。伊達保原の答え合わせ）
        rest = room.poly.difference(cover).buffer(-200).buffer(200)
        if rest.is_empty or rest.area < 1e4:   # 0.01m2未満は誤差
            break
        g = max(rest.geoms, key=lambda g: g.area) if hasattr(rest, "geoms") else rest
        c = g.representative_point()
        pts.append((c.x, c.y))
    # 壁際に残る細い帯も、0.3m2 以上なら警戒する（ヘッドは壁から 0.5m 離す。上熊本 倉庫の外壁際）
    inner = room.poly.buffer(-500)
    for _ in range(20):
        rest = room.poly.difference(unary_union([Point(p).buffer(r_mm, 32) for p in pts]))
        g = max(getattr(rest, "geoms", [rest]), key=lambda g: g.area)
        if g.area < 3e5 or inner.is_empty:
            break
        c = g.centroid
        q = c if inner.contains(c) else nearest_points(inner, c)[0]
        if any(math.dist((q.x, q.y), p) < 500 for p in pts):
            break
        pts.append((q.x, q.y))
    return pts


def _axis_pos(lines, lo, hi, smax):
    """通り芯の間を必要な数で等分し、その区画の中央に並べる（端の通り芯の外は隣の間隔で延長）。"""
    pos = []
    for a, b in zip(lines[:-1], lines[1:]):
        n = max(1, math.ceil((b - a) / smax - 1e-6))
        s = (b - a) / n
        pos += [a + s * (k + 0.5) for k in range(n)]
    if len(lines) >= 2:
        s0 = (lines[1] - lines[0]) / max(1, math.ceil((lines[1] - lines[0]) / smax - 1e-6))
        s1 = (lines[-1] - lines[-2]) / max(1, math.ceil((lines[-1] - lines[-2]) / smax - 1e-6))
        p = lines[0] - s0 / 2
        while p > lo:
            pos.insert(0, p); p -= s0
        p = lines[-1] + s1 / 2
        while p < hi:
            pos.append(p); p += s1
    return [p for p in pos if lo - smax / 2 <= p <= hi + smax / 2]


def _sp_column_grid(room: Room, r_mm: float, grid, pair=False, pitch=None, warm=False):
    """柱（通り芯）に合わせたSP配置: スパンを等分して梁（通り芯上）を避けた区画の中央に置く。
    列間隔 sx・行間隔 sy は長方形配置で sx²+sy² ≦ (2r)²（対角の中心から各ヘッドまで r 以内）。
    スパンの割り方を走査してヘッド数が最も少ないものを選ぶ
    （北見: 柱割5.4m → 2.7m×2.7m、岩出: 7.5m/15m → 3.75m×3.6m 前後）。
    pair: 片方の向きで、2スパンをまとめて等分する割り方も試す（7.5m×2 を5等分 = 3.0m。桂川土居・嬉野の設備図）。
    まとめたスパンの中の通り芯の上に来る列があるが、もう片方の向きは1スパンごとに割るので、柱には当たらない。
    warm: 温暖地の大きい店。通り芯が5.4m間隔の店も、2スパン（10.8m）を3等分する割り方を試す（養父・岐南八剣の設備図）。
    pitch: 列と行の間隔の上限 [mm]（月寒の設備図）。"""
    if not grid or not grid[0] or not grid[1]:
        return None
    D = 2 * r_mm
    minx, miny, maxx, maxy = room.poly.bounds
    area = room.poly.buffer(r_mm * 0.3)

    def cands(lines):
        sp = {round(b - a) for a, b in zip(lines[:-1], lines[1:]) if b - a > 500}
        return sorted({v / n for v in sp for n in range(1, 8) if D * 0.45 <= v / n < D and (not pitch or v / n <= pitch)}, reverse=True)

    def maxgap(pos):
        return max((b - a for a, b in zip(pos[:-1], pos[1:])), default=0.0)

    near = [rules.SP_PAIR_SPAN] + ([rules.SP_PAIR_SPAN_WARM] if warm else [])

    def layouts(lines):
        """通り芯の並びと、2スパンずつまとめた並び（始まりを1スパンずらした物も）。"""
        yield lines
        spans = sorted(b - a for a, b in zip(lines[:-1], lines[1:]))
        if pair and len(lines) >= 4 and any(a <= spans[len(spans) // 2] <= b for a, b in near):
            for i in (0, 1):
                yield sorted({lines[0], *lines[i::2], lines[-1]})

    best = None
    for first, lines in ((f, ln) for f in (0, 1) for ln in layouts(grid[f])):
        for c in cands(lines):
            p1 = _axis_pos(lines, (minx, miny)[first], (maxx, maxy)[first], c + 1)
            g1 = maxgap(p1)
            if g1 >= D:
                continue
            p2 = _axis_pos(grid[1 - first], (minx, miny)[1 - first], (maxx, maxy)[1 - first],
                           min(math.sqrt(D ** 2 - g1 ** 2) - 1, pitch or 1e9))
            if maxgap(p2) ** 2 + g1 ** 2 > D ** 2 + 1:
                continue
            xs, ys = (p1, p2) if first == 0 else (p2, p1)
            pts = [(x, y) for x in xs for y in ys if area.contains(Point(x, y))]
            if warm and lines is not grid[first] and not all(room.poly.distance(Point(p)) < 1 for p in pts):
                continue                     # 防火シャッターの線をはさんだ隣の売場の側へ出る割り方は使わない（養父: 流水検知装置の系統が分けられない）
            if pts and (best is None or len(pts) < len(best[0])):
                best = (pts, xs, ys, lines is not grid[first])
    if best is None:
        return None
    room._sp_grid, room._sp_pair = (best[1], best[2]), best[3]
    return best[0]


def _drawn_pitch(points) -> float:
    """意匠図に描かれたヘッドのふつうの間隔 [mm]: 近い4個までの距離の平均の、中央値。50個より少なければ 0。"""
    P = [tuple(p[:2]) for p in points]
    if len(P) < 50:
        return 0.0
    near = sorted(sum(sorted(math.dist(p, q) for j, q in enumerate(P) if j != i)[:4]) / 4 for i, p in enumerate(P))
    return near[len(near) // 2]


def _wide_pitch(grid, r_mm, drawn=0.0):
    """柱の間隔が広い（約10m）2.6m型の店の、ヘッドの間隔の上限 [mm]。ほかの店は None。
    意匠図のヘッドがそれより広い間隔で描かれている店（新唐津: 柱10.8m に3列、3.64m）は、図面の割り方を優先して上限を設けない（1店だけの根拠の決まりのため）。"""
    if drawn > rules.SP_WIDE_PITCH * 1.1:
        return None
    if r_mm >= rules.SP_PAIR_MAX_R * 1000 or not grid or not grid[0] or not grid[1]:
        return None
    med = max(sorted(b - a for a, b in zip(g[:-1], g[1:]))[(len(g) - 1) // 2] for g in grid if len(g) > 1)
    return rules.SP_WIDE_PITCH if rules.SP_WIDE_SPAN[0] <= med <= rules.SP_WIDE_SPAN[1] else None


def _sp_rect(room: Room, r_mm: float, pitch: float):
    """売場: 短辺方向を pitch 以下で等分、長辺方向は対角の半分が r 以内になる最大間隔で等分した長方形配置。
    TRIAL の設計図（鳥取大杙 機械-09: 2.8m × 4.1〜4.4m、伊達保原 機械-08: 2.8m × 3.6〜4.0m）。
    柱の通り芯には合わせない（梁の下を避ける必要がない高さ: 売場は天井なしで梁下にヘッド）。"""
    D = 2 * r_mm
    minx, miny, maxx, maxy = room.poly.bounds
    W, H = maxx - minx, maxy - miny
    short_x = W <= H
    Ls, Ll = (W, H) if short_x else (H, W)
    ns = max(1, math.ceil(Ls / pitch - 1e-6)); ps = Ls / ns
    pl_max = math.sqrt(max(D ** 2 - ps ** 2, 1.0)) - 1
    nl = max(1, math.ceil(Ll / pl_max - 1e-6)); pl = Ll / nl
    a_s = [(k + 0.5) * ps for k in range(ns)]; a_l = [(k + 0.5) * pl for k in range(nl)]
    xs = [minx + v for v in (a_s if short_x else a_l)]
    ys = [miny + v for v in (a_l if short_x else a_s)]
    area = room.poly.buffer(r_mm * 0.3)
    pts = _snap_inside(room, [(x, y) for x in xs for y in ys if area.contains(Point(x, y))])
    room._sp_grid = (xs, ys)
    return pts or None


def _snap_inside(room, pts, margin=300.0):
    """格子の外周で室の外（斜めの外壁の外など）に出たヘッドを、室内の壁から margin の位置へ寄せる
    （宮田 試行1: 斜めの外壁の外 0.2m にヘッドが出て、配管がつながらなかった）。"""

    inner = room.poly.buffer(-margin)
    if inner.is_empty:
        return pts
    out = []
    for x, y in pts:
        p = Point(x, y)
        if not inner.contains(p):
            q = nearest_points(inner, p)[0]
            x, y = q.x, q.y
        if all(math.hypot(x - a, y - b) > 600 for a, b in out):   # 寄せて重なったものは1個にする
            out.append((x, y))
    return out


def _sp_gondola(room: Room, r_mm: float, glines):
    """売場のSP: ゴンドラ（陳列棚）の上を避け、通路にヘッドが並ぶ長方形配置を探す。
    列間隔 sx・行間隔 sy は sx²+sy² ≦ (2r)²（利府・吉岡の設計図: 3.5〜4.1m × 3.2m）。
    間隔・向き・原点のずれを走査し、ゴンドラ上に来るヘッドが最も少ない配置を選ぶ。読めない場合は None。"""
    import numpy as np
    import shapely
    from shapely.ops import polygonize
    inner = [g for g in glines if g.intersects(room.poly)]
    if len(inner) < 20:
        return None
    bodies = [q for q in polygonize(unary_union(inner)) if 0.2e6 <= q.area <= 60e6]
    if not bodies:
        return None
    body = unary_union(bodies).buffer(150)
    shapely.prepare(body)
    area = room.poly.buffer(r_mm * 0.3)
    shapely.prepare(area)
    minx, miny, maxx, maxy = room.poly.bounds
    best = None
    D = 2 * r_mm * 0.97
    for sx in np.arange(3000.0, min(rules.SP_AISLE_MAX * 1000, D * 0.85) + 1, 200.0):
        sy = math.sqrt(D ** 2 - sx ** 2)
        for (ax, ay) in ((sx, sy), (sy, sx)):
            for ox in np.arange(0, ax, 300.0):
                for oy in np.arange(0, ay, 300.0):
                    xs = np.arange(minx - ax + ox, maxx + ax, ax)
                    ys = np.arange(miny - ay + oy, maxy + ay, ay)
                    X, Y = np.meshgrid(xs, ys)
                    X, Y = X.ravel(), Y.ravel()
                    m = shapely.contains_xy(area, X, Y)
                    X, Y = X[m], Y[m]
                    on = int(shapely.contains_xy(body, X, Y).sum())
                    sc = on * 1.0 + len(X) * 0.35
                    if best is None or sc < best[0]:
                        best = (sc, X.copy(), Y.copy(), on, ax, ay)
    if best is None:
        return None
    _, X, Y, on, ax, ay = best
    room._sp_grid = (ax, ay, on)
    return _snap_inside(room, list(zip(X.tolist(), Y.tolist())))


def design_rooms(plan: Plan, opt: Options):
    designs: list[RoomDesign] = []
    terms: dict[str, list[Terminal]] = {k: [] for k in rules.SYSTEMS}
    h = opt.ceiling_h
    rooms_use = {r.name: r.use for r in plan.rooms}
    sp_drawn = _assign_sp(plan, opt.sp_points)
    for room in plan.rooms:
        d = RoomDesign(room)
        A = room.area_m2
        u = room.use
        h = room.ceiling_h or (opt.shop_ceiling_h if u == "shop" and opt.shop_ceiling_h else opt.ceiling_h)
        if u == "unknown":
            d.warnings.append("室名が判定できません（室名文字を確認）。設備は配置していません。")
        if room.merged_names:
            d.warnings.append("壁線が途切れて複数の室がつながっています（" + "・".join(room.merged_names[:8]) +
                              "）。建物の主用途として扱いました。DXFで壁レイヤを分けると個別に判定できます。")

        # ---- 換気（居室）
        if u in rules.HABITABLE:
            N = rules.OCCUPANT_AREA_N.get(u, 10.0)
            sales = u == "shop" and not any(k in (room.name or "") for k in rules.SHOP_SEAT_NAMES)
            if sales:
                N = opt.shop_n
            N = min(N, 3.0 if opt.vent_n3 else 10.0)
            d.persons = A / N
            v1 = rules.VENT_LAW_PER_PERSON * A / N
            v3 = rules.VENT_PER_PERSON * A / N
            n = rules.SICKHOUSE_N.get(u, rules.SICKHOUSE_N_DEFAULT)
            v2 = n * A * h
            d.vent_req_m3h = math.ceil(max(v1, v2, v3) / 10) * 10
            d.vent_basis = (f"厚労省の指標 1人毎時30m3: 30×{A:.1f}/{N:g}={v3:.0f} / 令20条の2: 20×{A:.1f}/{N:g}={v1:.0f} / 令20条の8: {n}×{A:.1f}×{h}={v2:.0f}"
                            f" → {d.vent_req_m3h:.0f} m3/h")
            if sales and not opt.vent_n3:
                d.vent_basis += f"（売場は {N:g}m2/人で計算。ほかの面積での風量は 2-2 の表）"
        if getattr(room, "hood_spec", None):
            # 厨房図のフード寸法（建物条件 hoods）: 面速 0.3m/s × 開口面積で排気量を決める（GR大野城 マルゼン図 SUSフード GF付）
            hs = room.hood_spec
            area = sum(h["w"] * h["d"] for h in hs) / 1e6
            v = max(d.vent_req_m3h, area * rules.HOOD_FACE_V * 3600)
            d.exhaust_m3h = math.ceil(v / 10) * 10
            d.exhaust_basis = (f"フード {len(hs)} 台（" + "・".join(f"W{h['w']:.0f}×D{h['d']:.0f}" for h in hs)
                               + f"、計 {area:.2f}m2）× 面速 {rules.HOOD_FACE_V} m/s → {d.exhaust_m3h:.0f} m3/h（厨房図のフード寸法）")
            d.warnings.append(f"{room.name}は厨房図のフード {len(hs)} 台の寸法から排気 {d.exhaust_m3h:.0f} m3/h とし、"
                              + (f"給気は排気の{rules.KITCHEN_MAKEUP_RATIO:.0%}を給気ファンで機械給気し、室を負圧に保ちます"
                               "（自然給気だけでは大風量を取り込めず扉が開きにくくなる。グロッサリア館の点検で決めた厨房の負圧）。" if opt.owner != owner_std.TRIAL else
                               "給気は惣菜だけ給気ファンで排気と同じ量を入れ、ほかの作業室は売場・通路からのパスで補います（名古屋秋葉 機械-14〜16）。"))
        elif u == "kitchen":
            if opt.kitchen_fuel == "electric":
                # 電気厨房: 燃焼器具がないので令20条の3（火気使用室）の対象外。居室の換気（令20条の2）とフードの捕集で決める
                d.exhaust_m3h = d.vent_req_m3h
                d.exhaust_basis = "電気厨房（令20条の3の火気使用室に当たらない）: 居室の必要換気量"
            else:
                v = opt.hood_coef * rules.FIRE_ROOM_K * opt.kitchen_kw
                d.exhaust_m3h = math.ceil(v / 10) * 10
                d.exhaust_basis = (f"令20条の3・昭45建告1826: {opt.hood_coef}KQ = {opt.hood_coef}×"
                                   f"{rules.FIRE_ROOM_K}×{opt.kitchen_kw}kW → {d.exhaust_m3h:.0f} m3/h")
                d.warnings.append("厨房の火気使用量Qは仮定値。器具リストで要確認。")
            hc = getattr(room, "hood_count", 0)
            if hc and hc * rules.HOOD_M3H > d.exhaust_m3h:
                # フードの面速による排気量が火気使用量による値を上回ることが多い（電気厨房では面速で決まる）
                d.exhaust_m3h = math.ceil(hc * rules.HOOD_M3H / 10) * 10
                d.exhaust_basis = (f"フード {hc} 台 × 面速 {rules.HOOD_FACE_V} m/s（1台 約{rules.HOOD_M3H:.0f} m3/h）"
                                   f" → {d.exhaust_m3h:.0f} m3/h（グロッサリア館 機械-08 のフードリストの決め方）")
                sa_k = math.ceil(d.exhaust_m3h * rules.KITCHEN_MAKEUP_RATIO / 10) * 10
                n_oac = max(1, math.ceil(sa_k / rules.OAC_M3H))
                d.warnings.append(f"厨房のフード {hc} 台の排気 {d.exhaust_m3h:.0f} m3/h に対し、給気は {rules.KITCHEN_MAKEUP_RATIO:.0%}（{sa_k:.0f} m3/h）"
                                  "として厨房を負圧に保ちます（臭気・熱を客席へ出さない）。給気は外気処理エアコン"
                                  f" {rules.OAC_M3H:.0f} m3/h 程度 × {n_oac} 台（冷房 {rules.OAC_KW:g}kW/台、外気負荷 計 約{n_oac * rules.OAC_KW:.0f}kW は"
                                  "室内機の冷房負荷とは別。グロッサリア館 機械-04 OPAC）。フード寸法が決まれば面速0.3m/sで再計算してください。")
        elif u == "workroom" and "惣菜" in (room.name or "") and not getattr(room, "vent_table", None) \
                and opt.owner != owner_std.TRIAL:
            hc = getattr(room, "hood_count", 0)
            v = max(d.vent_req_m3h, hc * rules.HOOD_M3H if hc else rules.SOZAI_HOOD_M3H_GENERAL)
            d.exhaust_m3h = math.ceil(v / 10) * 10
            d.exhaust_basis = ((f"フード {hc} 台 × 約{rules.HOOD_M3H:.0f} m3/h" if hc else
                                f"惣菜のフード排気の目安 {rules.SOZAI_HOOD_M3H_GENERAL:.0f} m3/h（ドリームホープ館 KFE-1〜3 フード3台）")
                               + "。給気はファンを設けず外気取入口（OAG）から同量を自然給気")
            d.warnings.append(f"惣菜作業室はフード排気 {d.exhaust_m3h:.0f} m3/h とし、給気は外気取入口（OAG・防虫網付）から同量を"
                              "自然給気としました（ドリームホープ館 機械-07）。フードの台数・寸法は厨房図で確認してください。")
        elif u == "workroom" and "惣菜" in (room.name or "") and not getattr(room, "vent_table", None):
            v = max(d.vent_req_m3h, rules.SOZAI_HOOD_M3H)
            d.exhaust_m3h = math.ceil(v / 10) * 10
            d.exhaust_basis = (f"惣菜のフード排気の目安 {rules.SOZAI_HOOD_M3H:.0f} m3/h（足利 FEK-1〜5 計7,590・北見 約6,400 の設計図。"
                               "電気式のフライヤー・スチコンは令20条の3の火気使用室に当たらないが、油煙・熱の排出のため）")
            d.warnings.append(f"惣菜作業室はフード排気 {d.exhaust_m3h:.0f} m3/h・給気 {d.exhaust_m3h * (owner_std.SOZAI_MAKEUP_RATIO if opt.owner == owner_std.TRIAL else rules.SOZAI_MAKEUP_RATIO):.0f} m3/h"
                              "（目安。厨房機器の発熱・フード寸法で確定）としました。")
        elif u in rules.EXHAUST_ACH:
            ach = rules.EXHAUST_ACH[u]
            d.exhaust_m3h = max(50, math.ceil(ach * A * h / 10) * 10)
            d.exhaust_basis = f"慣用値 {ach:g}回/h × {A:.1f}m2 × {h}m → {d.exhaust_m3h:.0f} m3/h"
        elif u in rules.HABITABLE:
            d.exhaust_m3h = d.vent_req_m3h   # 第1種換気（全熱交換器）として給排バランス

        sa = d.vent_req_m3h
        trial_sa = None
        if opt.owner == owner_std.TRIAL and not getattr(room, "vent_table", None):
            nm_ = room.name or ""
            hit = next((v for v in owner_std.VENT if v[0] in nm_), None)
            ach = owner_std.ach_m3h(nm_, A, room.ceiling_h, opt.small, opt.warm or opt.cold_early)
            m2 = owner_std.m2_m3h(nm_, A) if opt.warm else None
            if hit and "喫煙" in hit[0] and opt.warm:
                hit = (hit[0], owner_std.smoking_warm(plan.rooms, opt.design_date, opt.kyushu), hit[2],
                       "FE 消音型の排気ファン（温暖地の大きい店。意匠図が2019年10月までの8店は 1,000〜1,200、2020年からの5店は 800）")
            elif opt.warm and any(k in nm_ for k, _ in owner_std.VENT_FIX_WARM):
                hit = ("授乳", next(v for k, v in owner_std.VENT_FIX_WARM if k in nm_), 0, "FE 天井換気扇（箕面森町・日向日知屋・都農）")
            elif hit and "喫煙" in hit[0] and opt.cold_early:
                hit = (hit[0], owner_std.SMOKING_COLD_EARLY, hit[2], "FE 消音型の排気ファン（滝沢・十和田東）")
            rate = owner_std.rate_m3h(nm_, A, opt.small) if u in rules.HABITABLE else None
            if any(k in nm_ for k in owner_std.VENT_NONE):
                d.exhaust_m3h, trial_sa, d.vent_req_m3h = 0, 0, 0
                d.persons = 0
                d.exhaust_basis = "TRIAL標準: 専用の換気扇を置かない（おいらせ・花巻の機器表になし。通路・倉庫との開口か扉のガラリ〔建築工事〕による）"
            elif opt.small == 2 and not rate and u != "workroom" and owner_std.small2_vent(nm_):
                d.exhaust_m3h = max(owner_std.small2_vent(nm_), d.exhaust_m3h if u in rules.HABITABLE else 0)
                d.exhaust_basis = f"TRIAL標準: 天井換気扇 {d.exhaust_m3h:.0f} m3/h（延べ約3,000m2 の小型店。月寒・札幌屯田の機器表が同じ値）"
            elif m2:
                d.exhaust_m3h = max(m2[0], d.exhaust_m3h if u in rules.HABITABLE else 0)
                d.exhaust_basis = f"TRIAL標準: 天井換気扇 {m2[1]:g}m3/h・m2 × {A:.1f}m2 → {d.exhaust_m3h:.0f} m3/h（温暖地の大きい店の機器表。10単位で切上げ）"
            elif rate:
                # 休憩室・事務室: 計算の人数の目安（3〜5m2/人）ではなく、2店の機器表に共通の床面積あたりの風量で決める
                N_ = owner_std.VENT_RATE_N
                d.exhaust_m3h, d.persons = rate[0], A / N_
                d.vent_req_m3h = math.ceil(rules.VENT_PER_PERSON * A / N_ / 10) * 10
                d.vent_basis = (f"厚労省の指標 1人毎時30m3: 30×{A:.1f}/{N_:g} → {d.vent_req_m3h:.0f} m3/h（令20条の2 は 20×{A:.1f}/{N_:g}"
                                f"={20 * A / N_:.0f}。{N_:g}m2/人は同条の人数の下限）")
                d.exhaust_basis = ((f"TRIAL標準: 天井換気扇（24時間換気） {rate[0]} m3/h（月寒・札幌屯田の機器表の値と、1人毎時30m3・{N_:g}m2/人 の量の大きい方。" if opt.small == 2 else
                                    f"TRIAL標準: 天井換気扇（24時間換気） {rate[1]:g}m3/h・m2 × {A:.1f}m2 = {rate[0]} m3/h（おいらせ・花巻の機器表。")
                                   +
                                   f"1人30m3 なら同時に {rate[0] // 30} 人まで。これより多く使う室は増やす）")
                sa = rate[0]
            elif ach:
                low = owner_std.barrier_free_min(A) if (opt.warm or opt.cold_early or opt.small == 2) and any(k in nm_ for k in ("便房", "福祉")) else 0
                d.exhaust_m3h = max(ach[0], low, d.exhaust_m3h if u in rules.HABITABLE else 0)
                d.exhaust_basis = (f"TRIAL標準: 天井換気扇 {ach[1]}回/h × {A:.1f}m2 × {room.ceiling_h or owner_std.VENT_CH}m = {ach[0]} m3/h"
                                   "（" + ("小型店の今宿・月寒" if opt.small and "客用" in nm_ else "滝沢・十和田東・名古屋秋葉・天理嘉幡" if opt.cold_early and "客用" in nm_ else "名古屋秋葉・天理嘉幡" if opt.warm and "客用" in nm_ else "名古屋秋葉・上熊本・おいらせ・花巻") + "の機器表から逆算した回数）")
                if low > ach[0]:
                    d.exhaust_basis += f" → 便房の下限 {low} m3/h（{"日向日知屋・都農" if low < owner_std.BARRIER_FREE_MIN_WARM else "天理嘉幡・関片倉"}の機器表）"
            elif u == "workroom" and not any(k in nm_ for k in ("惣菜", "検収")) and not (nm_ and "寿司" in nm_ and opt.sushi_hood_m3h) \
                    and owner_std.work_m3h(nm_, A, h, opt.warm, opt.small)[0] > d.exhaust_m3h:
                d.exhaust_m3h, why_ = owner_std.work_m3h(nm_, A, h, opt.warm, opt.small)
                d.exhaust_basis = f"TRIAL標準: 作業室の一般換気 {why_}"
            elif hit:
                d.exhaust_m3h = max(hit[1], d.exhaust_m3h if u in rules.HABITABLE else 0)
                if d.exhaust_m3h > hit[1]:
                    # 居室は計算した換気量が機器表の実績を上回ればそちらを採る（宮田 休憩室 370 > 実績250）。
                    # 計算の N（休憩室 3・事務室 5m2/人）は設計の目安で、法の上限（10m2/人）ではない → 法令違反とは書かない
                    d.exhaust_basis = (f"計算値 {d.exhaust_m3h:.0f} m3/h（N は設計の目安。TRIAL標準の実績 {hit[3]} {hit[1]} m3/h"
                                       f" より多い。建基法の下限（20m3/h・人、N=10）なら {math.ceil(20 * A / 10 / 10) * 10:.0f} m3/h）")
                else:
                    d.exhaust_basis = f"TRIAL標準（機器表の実績）: {hit[3]} {hit[1]} m3/h"
            elif u == "workroom" and "寿司" in nm_ and opt.sushi_hood_m3h:
                hood = opt.sushi_hood_m3h
                d.exhaust_m3h = hood + max(d.exhaust_m3h, 0)
                d.exhaust_basis = (f"寿司作業室のフード排気 {hood:.0f} m3/h（建物条件 sushi_hood_m3h）"
                                   f"＋室の換気 → {d.exhaust_m3h:.0f} m3/h")
                trial_sa = math.ceil(hood * owner_std.SOZAI_MAKEUP_RATIO / 10) * 10
            elif u == "storage" and A >= 100 and opt.store_inlets:
                d.exhaust_m3h, trial_sa = 0, 0
                d.exhaust_basis = "倉庫は外壁の給気口から外気を入れ、通路を通して作業室の排気へ回す（建物条件 store_inlets。富田林 機械-13・14）"
            elif u == "storage" and (A >= 100 or (opt.small and "倉庫" in nm_)) and not opt.store_transfer:
                d.exhaust_m3h, trial_sa = 0, 0
                d.exhaust_basis = "倉庫に専用の換気扇を設けない（建物条件 store_transfer。寒冷地か小型店で、売場に排気扇がある店の標準。おいらせ 機械-13・花巻 機械-15・今宿 機械-10）"
            elif u == "storage" and A >= 100 and any(v.get("wall") and rooms_use.get(v["room"]) == "shop" for v in opt.vent_units):
                n_t = max(1, round(A / owner_std.STORE_TRANSFER_AREA))
                d.exhaust_m3h = owner_std.STORE_TRANSFER_EA
                d.transfer = (n_t, owner_std.STORE_TRANSFER_M3H)
                trial_sa = 0
                d.exhaust_basis = (f"TRIAL標準: 売場から送風機 {n_t}台 × {owner_std.STORE_TRANSFER_M3H} m3/h で送り、壁の有圧換気扇で "
                                   f"{owner_std.STORE_TRANSFER_EA} m3/h を出す（名古屋秋葉・上熊本。残りは作業室・便所の排気へ回る）")
            elif u == "storage" and A >= 100:
                n_fs = max(1, math.ceil(A / owner_std.STORE_FS_AREA))
                d.exhaust_m3h = 0
                trial_sa = n_fs * owner_std.STORE_FS_M3H
                d.exhaust_basis = (f"TRIAL標準: 倉庫は給気ファン FS {n_fs}台 × {owner_std.STORE_FS_M3H} m3/h"
                                   "（排気は扉ガラリ・売場経由。郡山八山田 FS-1〜3、草津矢橋 FS-1）")
        elif opt.owner != owner_std.TRIAL and opt.store_rules and not getattr(room, "vent_table", None):
            hit = next((v for v in rules.VENT_BY_NAME_GENERAL if v[0] in (room.name or "")), None)
            if hit:
                d.exhaust_m3h = max(hit[1], d.exhaust_m3h)
                d.exhaust_basis = f"機器表の実績（ドリームホープ館 機械-04）: {hit[2]} {hit[1]} m3/h"
        if trial_sa is not None:
            sa = trial_sa
        elif d.exhaust_basis.startswith("フード "):
            sa = math.ceil(d.exhaust_m3h * (owner_std.SOZAI_MAKEUP_RATIO if opt.owner == owner_std.TRIAL else rules.KITCHEN_MAKEUP_RATIO) / 10) * 10
        elif d.exhaust_basis.startswith("惣菜のフード排気"):
            sa = math.ceil(d.exhaust_m3h * (owner_std.SOZAI_MAKEUP_RATIO if opt.owner == owner_std.TRIAL else rules.SOZAI_MAKEUP_RATIO) / 10) * 10
        vt = getattr(room, "vent_table", None)
        if vt:
            # 換気機器表がある室: 排気は機器表の風量（FE・FEK の合計）、給気は FS の風量（なければ第3種換気で給気ダクトなし）
            if vt["ea"]:
                d.exhaust_m3h = vt["ea"]
                d.exhaust_basis = "換気機器表: " + "・".join(vt["ids"])
            sa = vt["sa"]
            if d.vent_req_m3h and max(vt["ea"], vt["sa"]) < d.vent_req_m3h:
                d.warnings.append(f"換気機器表の風量 {max(vt['ea'], vt['sa']):.0f} m3/h が必要換気量 "
                                  f"{d.vent_req_m3h:.0f} m3/h（{d.vent_basis}）より少ない。開口・他室からの流入を確認。")
        elif u == "shop" and opt.ventilation and opt.store_rules and "客席" not in (room.name or ""):
            q = rules.SHOP_ACH * A * h
            if opt.owner != owner_std.TRIAL:
                # TRIAL以外: 天井換気扇で 0.3回/h（令20条の8）。ドリームホープ館 FE-1 460m3/h × 5台
                q = rules.SHOP_SICKHOUSE_ACH * A * h
                if opt.shop_window_vent:
                    d.vent_req_m3h = math.ceil(q / 10) * 10
                    d.vent_basis = f"令20条の8: {rules.SHOP_SICKHOUSE_ACH}×{A:.1f}×{h}={q:.0f}（法28条2項の開口がある前提で令20条の2は不要）"
                else:
                    # 開口の資料がなければ機械換気で決める（ドリームホープ館 A-04「機械換気による」）
                    q = max(q, d.vent_req_m3h)
                n_f = max(1, math.ceil(q / rules.SHOP_CEILING_FAN_M3H))
                d.exhaust_m3h = n_f * rules.SHOP_CEILING_FAN_M3H
                d.exhaust_basis = (f"売場の換気: 天井換気扇（24時間換気） {n_f}台 × {rules.SHOP_CEILING_FAN_M3H:.0f} m3/h"
                                   f" ≧ {d.vent_req_m3h:.0f} m3/h（{d.vent_basis}。ドリームホープ館 FE-1）")
                d.warnings.append(f"売場は天井換気扇 {n_f} 台（{rules.SHOP_CEILING_FAN_M3H:.0f} m3/h）で24時間換気とし、給気は外壁の外気取入口"
                                  "（防虫網付）からとしました。"
                                  + ("窓・扉による換気上有効な開口（法28条2項、床面積の1/20以上）を意匠図で確認し、"
                                     "足りなければ令20条の2（20×A/N）の換気量が必要です。" if opt.shop_window_vent else
                                     "換気上有効な開口（法28条2項）は見込まず、機械換気だけで必要換気量（1人毎時30m3）を満たす台数です。"))
                sa = 0
            elif not rules.SHOP_WALL_FANS:
                d.exhaust_basis = (f"売場の換気: 換気扇・ダクトを設けず、空調機の外気取入れとバックヤードの給排気で換気"
                                   f"（岩出・足利の設計図）。必要換気量 {d.vent_req_m3h:.0f} m3/h（{d.vent_basis}）")
                d.warnings.append(f"売場には換気扇・ダクトを設けません（岩出・足利の設計図）。必要換気量 {d.vent_req_m3h:.0f} m3/h"
                                  f"（{d.vent_basis}、天井高 {h}m）は空調設備（別途工事）の外気取入れ（全熱交換器等）と"
                                  "バックヤードの給気ファン・有圧換気扇で満たすことを確認してください。")
            else:
                # 売場: ダクトを設けず、外壁の給気ファン（壁付・FL+4,000以上）で 0.5回/h 相当を確保する。
                # 在室人数による換気量（令20条の2）は空調設備（別途工事）の外気取入れで満たす（利府・吉岡の設計図）。
                d.shop_fans = max(1, math.ceil(q / rules.SHOP_FAN_M3H))
                d.shop_fan_m3h = math.ceil(q / d.shop_fans / 10) * 10
                d.exhaust_basis = (f"売場の換気: {rules.SHOP_ACH}回/h × {A:.1f}m2 × {h}m = {q:.0f} m3/h → 壁付給気ファン "
                                   f"{d.shop_fans}台 × {d.shop_fan_m3h:.0f} m3/h（ダクトなし。排気はバックヤードの換気扇・扉ガラリ経由）")
                d.warnings.append(f"売場はダクトを設けず、外壁の給気ファン {d.shop_fans} 台（FL+4,000以上、羽板上向き）とし、"
                                  f"{rules.SHOP_ACH}回/h（利府の設計図の実績。シックハウス対策の24時間換気は令20条の8で居室 0.3回/h 以上、これを上回る）を確保します。在室人数による必要換気量 "
                                  f"{d.vent_req_m3h:.0f} m3/h（{d.vent_basis}）は空調設備（別途工事）の外気取入れで満たすことを確認してください。")
            if opt.owner == owner_std.TRIAL:
                d.exhaust_m3h = 0
            sa = 0
        gen_m3h = 0
        # 売場の有圧換気扇に風量がなければ（0 と未記入は同じ扱い）、店の大きさに合った TRIAL の値を入れる
        shop_blank = u == "shop" and (lambda v: v.get("assumed") or (opt.owner == owner_std.TRIAL and v.get("wall")))
        vu = [dict(v, m3h=store_air.unit_m3h(v) or (store_air.blank_shop_m3h(sum(r.area_m2 for r in plan.rooms if r.use == "shop"), opt.small, v.get("assumed")) if shop_blank and shop_blank(v) else 0.0))
              for v in (store_air.split_hoods([v for v in opt.vent_units if v["room"] == room.name], getattr(getattr(plan, "outline", None), "exterior", None))
                        if opt.owner == owner_std.TRIAL else [v for v in opt.vent_units if v["room"] == room.name])]
        if vu and opt.ventilation and opt.owner == owner_std.TRIAL and u != "shop":
            # 意匠図の換気扇は位置と型番だけが確かな店が多い。風量が空（0）なら、過去の店の回数で室の大きさから決める（フードの分は別に数える）。
            #   御所は過去の店の風量をそのまま入れて外れた（生ごみ庫 450 に対し答え 310。回数で決めれば 12.2m2 で 310）
            std_ = owner_std.work_m3h(room.name, A, h, opt.warm, opt.small)[0] if u == "workroom" else d.exhaust_m3h
            gen_ = [v for v in vu if not v.get("hood")]
            blank = [v for v in gen_ if not v["m3h"]]
            left_ = max(0.0, std_ - sum(w["m3h"] for w in gen_))
            for v in blank if std_ else []:
                v.update(m3h=math.ceil(left_ / len(blank) / 10) * 10, std_air=True)
            if gen_ and not blank and std_ and abs(sum(v["m3h"] for v in gen_) - std_) > 0.25 * std_:
                d.warnings.append(f"換気扇の風量 {sum(v['m3h'] for v in gen_):.0f} m3/h は、過去の店の回数で決めた {std_:.0f} m3/h と大きく違います。"
                                  "この店の機器表の値でなければ、建物条件 vent_units の m3h を 0 にすると、室の大きさから決めます。")
        if vu and opt.ventilation:
            q = sum(v["m3h"] for v in vu)
            d.exhaust_m3h = q
            d.exhaust_basis = ("設計側で足した換気扇（仮定）: " if all(v.get("assumed") or v.get("unmarked") for v in vu) else "平面図に記載の機種: ") + "・".join(f"{v['label']} {v['m3h']:.0f} m3/h" + ("（風量は図に記載なし。TRIAL標準の値）" if v.get("std_air") else "") for v in vu)
            d.vent_units = vu
            if opt.owner == owner_std.TRIAL and u == "workroom" and any(v.get("hood") for v in vu) \
                    and all(v.get("hood") for v in vu if not v.get("wall")):       # 図に天井扇の記載がある室（名古屋秋葉）には足さない
                # フードとは別に、室の一般換気の天井扇（24時間換気）が要る（おいらせ FE-9 鮮魚 380・FE-12 惣菜 460）
                gen_m3h, why_ = owner_std.work_m3h(room.name, A, h, opt.warm, opt.small)
                d.exhaust_m3h = q = q + gen_m3h
                d.exhaust_basis += f"・一般換気 {why_}"
            if u == "shop":
                d.warnings = [w for w in d.warnings if not w.startswith("売場に")]
                d.warnings.append(("売場の給気と釣り合わせるため、壁付の" if all(v.get("assumed") or v.get("unmarked") for v in vu) else "売場は平面図の記載どおり壁付の") + f"有圧換気扇 {len(vu)} 台（計 {q:.0f} m3/h）で排気します"
                                  f"（この室の必要換気量 {d.vent_req_m3h:.0f} m3/h: {d.vent_basis}）。"
                                  + ("" if opt.owner == owner_std.TRIAL else "給気の取入口は図面に記載がないため作図していません。排気と同じ量の給気口・給気ファンが要ります。"))
            elif sa and u == "workroom" and "惣菜" in (room.name or ""):
                hq = sum(v["m3h"] for v in vu if v.get("hood"))
                sa = math.ceil((hq if opt.owner == owner_std.TRIAL and hq else q * (owner_std.SOZAI_MAKEUP_RATIO if opt.owner == owner_std.TRIAL else rules.SOZAI_MAKEUP_RATIO)) / 10) * 10
                d.warnings = [w for w in d.warnings if not w.startswith("惣菜作業室はフード排気")]
                d.warnings.append(f"惣菜作業室の排気は平面図のフード・機種の合計 {q:.0f} m3/h、給気は倉庫の給気口から通路を通して入れます（建物条件 store_inlets）。" if opt.store_inlets else
                                  f"惣菜作業室の排気は平面図のフード・機種の合計 {q:.0f} m3/h、給気は {'フードの排気と同じ' if hq and opt.owner == owner_std.TRIAL else f'{sa / q:.0%} の'} {sa:.0f} m3/h"
                                  "（給気ファンは図面に記載がなく仮定）としました。")
            if d.vent_req_m3h and q < d.vent_req_m3h and u != "shop":
                d.warnings.append(f"平面図の換気扇の合計 {q:.0f} m3/h が必要換気量 {d.vent_req_m3h:.0f} m3/h より少ない（{d.vent_basis}）。")
        if not opt.ventilation:
            d.vent_req_m3h = d.exhaust_m3h = sa = 0
        if "喫煙" in (room.name or "") and opt.ventilation and d.exhaust_m3h:
            # 喫煙室は出入口から室内へ 0.2m/s 以上の気流が要る（健康増進法）。給気口は設けず、出入口から吸い込む
            sa = 0
            need = rules.SMOKING_DOOR_M2 * rules.SMOKING_DOOR_V * 3600
            if opt.law and 0 < d.exhaust_m3h < need:          # 法令順守版は、足りない分だけ排気を増やす（富田林では条件に手で入れていた）
                up = math.ceil(need / 10) * 10
                if vu:
                    k_up = up / d.exhaust_m3h
                    vu = d.vent_units = [dict(v, m3h=v["m3h"] * k_up) for v in vu]
                d.exhaust_basis += f"・法令順守版で {d.exhaust_m3h:.0f}→{up} m3/h に増やした（出入口の気流 0.2m/s）"
                d.exhaust_m3h = up
            d.warnings.append(f"喫煙室は出入口で室内へ向かう気流 0.2m/s 以上が要ります。開口を {rules.SMOKING_DOOR_M2:.1f}m2（幅0.8×高さ2.0m、仮定）とすると "
                              f"{need:.0f} m3/h で、排気 {d.exhaust_m3h:.0f} m3/h は" + ("足りません（開口を "
                              f"{d.exhaust_m3h / 3600 / rules.SMOKING_DOOR_V:.1f}m2 以下に絞るか、風量を上げる）。" if d.exhaust_m3h < need else "足ります。"))
        if opt.owner == owner_std.TRIAL and not vt and opt.ventilation and u in ("workroom", "office", "rest", "meeting") and "喫煙" not in (room.name or ""):
            # 惣菜のフード分だけ給気ファンで入れ、残りは売場・通路からのパスで補う（室は負圧）
            hood_sa = 0 if opt.store_inlets else sa if "惣菜" in (room.name or "") or trial_sa is not None else 0
            d.pass_m3h = max(0.0, d.exhaust_m3h - hood_sa)
            sa = hood_sa
        if sa:
            n_g = max(1, math.ceil(sa / (rules.MAKEUP_TERMINAL_MAX_M3H if sa > 3000 and u == "workroom" else rules.TERMINAL_MAX_M3H)))
            for (x, y) in _grid_points(room, n_g, 300):
                terms["OA"].append(Terminal("OA", x + 400, y, room.id, sa / n_g, "SA"))
        if vu and opt.ventilation:
            duct = [v for v in vu if not v.get("wall")]
            for v, p in zip(duct, _grid_points(room, max(1, len(duct)), 300)):
                at = v.get("at") or [p]
                at = at if isinstance(at[0], (list, tuple)) else [at]      # フード2台を1台のファンで受けるときは2点
                for q_ in at:
                    t = Terminal("EA", q_[0], q_[1], room.id, v["m3h"] / len(at), "EA " + v["label"])
                    t.outlet = (v["x"], v["y"])
                    t.outlet_assumed = bool(v.get("assumed"))
                    t.hood = bool(v.get("hood")) and opt.owner == owner_std.TRIAL
                    terms["EA"].append(t)
            for (x, y) in _grid_points(room, 1, 300) if gen_m3h else []:
                terms["EA"].append(Terminal("EA", x - 400, y, room.id, gen_m3h, "EA"))
        elif d.exhaust_m3h:
            n_g = max(1, math.ceil(d.exhaust_m3h / rules.TERMINAL_MAX_M3H))
            for (x, y) in _grid_points(room, n_g, 300):
                terms["EA"].append(Terminal("EA", x - 400, y, room.id, d.exhaust_m3h / n_g, "EA"))

        # ---- 空調（ビル用マルチ）
        # 居室でなくても、図面に空調機の記載がある室（生ごみ庫の RAC-1 など）は描く
        t_small = owner_std.ac_kw(room.name, A, opt.small) if opt.small and u == "storage" else None      # 小型店は倉庫・生ごみ庫にも置く
        if (u in rules.HABITABLE or t_small or any(a["room"] == room.name for a in opt.ac_units)) and opt.air_conditioning:
            wpm = rules.COOLING_W_PER_M2.get(u, 150)
            if u == "shop" and opt.store_rules and opt.owner != owner_std.TRIAL and "客席" not in (room.name or ""):
                wpm = rules.SHOP_W_PER_M2_GENERAL
            kw = A * wpm / 1000
            d.cooling_kw = kw
            n = max(1, math.ceil(A / rules.INDOOR_UNIT_MAX_AREA), math.ceil(kw / rules.INDOOR_UNIT_KW[-1]))
            is_store = u == "shop" and opt.store_rules and "客席" not in (room.name or "")   # 飲食の客席は一般の空調（グロッサリア館 PAC-1 14kW）
            if is_store:
                # 売場: 空冷パッケージ 25kW 同時ツイン（岩出・足利の設計図 約110W/m2）
                n = max(1, math.ceil(kw / rules.SHOP_PAC_KW))
                d.warnings.append(f"売場の空調は空冷パッケージ {rules.SHOP_PAC_KW:g}kW 同時ツイン × {n} 組"
                                  f"（{wpm}W/m2 × {A:.0f}m2 = {kw:.0f}kW。"
                                  + ("岩出・足利の設計図の実績）。" if opt.owner == owner_std.TRIAL else "ドリームホープ館 PAC-1 25kW×7組の実績）。"))
            unit = next(c for c in rules.INDOOR_UNIT_KW if c >= kw / n - 1e-6) if kw / n <= rules.INDOOR_UNIT_KW[-1] else rules.INDOOR_UNIT_KW[-1]
            if is_store:
                unit = rules.SHOP_PAC_KW
            t_kw = owner_std.ac_kw(room.name, A, opt.small, opt.warm, opt.cold_large, opt.kinki, opt.design_date, opt.chugoku, opt.tokai, opt.hyogo, opt.kyushu) if opt.owner == owner_std.TRIAL and not is_store else None
            if t_kw:
                n, unit = 1, t_kw
                d.warnings.append(f"空調の能力 {t_kw:g}kW は、TRIALの過去の機器表の能力÷面積から決めた目安です（負荷計算ではありません）。"
                                  + (f"事務室に氷蓄熱マルチを使う店は {owner_std.AC_OFFICE_ICE:g}kW でした（富田林・天理嘉幡・御所・橿原豊田）。所在地が近畿なら建物条件 prefecture を入れてください。" if opt.warm and t_kw == owner_std.AC_OFFICE_WARM and "事務" in (room.name or "") else "")
                                  + ("兵庫の2店（三田・養父）の設備図の値です（事務12.5kWは氷蓄熱、惣菜14kWは冷房専用のスポット）。" if opt.hyogo and re.search("事務|惣菜", room.name or "") and "テナント" not in (room.name or "") else "近畿の大きい店（富田林・天理嘉幡・御所・橿原豊田）の設備図の値です。桜井粟殿は違う値（事務12.5・惣菜14kW）だったので、空調の設計者に確かめてください。" if opt.kinki and re.search("事務|惣菜", room.name or "") and "テナント" not in (room.name or "") else "")
                                  + ("中国地方の大きい店（下関長府・雲南加茂）は事務室が氷蓄熱マルチでした（12.5kW は雲南加茂の値）。空調の設計者に確かめてください。" if opt.chugoku and re.search("事務", room.name or "") and "テナント" not in (room.name or "") else ""))
            au = [a for a in opt.ac_units if a["room"] == room.name]
            if opt.owner == owner_std.TRIAL and not au and owner_std.no_ac(room.name):
                d.warnings = [w for w in d.warnings if not w.startswith("空調の能力 ")]
                d.warnings.append("この室には空調機を置きません（天理嘉幡・関片倉・日向日知屋・桜井粟殿・滝沢・都農・橿原豊田の機器表と同じ。換気だけ）。人が長くいる使い方なら、暑さの対策を施主に確かめてください。")
                n = 0
            elif opt.ac_units and not au:
                d.warnings = [w for w in d.warnings if not w.startswith("売場の空調は空冷パッケージ")]
                d.warnings.append(f"平面図にこの室の空調機の記載がないため、空調は作図していません（概算の冷房負荷 {kw:.1f}kW）。")
                n = 0
            if au:
                n = len(au)
                tot = sum(a["kw"] for a in au)
                d.warnings = [w for w in d.warnings if not w.startswith(("売場の空調は空冷パッケージ", "空調の能力 "))]
                d.warnings.append(f"空調は{'仮の配置の' if opt.ac_assumed else '平面図に記載の'}機種 {n} 組（計 {tot:.1f}kW: " + "・".join(dict.fromkeys(a["label"] for a in au))
                                  + f"）。概算の冷房負荷 {kw:.1f}kW" + ("より小さいので、空調の設計者に負荷計算の確認が要ります。" if tot < kw * 0.95 else "を満たします。"))
            seika = [r for r in plan.rooms if "青果作業室" in (r.name or "")] if is_store and opt.owner == owner_std.TRIAL and not opt.ac_units else []
            d.ac_kind = next((a["kind"] for a in au if a.get("kind")), owner_std.ac_kind(room.name) if opt.owner == owner_std.TRIAL else "")
            units_ = [au[i]["kw"] if au else unit for i in range(n)]
            pts_ = list(_grid_points(room, n, 600))
            if seika and room is min((r for r in plan.rooms if r.use == "shop"), key=lambda r: r.poly.distance(seika[0].poly)):
                p_ = room.poly.buffer(-2500)
                p_ = nearest_points(p_, seika[0].poly)[0] if not p_.is_empty else room.poly.representative_point()
                pts_.append((p_.x, p_.y))
                units_.append(owner_std.AC_SEIKA_SHOP_SMALL2 if opt.small == 2 else owner_std.AC_SEIKA_SHOP_KW)
                d.warnings.append(f"青果作業室の前の売場に、売場の空調とは別の {units_[-1]:g}kW を1台置きました（TRIAL標準。郡山八山田・宮田・名古屋秋葉・上熊本・花巻・今宿の機器表の「店舗（青果）」）。")
            drawn = bool(au) and all(a.get("at") for a in au)          # 室内機の位置が図面にある（同時ツインは1台の屋外機に2点）
            if drawn:
                units_, pts_ = zip(*[(a["kw"] / len(a["at"]), p) for a in au for p in a["at"]])
            for unit, (x, y) in zip(units_, pts_):
                d.indoor_units.append((x, y, unit))
                terms["R"].append(Terminal("R", x, y + 300, room.id, unit, f"{unit}kW"))
                if opt.drain_for_ac:
                    terms["DR"].append(Terminal("DR", x + 300, y + 300, room.id, unit, "DR"))

        elif (opt.air_conditioning and opt.store_rules and opt.owner != owner_std.TRIAL
              and "風除" in (room.name or "") and A >= 10):
            # 物販店舗の風除室は空調する（ドリームホープ館 PAC-2 20kW ツイン / 65m2 ≒ 300W/m2）
            kw = A * rules.WINDBREAK_W_PER_M2 / 1000
            d.cooling_kw = kw
            n = max(1, math.ceil(kw / rules.INDOOR_UNIT_KW[-1]))
            unit = next((c for c in rules.INDOOR_UNIT_KW if c >= kw / n - 1e-6), rules.INDOOR_UNIT_KW[-1])
            d.warnings.append(f"風除室は出入口の外気負荷が大きいため空調します（{rules.WINDBREAK_W_PER_M2}W/m2 × {A:.0f}m2 = {kw:.0f}kW。"
                              "ドリームホープ館 PAC-2 20kW）。")
            for (x, y) in _grid_points(room, n, 600):
                d.indoor_units.append((x, y, unit))
                terms["R"].append(Terminal("R", x, y + 300, room.id, unit, f"{unit}kW"))
                if opt.drain_for_ac:
                    terms["DR"].append(Terminal("DR", x + 300, y + 300, room.id, unit, "DR"))

        # ---- 衛生器具
        if "集水桝設置" in room.finish_note and not any(f.kind == "sump" for f in room.fixtures):
            from .model import FixtureInsert
            c = room.poly.representative_point()
            room.fixtures = room.fixtures + [FixtureInsert("sump", c.x, c.y, "内部仕上表: " + room.finish_note)]
            d.warnings.append("内部仕上表の備考「集水桝設置」により集水桝（床排水）を室の中央付近に仮置きしました。位置は厨房機器配置に合わせて調整してください。")
        if "既存グリーストラップ" in room.finish_note or "既存排水ピット" in room.finish_note:
            d.warnings.append(f"内部仕上表の備考: {room.finish_note}（既存設備への接続を確認）")
        # 器具が物理的に置けない小さな区画（壁の欠けで切れた断片。1.1m2 の「女子トイレ」等）には推定で器具を置かない
        need_est = (u in ("pantry", "workroom", "kitchen") and not room.fixtures and A >= 3.0) or \
            (u == "toilet" and A >= 1.2 and not any(f.kind in ("wc_fv", "wc_tank", "urinal") for f in room.fixtures))
        if getattr(room, "fixtures_given", False) and not room.fixtures:
            need_est = False          # fixture_points の "none" = 図面に器具がない室
        if need_est:
            room.fixtures = room.fixtures + [f for f in _estimate_fixtures(room)
                                             if not (f.kind == "lav" and any(g.kind == "lav" for g in room.fixtures))]
            if room.fixtures:
                d.warnings.append("衛生器具が図面から読めないため、室の大きさから推定しました（" +
                                  "・".join(sorted({rules.FIXTURES[f.kind][0] for f in room.fixtures})) +
                                  f" 計{len(room.fixtures)}台）。器具配置を確認してください。")
        if opt.store_rules and not room.fixtures and not getattr(room, "fixtures_given", False):
            # 物販店舗のバックヤード（ドリームホープ館 機械-09・12）: 休憩室は流し（流し台は建築工事、水栓・排水は本工事）、
            # 生ごみ庫はステンレスのバスケット桝 DT（床排水）と散水用の水栓。どちらも北側（バックヤード）の屋外桝へ出る
            from .model import FixtureInsert
            nm_ = room.name or ""
            c = room.poly.representative_point()
            if "休憩" in nm_:
                room.fixtures = [FixtureInsert("sink", c.x, c.y, "推定（休憩室の流し。ドリームホープ館 器具表）")]
            elif "生ごみ" in nm_ or "生ゴミ" in nm_:
                room.fixtures = [FixtureInsert("sump", c.x, c.y, "推定（生ごみ庫のバスケット桝 DT。ドリームホープ館 器具表）")]
        if (opt.store_rules and u == "toilet" and "客用" in (room.name or "") and "男" in (room.name or "")
                and not any(f.kind == "mop" for f in room.fixtures)
                # 図面で客用トイレの近くの掃除用具庫に掃除流しがある店は、男子便所に足さない（須恵旅石・下関長府・日向日知屋）
                and not any(f.kind == "mop" for r in plan.rooms if "掃除" in (r.name or "") and r.poly.distance(room.poly) < MOP_ROOM_NEAR for f in r.fixtures)):
            from .model import FixtureInsert
            c = room.poly.representative_point()
            room.fixtures = room.fixtures + [FixtureInsert("mop", c.x, c.y, "推定（客用トイレ男子の掃除流し SK。ドリームホープ館 器具表）")]
        if room.fixtures:
            far = None
            for f in room.fixtures:
                name, fu, dfu, wmin, dmin, hot = rules.FIXTURES[f.kind]
                if fu > 0:
                    terms["CW"].append(Terminal("CW", f.x, f.y, room.id, fu, name, wmin))
                if hot and opt.hot_water:
                    terms["HW"].append(Terminal("HW", f.x + 150, f.y, room.id, fu * 0.75, name, 15))
                if dfu > 0:
                    terms["D"].append(Terminal("D", f.x, f.y - 150, room.id, dfu, name, dmin))
                if fu > 0 and dfu > 0:
                    far = f
            # ループ通気: 室内の最上流器具から通気を取り出す（床排水のみの室は不要）
            if far and (opt.owner != owner_std.TRIAL or u == "toilet"):
                terms["V"].append(Terminal("V", far.x - 150, far.y - 150, room.id, 0, "通気",
                                           owner_std.VENT_A if opt.owner == owner_std.TRIAL else rules.VENT_MIN))
        elif u in ("toilet", "pantry", "kitchen", "bath"):
            d.warnings.append("水回り室ですが衛生器具が図面から検出できません（ブロック名/文字を確認）。")

        # ---- スプリンクラー（消防法施行規則13条の2）
        in_scope = opt.sp_scope is None or u in opt.sp_scope
        # 室名のない室: 範囲に "unknown" を含む場合のみ、10m2以上をヘッドの対象にする（小さいものはプレファブ内の区切り等）
        unk_ok = u != "unknown" or (bool(opt.sp_scope) and "unknown" in opt.sp_scope and A >= 10)
        nm = room.name or ""
        # 荷受けステージ等: 屋内的用途（床面積に算入）なら対象（利府・吉岡・北見）、開放の庇下なら対象外（伊達保原）
        sp_inc = opt.sp_loading and any(k in nm for k in rules.SP_INCLUDE_NAMES)
        if not opt.sp_loading and any(k in nm for k in rules.SP_INCLUDE_NAMES + ("トラックヤード",)):
            in_scope = False
            if opt.sprinkler:
                d.warnings.append("荷受け・トラックヤードは開放の庇下（床面積に算入しない）としてSPヘッドを設けません（建物条件 sp_loading=False）。")
        # 寒冷地: プレファブ冷蔵庫・冷凍庫にもヘッド（乾式・予作動式または不凍液。北見・伊達保原の設計図）
        cold_sp = (opt.cold_region or opt.law) and u == "cold"
        sp_exc = any(k in nm for k in rules.SP_EXEMPT_NAMES)        # ポンプ室等（規則13条3項）
        if opt.owner == owner_std.TRIAL:
            # TRIAL標準（郡山八山田 機械-12）: 冷蔵・冷凍庫・PC保管庫・生ごみ庫には設けない（補助散水栓で包含）、
            # 便所・便房・ポンプ室には設ける
            if opt.law and (u in owner_std.SP_SKIP_USES or any(k in nm for k in owner_std.SP_SKIP_NAMES)):
                sp_exc, sp_inc = False, True
                if opt.sprinkler:
                    d.warnings.append("法令順守版: ヘッドを付けない TRIAL の慣行をやめ、ヘッドを設けます（冷蔵庫・冷凍庫・PC保管庫・生ごみ庫は、省ける場所を定めた"
                                      "消防法施行規則13条3項に書かれていない。庫内は凍結を防ぐ配管とする）。")
            elif "生ごみ" in nm or "生ゴミ" in nm or (u == "cold" and any(k in nm for k in owner_std.SP_COLD_NAMES)):
                sp_inc = True
                if opt.sprinkler:
                    d.warnings.append("TRIAL の新しい店に合わせてヘッドを設けます（生ごみ庫は苫小牧錦岡・富田林・天理嘉幡、日配の冷蔵庫・冷凍庫は富田林・天理嘉幡）。庫内は凍結を防ぐ配管とする。")
            elif u in owner_std.SP_SKIP_USES or any(k in nm for k in owner_std.SP_SKIP_NAMES):
                cold_sp = False
                if opt.sprinkler:
                    d.warnings.append("TRIAL標準: SPヘッドを設けない（作業室のプレファブ冷蔵・冷凍庫・PC保管庫は補助散水栓で包含。郡山八山田 機械-12）。")
                in_scope = False
                sp_inc = False
            elif any(k in nm for k in owner_std.SP_FORCE_NAMES) and in_scope is not None:
                sp_exc = False
                sp_inc = True
        if nm in opt.sp_exclude and not opt.law:
            in_scope = cold_sp = sp_inc = False
            d.warnings = [w for w in d.warnings if "ヘッド" not in w]
            if opt.sprinkler:
                d.warnings.append("図面の指定で SPヘッドを設けません" + (f"（{opt.sp_exclude_basis}）" if opt.sp_exclude_basis else "")
                                  + "。補助散水栓で包含。冷蔵庫・冷凍庫は消防法施行規則13条3項に書かれていないので、所轄消防の了解が要る。")
        if sp_exc and opt.sprinkler:
            d.warnings.append("SPヘッドを設けない（消防法施行規則13条3項: 機械室その他これらに類する室）。補助散水栓で包含。")
        drawn = sp_drawn.get(room.id, [])
        if opt.sprinkler and drawn:
            r = (opt.sp_radius or rules.SP_RADIUS[opt.building]) * 1000
            d.sp_heads = len(drawn)
            d.warnings.append(f"スプリンクラーのヘッドは、意匠図に描かれた位置に置きました（{len(drawn)}個。建物条件 sp_points）。")
            for (x, y) in drawn:
                terms["SP"].append(Terminal("SP", x, y, room.id, 1, "SPヘッド", radius=r))
        elif opt.sprinkler and opt.sp_points and not opt.law:
            d.warnings.append("意匠図にスプリンクラーのヘッドが描かれていない室なので、設けません（補助散水栓で包含。建物条件 sp_points）。")
        elif opt.sprinkler and not sp_exc and (sp_inc or cold_sp or (u not in rules.SP_EXEMPT_USES and unk_ok and in_scope)):
            if cold_sp and opt.cold_region:
                d.warnings.append("寒冷地のためプレファブ冷蔵・冷凍庫にもSPヘッドを設けます（庫内は凍結するので乾式・予作動式"
                                  "または不凍液充填の配管とする。所轄消防と協議）。")
            r = (opt.sp_radius or rules.SP_RADIUS[opt.building]) * 1000
            gl = getattr(plan, "gondola_lines", None)
            grid = getattr(plan, "grid_lines", None)
            import numpy as np
            pts = None
            if u == "shop" and not getattr(plan, "sp_layout_explicit", False) and rules.SP_SHOP_LAYOUT == "rect" \
                    and not (opt.owner == owner_std.TRIAL and grid) \
                    and A >= rules.SP_GRID_MIN_AREA:
                pts = _sp_rect(room, r, rules.SP_SHOP_PITCH * 1000)
                if pts is not None:
                    pts = _fill_sp(room, r, pts)
                    d.warnings.append(f"売場のSPヘッドは柱に合わせず長方形に並べました（{len(pts)}個、列 {max(np.diff(room._sp_grid[0]), default=0) / 1000:.2f}m × "
                                      f"行 {max(np.diff(room._sp_grid[1]), default=0) / 1000:.2f}m、短辺方向 2.8m 以下・対角の半分が散水半径 {r / 1000:.1f}m 以内。"
                                      + ("TRIAL の設計図の売場（鳥取大杙 2.8m × 4.1〜4.4m、高感度型）に合わせた）。" if r >= 2550 else
                                         "標準型ヘッドのため TRIAL の設計図の売場（伊達保原 2.8m × 3.6〜4.0m）に合わせた。"
                                         "高感度型（r=2.6m、建物条件 hs_sprinkler）なら 2.8m × 4.1〜4.4m に広がる）。"))
            if pts is None and getattr(plan, "sp_layout", rules.SP_LAYOUT) == "column" and grid and A >= rules.SP_GRID_MIN_AREA:
                pts = _sp_column_grid(room, r, grid, pair=opt.owner == owner_std.TRIAL and not opt.law and u == "shop" and r < rules.SP_PAIR_MAX_R * 1000,
                                      pitch=_wide_pitch(grid, r, opt.sp_drawn_pitch) if opt.owner == owner_std.TRIAL and not opt.law and u in ("shop", "storage") else None,
                                      warm=opt.warm)
                if pts is not None:
                    pts = _fill_sp(room, r, pts)
                    on_ = getattr(room, "_sp_pair", False) and sum(1 for x in {round(p[0]) for p in pts} if any(abs(x - g) < 300 for g in grid[0])) + sum(
                        1 for y in {round(p[1]) for p in pts} if any(abs(y - g) < 300 for g in grid[1]))
                    d.warnings.append(f"SPヘッドは柱の通り芯に合わせ、" + (f"2スパンをまとめて等分しました（柱7.5mの桂川土居・嬉野、通り芯5.4mの養父・岐南八剣の設備図と同じ割り方。通り芯の近くに来る列が {on_} 列あるので、梁とヘッドの離れを確かめてください）"
                                      if on_ else "スパンを等分して梁を避けた位置に並べました")
                                      + f"（{len(pts)}個、列 {max(np.diff(room._sp_grid[0]), default=0) / 1000:.2f}m × "
                                      f"行 {max(np.diff(room._sp_grid[1]), default=0) / 1000:.2f}m 以下、対角の半分が散水半径 {r / 1000:.1f}m 以内）。")
            if pts is None and u == "shop" and gl:
                pts = _sp_gondola(room, r, gl)
                if pts is not None:
                    pts = _fill_sp(room, r, pts)
                    ax_, ay_, on_ = room._sp_grid
                    d.warnings.append(f"SPヘッドはゴンドラの上を避けて通路に並ぶ長方形配置にしました（{len(pts)}個、"
                                      f"{ax_ / 1000:.1f}m × {ay_ / 1000:.1f}m、ゴンドラ上に残るヘッド {on_} 個は棚上に散水障害がないか確認）。")
            if pts is None:
                pts = _sprinkler_points(room, r)
            d.sp_heads = len(pts)
            for (x, y) in pts:
                terms["SP"].append(Terminal("SP", x, y, room.id, 1, "SPヘッド", radius=r))
        # ---- 排煙（令126条の3: 防煙区画≦500m2、排煙口まで水平距離30m以内）
        if opt.smoke and u in rules.SMOKE_USES:
            n_zone = max(1, math.ceil(A / rules.SMOKE_ZONE_MAX))
            if n_zone > 1:
                d.warnings.append(f"{A:.0f}m2 > 500m2 のため防煙壁(垂れ壁)で{n_zone}区画に分割が必要。")
            pts = _sprinkler_points(room, rules.SMOKE_OUTLET_RADIUS * 1000)
            d.smoke_m3min = A * rules.SMOKE_RATE
            for (x, y) in pts:
                terms["SE"].append(Terminal("SE", x + 600, y - 600, room.id, d.smoke_m3min / len(pts), "排煙口"))
        designs.append(d)

    # ---- 屋内消火栓（令11条3項: ホース接続口まで水平距離25m/15m）
    if opt.hydrant:
        terms["FH"] = _place_hydrants(plan, rules.FH_RADIUS[opt.hydrant_type] * 1000)
    _heads_inside(plan, terms)
    if opt.sprinkler and opt.law:
        _fill_sp_gaps(plan, designs, terms, drawn=bool(opt.sp_points))
    # ---- 補助散水栓（規則13条の6第4項）: SPヘッドを設けない部分をSP配管から包含
    if opt.sprinkler and opt.sp_aux:
        covered = {t.room_id for t in terms["SP"]}
        area = [rm for rm in plan.rooms if rm.id not in covered and rm.use not in rules.SP_AUX_NOT_NEEDED]
        spots = None
        if opt.warm and len(opt.aux_points) < AUX_DRAWN_ALL:
            # TRIAL の温暖地の大きい店: 答えの円は、ヘッドの有無に関係なく売場以外（倉庫・通路・作業室・便所・風除室）の全体を包む。
            #   関片倉 答え6・この決め方6（ヘッドのない室だけだと3）、富田林 6・7、天理嘉幡 5・6
            back = [rm for rm in plan.rooms if rm.use != "shop" and rm.use not in rules.SP_AUX_NOT_NEEDED]
            area = area + [rm for rm in back if rm not in area]
            # 箱は壁に付くので、便所・冷蔵庫・冷凍庫・物入れの中は避ける
            spots = [rm for rm in back if rm.use in ("corridor", "storage", "workroom") and not any(k in (rm.name or "") for k in AUX_NOT_IN)]
        elif opt.warm:
            # 作業室側だけに描かれた図（日南平野 A-10 は4か所で、設備図は風除室と客用便所の前に足して6か所。御所は休憩室が外れ、図5・設備図6）
            pts = unary_union([Point(p[0], p[1]).buffer(rules.SP_AUX_RADIUS * 1000) for p in opt.aux_points])
            bare = [rm for rm in plan.rooms if any(k in (rm.name or "") for k in AUX_FRONT) and rm.poly.difference(pts).area > 0.5 * rm.poly.area]
            if bare:
                area = area + [rm for rm in bare if rm not in area]
                spots = [rm for rm in plan.rooms if rm.use in ("corridor", "storage", "workroom", "rest") and not any(k in (rm.name or "") for k in AUX_NOT_IN + ("便", "トイレ", "授乳"))]
        if area:
            if spots is None:                 # 箱は冷蔵庫・冷凍庫の中に置けない（凍結・腐食）。ほかの室の壁で届くなら、そちらから選ぶ（月寒）
                spots = [rm for rm in plan.rooms if rm.use != "cold"]
            aux = [(t.x, t.y, t.room_id) for t in _place_hydrants(plan, rules.SP_AUX_RADIUS * 1000, area=area, fixed=opt.aux_points, spots=spots)]
        else:                              # 全室にヘッドがあっても、図面に描かれた補助散水栓は残す（苫小牧錦岡 A-10）
            aux = [(x, y, min(plan.rooms, key=lambda r: r.poly.distance(Point(x, y))).id) for x, y in opt.aux_points]
        for x, y, rid in aux:
            terms["SP"].append(Terminal("SP", x, y, rid, 1, "補助散水栓", rules.SP_AUX_BRANCH, radius=rules.SP_AUX_RADIUS * 1000))
    return designs, terms


def _estimate_fixtures(room):
    """器具が描かれていない（記号が名前のない図形の）便所・給湯室に器具を推定配置する。★

    便所: 約4m2に1台の便器（男子は4割が大便器・6割が小便器）、洗面器は女子2台・男子3台に1台。給湯室: 流し1台。
    器具は室の長辺の壁沿いに並べる。
    """
    from .model import FixtureInsert
    A = room.area_m2
    g = room.poly.buffer(-300)
    if g.geom_type == "MultiPolygon":
        g = max(g.geoms, key=lambda x: x.area)
    if g.is_empty or g.geom_type != "Polygon":
        return []
    ring = g.exterior
    if room.use == "pantry":
        p = ring.interpolate(0.1, normalized=True)
        return [FixtureInsert("sink", p.x, p.y, "推定")]
    if room.use in ("workroom", "kitchen"):
        # 作業室・厨房（飲食店の調理室。グロッサリア館で厨房扱いにしたら器具が0になっていた）（店舗バックヤードの精肉・鮮魚・惣菜等）: 料理場流し 約25m2に1台・手洗器1台を壁沿いに、
        # 床排水（グレーチング・集水桝）1箇所を室の中央付近に置く。厨房機器図があればそちらを優先する ★
        n = max(1, round(A / 25.0))
        kinds = ["kitchen"] * n + ["hand"]
        out = [FixtureInsert(k, *(lambda p: (p.x, p.y))(ring.interpolate((i + 0.5) / len(kinds) * 0.5, normalized=True)),
                             "推定") for i, k in enumerate(kinds)]
        c = room.poly.representative_point()
        out.append(FixtureInsert("sump", c.x, c.y, "推定（床排水）"))
        return out
    if any(k in (room.name or "") for k in ("便房", "多目的", "福祉", "だれでも", "バリアフリー")):
        # 福祉型便房・多目的便所は1人用（大便器1・洗面器1）。オストメイト等は器具表で確認 ★
        kinds = ["wc_tank", "lav"]
        return [FixtureInsert(k, *(lambda p: (p.x, p.y))(ring.interpolate((i + 0.5) / 2 * 0.5, normalized=True)),
                              "推定") for i, k in enumerate(kinds)]
    # 便器（大＋小）約4m2に1台、男子は4割を大便器・残りを小便器、洗面器は女子 便器2台に1台・男子 3台に1台
    # （吉岡店 器具表で較正: 客用男17.7m2=大2小3洗1 / 客用女17.5m2=大4洗2 / 従業員男8.4m2=大1小2洗1）★
    n = max(1, round(A / 4.0))
    male = "男" in (room.name or "")
    if male:
        nw = max(1, round(n * 0.4))
        kinds = ["wc_tank"] * nw + ["urinal"] * (n - nw)
        kinds += ["lav"] * max(1, n // 3)
    else:
        kinds = ["wc_tank"] * n + ["lav"] * max(1, n // 2)
    return [FixtureInsert(k, *(lambda p: (p.x, p.y))(ring.interpolate((i + 0.5) / len(kinds) * 0.5, normalized=True)),
                          "推定") for i, k in enumerate(kinds)]


def _assign_sp(plan, points):
    """意匠図に描かれたヘッドを室ごとに分ける {室の id: [(x, y)]}。室の外（ポーチの庇の下など）の物は、いちばん近い室に付ける。"""
    out = {}
    for x, y in points:
        p = Point(x, y)
        room = min(plan.rooms, key=lambda r: r.poly.distance(p), default=None)
        if room is not None:
            out.setdefault(room.id, []).append((x, y))
    return out


def _heads_inside(plan, terms):
    """斜めの外壁の近くで、柱の割り付けの点が建物の外に出たヘッドを、壁から 0.3m 内側へ寄せる（新唐津: 倉庫の斜めの壁で 0.7m 外に出て、管がつながらなかった）。"""
    heads = [t for t in terms.get("SP", []) if t.label != "補助散水栓"]
    outline = getattr(plan, "outline", None)
    inner = outline.buffer(-300) if heads and outline is not None else None
    if inner is None or inner.is_empty:
        return 0
    n = 0
    for t in heads:
        p = Point(t.x, t.y)
        if not outline.contains(p):
            q = nearest_points(inner, p)[0]
            t.x, t.y, n = q.x, q.y, n + 1
    return n


def _fill_sp_gaps(plan, designs, terms, drawn=False):
    """法令順守版: 意匠図のヘッドや柱の通り芯に合わせた並べ方で散水が届かない所（0.3m2以上。selfcheck と同じ基準）に、ヘッドを足す。"""
    heads = [t for t in terms["SP"] if t.label != "補助散水栓"]
    if not heads:
        return
    cover = unary_union([Point(t.x, t.y).buffer(t.radius, 32) for t in heads])
    by_id = {}
    for t in heads:
        by_id.setdefault(t.room_id, t)
    for d in designs:
        room = d.room
        if room.id not in by_id:
            continue
        gap, n = room.poly.difference(cover), 0
        # 小さな三角の残りも合わせて 0.3m2 以上になるので、大きい所から、残りが基準を下回るまで足す
        while gap.area >= 0.3e6 and n < 20:
            g = max(getattr(gap, "geoms", [gap]), key=lambda q: q.area)
            p = g.representative_point()
            inner = room.poly.buffer(-300)
            if not inner.is_empty and not inner.contains(p):       # 壁から0.3m離す
                q = inner.exterior if inner.geom_type == "Polygon" else inner
                p = q.interpolate(q.project(p)) if hasattr(q, "interpolate") and q.geom_type == "LinearRing" else p
            r = by_id[room.id].radius
            terms["SP"].append(Terminal("SP", p.x, p.y, room.id, 1, "SPヘッド", radius=r))
            c = Point(p.x, p.y).buffer(r, 32)
            cover, gap, n = cover.union(c), gap.difference(c), n + 1
        if n:
            d.sp_heads += n
            d.warnings.append(f"法令順守版: {'意匠図のヘッド' if drawn else '柱の通り芯に合わせた並べ方'}では散水が届かない所があるため、ヘッドを {n} 個足しました（消防法施行令12条2項2号・施行規則13条の2の水平距離）。")


# 補助散水栓: 意匠図にこの数以上描かれていれば、全部描かれている図と見て増やさない（富田林・天理嘉幡は6か所、関片倉は1か所だけ描かれていた）
AUX_DRAWN_ALL = 3
AUX_FRONT = ("風除室", "客用", "便房", "休憩")       # 正面側の室。描かれた補助散水栓の円から外れていれば足す
AUX_NOT_IN = ("冷蔵", "冷凍", "掃除", "金庫", "保管庫", "ポンプ室", "生ごみ", "生ゴミ", "ゴミ")


def _fewer_hydrants(chosen, cands, ok, S, C, r_mm, n_fixed):
    """補助散水栓を1か所ずつ選んだ後で、2か所を1か所に置き換えても全部包めるなら、少ない方に直す（図面の位置の n_fixed か所は動かさない）。

    1か所ずつ選ぶと、先に置いた物のせいで最後に小さな漏れが残り、1か所多くなる（三田・箕面森町・都農・嬉野: 7か所 → 6か所。答えは 6・6・6・5）。"""
    import numpy as np
    from itertools import combinations
    if not len(S):
        return chosen
    idx = np.flatnonzero(ok)
    D = np.hypot(C[idx, None, 0] - S[None, :, 0], C[idx, None, 1] - S[None, :, 1]) <= r_mm
    better = True
    while better:
        better = False
        d = np.array([np.hypot(S[:, 0] - p.x, S[:, 1] - p.y) <= r_mm for p, _ in chosen])
        for out in combinations(range(n_fixed, len(chosen)), 2):
            left = ~np.delete(d, out, axis=0).any(axis=0)          # この2か所を外すと届かなくなる点
            hit = np.flatnonzero(D[:, left].all(axis=1))
            if len(hit):
                chosen = [c for k, c in enumerate(chosen) if k not in out] + [cands[idx[hit[0]]]]
                better = True
                break
    return chosen


def _place_hydrants(plan: Plan, r_mm: float, area=None, fixed=(), spots=None, extra=()):
    """廊下等の共用部の壁際に、階の全域（area指定時はその室群）を半径rで包含するよう貪欲法で配置する。

    spots を渡すと、まずその室の壁際だけから選び、届かない所が残ったときに全部の候補から足す。"""
    floor = unary_union([rm.poly for rm in (area or plan.rooms)])
    cands = []
    for rm in plan.rooms:
        if rm.use in ("corridor", "stair") or rm.use == "unknown":
            g0 = rm.poly.buffer(-300)
            b = g0.exterior if g0.geom_type == "Polygon" and not g0.is_empty else None
            if b is None:
                continue
            n = max(4, int(b.length / 2000))
            cands += [(b.interpolate(i / n, normalized=True), rm.id) for i in range(n)]
    if area is not None:
        # 対象範囲内の室の壁際も候補に加える（売場の柱・壁際など）
        for rm in area:
            g = rm.poly.buffer(-300)
            if g.geom_type == "Polygon" and not g.is_empty:
                n = max(4, int(g.exterior.length / 3000))
                cands += [(g.exterior.interpolate(i / n, normalized=True), rm.id) for i in range(n)]
    if not cands:
        cands = [(rm.poly.representative_point(), rm.id) for rm in plan.rooms]
    # 被覆チェック用サンプル点（1m格子）
    import numpy as np
    from shapely import contains_xy
    minx, miny, maxx, maxy = floor.bounds
    gx, gy = np.meshgrid(np.arange(minx, maxx, 1000.0), np.arange(miny, maxy, 1000.0))
    gx, gy = gx.ravel(), gy.ravel()
    m = contains_xy(floor, gx, gy)
    S = S0 = np.r_[np.c_[gx[m], gy[m]], np.array(extra, float).reshape(-1, 2)]
    C = np.array([(p.x, p.y) for p, _ in cands])
    cen = floor.centroid   # 被覆数が同じなら階の中心に近い（共用部中央の）位置を優先
    dc = np.hypot(C[:, 0] - cen.x, C[:, 1] - cen.y)
    chosen = []
    ok = None if spots is None else np.isin([rid for _, rid in cands], [rm.id for rm in spots])
    for x, y in fixed or ():       # 図面に位置のあるものを先に置く
        p = Point(x, y)
        chosen.append((p, min(plan.rooms, key=lambda r: r.poly.distance(p)).id))
        if len(S):
            S = S[np.hypot(S[:, 0] - x, S[:, 1] - y) > r_mm]
    while len(S):
        D = np.hypot(C[:, None, 0] - S[None, :, 0], C[:, None, 1] - S[None, :, 1]) <= r_mm
        cnt = D.sum(axis=1)
        if cnt.max() == 0:
            break
        if ok is not None and (cnt * ok).max() > 0:
            cnt = cnt * ok
        i = int(np.lexsort((dc, -cnt))[0])
        chosen.append(cands[i])
        S = S[~D[i]]
    if spots is not None:              # 後から置いた物で全部包めるようになった先の物は、置かない（桜井粟殿: 小さな漏れのために4か所が近くに並んだ）
        d = np.array([np.hypot(S0[:, 0] - p.x, S0[:, 1] - p.y) <= r_mm for p, _ in chosen])
        keep = list(range(len(chosen)))
        for i in sorted(range(len(fixed or ()), len(chosen)), key=lambda i: d[i].sum()):
            rest = [k for k in keep if k != i]
            if rest and not (d[i] & ~d[rest].any(axis=0)).any():
                keep = rest
        chosen = _fewer_hydrants([chosen[k] for k in keep], cands, ok, S0, C, r_mm, len(fixed or ()))
    if not extra and area is not None and chosen:
        # 1m の格子では室の隅の漏れが見えない（月寒の青果冷蔵庫）。0.3m² を超えて残る室があれば、その隅も点に加えて置き直す
        cover = unary_union([p.buffer(r_mm - 20, 32) for p, _ in chosen])
        left = [g for g in (rm.poly.difference(cover) for rm in area) if g.area > 3e5]
        if left:
            pts = [q for g in left for h in getattr(g, "geoms", [g]) for q in h.convex_hull.exterior.coords]
            return _place_hydrants(plan, r_mm, area, fixed, spots, pts)
    return [Terminal("FH", p.x, p.y, rid, 1, "消火栓", radius=r_mm) for p, rid in chosen]
