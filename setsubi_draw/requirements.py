"""建物条件から、必要な設備を法令に基づいて自動判定する。

判定は主要な条文の一般規定による一次判定であり、緩和・特例（令32条、各種告示、
条例、所轄消防の指導）は反映しきれない。最終判断は所轄行政庁・消防署との協議による。
"""
from __future__ import annotations
from dataclasses import dataclass

from .conditions import BuildingConditions, FloorInfo, SPECIFIC_USES


@dataclass
class Judgement:
    key: str          # SP / FH(屋内消火栓) / AFA(自火報) / SE(排煙) / VENT / HW / AC
    name: str
    required: bool
    basis: str


def _in(use, *keys):
    """項の一致判定。"1" は "1イ""1ロ" に一致し、"15" には一致しない。"""
    return any(use == k or (use.startswith(k) and not use[len(k)].isdigit()) for k in keys)


def sprinkler(c: BuildingConditions, f: FloorInfo, floor_area: float) -> Judgement:
    u, A = c.fire_use, c.total_area
    one_story = c.floors_above <= 1 and c.floors_below == 0
    r = []
    if _in(u, "6イ", "6ロ"):
        r.append("令12条1項1号: (6)項イ・ロ（病院・入所施設等）は原則全部（一部除外規定あり）")
    if _in(u, "4") and A >= 3000 and not one_story:
        r.append(f"令12条1項4号: (4)項 平屋以外で延べ{A:.0f}m2≧3000m2")
    if _in(u, "1", "2", "3", "5イ", "6", "9イ") and A >= 6000 and not one_story:
        r.append(f"令12条1項3号: 特定用途 平屋以外で延べ{A:.0f}m2≧6000m2")
    if u == "16イ" and A >= 3000:
        r.append("令12条1項10号: (16)項イ 特定用途部分3000m2以上（部分の床面積で要確認）")
    if (f.level < 0 or f.windowless) and _in(u, "1", "2", "3", "4", "5イ", "6", "9イ") and floor_area >= 1000:
        r.append(f"令12条1項11号: 地階・無窓階で床面積{floor_area:.0f}m2≧1000m2")
    if 4 <= f.level <= 10 and _in(u, "1", "2", "3", "4", "5イ", "6", "9イ"):
        lim = 1000 if _in(u, "2", "4") else 1500
        if floor_area >= lim:
            r.append(f"令12条1項11号: 4〜10階の階で床面積{floor_area:.0f}m2≧{lim}m2")
    if f.level >= 11:
        r.append("令12条1項12号: 地階を除く階数11以上の建築物の11階以上の階")
    if u == "14" and c.ceiling_h > 10 and A >= 700:
        r.append("令12条1項5号: ラック式倉庫 天井高10m超・延べ700m2以上")
    return Judgement("SP", "スプリンクラー設備", bool(r), " / ".join(r) or "令12条の設置基準に該当しない")


def hydrant(c: BuildingConditions, f: FloorInfo, floor_area: float, sp: bool) -> Judgement:
    u = c.fire_use
    if _in(u, "1"):
        base, fl = 500, 100
    elif _in(u, "11", "15", "16ロ"):
        base, fl = 1000, 200
    else:
        base, fl = 700, 150
    k = 1
    if c.structure == "fireproof":
        k = 3 if c.interior_finish else 2
    elif c.structure == "quasi" and c.interior_finish:
        k = 2
    r = []
    if c.total_area >= base * k:
        r.append(f"令11条1項: 延べ{c.total_area:.0f}m2≧{base}m2×{k}（令11条2項 構造・内装による倍読み）")
    if (f.level < 0 or f.windowless or f.level >= 4) and floor_area >= fl * k:
        r.append(f"令11条1項6号: 地階・無窓階・4階以上の階で床面積{floor_area:.0f}m2≧{fl}m2×{k}")
    req = bool(r)
    if req and sp:
        return Judgement("FH", "屋内消火栓設備", False,
                         " / ".join(r) + " → 令11条4項: スプリンクラー有効範囲内は設置免除")
    return Judgement("FH", "屋内消火栓設備", req, " / ".join(r) or "令11条の設置基準に該当しない")


def fire_alarm(c: BuildingConditions, f: FloorInfo, floor_area: float) -> Judgement:
    u, A = c.fire_use, c.total_area
    r = []
    if _in(u, "5イ", "6ロ", "2ニ") or u == "6イ":
        r.append("令21条1項1号: 全部")
    elif _in(u, "1", "2", "3", "4", "6", "16イ") and A >= 300:
        r.append(f"令21条1項3号: 延べ{A:.0f}m2≧300m2")
    elif _in(u, "5ロ", "7", "8", "9ロ", "10", "12", "13イ", "14") and A >= 500:
        r.append(f"令21条1項4号: 延べ{A:.0f}m2≧500m2")
    elif A >= 1000:
        r.append(f"令21条1項7号: 延べ{A:.0f}m2≧1000m2")
    if (f.level < 0 or f.windowless or f.level >= 3) and floor_area >= 300:
        r.append(f"令21条1項11号: 地階・無窓階・3階以上の階で床面積{floor_area:.0f}m2≧300m2")
    if f.level >= 11:
        r.append("令21条1項14号: 11階以上の階")
    return Judgement("AFA", "自動火災報知設備（電気設備・感知器配置は別途）", bool(r),
                     " / ".join(r) or "令21条の設置基準に該当しない")


def smoke_exhaust(c: BuildingConditions, f: FloorInfo, floor_area: float) -> Judgement:
    """建築基準法施行令126条の2"""
    A = c.total_area
    r = []
    if c.special_building and A > 500:
        r.append(f"令126条の2第1項: 特殊建築物で延べ{A:.0f}m2>500m2")
    if c.floors_above + c.floors_below >= 3 and A > 500:
        r.append(f"令126条の2第1項: 階数3以上で延べ{A:.0f}m2>500m2")
    if A > 1000:
        r.append(f"令126条の2第1項: 延べ{A:.0f}m2>1000m2（床面積200m2超の居室）")
    if f.windowless:
        r.append("令126条の2第1項: 排煙上の無窓居室（令116条の2第1項2号）")
    if _in(c.fire_use, "7"):
        return Judgement("SE", "排煙設備", False, "令126条の2第1項2号: 学校等は適用除外")
    method = "自然排煙（開放可能部分≧床面積1/50, 令126条の3第1項3号）" if c.smoke_natural else \
        "機械排煙（令126条の3第1項9号: 120m3/min以上かつ1m3/min・m2以上）"
    return Judgement("SE", "排煙設備", bool(r) and not c.smoke_natural,
                     (" / ".join(r) + " → " + method) if r else "令126条の2の設置基準に該当しない")


def judge(c: BuildingConditions, f: FloorInfo, floor_area: float, has_hot_fixtures: bool) -> dict:
    sp = sprinkler(c, f, floor_area)
    out = {
        "SP": sp,
        "FH": hydrant(c, f, floor_area, sp.required),
        "AFA": fire_alarm(c, f, floor_area),
        "SE": smoke_exhaust(c, f, floor_area),
        "VENT": Judgement("VENT", "機械換気（居室・便所等）", True,
                          "建基法28条2項・3項, 令20条の2, 令20条の8（シックハウス: 全居室に24時間換気）"),
        "AC": Judgement("AC", "空気調和設備", True, "居室の温熱環境確保（建築物衛生法 令2条: 延べ3000m2以上の特定建築物は基準適合が必要）"
                        if c.total_area >= 3000 else "居室の温熱環境確保（設計方針）"),
        "HW": Judgement("HW", "給湯設備",
                        c.hot_water != "none" and (c.hot_water != "auto" or has_hot_fixtures),
                        "洗面器・流し等の湯栓のある器具を検出" if has_hot_fixtures else "湯栓のある器具なし"),
    }
    for k, v in c.force.items():   # 入力画面からの上書き
        if k in out:
            out[k].required = bool(v)
            out[k].basis += "（設計者指定により上書き）"
    return out
