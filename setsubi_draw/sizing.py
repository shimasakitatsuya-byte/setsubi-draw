"""管径・ダクトサイズの算定。"""
from __future__ import annotations
import math
from . import owner_std, rules


def hunter_flow(fu: float, flush_valve: bool) -> float:
    """器具給水負荷単位 → 同時使用流量 [L/min]（線形補間）"""
    col = 1 if flush_valve else 2
    tbl = rules.HUNTER
    if fu <= tbl[0][0]:
        return tbl[0][col] * max(fu, 0.5) / tbl[0][0]
    for a, b in zip(tbl, tbl[1:]):
        if fu <= b[0]:
            t = (fu - a[0]) / (b[0] - a[0])
            return a[col] + t * (b[col] - a[col])
    return tbl[-1][col] * fu / tbl[-1][0]


def water_size(fu: float, flush_valve: bool, min_size: int = 15) -> tuple[int, float]:
    q = hunter_flow(fu, flush_valve) / 60000  # m3/s
    for a, d in rules.PIPE_ID.items():
        if a < min_size:
            continue
        v = q / (math.pi * (d / 1000) ** 2 / 4)
        if v <= rules.WATER_V_MAX:
            return a, q * 60000
    return max(rules.PIPE_ID), q * 60000


def drain_size(dfu: float, min_size: int = 40) -> tuple[int, str]:
    for a, mx in rules.DRAIN_BRANCH_MAX:
        if a >= min_size and dfu <= mx:
            break
    for lim, s in rules.DRAIN_SLOPE:
        if a <= lim:
            return a, s
    return a, "1/200"


def vent_size(drain_a: int) -> int:
    for a, _ in rules.DRAIN_BRANCH_MAX:
        if a >= max(rules.VENT_MIN, drain_a / 2):
            return a
    return drain_a


def hood_duct_size(q_m3h: float, warm: bool = False) -> str:
    """フード1台に1本の排気ダクト（TRIAL）。風速 HOOD_DUCT_V 以下で選び、HOOD_DUCT_MIN より細くしない。
    温暖地の大きい店（warm）の惣菜のフードは角ダクト（owner_std.HOOD_RECT）。"""
    side = next((s for q, s in owner_std.HOOD_RECT if q_m3h <= q), 0) if warm else 0
    if side:
        return f"{side}x{side}"
    d = math.sqrt(4 * q_m3h / 3600 / owner_std.HOOD_DUCT_V / math.pi) * 1000
    fit = [s for s in rules.SPIRAL_D if s >= max(d, owner_std.HOOD_DUCT_MIN) and s <= rules.DUCT_MAX_H]
    return f"φ{fit[0]}" if fit else duct_size(q_m3h, True)


def duct_size(q_m3h: float, main: bool) -> str:
    v = rules.DUCT_V_MAIN if main else rules.DUCT_V_BRANCH
    area = q_m3h / 3600 / v           # m2
    d = math.sqrt(4 * area / math.pi) * 1000
    for s in rules.SPIRAL_D:
        if s >= d and s <= rules.DUCT_MAX_H:
            return f"φ{s}"
    # 矩形ダクト（高さ制限, 50mm刻み）
    hgt = rules.DUCT_MAX_H
    w = math.ceil(area * 1e6 / hgt / 50) * 50
    return f"{w}x{hgt}"


def sprinkler_size(n: int) -> int:
    for a, mx in rules.SP_PIPE:
        if n <= mx:
            return a
    return 100


def refrigerant_size(kw: float) -> str:
    for lim, liq, gas in rules.REFRIGERANT_PIPE:
        if kw <= lim:
            return f"{liq}/{gas}"
    return rules.REFRIGERANT_PIPE[-1][1] + "/" + rules.REFRIGERANT_PIPE[-1][2]


def drain_ac_size(kw: float) -> int:
    # 空調ドレン: 冷房能力に応じた慣用値 ★
    return 25 if kw <= 14 else 32 if kw <= 45 else 40 if kw <= 90 else 50
