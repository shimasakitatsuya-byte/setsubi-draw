"""建物条件から、必要な設備を法令に基づいて自動判定する。

判定は主要な条文の一般規定による一次判定であり、緩和・特例（令32条、各種告示、
条例、所轄消防の指導）は反映しきれない。最終判断は所轄行政庁・消防署との協議による。
"""
from __future__ import annotations
from dataclasses import dataclass

from . import rules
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
    """消防法施行令12条1項（e-Gov 現行条文の構成に準拠）"""
    u, A = c.fire_use, c.total_area
    one_story = c.floors_above <= 1 and c.floors_below == 0
    SP_USES = ("1", "2", "3", "4", "5イ", "6", "9イ")
    r = []
    if _in(u, "6イ", "6ロ"):
        r.append("令12条1項1号: (6)項イ(1)(2)・ロ（病院・入所施設等）は原則全部（延焼抑制構造等の除外あり）")
    if u == "1イ" or u == "1ロ":
        r.append("令12条1項2号: (1)項の舞台部（地階・無窓階・4階以上300m2、その他500m2以上）は要確認")
    if (_in(u, *SP_USES) or u == "16イ") and c.floors_above >= 11:
        r.append("令12条1項3号: 地階を除く階数11以上（全階）")
    elif _in(u, *SP_USES) and not one_story:
        lim = 3000 if (_in(u, "4") or u == "6イ") else 6000
        if A >= lim:
            r.append(f"令12条1項4号: 平屋建以外で床面積合計{A:.0f}m2≧{lim}m2")
    if _in(u, "14") and c.ceiling_h > 10 and A >= 700:
        r.append("令12条1項5号: ラック式倉庫 天井高10m超・延べ700m2以上")
    if u == "16イ" and A >= 3000:
        r.append("令12条1項10号: (16)項イ 特定用途部分3000m2以上の階（部分の床面積で要確認）")
    if _in(u, *SP_USES) and (f.level < 0 or f.windowless) and floor_area >= 1000:
        r.append(f"令12条1項11号: 地階・無窓階で床面積{floor_area:.0f}m2≧1000m2")
    if _in(u, *SP_USES) and 4 <= f.level <= 10:
        lim = 1000 if _in(u, "2", "4") else 1500
        if floor_area >= lim:
            r.append(f"令12条1項11号: 4〜10階の階で床面積{floor_area:.0f}m2≧{lim}m2")
    if f.level >= 11:
        r.append("令12条1項12号: 11階以上の階")
    if not r and _in(u, "4") and one_story and A >= 3000:
        return Judgement("SP", "スプリンクラー設備", False,
                         f"令12条1項4号は平屋建を除くため法令上は不要（延べ{A:.0f}m2）。条例・行政指導・施主標準で設置する場合あり")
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
    if getattr(c, "evac_verified", False):
        return Judgement("SE", "排煙設備", False, ((" / ".join(r) + " → ") if r else "") +
                         "令129条の2（全館避難安全検証法）により令126条の2・126条の3を適用除外"
                         "（法規チェックリスト）。区画・内装等の検証条件は意匠側で確認")
    method = "自然排煙（開放可能部分≧床面積1/50, 令126条の3第1項3号）" if c.smoke_natural else \
        "機械排煙（令126条の3第1項9号: 120m3/min以上かつ1m3/min・m2以上）"
    return Judgement("SE", "排煙設備", bool(r) and not c.smoke_natural,
                     (" / ".join(r) + " → " + method) if r else "令126条の2の設置基準に該当しない")


def hygiene_building(c: BuildingConditions) -> bool:
    """ビル管理法（建築物衛生法）の特定建築物に当たるか（店舗・事務所等で延べ 3,000m2 以上）。"""
    return c.fire_use in rules.BLDG_HYGIENE_USES and c.total_area >= rules.BLDG_HYGIENE_AREA


def judge(c: BuildingConditions, f: FloorInfo, floor_area: float, has_hot_fixtures: bool) -> dict:
    sp = sprinkler(c, f, floor_area)
    out = {
        "SP": sp,
        "FH": hydrant(c, f, floor_area, sp.required),
        "AFA": fire_alarm(c, f, floor_area),
        "SE": smoke_exhaust(c, f, floor_area),
        "VENT": Judgement("VENT", "機械換気（居室・便所等）", True,
                          "建基法28条2項・3項, 令20条の2, 令20条の8（シックハウス: 全居室に24時間換気）"),
        "AC": Judgement("AC", "空気調和設備", True, "居室の温熱環境確保（設計方針）。ビル管理法の特定建築物（店舗等で延べ3000m2以上）→ 空気環境の基準（「2-2」の表）を満たす計画とする"
                        if hygiene_building(c) else "居室の温熱環境確保（設計方針）"),
        "HW": Judgement("HW", "給湯設備",
                        c.hot_water != "none" and (c.hot_water != "auto" or has_hot_fixtures),
                        "洗面器・流し等の湯栓のある器具を検出" if has_hot_fixtures else "湯栓のある器具なし"),
    }
    # 条例・行政指導・施主標準・令32条特例（一般規定の判定を上書き）
    hint = getattr(c, "_fire_hint", None)
    for rule in c.local_rules:
        k = rule.get("key")
        if k == "SP" and hint and hint[0] == "FH" and rule.get("soft", "標準" in str(rule.get("basis", ""))):
            # 施主標準（TRIAL標準）の SP は図面の「屋内消火栓に変更」の記載を優先して適用しない
            out["SP"].basis += f" → 【追加ルール（施主標準のSP）は適用しない】平面図に「{hint[1][:30]}」の記載 → 屋内消火栓設備とする"
            continue
        if k in out:
            out[k].required = bool(rule.get("required", True))
            out[k].basis += f" → 【追加ルール】{rule.get('basis', '')}"
    # 特記仕様書・設計者指定（最優先）
    for k, v in c.force.items():
        if k in out:
            prev = out[k].required
            out[k].required = bool(v)
            why = c.force_basis.get(k, "設計者指定")
            out[k].basis += f" → 【{why}】により{'必要' if v else '不要'}" + ("" if prev == bool(v) else "（法令判定と異なる）")
    # SP設置で屋内消火栓免除（令11条4項）を、上書き後の結果で再評価
    if out["SP"].required and out["FH"].required and "FH" not in c.force:
        out["FH"].required = False
        out["FH"].basis += " → 令11条4項: スプリンクラー有効範囲内は設置免除"
    if hint and hint[0] == "FH" and not out["SP"].required and "FH" not in c.force:
        out["FH"].required = True
        if "令11条1項" not in out["FH"].basis:
            out["FH"].basis += " → 平面図の記載により屋内消火栓（易操作性1号）を設ける"
    if out["SP"].required and "令11条1項" in out["FH"].basis and \
            any(r.get("key") == "SP" and r.get("aux_hydrant") for r in c.local_rules):
        out["FH"].basis += ("。SPヘッドを設けない部分（便所・プレファブ等）は有効範囲外のため、"
                            "補助散水栓（規則13条の6第4項の基準）で包含して代替（所轄消防と協議）")
    return out
