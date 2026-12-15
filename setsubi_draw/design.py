"""室ごとの設計値算定（法規・基準）と末端機器の配置。"""
from __future__ import annotations
import math
from dataclasses import dataclass, field

from shapely.geometry import Point
from shapely.ops import unary_union

from .model import Plan, Room, Terminal
from . import rules


@dataclass
class Options:
    building: str = "fireproof"       # 耐火建築物: fireproof / fireproof_hs / other
    sprinkler: bool = True            # スプリンクラー設置対象か（消防法施行令12条の判定は設計者）
    special_building: bool = False    # 特殊建築物（令20条の2 N≦3）
    kitchen_kw: float = 20.0          # 厨房の火気使用器具 燃料消費量 [kW]
    hood_coef: int = rules.FIRE_ROOM_COEF
    ceiling_h: float = 2.7            # 天井高 [m]
    hot_water: bool = True            # 中央式給湯を作図するか
    drain_for_ac: bool = True         # 空調ドレン管を作図するか


@dataclass
class RoomDesign:
    room: Room
    vent_req_m3h: float = 0.0
    vent_basis: str = ""
    exhaust_m3h: float = 0.0
    exhaust_basis: str = ""
    cooling_kw: float = 0.0
    indoor_units: list = field(default_factory=list)
    sp_heads: int = 0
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
                pts.append((p.x, p.y))
    for _ in range(50):
        cover = unary_union([Point(p).buffer(r_mm, 32) for p in pts]) if pts else Point(0, 0).buffer(0)
        rest = room.poly.difference(cover)
        if rest.area < 1e4:   # 0.01m2未満は誤差
            break
        g = max(rest.geoms, key=lambda g: g.area) if hasattr(rest, "geoms") else rest
        c = g.representative_point()
        pts.append((c.x, c.y))
    return pts


def design_rooms(plan: Plan, opt: Options):
    designs: list[RoomDesign] = []
    terms: dict[str, list[Terminal]] = {k: [] for k in rules.SYSTEMS}
    h = opt.ceiling_h
    for room in plan.rooms:
        d = RoomDesign(room)
        A = room.area_m2
        u = room.use
        if u == "unknown":
            d.warnings.append("室名が判定できません（室名文字を確認）。設備は配置していません。")

        # ---- 換気（居室）
        if u in rules.HABITABLE:
            N = rules.OCCUPANT_AREA_N.get(u, 10.0)
            N = min(N, 3.0 if opt.special_building else 10.0)
            v1 = 20 * A / N
            n = rules.SICKHOUSE_N.get(u, rules.SICKHOUSE_N_DEFAULT)
            v2 = n * A * h
            d.vent_req_m3h = math.ceil(max(v1, v2) / 10) * 10
            d.vent_basis = (f"令20条の2: 20×{A:.1f}/{N:g}={v1:.0f} / 令20条の8: {n}×{A:.1f}×{h}={v2:.0f}"
                            f" → {d.vent_req_m3h:.0f} m3/h")
        if u == "kitchen":
            v = opt.hood_coef * rules.FIRE_ROOM_K * opt.kitchen_kw
            d.exhaust_m3h = math.ceil(v / 10) * 10
            d.exhaust_basis = (f"令20条の3・昭45建告1826: {opt.hood_coef}KQ = {opt.hood_coef}×"
                               f"{rules.FIRE_ROOM_K}×{opt.kitchen_kw}kW → {d.exhaust_m3h:.0f} m3/h")
            d.warnings.append("厨房の火気使用量Qは仮定値。器具リストで要確認。")
        elif u in rules.EXHAUST_ACH:
            ach = rules.EXHAUST_ACH[u]
            d.exhaust_m3h = max(50, math.ceil(ach * A * h / 10) * 10)
            d.exhaust_basis = f"慣用値 {ach:g}回/h × {A:.1f}m2 × {h}m → {d.exhaust_m3h:.0f} m3/h"
        elif u in rules.HABITABLE:
            d.exhaust_m3h = d.vent_req_m3h   # 第1種換気（全熱交換器）として給排バランス

        if d.vent_req_m3h:
            n_g = max(1, math.ceil(d.vent_req_m3h / rules.TERMINAL_MAX_M3H))
            for (x, y) in _grid_points(room, n_g, 300):
                terms["OA"].append(Terminal("OA", x + 400, y, room.id, d.vent_req_m3h / n_g, "SA"))
        if d.exhaust_m3h:
            n_g = max(1, math.ceil(d.exhaust_m3h / rules.TERMINAL_MAX_M3H))
            for (x, y) in _grid_points(room, n_g, 300):
                terms["EA"].append(Terminal("EA", x - 400, y, room.id, d.exhaust_m3h / n_g, "EA"))

        # ---- 空調（ビル用マルチ）
        if u in rules.HABITABLE:
            kw = A * rules.COOLING_W_PER_M2.get(u, 150) / 1000
            d.cooling_kw = kw
            n = max(1, math.ceil(A / rules.INDOOR_UNIT_MAX_AREA), math.ceil(kw / rules.INDOOR_UNIT_KW[-1]))
            unit = next(c for c in rules.INDOOR_UNIT_KW if c >= kw / n - 1e-6) if kw / n <= rules.INDOOR_UNIT_KW[-1] else rules.INDOOR_UNIT_KW[-1]
            for (x, y) in _grid_points(room, n, 600):
                d.indoor_units.append((x, y, unit))
                terms["R"].append(Terminal("R", x, y + 300, room.id, unit, f"{unit}kW"))
                if opt.drain_for_ac:
                    terms["DR"].append(Terminal("DR", x + 300, y + 300, room.id, unit, "DR"))

        # ---- 衛生器具
        if room.fixtures:
            far = None
            for f in room.fixtures:
                name, fu, dfu, wmin, dmin, hot = rules.FIXTURES[f.kind]
                terms["CW"].append(Terminal("CW", f.x, f.y, room.id, fu, name, wmin))
                if hot and opt.hot_water:
                    terms["HW"].append(Terminal("HW", f.x + 150, f.y, room.id, fu * 0.75, name, 15))
                terms["D"].append(Terminal("D", f.x, f.y - 150, room.id, dfu, name, dmin))
                far = f
            # ループ通気: 室内の最上流器具から通気を取り出す
            terms["V"].append(Terminal("V", far.x - 150, far.y - 150, room.id, 0, "通気", rules.VENT_MIN))
        elif u in ("toilet", "pantry", "kitchen", "bath"):
            d.warnings.append("水回り室ですが衛生器具が図面から検出できません（ブロック名/文字を確認）。")

        # ---- スプリンクラー（消防法施行規則13条の2）
        if opt.sprinkler and u not in rules.SP_EXEMPT_USES and u != "unknown":
            r = rules.SP_RADIUS[opt.building] * 1000
            pts = _sprinkler_points(room, r)
            d.sp_heads = len(pts)
            for (x, y) in pts:
                terms["SP"].append(Terminal("SP", x, y, room.id, 1, "SPヘッド"))
        designs.append(d)
    return designs, terms
