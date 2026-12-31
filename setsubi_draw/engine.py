"""全体の処理フロー。

1フロア: 読込 → 室解析 → 必要設備の自動判定 → 設計値・機器配置 → ルーティング
          → サイズ決定 → 防火区画貫通の検出 → 断面納まりチェック
建物全体: 各階を処理 → 立管位置の整合チェック → 系統図（立管サイズ）
"""
from __future__ import annotations
import math
import os
import re
import unicodedata
from collections import defaultdict
import dataclasses
from dataclasses import dataclass, field

from shapely.ops import nearest_points, unary_union
from shapely.geometry import LineString, Point, Polygon

from . import laws, modes, owner_std, selfcheck, store_air
from . import io_input, analyze, design, router, sizing, rules, requirements, outdoor
from .conditions import BuildingConditions, FloorInfo
from .model import FixtureInsert, Plan, Route, Terminal

# 名前のない大きな室に当てはめる主用途（消防法施行令別表第一の項 → 室名・室用途）
MAIN_USE = {"4": ("店舗", "shop"), "3ロ": ("客席", "shop"), "15": ("事務室", "office"),
            "5ロ": ("住戸", "living"), "7": ("教室", "meeting"), "12イ": ("作業場", "workroom")}

PIPE_SYSTEMS = ["D", "CW", "HW", "V", "DR", "SP", "FH"]
DUCT_SYSTEMS = ["SE", "EA", "OA"]


@dataclass
class Penetration:
    x: float
    y: float
    system: str
    kind: str      # 防火区画 / 竪穴区画
    treatment: str


@dataclass
class SectionIssue:
    system: str
    x: float
    y: float
    message: str


@dataclass
class Result:
    plan: Plan
    designs: list
    floor: FloorInfo = None
    judgements: dict = field(default_factory=dict)
    routes: dict = field(default_factory=dict)        # system -> list[Route]
    warnings: list = field(default_factory=list)
    sources: dict = field(default_factory=dict)       # (x, y) -> [系統]
    penetrations: list = field(default_factory=list)
    section: list = field(default_factory=list)
    section_summary: list = field(default_factory=list)
    floor_loads: dict = field(default_factory=dict)   # 立管への負荷 {系統: 値}
    stack_xy: tuple | None = None
    kitchens: list = field(default_factory=list)       # 厨房図の読取り結果
    mode: str = ""                                     # 図面の種類（modes.py）
    marks: list = field(default_factory=list)          # 落としどころ版の印 (x, y, 系統, 文)


def _pick_shaft(plan: Plan, terms, warnings, uses=("ps",)):
    cands = [r for r in plan.rooms if r.use in uses] or [r for r in plan.rooms if r.use in ("ps", "ds", "machine")]
    if not terms:
        return None
    cx = sum(t.x for t in terms) / len(terms)
    cy = sum(t.y for t in terms) / len(terms)
    if cands:
        r = min(cands, key=lambda r: r.poly.centroid.distance(Point(cx, cy)))
        p = r.poly.representative_point()
        return (p.x, p.y)
    hints = [h for h in getattr(plan, "ps_hints", []) if plan.outline.buffer(500).contains(Point(h))]
    if hints and "ps" in uses:
        h = min(hints, key=lambda h: math.dist(h, (cx, cy)))
        warnings.append(f"PS が図面にありません。他の階のPS位置 ({h[0]:.0f},{h[1]:.0f}) にそろえて立管を通しました"
                        "（この階にもPSの確保が必要です）。")
        return h
    p = plan.outline.exterior.interpolate(plan.outline.exterior.project(Point(cx, cy)))
    warnings.append(f"{'/'.join(uses).upper()} が図面にありません。立管位置を外壁際 ({p.x:.0f},{p.y:.0f}) に仮置きしました。")
    return (p.x, p.y)


def _duct_h_mm(label: str) -> float:
    m = re.search(r"φ(\d+)", label)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+)x(\d+)", label)
    return float(m.group(2)) if m else 0.0


def run_floor(path: str, cond: BuildingConditions | None = None, floor: FloorInfo | None = None,
              res: float = 200.0, **load_kw) -> Result:
    cond = cond or BuildingConditions()
    floor = floor or (cond.floors[0] if cond.floors else FloorInfo())
    if getattr(floor, "fire_layers", None) and not load_kw.get("fire_layers"):
        load_kw = dict(load_kw, fire_layers=list(floor.fire_layers))
    if getattr(floor, "wall_layers", None) and not load_kw.get("wall_layers"):
        load_kw = dict(load_kw, wall_layers=list(floor.wall_layers))
    plan = io_input.load(path, **load_kw)
    off = getattr(floor, "offset", None)
    if off:
        io_input.translate(plan, off[0], off[1])
    # JWW（CADの室名文字がある図面）では、名前のない領域（外周の庇・寸法の囲み等）を主用途の室とみなさない
    # 冷蔵庫の両引き戸（有効2m＋枠）を開口として閉じられるよう、CAD図面では開口幅の上限を広げる
    is_cad = plan.source_type == "jww"
    from .model import Text
    for hx, hy, hn in getattr(floor, "label_hints", None) or []:
        _t = Text(float(hx) + (off[0] if off else 0), float(hy) + (off[1] if off else 0), hn, True)
        _t.hint = True      # 室名の補足は、室内の什器名・部門表示（例: 売場の「惣菜」）より優先する（GR大野城）
        plan.texts.append(_t)
    from shapely.geometry import LineString as _LS
    for pl in getattr(floor, "fire_polylines", None) or []:
        pts = [(float(x) + (off[0] if off else 0), float(y) + (off[1] if off else 0)) for x, y in pl]
        plan.fire_lines.extend(_LS([a, b]) for a, b in zip(pts[:-1], pts[1:]))
    for pl in getattr(floor, "wall_polylines", None) or []:
        pts = [(float(x) + (off[0] if off else 0), float(y) + (off[1] if off else 0)) for x, y in pl]
        plan.walls.extend(_LS([a, b]) for a, b in zip(pts[:-1], pts[1:]))
    plan.gondola_lines = []
    if getattr(floor, "gondola_layers", None) and path.lower().endswith((".jww", ".jwc")):
        from . import jww_reader as jr
        gd = jr.read(path)
        lay = set(floor.gondola_layers)
        for e in jr.entities_mm(gd):
            if e.kind == "line" and f"{getattr(e, 'topgroup', e.group):X}-{e.layer:X}" in lay:
                x0, y0, x1, y1 = e.data[:4]
                if off:
                    x0 += off[0]; x1 += off[0]; y0 += off[1]; y1 += off[1]
                if math.hypot(x1 - x0, y1 - y0) > 50:
                    plan.gondola_lines.append(_LS([(x0, y0), (x1, y1)]))
    analyze.detect_rooms(plan, default_use=None if is_cad else MAIN_USE.get(cond.fire_use),
                         door_max=2400.0 if is_cad else 2100.0)
    if is_cad and MAIN_USE.get(cond.fire_use):
        # 室名のない大きな領域（例: 売場。室名が面積表側にしか書かれていない図面）は主用途とみなす
        mname, muse = MAIN_USE[cond.fire_use]
        for r in plan.rooms:
            if r.use == "unknown" and not r.name and r.area_m2 >= 300:
                r.name, r.use = mname, muse
    dx_, dy_ = (off[0], off[1]) if off else (0.0, 0.0)
    if getattr(floor, "room_polys", None):
        analyze.rooms_from_polys(plan, [dict(s, poly=[(q[0] + dx_, q[1] + dy_) for q in s["poly"]]) for s in floor.room_polys])
    if getattr(floor, "fixture_points", None):
        from .model import FixtureInsert as _FI
        byr = defaultdict(list)
        for x, y, k in floor.fixture_points:
            p_ = Point(x + dx_, y + dy_)
            r = min(plan.rooms, key=lambda r: r.poly.distance(p_))
            if r.poly.distance(p_) > 600:
                raise ValueError(f"fixture_points の ({x}, {y}, {k}) がどの室にも入りません")
            byr[r.id]
            if k != "none":
                byr[r.id].append(_FI(k, p_.x, p_.y, "図面"))
        for r in plan.rooms:
            if r.id in byr:
                r.fixtures = byr[r.id]
                r.fixtures_given = True
    plan.ps_hints = list(getattr(cond, "_ps_hints", []))
    finish_notes = []
    if owner_std.is_trial(cond):
        n_ice = _ice_machines(plan)
        if n_ice:
            finish_notes.append(f"平面図の「製氷機」の文字 {n_ice} か所に、給水 {rules.FIXTURES['ice'][3]}A と排水 {rules.FIXTURES['ice'][4]}A を描きました"
                                "（苫小牧錦岡・桜井粟殿・御所・滝沢・敷戸の設備図は、どれも製氷機の給水と、外壁の外のトラップ付き桝への排水がある）。排水は排水口空間をとった間接排水にし、接続口の位置は機種の図で確かめてください。")
    if getattr(cond, "_finish", None) is not None:
        from . import finish_table
        finish_notes = finish_table.apply(plan, cond._finish, floor.level)
    if getattr(cond, "_fixtures", None) is not None:
        from . import fixture_table
        hit, miss = [], []
        for r in plan.rooms:
            c = cond._fixtures.lookup(r.name or "")
            if not c:
                continue
            r.fixtures = fixture_table.place(r, c)
            if r.use == "workroom" and not c.get("sump"):
                q = r.poly.representative_point()
                r.fixtures.append(FixtureInsert("sump", q.x, q.y, "床排水（作業室）"))
            hit.append(r.name)
        miss = [k for k in cond._fixtures.rooms if not any(cond._fixtures.lookup(r.name or "") is cond._fixtures.rooms[k]
                                                           for r in plan.rooms)]
        finish_notes.append(f"器具表: {len(hit)}室の器具の種類・台数を器具表から取りました（位置は推定）"
                            + (f"。平面図で見つからない室: {'・'.join(miss)}" if miss else ""))
    if getattr(cond, "_vent", None) is not None:
        hit = []
        for r in plan.rooms:
            v = cond._vent.lookup(r.name or "")
            if v:
                r.vent_table = v
                hit.append(r.name)
        finish_notes.append(f"換気機器表: {len(hit)}室の換気量を機器表の風量にしました（{'・'.join(hit)}）")
    if getattr(cond, "law_checklist", "") and cond.law_checklist.lower().endswith((".jww", ".jwc")):
        import unicodedata
        try:
            at = _read_area_table(cond.law_checklist)
        except Exception:
            at = {}
        norm = lambda s: re.sub(r"[\s（）()]", "", unicodedata.normalize("NFKC", s or ""))
        cnt = {}
        for r in plan.rooms:
            cnt[norm(r.name)] = cnt.get(norm(r.name), 0) + 1
        hit = []
        for r in plan.rooms:
            k = norm(r.name)
            v = next((a for n, a in at.items() if norm(n) == k), None)
            # 図面の線で室が割れて小さく読めたときだけ（面積表の方が15%以上大きい・同名の室が1つ）
            if v and cnt.get(k) == 1 and v > r.area_m2 * 1.15 and v < r.area_m2 * 4:
                hit.append(f"{r.name} {r.area_m2:.1f}→{v:.1f}")
                r.area_table = v
        if hit:
            finish_notes.append("面積表: 図面の線（プレハブ・作業台等）で室が割れて小さく読めた室は、換気・空調・器具の計算に"
                                "面積表の床面積（壁芯）を使いました: " + "・".join(hit))
    plan.site = None
    if getattr(cond, "site_plan", "") and floor.level == min(f.level for f in cond.floors):
        from . import site_reader
        try:
            pt = [(t.text, (t.x, t.y)) for t in list(plan.texts) + list(getattr(plan, "other_texts", []))]
            plan.site = site_reader.read(cond.site_plan, pt, getattr(cond, "site_offset", None))
            finish_notes.append(plan.site["note"])
            if plan.site.get("septic") and not cond.septic:
                cond.septic = True
                finish_notes.append("配置図に「浄化槽」があり公設汚水桝がないため、汚水・雑排水の放流先を合併浄化槽としました。")
        except Exception as ex:
            finish_notes.append(f"配置図を読めませんでした: {ex}")
    pick_ = outdoor.pick_sewer(plan, cond) if floor.level == min(f.level for f in cond.floors) else None
    if pick_:
        cond.site_points = dict(cond.site_points or {}, sewer=pick_[0])
        cond.sewer_depth = cond.sewer_depth or pick_[1]
        cond.site_assumed = cond.site_assumed or "公共桝の位置は現況測量図の人孔から選んだ仮定"
        finish_notes.append(pick_[2])
    sp_ = getattr(cond, "site_points", None) or {}
    if sp_ and floor.level == min(f.level for f in cond.floors):
        plan.site = dict(plan.site or {"sewer": None, "meter": None, "main": None, "rain": None, "sewer_depth": 0.0})
        if getattr(cond, "site_assumed", ""):
            plan.site["assumed"], plan.site["sewer_assumed"] = cond.site_assumed, True
            if owner_std.is_trial(cond) and (cond.site_points or {}).get("meter"):
                finish_notes.append("量水器の位置は仮定です。" + owner_std.METER_HINT)
            if owner_std.is_trial(cond) and (cond.site_points or {}).get("sewer") and not getattr(cond, "septic", False):
                finish_notes.append("公共桝の位置は仮定です。" + owner_std.SEWER_HINT)
        for k, v in sp_.items():
            if k != "meter_via":                 # 引込み管の経路の点の列は位置ではない
                plan.site[k] = tuple(v)
        plan.tank_given = tuple(sp_.get("tank") or ())
        finish_notes.append("放流先・引込み位置を建物条件の指定で設定: " + "・".join(
            {"sewer": "浄化槽" if getattr(cond, "septic", False) else "公設汚水桝", "meter": "量水器", "rain": "雨水の放流先", "tank": "受水槽", "main": "給水本管", "meter_via": "給水引込みの経路", "sewer_via": "公共桝までの汚水管の経路", "sewer_relay": "汚水の中継ポンプ槽", "trackyard_pit": "トラックヤードの排水ピット", "trackyard_ditch": "トラックヤードの排水を流す側溝"}.get(k, k) for k in sp_))
    plan.site_boundary = getattr(cond, "site_boundary", None) or []
    plan.sewer_offset, plan.rain_offset = getattr(cond, "sewer_offset", 0), getattr(cond, "rain_offset", 0)
    plan.shop_ceiling_h = getattr(cond, "shop_ceiling_h", 0)
    plan.septic = bool(getattr(cond, "septic", False))
    plan.single_relay = owner_std.is_trial(cond)
    plan.sewer_crossings = list(getattr(cond, "sewer_crossings", None) or [])
    plan.no_back_exit = owner_std.is_trial(cond)
    plan.low_yards = getattr(cond, "low_yards", None) or []
    plan.pile_caps = [tuple(p) for p in getattr(cond, "pile_caps", None) or []]
    plan.gentle_sewer = owner_std.is_trial(cond) and getattr(cond, "drawing_mode", "") == modes.PRACTICE
    if plan.gentle_sewer and plan.low_yards and getattr(cond, "sewer_pits", None):
        cond.sewer_pits, cond.beam_sleeves, no_ = outdoor.skip_yard_pits(cond.sewer_pits, plan.low_yards, getattr(cond, "beam_sleeves", None) or [])
        if no_:
            finish_notes.append(f"配置図の汚水桝 {'・'.join(map(str, no_))} は、次の桝までの管が低い荷受場の床下（排水ポンプ槽のある所）を通るのでやめ、その分の排水は倉庫の床下を通して"
                                "荷受場より下流の桝へ出しました（嬉野の設備図と同じ収まり。1店だけの根拠）。床下の管が長くなるので、掃除口の位置を確かめてください（要確認）。")
    plan.sewer_avoid = getattr(cond, "sewer_avoid", None) or []
    plan.sewer_pump = bool(getattr(cond, "sewer_pump", False))
    plan.sewer_depth_assumed = _depth_assumed(cond)
    plan.indoor_pits = outdoor.indoor_pits(plan, getattr(cond, "sewer_pits", None)) if getattr(cond, "beam_sleeves", None) else []
    floor_area = sum(r.area_m2 for r in plan.rooms)
    if not cond.total_area:
        cond.total_area = floor_area * max(1, cond.total_floors)
    hot = any(rules.FIXTURES[f.kind][5] for r in plan.rooms for f in r.fixtures) or \
        any(r.use in ("workroom", "pantry") and not r.fixtures for r in plan.rooms)   # 器具を推定する作業室・給湯室は湯を使う
    # 平面図の改訂履歴・凡例から消火設備の種別を読む（赤穂細野 A-10「220720 屋内消火栓に変更反映」→ 竣工図は SP なし・易操作性1号消火栓12台）
    alltx = [t.text for t in list(plan.texts) + list(getattr(plan, "other_texts", []))]
    hint = next((t for t in alltx if re.search(rules.FIRE_TO_HYDRANT_RE, t)), None)
    cond._fire_hint = ("FH", hint) if hint else None
    judg = requirements.judge(cond, floor, floor_area, hot)
    opt = design.Options.from_conditions(cond, judg)
    ac_diff, shop_ac, grid_note, roof_n = [], "", "", 0
    if owner_std.is_trial(cond) and opt.ac_units:
        opt.ac_units, ac_diff = owner_std.standard_ac(opt.ac_units, {r.name: r.area_m2 for r in plan.rooms}, opt.small, opt.warm, opt.cold_large, opt.kinki, opt.design_date, opt.chugoku, opt.tokai, opt.hyogo, opt.kyushu)
        opt.ac_units, shop_ac = owner_std.shop_ac_count(opt.ac_units, [r for r in plan.rooms if r.use == "shop"],
                                                        (opt.warm or opt.cold_early) and getattr(cond, "drawing_mode", "") == modes.PRACTICE, opt.warm or opt.cold_early,
                                                        bool(getattr(cond, "desiccant", None)) or any("デシカント" in t.text for t in list(plan.texts) + list(getattr(plan, "other_texts", None) or [])), opt.design_date if opt.warm else "")
    plan.sp_layout = getattr(cond, "sp_layout", "") or rules.SP_LAYOUT
    plan.sp_layout_explicit = bool(getattr(cond, "sp_layout", ""))   # 明示指定なら売場もその並べ方（北見は柱割り）
    for r in plan.rooms:
        hs = [h for h in getattr(cond, "hoods", None) or [] if r.name and r.name.startswith(h.get("room", "\0"))]
        if hs:
            r.hood_spec = hs
    hood_note = _detail_hoods(cond, plan, opt) if owner_std.is_trial(cond) else []
    if cond.grid_lines:
        plan.grid_lines = (sorted(cond.grid_lines["x"]), sorted(cond.grid_lines["y"]))
        off_ = io_input.column_shift(plan, cond.grid_lines)
        if off_:
            grid_note = ("建物条件 grid_lines の通り芯が、図面の柱の中心から " + "・".join(f"{k} 方向に {v:+.0f}mm" for k, v in off_.items())
                         + " ずれています。SPヘッドの列と梁の位置に使うので、柱の中心の値に直してください。")
    plan.party_walls = [LineString(p) for p in getattr(cond, "party_walls", None) or []]
    if owner_std.is_trial(cond):
        roof_n = _roof_units(plan, opt)
    plan.ground_units = [(a["x"], a["y"]) for a in opt.ac_units or [] if a.get("x") is not None and not a.get("roof")]      # 外壁の前の屋外機（中継ポンプ槽からの管を通さない面を選ぶ）
    mode = modes.check(cond)
    air_notes = store_air.warm_layout(plan, cond, opt, mode) + store_air.small_layout(plan, cond, opt, mode) if owner_std.is_trial(cond) else []
    sp_alt = _sp_other_radius(plan, opt) if owner_std.is_trial(cond) else None
    designs, terms = design.design_rooms(plan, opt)
    R = Result(plan, designs, floor, judg)
    R.sp_alt = sp_alt
    n_sp = sum(t.label == "SPヘッド" for t in terms["SP"])
    if n_sp and cond.sp_points and not cond.sp_points_fixed:
        R.warnings.append(f"意匠図にスプリンクラーのヘッドが {len(cond.sp_points)} 個"
                          + (f"（散水の円 {cond.sp_plan_radius:g}m）" if cond.sp_plan_radius else "") + f"描かれていますが、参考とし、柱割りで {n_sp} 個を置きました。"
                          "意匠図の位置は、設備図と合った店（富田林）と、数も半径も違った店（桂川土居 412個・2.8m と 510個・2.6m、御所 414個・2.8m と 640個・2.6m）があります。"
                          "消火設備の設計者か所轄消防の同意図で確かめ、正しければ sp_points_fixed を指定してください。")
    R.mode = mode
    R.warnings += air_notes + ([grid_note] if grid_note else [])
    if roof_n or (owner_std.is_trial(cond) and plan.party_walls and not opt.ac_units and opt.air_conditioning):
        R.warnings.append((f"売場の屋外機{f' {roof_n} 台' if roof_n else ''}は、隣の店との界壁があって外壁の前に並べられないため、屋上に置きました（東水巻の空調図: 同時ツイン11組が屋上、売場の1台と作業室側は横の外壁の前。1店だけの根拠）。" if plan.party_walls else
                           f"空調の屋外機 {roof_n} 台は、建物条件の指定で屋上に置きました。" + getattr(cond, "ac_units_note", "") + "。")
                          +
                          "屋上の荷重と架台は構造の設計者に、屋根の貫通と防水、点検の上り口は建築の設計者に確かめてください。")
    if owner_std.is_trial(cond):
        gap_ = _unit_number_gap([t.text for t in list(plan.texts) + list(getattr(plan, "other_texts", None) or [])])
        if gap_:
            R.warnings.append("平面図の空調機の番号に欠番があります（" + "・".join(gap_) + "）。描き忘れか、風除室など別の室に付く分かを確かめてください（東水巻は 021 が欠番で、答えの図では風除室にあった）。")
    store_in = plan.store_inlets = store_air.store_inlet_list(plan, designs, cond)
    if shop_ac:
        R.warnings.append(shop_ac)
    if ac_diff:
        R.warnings.append("空調の能力は、意匠図の型番ではなく TRIAL の過去の機器表の値（能力÷面積）にしました: "
                          + "・".join(f"{n} {a:g}→{b:g}kW" for n, a, b in ac_diff)
                          + "（苫小牧錦岡では、意匠図の型番より設備図の能力が小さく、過去の店の値と合った）。型番のままにするときは design_model を外してください。")
    if mode == modes.LAW and owner_std.is_trial(cond) and opt.ventilation and not getattr(cond, "supply_fans", None):
        store_air.fill_shop_exhaust(plan, designs, terms, opt, R.warnings, sum(p[2] for p in store_in))
    if mode == modes.PRACTICE and owner_std.is_trial(cond):
        store_air.trim_shop_exhaust(plan, designs, R.warnings, opt.small, opt.cold_region, sum(p[2] for p in store_in), opt.cold_six,
                                    bool(getattr(cond, "design_date", "")), cond=cond)
    R.warnings += hood_note
    R.warnings += finish_notes
    for ksh in cond.kitchen_sheets:
        if ksh.get("level", floor.level) == floor.level:
            for k2 in _split_kitchen_sheet(ksh):
                _add_kitchen(R, plan, k2, terms, opt)
    shop_ = [r for r in plan.rooms if r.use == "shop"]
    for x, y in getattr(cond, "roof_condensers", None) or []:
        rid_ = min(shop_ or plan.rooms, key=lambda r: r.poly.distance(Point(x, y))).id
        terms["CW"].append(Terminal("CW", x, y, rid_, rules.FIXTURES["tap"][1], "屋根の冷凍機の掃除用の水栓（天井から屋根へ立上げ）", 20))
        cond.elec_points = [p for p in cond.elec_points if (p[0], p[1]) != (x, y)] + [[x, y, "屋根の冷凍機"]]
    if owner_std.is_trial(cond) and not cond.roof_condensers and any("冷凍機" in t for t in alltx):
        R.warnings.append("図面に「冷凍機」の文字があります。屋根の上に置く店では、そばに掃除用の給水20Aと消火器1本が要ります（今宿の設備図）。位置を建物条件 roof_condensers に入れてください。")
    if opt.small:
        R.warnings.append(f"小型店（延べ {owner_std.SMALL_STORE_M2:,.0f}m2 未満）の TRIAL の値を使いました（延べ面積の近い{'月寒 2,999.9m2・札幌屯田 2,990.4m2' if opt.small == 2 else '今宿 1,986m2'} の設備図の値。小型店の答えは今宿・月寒・札幌屯田の3店だけ）。"
                          + ("" if opt.small == 2 else f"天井内の湿気対策として {owner_std.DEHUMID_SMALL} の例があります（空調の設計者に確認）。"))
    grid = router.Grid(plan, res=res)

    def tree(system, root_xy, ts, root_is_outside=False):
        duct = system in DUCT_SYSTEMS
        # 梁・防火区画の横断はダクトほど不利（梁貫通・FD）なのでペナルティを大きくする
        grid.set_penalty(beam=8.0 if duct else 1.0, fire=15.0 if duct else 6.0)
        # 給排気のダクトは、荷捌きのように外に開いた所を屋外とみなして、建物側の壁で止める
        # （図面の換気口が荷捌きの外側の外壁にあるときは、荷捌きの天井を通してそこまで引く。花巻 A-10 の17通）
        q = Point(root_xy)
        over = any(r.use == "outdoor" and r.poly.distance(q) < 600 for r in plan.rooms) and plan.outline.exterior.distance(q) < 600
        grid.open_yard(system in ("EA", "OA") and not over)
        roots = grid.outside_cells_near(grid.cell(*root_xy)) if root_is_outside else {grid.cell(*root_xy)}
        parent, cells, failed = router.build_tree(grid, roots, ts, next(iter(roots)))
        for t in failed:
            R.warnings.append(f"[{system}] 末端 ({t.x:.0f},{t.y:.0f}) への経路が見つかりません。")
        # 干渉回避: 使用済みセルのコストを上げ、後から引く系統が並行して避けるようにする
        grid.occupy(set(parent) | set(roots), 0.8 if system in DUCT_SYSTEMS else 0.4)
        return parent, cells

    ps_xy = _pick_shaft(plan, terms["CW"] + terms["D"], R.warnings) if (terms["CW"] or terms["D"]) else None
    R.stack_xy = ps_xy
    fv = any(f.kind == "wc_fv" for r in plan.rooms for f in r.fixtures)

    # ---------------- ダクト（大きいものから先に経路を確保）
    if terms["SE"]:
        use_ds = any(r.use == "ds" for r in plan.rooms)
        if use_ds:
            src = _pick_shaft(plan, terms["SE"], R.warnings, ("ds",))
        else:
            p = plan.outline.exterior.interpolate(plan.outline.exterior.project(plan.outline.centroid))
            src = (p.x, p.y)
        R.sources.setdefault(src, []).append("排煙立ダクト" if use_ds else "排煙機(外壁)")
        parent, cells = tree("SE", src, terms["SE"], root_is_outside=not use_ds)
        load = router.accumulate(parent, cells, terms["SE"])
        rooms_se = {t.room_id for t in terms["SE"]}
        biggest = max(plan.rooms[i].area_m2 for i in rooms_se)
        fan = max(rules.SMOKE_FAN_MIN, biggest * (2 if len(rooms_se) > 1 else 1) * rules.SMOKE_RATE)
        R.floor_loads["SE"] = fan

        def se_label(c):
            q = min(load.get(c, 0), fan)       # m3/min
            a = q / 60 / rules.SMOKE_DUCT_V    # m2
            d = math.sqrt(4 * a / math.pi) * 1000
            fit = [s for s in rules.SPIRAL_D if s >= d and s <= rules.DUCT_MAX_H]
            if fit:
                return f"SE φ{fit[0]}"
            return f"SE {math.ceil(a * 1e6 / rules.DUCT_MAX_H / 50) * 50}x{rules.DUCT_MAX_H}"
        R.routes["SE"] = [Route("SE", src, terms["SE"], router.segments(grid, parent, se_label))]

    moved, far_side, side_ea = [], [], []
    party = owner_std.is_trial(cond) and bool(plan.party_walls)
    fixed_out = [t.outlet for t in terms["EA"] if getattr(t, "outlet", None)]
    trial_front = store_air.front_test(plan) if owner_std.is_trial(cond) else None
    # 図面で事務室か喫煙室の排気が正面に描かれた店は、もう一方もそれにそろえる（御所: 答えは両方とも正面）
    side_ok = owner_std.is_warm_large(cond) and trial_front and not any(
        getattr(t, "outlet", None) and not getattr(t, "outlet_assumed", False) and owner_std.side_vent(plan.rooms[t.room_id].name) and trial_front(Point(t.outlet))
        for t in terms["EA"])
    for sysk in ("EA", "OA"):
        by_room = defaultdict(list)
        for t in terms[sysk]:
            by_room[t.room_id].append(t)
        jobs = []
        for rid, ts in by_room.items():
            own = [t for t in ts if getattr(t, "outlet", None)]        # 図面に吐出口の位置がある換気扇は1台ずつ外壁へ
            rest = [t for t in ts if not getattr(t, "outlet", None)]
            jobs += [(rid, [t for t in own if t.outlet == o], Point(o)) for o in dict.fromkeys(t.outlet for t in own)] + ([(rid, rest, plan.rooms[rid].poly.centroid)] if rest else [])
        for rid, ts, to in jobs:
            air = _air_wall(plan)
            if getattr(ts[0], "outlet", None) and plan.outline.exterior.distance(to) < 600:
                air = plan.outline.exterior      # 図面の吐出口が外周の壁にあれば、荷捌きの側の壁へ動かさない
            p = air.interpolate(air.project(to))
            to_side = sysk == "EA" and side_ok and owner_std.side_vent(plan.rooms[rid].name)      # 事務室・喫煙室は作業室側の外壁へ
            if trial_front and (not getattr(ts[0], "outlet", None) or to_side and getattr(ts[0], "outlet_assumed", False)) and trial_front(p) and trial_front.side:
                # 排気口・取入口を客の来る正面の外壁に出さない（今宿: 作業室・便所・惣菜とも側面の外壁）
                # ただし側面の外壁が遠い室は正面のままにする（花巻・おいらせの答えは、客用便所・休憩室・事務室を正面の外壁へ出している）
                # 隣の店との界壁があるモールの区画は、遠くても正面に出さず、界壁でない横の外壁まで引く（東水巻: 客用便所・休憩室・事務室も最長約45m）
                side = [outdoor.free_wall(plan, g) for g in trial_front.side if not (party and outdoor.on_party_wall(plan, g.centroid))] or trial_front.side
                gs_ = [g for s in side for g in getattr(s, "geoms", [s])]
                if party or opt.small or to_side:       # 売場の側の壁ではなく、作業室の排気が出ている側の壁へまとめる
                    back = unary_union([r.poly for r in plan.rooms if r.use in ("workroom", "kitchen")])
                    gs_ = [g for g in gs_ if g.distance(back) < 5000] or gs_
                q = min((g.interpolate(g.project(to)) for g in gs_), key=lambda k: k.distance(to))
                # 小型店は遠くても横の外壁へ出す（今宿・月寒とも、客用便所・休憩室・事務室を作業室側の外壁へ。月寒は約25m）
                if party or opt.small or to_side or q.distance(to) <= p.distance(to) + rules.FRONT_VENT_DETOUR:
                    p = _spaced(q, plan, [rt.source for rt in R.routes.get("EA", [])] + fixed_out) if (party or opt.small or to_side) and sysk == "EA" else q
                    if to_side and not party:
                        side_ea.append((plan.rooms[rid].name, p.distance(plan.rooms[rid].poly)))
                    if party:
                        far_side.append((plan.rooms[rid].name, p.distance(to)))
            given_in = sysk == "OA" and plan.rooms[rid].name in cond.oa_inlets
            if given_in:
                p = air.interpolate(air.project(Point(cond.oa_inlets[plan.rooms[rid].name])))
            if given_in and mode != modes.LAW:
                q_near = min([math.dist((p.x, p.y), o) for o in _outlets(R, designs)] or [1e9])
                if q_near < rules.AIR_INTAKE_CLEAR:
                    R.warnings.append(f"[{plan.rooms[rid].name}] 図面の外気の取入口は、排気口から {q_near / 1000:.1f}m しか離れていません（目安 {rules.AIR_INTAKE_CLEAR / 1000:.0f}m）。"
                                      "排気を屋根の上まで立ち上げるなど、排気を吸い込まない形か確かめてください。")
                    if mode == modes.PRACTICE:
                        R.marks.append((p.x, p.y, "OA", f"取入口と排気口が {q_near / 1000:.1f}m（図面のまま）"))
            elif sysk == "OA":
                q, ok = _clear_point(plan, p, _outlets(R, designs), [(a["x"], a["y"]) for a in opt.ac_units if not a.get("roof")])
                if not ok:
                    R.warnings.append(f"[{plan.rooms[rid].name}] 外気の取入口を排気口から{rules.AIR_INTAKE_CLEAR / 1000:.0f}m以上離せません。高さか向きを変えてください。")
                elif q.distance(p) > 200:
                    moved.append(plan.rooms[rid].name)
                p = q
            parent, cells = tree(sysk, (p.x, p.y), ts, root_is_outside=True)
            load = router.accumulate(parent, cells, ts)
            total = sum(t.load for t in ts)
            hood = all(getattr(t, "hood", False) for t in ts)
            rt = router.segments(grid, parent, lambda c, load=load, total=total, s=sysk, hood=hood:
                                 f"{s} {sizing.hood_duct_size(load.get(c, 0), opt.warm) if hood else sizing.duct_size(load.get(c, 0), load.get(c, 0) >= total * 0.99)}")
            R.routes.setdefault(sysk, []).append(Route(sysk, (p.x, p.y), ts, rt))

    if far_side:
        nm_, L_ = max(far_side, key=lambda k: k[1])
        R.warnings.append("隣の店との界壁があるモールの区画なので、" + "・".join(dict.fromkeys(n for n, _ in far_side)) + " の給排気口は正面に出さず、横の外壁まで引きました"
                          f"（東水巻の換気図にならう。1店だけの根拠。独立した店は、天理嘉幡・富田林・関片倉とも客用便所と休憩室を正面へ出している）。"
                          f"最も遠い {nm_} は直線で約{L_ / 1000:.0f}m あるので、換気扇の静圧がダクトの抵抗に足りるかを機種の表で確かめてください。")
    if side_ea:
        nm_, L_ = max(side_ea, key=lambda k: k[1])
        R.warnings.append("・".join(dict.fromkeys(n for n, _ in side_ea)) + " の排気は、正面ではなく作業室側の外壁へ出しました（温暖地の大きい店の換気の図は、12店のうち9店がこの形）。"
                          f"最も遠い {nm_} は外壁まで直線で約{L_ / 1000:.0f}m あるので、換気扇の静圧がダクトの抵抗に足りるかを機種の表で確かめてください。")
    if moved:
        R.warnings.append(f"外気の取入口は排気口から水平に{rules.AIR_INTAKE_CLEAR / 1000:.0f}m以上、屋外機から{rules.OUTDOOR_UNIT_CLEAR / 1000:.1f}m以上離れた外壁へ移しました（排気の吸い戻しと熱風を防ぐ）: "
                          + "・".join(dict.fromkeys(moved)) + "。")
    for d in designs:
        wall = [v for v in getattr(d, "vent_units", None) or [] if v.get("wall")]
        for i, v in enumerate(wall):
            # 設計側で並べた同じ換気扇は、文字が重ならないように最後の1台だけに風量を書く
            same = v.get("assumed") and i < len(wall) - 1 and v["m3h"] == wall[-1]["m3h"]
            R.sources.setdefault((round(v["x"]), round(v["y"])), []).append(
                f"EA {v['label']}" if same else f"EA {v['label']}（壁付 {'各 ' if v.get('assumed') and i else ''}{v['m3h']:.0f}m3/h）")

    # ---------------- 売場の壁付給気ファン（ダクトなし）: 室の外壁部分に等間隔
    for d in designs:
        if not d.shop_fans:
            continue
        from shapely.ops import linemerge as _lm
        # 外壁に面する部分（外壁との間にフカシ壁・二重壁の細い隙間があっても外壁側とみなす: 2m以内）
        ext = d.room.poly.exterior.intersection(plan.outline.exterior.buffer(2000))
        ls_ = [g for g in getattr(ext, "geoms", [ext]) if g.geom_type == "LineString"]
        if ls_:
            ext = _lm(ls_) if len(ls_) > 1 else ls_[0]
        segs_ = [g for g in getattr(ext, "geoms", [ext]) if g.geom_type == "LineString" and g.length > 2000]
        if not segs_:
            segs_ = [d.room.poly.exterior]
        tot = sum(g.length for g in segs_)
        # 外壁部分の延長に沿って等間隔（全長を台数で割った中央の位置）
        for k in range(d.shop_fans):
            pos_ = (k + 0.5) / d.shop_fans * tot
            for g in segs_:
                if pos_ <= g.length:
                    break
                pos_ -= g.length
            q = g.interpolate(min(pos_, g.length))
            R.sources.setdefault((round(q.x), round(q.y)), []).append(
                f"OA 給気ファン FS（壁付 {d.shop_fan_m3h:.0f}m3/h・FL+4,000以上）")

    # ---------------- 配管（排水: 勾配が必要なので最優先）
    drain_len = []
    buried = floor.level == min(f.level for f in cond.floors) and cond.floors_below == 0

    def _route_pipe(sysk, src, ts, outside, src_name=None):
        nonlocal drain_len
        R.sources.setdefault(src, []).append(src_name or ("屋外桝" if outside else sysk))
        # 給水・給湯・排水は冷凍庫・冷蔵庫（プレファブ）の中・床下を通さない（凍結・結露・点検できない）
        keep = grid.cold_pen
        grid.cap_pen = 60.0 if sysk == "D" and buried else 0.0
        if sysk in ("CW", "HW", "D"):
            grid.cold_pen = max(keep, 60.0)
        parent, cells = tree(sysk, src, ts, root_is_outside=outside)
        grid.cold_pen, grid.cap_pen = keep, 0.0
        route = _label_route(sysk, src, ts, parent, cells)
        if sysk == "D":
            drain_len += list(zip(ts, router.path_lengths(grid, parent, cells)))
        R.routes.setdefault(sysk, []).append(route)
        return parent, cells

    def _label_route(sysk, src, ts, parent, cells):
        load = router.accumulate(parent, cells, ts)
        mins = router.accumulate(parent, cells, [type(t)(t.system, t.x, t.y, t.room_id, t.min_size) for t in ts], "max")
        nv = router.accumulate(parent, cells, [type(t)(t.system, t.x, t.y, t.room_id, 1) for t in ts]) if sysk == "V" else {}
        # 水源からいちばん遠い末端までの長さ（枝ごと）。15A のまま長く引かない
        far = router.accumulate(parent, cells, [type(t)(t.system, t.x, t.y, t.room_id, n) for t, n in zip(ts, router.path_lengths(grid, parent, cells))], "max") \
            if sysk in ("CW", "HW") else {}
        main100 = sysk == "D" and owner_std.is_trial(cond) and cond.floors_above == 1
        nd = router.accumulate(parent, cells, [type(t)(t.system, t.x, t.y, t.room_id, 1) for t in ts]) if main100 else {}

        def label(c, sysk=sysk, load=load, mins=mins):
            L, m = load.get(c, 0), int(mins.get(c, 0))
            if sysk in ("CW", "HW"):
                a = sizing.water_size(L, fv and sysk == 'CW', max(m, 15))[0]
                if a < 20 and far.get(c, 0) >= rules.WATER_LONG_RUN * 1000:
                    a = 20
                return f"{sysk} {a}A"
            if sysk == "D":
                if main100 and nd.get(c, 0) >= 2:
                    m = max(m, owner_std.DRAIN_MAIN_MIN)
                a, s = sizing.drain_size(L, max(m, 40))
                return f"D {a}A {s}"
            if sysk == "V":
                return f"V {int(max(m, rules.VENT_MIN, 50 if nv.get(c, 0) >= 2 else 0))}A"      # 100A の排水横枝管の1/2以上
            if sysk == "DR":
                return f"DR {sizing.drain_ac_size(L)}A"
            if sysk == "SP":
                return f"SP {sizing.sprinkler_size(int(L))}A"
            if sysk == "FH":
                return f"FH {rules.FH_RISER_MIN[opt.hydrant_type] if L > 1 else rules.FH_BRANCH[opt.hydrant_type]}A"
        return Route(sysk, src, ts, router.segments(grid, parent, label))


    if judg["HW"].required and getattr(cond, "hot_water", "auto") == "local":
        hot_rooms = sorted({d.room.name for d in designs if d.room.use != "toilet"
                            and any(rules.FIXTURES[f.kind][5] for f in d.room.fixtures)})
        if owner_std.is_trial(cond):
            # TRIAL標準: 14L 貯湯式を各作業室・サラダ・休憩室に1台、精肉・惣菜は瞬間式を追加（郡山八山田 機械-02）
            hot_rooms = sorted({d.room.name for d in designs if d.room.name and (d.room.use == "workroom" or
                                any(k in d.room.name for k in owner_std.EH_ROOMS))
                                and (d.room.fixtures or not getattr(d.room, "fixtures_given", False))})
            eh_all = hot_rooms
            if opt.small == 1:
                hot_rooms = [nm for nm in hot_rooms if any(k in nm for k in owner_std.EH_SMALL)]
            R.local_instant = [(nm, v) for nm in eh_all for k, v in owner_std.EH_INSTANT.items() if k in nm]
        R.warnings.append("給湯は局所式（各室に電気温水器・瞬間湯沸器）とし、中央式の給湯配管は作図していません。"
                          "対象室: " + "・".join(hot_rooms))
        drawn = {k_["room"] for k_ in cond.kitchen_sheets for p_ in k_.get("points") or [] if len(p_) > 4 and owner_std.EH_DRAWN in str(p_[4])}
        if owner_std.is_trial(cond) and not opt.small and drawn:      # 小型店の月寒は、描かれた数ではなく EH_COUNT で合う
            hot_rooms = [nm for nm in hot_rooms if nm in drawn or "作業室" not in nm]
        elif owner_std.is_trial(cond) and opt.small != 1:
            hot_rooms = [nm for nm in hot_rooms for _ in range(next((n for k, n in owner_std.EH_COUNT.items() if k in nm), 1))]
        R.local_heaters = hot_rooms     # 材料拾い表に電気温水器を各室1台で計上（台数・容量は平面詳細図・厨房機器表で確認）
    ev = [r for r in plan.rooms if r.use in ("eave", "void")]
    if ev and judg["SP"].required:
        R.warnings.append("SPヘッドを設けない部分: " + "・".join(sorted({f"{r.name}" for r in ev})) +
                          f"（計{sum(r.area_m2 for r in ev):.0f}m²）。外壁の外側の庇下等は外気に開放され床面積に算入しない部分のため"
                          "SPの設置対象外（荷さばき等の屋内的用途で床面積に算入する庇下は対象。所轄消防と確認）。"
                          "フカシ壁の内部は室ではないため対象外。")
    food_ids = {d.room.id for d in designs if d.room.use in ("workroom", "kitchen")
                and any(k in (d.room.name or "") for k in rules.GREASE_ROOMS)}
    def _grease_traps(ts):
        """油脂を含む排水の室（精肉・鮮魚・惣菜等）: 室内の排水を最終の排水器具から3m以内の
        グリース阻集器に集め、阻集器の出口から先を一般の排水と同様に流す（昭50建告1597号 阻集器）。"""
        from shapely.ops import nearest_points
        out = [t for t in ts if t.room_id not in food_ids]
        notes = []
        # 部門ごとに1台: 隣り合う同じ部門の作業室（鮮魚・刺身・寿司など）は1台にまとめる
        # （伊達保原・岩出・北見の設計図: GT-2 鮮魚＋寿司 80L。精肉・惣菜はそれぞれ1台）
        def dept(r):
            n = r.name or ""
            return next((k for k, ws in rules.GREASE_DEPTS.items() if any(w in n for w in ws)), f"室{r.id}")
        groups = []
        for rid in sorted(food_ids):
            r = plan.rooms[rid]
            g = next((g for g in groups if dept(plan.rooms[g[0]]) == dept(r)
                      and min(plan.rooms[x].poly.distance(r.poly) for x in g) < rules.GREASE_DEPT_GAP * 1000), None)
            if g:
                g.append(rid)
            else:
                groups.append([rid])
        for grp in groups:
            rt = [t for t in ts if t.room_id in grp]
            # 室内GTが床排水の受けを兼ねる: 鮮魚・寿司等（SUMP_ROOMS）と仕上表に「集水桝」がある室以外は推定の集水桝を置かない
            drop = [t for t in rt if t.label == rules.FIXTURES["sump"][0]
                    and not any(k in (plan.rooms[t.room_id].name or "") for k in rules.SUMP_ROOMS)
                    and not getattr(plan.rooms[t.room_id], "fixtures_given", False)
                    and "集水桝" not in (plan.rooms[t.room_id].finish_note or "")]
            if drop and len(drop) < len(rt):
                rt = [t for t in rt if t not in drop]
                notes.append("（" + "・".join(dict.fromkeys(plan.rooms[t.room_id].name for t in drop))
                             + " は室内GTが床排水を受ける）")
            if not rt:
                continue
            ox, oy = _outfall_clear(plan, rt)
            last = min(rt, key=lambda t: math.hypot(t.x - ox, t.y - oy))     # 最終（最下流）の排水器具
            rid = last.room_id
            room = plan.rooms[rid]
            d = math.hypot(ox - last.x, oy - last.y) or 1.0
            step = min(rules.GT_OFFSET * 1000, d)
            p = Point(last.x + (ox - last.x) / d * step, last.y + (oy - last.y) / d * step)
            inner = room.poly.buffer(-400)
            if not inner.is_empty and not inner.contains(p):
                p = nearest_points(inner, p)[0]
            gx, gy = p.x, p.y
            # 図面の GT の位置（建物条件 gt_points。厨房図・配灯図の「GT」の位置）があればそこに置く（GR大野城: 惣菜作業室の西側）
            _gp = [q for q in getattr(cond, "gt_points", None) or []
                   if any(plan.rooms[x].poly.buffer(1500).contains(Point(q[0], q[1])) for x in grp)]
            cold_ = _gt_by_cold(plan, [plan.rooms[x] for x in grp]) if owner_std.is_trial(cond) and not _gp else None
            if _gp:
                gx, gy = float(_gp[0][0]), float(_gp[0][1])
            elif cold_:
                gx, gy = cold_
                rid = min(grp, key=lambda x: plan.rooms[x].poly.distance(Point(cold_)))
                room = plan.rooms[rid]
            dist = min(math.hypot(gx - t.x, gy - t.y) for t in rt) if _gp or cold_ else math.hypot(gx - last.x, gy - last.y)
            gname = "＋".join(dict.fromkeys(plan.rooms[x].name for x in grp))
            if owner_std.is_trial(cond):
                lit = owner_std.gt_label(gname, cond.gt_liter, cond.gt_liters)
            else:
                v_ = next((v for k, v in cond.gt_liters.items() if k in gname), None) or cond.gt_liter
                lit = f"{v_:g}L" if v_ else ""
            name = f"GT グリース阻集器{f' {lit}' if lit else ''}（{gname}）"
            _route_pipe("D", (gx, gy), rt, False, name)
            out.append(Terminal("D", gx, gy, rid, sum(t.load for t in rt), "GT出口", max([t.min_size for t in rt] + (
                # 阻集器へ入る横主管より出口の管を細くしない（排水は流れの方向に縮めない。今宿: 100A→75A になっていた）
                [owner_std.DRAIN_MAIN_MIN] if len(rt) >= 2 and owner_std.is_trial(cond) and cond.floors_above == 1 else []))))
            notes.append(f"{gname}（{f'{lit}・' if lit else ''}最終器具から{dist / 1000:.1f}m）")
            if dist > rules.GT_MAX_DIST * 1000:
                R.warnings.append(f"[{room.name}] グリース阻集器が最終の排水器具から{dist / 1000:.1f}mで、"
                                  f"{rules.GT_MAX_DIST:.0f}mを超えています。位置を確認してください。")
        if notes:
            R.warnings.append("油脂を含む排水はグリース阻集器（床埋込型）を経由させました: " + "・".join(notes) +
                              "。阻集器は最終の排水器具から3m以内とし、容量は SHASE-S217 により器具・使用状況から選定"
                              "。" + (owner_std.GT_NOTE if owner_std.is_trial(cond) else ""))
        return out

    tank_room = next((r for r in plan.rooms if "受水槽" in (r.name or "")), None)
    fire_tank = any("消火水槽" in t.text for t in plan.texts + getattr(plan, "other_texts", []))
    pump_room = next((r for r in plan.rooms if "消火ポンプ" in (r.name or "")
                      # TRIAL の「ポンプ室」は消火ポンプの室（加圧給水ポンプは受水槽のそば）。平面図に「消火水槽」の文字がない店も起点にする（大町・都農）
                      or ("ポンプ室" in (r.name or "") and (fire_tank or owner_std.is_trial(cond)))), None)
    for sysk in PIPE_SYSTEMS:
        ts = terms.get(sysk) or []
        if not ts:
            continue
        R.floor_loads[sysk] = sum(t.load for t in ts)
        gt_out = buried and sysk == "D" and _gt_outdoor(cond, plan, food_ids, R)
        if sysk == "D" and food_ids and not gt_out:
            ts = _grease_traps(ts)
        if sysk == "D" and buried:
            R.floor_loads[sysk] = 0       # 最下階は単独排水（立管に負荷をかけない）
            if cond.floors_above == 1 and cond.floors_below == 0:
                # 平屋: 器具群ごとに最寄りの外壁から屋外へ出し、建物外周の屋外排水管（桝でつなぐ）で放流先へ
                if gt_out and food_ids:     # 油脂系統と一般系統は別々にまとめる（汚水を阻集器に通さない）
                    cl = _cluster([t for t in ts if t.room_id in food_ids], rules.PERIM_CLUSTER * 1000) + \
                        _cluster([t for t in ts if t.room_id not in food_ids], rules.PERIM_CLUSTER * 1000)
                elif owner_std.is_trial(cond):
                    cl = _by_room(plan, ts, rules.PERIM_CLUSTER * 1000)
                else:
                    cl = _cluster(ts, rules.PERIM_CLUSTER * 1000)
                groups = _drain_outlets(plan, cl, getattr(cond, "beam_sleeves", None), keep=_case_keep(plan, floor, cond))
                if plan.indoor_pits:
                    R.warnings.append(f"図面の汚水桝のうち {len(plan.indoor_pits)} か所は建物の床下（床の上に蓋）にあるため、近い器具の排水は外壁へ出さず、床下でじかにつなぎました。"
                                      "蓋の位置が棚・機器の下にならないか、床下の管が柱の基礎や内側の基礎梁に当たらないかを、構造図で確かめてください（要確認）。")
                if getattr(cond, "beam_sleeves", None) and getattr(cond, "beam_sleeves_proposed", False):
                    # 構造図に孔の指定がなく「梁貫通位置・径・箇所数は設備図による」（宮若宮田 S-01）→ 設備側から孔を提案する
                    R.warnings.append(f"床下の排水は、設備側で提案した基礎梁の貫通孔（{len(cond.beam_sleeves)} か所）から外へ出しました"
                                      f"（{getattr(cond, 'beam_sleeves_note', '') or '構造図に孔の指定がなく「梁貫通位置・径・箇所数は設備図による」'}。"
                                      "孔径は梁成の1/3以下・柱面から梁成以上離す"
                                      "・既製補強材。位置と径は構造設計者の承認が必要）。")
                elif getattr(cond, "beam_sleeves", None):
                    R.warnings.append(f"床下の排水は、構造図で指定された基礎梁の貫通孔（{len(cond.beam_sleeves)} か所）のうち器具群に近いものから"
                                      "外へ出しました（構造特記: 特記以外の梁貫通孔は設けない）。孔の径（φ50〜150）が排水管径＋保温・勾配の"
                                      "余裕に足りるかを確認してください。")
                grid.cold_pen = 60.0
                for src, g, outside in groups:
                    _route_pipe(sysk, src, g, outside, "外壁貫通" if outside else "床下の桝へ接続")
                grid.cold_pen = 0.0
                outs = [(src, sum(t.load for t in g), any(t.room_id in food_ids for t in g)) for src, g, _ in groups]
                if not getattr(floor, "case_drain", None) and any(r.use == "shop" for r in plan.rooms) \
                        and ((cond.owner_standard or "").lower() == "trial" or cond.fire_use == "4"):
                    R.warnings.append("売場の冷ケース排水は、冷ケースピット掘込図がないため作図していません（TRIAL店舗では売場床下の"
                                      "横主管と VP65A の立上り 約20〜45か所。足利 31・北見 45・岩出 42）。冷ケースピット掘込図を共有してください。")
                tpp = (cond.site_points or {}).get("trackyard_pump")
                if tpp:
                    R.sources.setdefault((round(tpp[0]), round(tpp[1])), []).append(
                        "PD-1 トラックヤード排水ポンプ槽 600×600×1000H程度（標準図）・水中ポンプ")
                    R.warnings.append("トラックヤードの排水は平面図の排水ポンプ槽の位置に PD-1（ピット 600×600×1000H 程度、"
                                      "TRIAL標準図）を置きました。ポンプの吐出し先（雨水系か汚水系か）は荷受場の汚れの程度で決まるため、"
                                      "設計者に確認してください（油・洗浄水を含むなら汚水系）。")
                td, tp_ = (cond.site_points or {}).get("trackyard_ditch"), (cond.site_points or {}).get("trackyard_pit")
                if td and tp_:
                    outdoor.trackyard_gravity(R, tp_, td, max([-y["gl"] for y in plan.low_yards if y["box"][0] <= tp_[0] <= y["box"][2] and y["box"][1] <= tp_[1] <= y["box"][3]] or [0]))
                kind = cond.septic_kind
                kn = rules.SEPTIC_N_PER_M2.get(kind, 0.075)
                given_n = getattr(cond, "septic_people", 0)
                if cond.septic and owner_std.is_trial(cond) and kn == 0.075:
                    A_s = cond.total_area or plan.outline.area / 1e6
                    hi = math.ceil(owner_std.SEPTIC_N_HIGH * A_s / 10) * 10
                    R.warnings.append((f"浄化槽の処理対象人員は、浄化槽の図のとおり {given_n} 人としました（{given_n / A_s:.4f}人/m2）。" if given_n else
                                       f"浄化槽の処理対象人員は、物販の {kn:g}人/m2 で見込みました。作業室の分を足した店もあるので、最大 約{hi} 人まで見てください"
                                       "（答えの図は 苫小牧錦岡 435人＝0.076人/m2、おいらせ 490人・宮田 450人＝0.093人/m2、桂川土居 565人＝0.104人/m2。都農だけ 260人＝0.045人/m2 と少なく、算定の方法が違う）。"
                                       + ("501人をまたぐので、水質汚濁防止法の届出が要るかは人員の決め方で変わります（要確認）。" if hi >= 501 > kn * A_s else ""))
                                      + f"処理水は放流ポンプ（吐出 {owner_std.SEPTIC_PUMP_A}A・2台交互、屋外の圧送管は{owner_std.SEPTIC_PUMP_OUT}）で放流先へ圧送します。"
                                      "人員の算定根拠は浄化槽の届出書で確認してください。")
                if cond.septic and getattr(cond, "renovation", False):
                    n = math.ceil(kn * (cond.total_area or plan.outline.area / 1e6) / 10) * 10
                    R.warnings.append(f"既存建物の改修のため、汚水・雑排水は敷地内の既設の排水桝・浄化槽（隣接棟のものを含む）へ接続する前提です"
                                      f"（グロッサリア館 機械-09: 隣のドリームホープ館の排水桝17へ接続、浄化槽は既設で臭突管のみ本工事）。"
                                      f"既設浄化槽の処理対象人員に、この建物の負荷 約{n} 人（JIS A 3302 {kind} n={kn:g}A）を加えて余裕があるか確認してください。"
                                      "仮の最終桝の位置は既設桝の位置に合わせて直してください。")
                elif cond.septic:
                    n = given_n or math.ceil(kn * (cond.total_area or plan.outline.area / 1e6) / 10) * 10
                    sb = getattr(cond, "site_buildings", None) or []
                    n_self = n
                    if sb:
                        parts = [f"この建物 {n}"]
                        for b in sb:
                            k = b.get("n_per_m2") or next((v for kk, v in rules.SEPTIC_N_PER_M2.items() if kk in str(b.get("use", ""))), 0.075)
                            nb = math.ceil(k * float(b.get("area", 0)) / 10) * 10
                            parts.append(f"{b.get('name', '他棟')} {nb}（n={k:g}A）")
                            n += nb
                        R.warnings.append(f"浄化槽は同じ敷地の建物と共用です。処理対象人員の合計 約{n} 人（" + "、".join(parts) +
                                          "。JIS A 3302）。浄化槽への流入管は建物ごとに分ける場合があります（ドリームホープ館 機械-15: 578人槽・流入管2本）。")
                    R.warnings.append(f"合併浄化槽の処理対象人員（{'浄化槽の図' if given_n else f'JIS A 3302 {kind} n={kn:g}A'}）は この建物だけで 約{n_self} 人槽です"
                                      "（延べ面積から。浄化槽の容量・構造は浄化槽設備図と浄化槽法・構造基準で決まり、本ソフトでは作図しない）。"
                                      "雨水を除き、汚水・雑排水（GTを経た厨房排水・冷ケース排水を含む）を全て浄化槽へ入れます。"
                                      "敷地内の他の建物と共用する浄化槽なら、人槽は全棟の合計で決まります（ドリームホープ館はグロッサリア館と共用で"
                                      " 578人槽・流入管2本。機械-15）。処理水は放流ポンプで側溝へ（土被り600以上）。")
                    if n >= 501:
                        R.warnings.append(f"浄化槽の処理対象人員が 約{n} 人で 501人以上になるため、水質汚濁防止法の特定施設（施行令別表第一 72号"
                                          " し尿処理施設）に当たります。設置の届出（工事着手の60日前まで）と排水基準を県・政令市に確認してください。")
                if any("トラックヤード" in t.text for t in plan.texts) and not tpp and not (td and tp_):
                    R.warnings.append("トラックヤードの排水ピット・排水ポンプ（北見・岩出・足利の設計図では PD-1）は、ピットの資料がないため"
                                      "作図していません。トラックヤードの排水計画（ピット位置・放流先）の資料を共有してください。")
                if getattr(floor, "case_drain", None):
                    from . import case_drain
                    # 同じ層に描かれたプレハブ冷蔵庫の排水（器具 cold_drain）は冷ケースではないので除く（苫小牧錦岡 A-10: 37か所のうち9か所）
                    cold = [f[:2] for f in getattr(floor, "fixture_points", None) or [] if f[2] == "cold_drain"]
                    cpts = [p for p in case_drain.read(floor.case_drain, plan) if all(math.dist(p, c) > 500 for c in cold)]
                    rfl = floor.case_drain.get("_riser_fl") if isinstance(floor.case_drain, dict) else None
                    if cpts and floor.case_drain.get("points"):
                        R.warnings.append(f"冷ケースの排水点 {len(cpts)} か所は、図面に描かれた印から写しました（{floor.case_drain['note']}）。" if "印" in (floor.case_drain.get("note") or "") else
                                          f"冷ケースの排水点 {len(cpts)} か所の位置は仮定です（{floor.case_drain.get('note') or '冷ケースピット掘込図がないため、平面図の冷ケースの並びから置いた'}）。"
                                          "冷ケースピット掘込図が届いたら、位置と数を合わせてください。")
                    if cpts and owner_std.is_trial(cond):
                        slv = getattr(cond, "beam_sleeves", None)
                        case_drain.risers(R, cpts, rfl, main=True)
                        if slv:
                            # 基礎梁の孔が決まっている店は、床下の主管を屋外の桝まで描く（上熊本・おいらせ 機械-04）。室の排水が使った孔は避ける
                            free = ([s for s in slv if all(math.dist(s, o[0]) > 700 for o in outs)] or slv) + plan.indoor_pits
                            if floor.case_drain.get("exits"):       # 図面に、冷ケースの横主管をつなぐ桝・孔が描いてある店
                                free = [tuple(map(float, e)) for e in floor.case_drain["exits"]]
                            wat_ = (cond.site_points or {}).get("meter_via") or []          # 給水の引込みに決めた孔は、排水の出口にしない
                            used_ = [] if floor.case_drain.get("exits") else [s for s in slv if tuple(s) not in {tuple(f) for f in free} and all(math.dist(s, w) > 700 for w in wat_)]
                            outs += [(a, w, False) for a, w in case_drain.route(R, plan, cpts, sleeves=free, riser_fl=rfl, used=used_,
                                                                              main_min=owner_std.DRAIN_MAIN_MIN, proposed=getattr(cond, "beam_sleeves_proposed", False))]
                        else:
                            # 孔の指定がない店も、床下の主管を屋外の桝まで設備工事で描く（日向日知屋・下関長府・桂川土居 機械-04）
                            outs += [(a, w, False) for a, w in case_drain.route(R, plan, cpts, riser_fl=rfl, main_min=owner_std.DRAIN_MAIN_MIN)]
                    elif cpts:
                        outs += [(a, w, False) for a, w in case_drain.route(R, plan, cpts, sleeves=getattr(cond, "beam_sleeves", None),
                                                                          riser_fl=rfl)]
                    else:
                        R.warnings.append("冷ケースの排水点を読み取れませんでした（ピット掘込図の層・円の半径を確認）。")
                tank_ = _outdoor_tank(plan)
                extra_ = _site_extra(cond)
                if tank_ and owner_std.is_trial(cond) and not cond.septic and outs and \
                        outdoor.along_wall(plan, tank_, [a for a, *_ in outs]) > rules.TANK_DRAIN_FAR * 1000:
                    # 汚水の出口がない側にある受水槽のために、外周を回る汚水管を敷かない（嬉野 機械-03: 槽の近くに汚水桝はなく、雨水桝と側溝だけ）
                    R.warnings.append(f"屋外の{outdoor.TANK_DRAIN}は、いちばん近い汚水の出口から外周で {rules.TANK_DRAIN_FAR:g}m より遠いため、汚水管へはつないでいません（嬉野の設備図も、槽の近くに汚水桝がない。1店だけの根拠）。"
                                      "排水口空間をとった間接排水で、そばの雨水桝か側溝へ流してよいかを確認してください（要確認）。")
                elif tank_ and owner_std.is_trial(cond) and not cond.septic:
                    # 屋外の受水槽の水抜き・オーバーフロー: 間接排水で受けて、そばのトラップ付き桝から外周の汚水管へ（橿原豊田 機械-03・04 の桝1）
                    extra_ = extra_ + [(tank_, rules.TANK_DRAIN_DFU, outdoor.TANK_DRAIN)]
                sd_, sn_ = getattr(cond, "drain_start_depth", 0.0), getattr(cond, "drain_start_note", "")
                ub_ = _under_beam(R, cond, [(a, w) for a, w, _ in outs])
                part_ = R.under_beam["need"] if ub_ and cond.drain_under_beam_boxes else None     # 範囲の指定があるときは、その出口だけを深くする
                if ub_ > sd_ and not part_:
                    sd_, sn_ = ub_, f"排水管を基礎梁の下端 GL-{cond.drain_under_beam:.2f}m より下に通す（梁下通し）"
                _case_gentle(R, cond)
                deep_ = _case_under_beam(R, cond)
                if not cond.beam_sleeves:                # 孔の指定がない店も、長い冷ケースの主管は外壁での深さを屋外の管に伝える
                    long_ = selfcheck.case_deep(R, cond)
                    deep_ = deep_ + [(a, d) for a, _, d in long_]
                    if long_:
                        R.warnings.append(f"冷ケースの床下の横主管 {len(long_)} 系統（最長 {max(m for _, m, _ in long_):.0f}m）は、1/100 で下げると外壁での管底が GL-{max(d for *_, d in long_):.2f}m になります。"
                                          "屋外の桝の深さはこれに合わせました。基礎梁と当たる高さなら、梁の下を通すか孔を設けるかを構造設計者と決めてください（要確認）。")
                if part_:
                    deep_ = deep_ + [(a, d) for d, _, a in part_]
                    R.warnings.append(f"外壁の一部だけ梁下通しとしたので、その {len(part_)} 系統は管底 GL-{max(d for d, *_ in part_):.2f}m 以深で外へ出し、ほかの出口は浅い起点のままとしました。")
                low_ = outdoor.low_ground_exits(plan, getattr(cond, "low_grounds", None), [a for a, *_ in outs], _frost_drain(cond))
                if low_:
                    deep_ = deep_ + [(a, d) for a, d, _ in low_]
                    R.warnings.append(f"設計GLより低い地盤（{'・'.join(sorted({n for *_, n in low_}))}）へ出る汚水管 {len(low_)} 系統は、その地盤から起点の深さをとり、管底を GL-{max(d for _, d, _ in low_):.2f}m としました"
                                      "（敷戸の設備図の桝1と同じ考え方）。外壁を抜ける高さは基礎梁の孔のままで、外の桝の手前で落とします。")
                if terms.get("DR") and _ac_drain_to(cond, plan) == "sewer":       # 空調ドレンは外壁の外を下ろすので、基礎梁の孔は使わない
                    outs += [(p, rules.AC_DRAIN_DFU * len(g), False) for p, g in _ac_drain_outlets(cond, plan, terms["DR"])]
                if getattr(cond, "sewer_pits", None) and not gt_out:
                    outdoor.drain_pits(R, cond.sewer_pits, (cond.site_points or {}).get("sewer"), [(a, w) for a, w, _ in outs],
                                       main=cond.sewer_main, as_drawn=mode == modes.PRACTICE, septic=getattr(cond, "septic", False), sewer_depth=cond.sewer_depth or None, frost_depth=_frost_drain(cond), exit_depth=ub_, deep=deep_,
                                       relay=(cond.site_points or {}).get("sewer_relay"), via=(cond.site_points or {}).get("sewer_via"), yards=cond.low_yards)
                    if any(nm_ == outdoor.TANK_DRAIN for *_, nm_ in extra_):
                        R.warnings.append("屋外の受水槽の水抜き・オーバーフローの行き先は、図面の汚水桝のつながりにないので描いていません。排水口空間をとった間接排水で、どの桝へつなぐかを決めてください（要確認）。")
                elif gt_out and any(o[2] for o in outs):
                    outdoor.drain(R, plan, [(a, w) for a, w, gr in outs if not gr],
                                  grease=[(a, w) for a, w, gr in outs if gr], sewer_depth=cond.sewer_depth or None, frost_depth=_frost_drain(cond), septic=getattr(cond, "septic", False) and not getattr(cond, "renovation", False),
                                  slope=getattr(cond, "outdoor_drain_slope", 0.0), existing=getattr(cond, "renovation", False),
                                  trunk=_trunk(cond), extra=extra_, perim_min=_perim_min(cond), pit_gap=owner_std.PIT_GAP_M if owner_std.is_trial(cond) else 0.0, holes=_given_holes(cond),
                                  start_depth=sd_, start_note=sn_, deep=deep_)
                else:
                    outdoor.drain(R, plan, [(a, w) for a, w, _ in outs], sewer_depth=cond.sewer_depth or None, frost_depth=_frost_drain(cond), septic=getattr(cond, "septic", False) and not getattr(cond, "renovation", False),
                                  slope=getattr(cond, "outdoor_drain_slope", 0.0), existing=getattr(cond, "renovation", False),
                                  trunk=_trunk(cond), extra=extra_, perim_min=_perim_min(cond), pit_gap=owner_std.PIT_GAP_M if owner_std.is_trial(cond) else 0.0, holes=_given_holes(cond),
                                  start_depth=sd_, start_note=sn_, deep=deep_)
                if opt.small == 2 and not getattr(cond, "sewer_pits", None):
                    _trap_pits(R, plan, groups)
                if not any(g.get("sys") == "RD" for g in getattr(cond, "given_pipes", None) or []):
                    outdoor.rain(R, plan, downspouts=_downspouts(cond, plan), septic=getattr(cond, "septic", False),
                                 how="建物条件で指定した竪樋・樋桝の位置" if getattr(cond, "downspouts", None) else getattr(plan, "downspout_how", None),
                                 ditch=owner_std.rain_direct(cond) if owner_std.is_trial(cond) else cond.fire_use == "4",
                                 main_note=owner_std.RAIN_MAIN_NOTE if owner_std.is_trial(cond) else "", cold=getattr(cond, "cold_region", False),
                                 direct_boxes=getattr(cond, "rain_ditch_boxes", None))
                _ground_notes(R, cond, plan, fire_tank, tpp)
                continue
            groups = [(_outfall_clear(plan, g), g, True) for g in _cluster(ts, rules.OUTFALL_CLUSTER * 1000)]
            grid.cold_pen = 60.0
            if gt_out and food_ids:
                gl = [src for src, g, _ in groups if any(t.room_id in food_ids for t in g)]
                for xy in gl:
                    R.sources.setdefault(xy, []).append("GT グリース阻集器（屋外・この桝の下流）")
                if gl:
                    R.warnings.append(f"油脂を含む排水の系統（{len(gl)} 箇所）は屋外の桝の下流にグリース阻集器を設けます"
                                      "（昭50建告1597号第2第四号、容量は SHASE-S217 により選定）。")
            R.warnings.append(f"最下階のため排水は床下埋設とし、屋外桝 {len(groups)} 箇所へ単独排水としました。")
        elif sysk == "CW" and tank_room is not None:
            # 受水槽のある階: 受水槽（加圧給水ポンプ）から給水し、上階へは立管で送る
            c = tank_room.poly.representative_point()
            src = (c.x, c.y)
            upper = [f for f in cond.floors if f.path and f.level > floor.level]
            riser = None
            if upper and ps_xy:
                riser = Terminal("CW", ps_xy[0], ps_xy[1], -1, 0.0, "給水立管（上階へ）", 20)
                ts = ts + [riser]
            parent, cells = _route_pipe(sysk, src, ts, False, "受水槽・加圧給水ポンプ")
            R.warnings.append(f"給水は{tank_room.name}（受水槽・加圧給水ポンプ）を起点としました"
                              + ("。上階へは立管で送ります。" if riser else "。"))
            if riser:
                def _relabel(upper_fu, sysk=sysk, src=src, ts=ts, parent=parent, cells=cells, riser=riser):
                    riser.load = upper_fu
                    R.routes[sysk] = [rt for rt in R.routes[sysk] if rt.source != src] + \
                        [_label_route(sysk, src, ts, parent, cells)]
                R._cw_relabel = _relabel
            continue
        elif sysk == "V" and _vent_mode(cond) == "aav":
            R.warnings.append(f"通気は通気弁（通気金物）とし、通気管は作図していません（器具群 {len(ts)} 箇所に通気弁）。"
                              "通気弁は SHASE-S218 適合品・点検口のある位置に設けてください。")
            continue
        elif sysk == "CW" and tank_room is None and cond.floors_above == 1 and cond.floors_below == 0:
            # 平屋で受水槽なし: 水道本管から量水器を経て直結給水。屋外（量水器側）から最寄りの外壁で引き込む
            site = getattr(plan, "site", None) or {}
            # 屋外の受水槽（平面図の建物外に「受水槽」の文字。草津矢橋: 東側の屋外機置場に受水槽・加圧給水ポンプ）
            tank_out = _outdoor_tank(plan)
            if tank_out and site.get("meter") and not site.get("well") and math.dist(site["meter"], tank_out) > rules.METER_TANK_FAR:
                R.warnings.append(f"量水器から屋外の受水槽まで、直線で約{math.dist(site['meter'], tank_out) / 1000:.0f}m あります。橿原豊田店の設備図は、開発の図に描かれた量水器を使わず、"
                                  "受水槽にいちばん近い道路の本管から引き込み、量水器も受水槽のそばに置いていました。給水本管の位置を確かめ、近くから引き込めるかを水道の事業者に確認してください（要確認）。")
            if site.get("well"):
                R.warnings.append("給水源は敷地内の井戸（配置図「井戸新規掘削」）です。井戸ポンプ→ろ過器・滅菌装置→受水槽→給水ポンプの"
                                  "水質浄化システムを経て建物へ送るものとし、建物への給水は受水槽・給水ポンプを起点に作図しました。"
                                  "井戸〜受水槽まわりの機器・配管（ろ過器の逆洗排水を含む）は水質浄化システムの図で確認してください。"
                                  "飲用は水道法の水質基準（51項目）の検査と保健所への届出が要ります。"
                                  "1日最大給水量が 20m³ を超える（または居住者が100人を超える）と水道法の専用水道に当たり、布設工事の設計確認・"
                                  "水道技術管理者・定期の水質検査が要ります。使用水量を共用の全棟で合計して保健所に確認してください。")
                if getattr(cond, "site_buildings", None):
                    nm_ = "・".join(b.get("name", "他棟") for b in cond.site_buildings)
                    R.warnings.append(f"井戸・受水槽・給水ポンプは同じ敷地の {nm_} と共用です。受水槽の容量（1日使用水量の4/10〜6/10）と"
                                      "給水ポンプの水量は全棟の合計で決め、他棟への給水管・量水器（棟ごとの子メーター）を分岐してください"
                                      "（ドリームホープ館: 受水槽16m³・給水ポンプ330L/min、量水器40mm×2）。")
            if (owner_std.is_trial(cond) or cond.fire_use == "4") and (tank_out is not None or site.get("meter")):
                # TRIAL標準・物販店舗（ドリームホープ館 機械-13「床下給水配管を天井内配管に変更」も同じ）: 受水槽（または量水器）から最寄りの外壁で1か所引き込み、1階天井配管で各室へ下ろす
                # （郡山八山田 機械-04 ※3・※4・※11、草津矢橋 竣工図。作業室は FL+2,000 以下に露出させない）
                org = tank_out if tank_out is not None else site["meter"]
                L = 0.0
                tgroups = _by_compartment(plan, ts)
                for tg in tgroups:
                    ext = plan.outline.exterior
                    via = [] if tank_out is not None else [tuple(map(float, v)) for v in (cond.site_points or {}).get("meter_via", [])]
                    q = ext.interpolate(ext.project(Point(via[-1] if via else org)))
                    entry = (q.x, q.y)
                    if not L:         # 引込みは1か所。防火区画ごとに室内の系統を分けても、屋外の管は1本だけ描く（苫小牧錦岡で二重に拾っていた）
                        L = outdoor.water_entry(R, plan, org, entry, via=via, cold=getattr(cond, "cold_region", False),
                                                 frost_depth=getattr(cond, "frost_depth", 0.0), depth=cond.water_depth, size=cond.water_entry,
                                                 label="受水槽・加圧給水ポンプ（屋外）" if tank_out is not None else "量水器（位置は仮）" if site.get("assumed") else "量水器（配置図）")
                    _route_pipe(sysk, entry, tg, True, "給水引込み（外壁）→ 1階天井配管")
                if tank_out is not None and site.get("meter") and not site.get("well") and owner_std.is_trial(cond):
                    pts_ = [tuple(map(float, q)) for q in (site["meter"], *(cond.site_points or {}).get("meter_via", []), tank_out)]
                    if len(pts_) == 2 and abs(pts_[0][0] - pts_[1][0]) > 1 and abs(pts_[0][1] - pts_[1][1]) > 1:
                        pts_.insert(1, (pts_[1][0], pts_[0][1]))
                    R.routes["CW"].append(Route("CW", pts_[0], [], [(a, b, f"CW {rules.TANK_INTAKE}A 埋設（受水槽へ）") for a, b in zip(pts_[:-1], pts_[1:])]))
                    R.sources.setdefault((round(pts_[0][0]), round(pts_[0][1])), []).append("量水器（配置図）")
                    R.warnings.append(owner_std.TANK_NOTE)
                R.warnings.append(("給水はTRIAL標準により、" if owner_std.is_trial(cond) else "給水は物販店舗の標準（ドリームホープ館 機械-13・14）により、") + ("屋外の受水槽（加圧給水ポンプ）" if tank_out is not None else "量水器")
                                  + f"から最寄りの外壁で引き込み（屋外埋設 約{L:.0f}m）、1階の天井配管で各室へ下ろしました。"
                                  "作業室内は FL+2,000 以下に配管を露出させない。"
                                  + ("寒冷地のため屋内の給水管の各所に水抜き弁、天井の 25A 以下はテープヒーター巻、引込み部に水抜栓。"
                                     if getattr(cond, "cold_region", False) else ""))
            elif tank_out is not None:
                tgroups = _by_compartment(plan, ts)
                L = 0.0
                for tg in tgroups:
                    entry = _outfall_clear(plan, tg)
                    L += outdoor.water_entry(R, plan, tank_out, entry, cold=getattr(cond, "cold_region", False),
                                             frost_depth=getattr(cond, "frost_depth", 0.0), depth=cond.water_depth, size=cond.water_entry,
                                             label="受水槽・加圧給水ポンプ（屋外）")
                    _route_pipe(sysk, entry, tg, True, "給水引込み（外壁）")
                R.warnings.append(f"給水は屋外の受水槽（加圧給水ポンプ）を起点に、建物の外周を地中（埋設、延長 約{L:.0f}m）で回し、"
                                  + (f"防火区画ごと（{len(tgroups)} か所）に" if len(tgroups) > 1 else "")
                                  + "器具群に近い外壁から引き込みました。量水器から受水槽までは配置図で確認してください。")
            elif site.get("meter"):
                # 量水器から建物外周を地中で回し、器具群に近い外壁で引き込む（売場の天井・防火区画を通さない）
                # 防火区画ごとに器具をまとめ、区画ごとに外壁から引き込む（区画を屋内で貫通しない）
                tgroups = _by_compartment(plan, ts)
                L = 0.0
                for tg in tgroups:
                    entry = _outfall_clear(plan, tg)
                    L += outdoor.water_entry(R, plan, site["meter"], entry, label="量水器（位置は仮）" if site.get("assumed") else "量水器（配置図）", cold=getattr(cond, "cold_region", False),
                                             frost_depth=getattr(cond, "frost_depth", 0.0), depth=cond.water_depth, size=cond.water_entry)
                    _route_pipe(sysk, entry, tg, True, "給水引込み（外壁）")
                R.warnings.append(f"給水は量水器から建物の外周を地中（埋設、延長 約{L:.0f}m）で回し、"
                                  + (f"防火区画ごと（{len(tgroups)} か所）に" if len(tgroups) > 1 else "")
                                  + "器具群に近い外壁から引き込みました（売場の天井と防火区画を通さない）。"
                                  + (f"寒冷地のため引込み部に地下型水抜栓を設け、埋設深さは凍結深度（{getattr(cond, 'frost_depth', 0) or '所轄の値'}m）以深とします。"
                                     if getattr(cond, "cold_region", False) else ""))
            else:
                src = _outfall(plan, ts)
                _route_pipe(sysk, src, ts, True, "給水引込み（屋外・量水器から直結）")
                R.warnings.append("給水は受水槽がないため水道直結とし、屋外（量水器側）から外壁を貫通して引き込みました。"
                                  "量水器・引込み位置は配置図で確認してください。")
            continue
        elif sysk in ("SP", "FH") and (pump_room is not None or getattr(cond, "fire_source", None)):
            # 消火ポンプ室（消火水槽・加圧送水装置）がある場合はそこを起点にする
            # 複合の建物の1区画でポンプ室が別の区画にある店は、図面の消火管の受け口（fire_source）を起点にする
            fs = getattr(cond, "fire_source", None)
            c = Point(fs[0], fs[1]) if fs else pump_room.poly.representative_point()
            src_nm = (fs[2] if len(fs) > 2 else "消火管の受け口") if fs else f"消火ポンプ（{pump_room.name}）"
            # 流水検知装置1個の警戒区域は3,000m2以下。超えるときは防火区画ごとに系統を分ける
            sp_a = sum(plan.rooms[i].area_m2 for i in {t.room_id for t in ts} if i >= 0)
            lim, parts = rules.SP_ZONE_MAX, [ts]
            if sysk == "SP" and sp_a > lim:
                own = owner_std.sp_own_zone(cond)
                parts = _pack_zones(plan, _by_compartment(plan, ts), lim, own)
                if own and len(parts) > len(_pack_zones(plan, _by_compartment(plan, ts), lim)):
                    R.warnings.append(f"流水検知装置は、{own:,.0f}m2 以上の防火区画ごとに1個としました（九州の3区画の店は、日南平野・山鹿・大町・須恵旅石の4店とも3個）。"
                                      "隣の区画とまとめて減らせるかは、所轄消防と決めてください。")
                if not own and getattr(cond, "drawing_mode", "") == modes.PRACTICE and owner_std.is_trial(cond):
                    lims, want = modes.sp_zone_limits(sp_a, lim)
                    tries = ((l_, _pack_zones(plan, _by_compartment(plan, ts), l_)) for l_ in lims)
                    lim, parts = next(((l_, g_) for l_, g_ in tries if len(g_) <= want), (lim, parts))
            want_, src_ = sp_systems(cond, plan) if sysk == "SP" else (0, "")
            if want_ > len(parts):
                n0 = len(parts)
                parts = _split_front(plan, parts, want_)
                R.warnings.append(f"流水検知装置は、{src_}に合わせて {want_} 系統としました（面積と防火区画だけなら {n0} 系統。風除室と客用便所まわりを1系統に分けた）。" if len(parts) == want_ else
                                  f"流水検知装置は {len(parts)} 系統で描きましたが、{src_}では {want_} 系統です。分け方を図面で確かめてください（要確認）。")
            elif want_ and want_ < len(parts):
                R.warnings.append(f"流水検知装置は、面積と防火区画から {len(parts)} 系統で描きましたが、{src_}では {want_} 系統です。まとめ方を図面で確かめてください（要確認）。")
            for k, g in enumerate(parts):
                # 1系統の中でも、管は防火区画ごとに引く（枝管ごとに区画の壁を貫通させない）
                sub = _by_compartment(plan, g) if len(parts) > 1 else [g]
                for g2 in sub[1:]:
                    _route_pipe(sysk, (c.x, c.y), g2, False)
                _route_pipe(sysk, (c.x, c.y), sub[0], False, src_nm if k == 0 else f"SP 流水検知装置（{len(parts)}系統）")
            if len(parts) > 1:
                za = [sum(plan.rooms[i].area_m2 for i in {t.room_id for t in g} if i >= 0) for g in parts]
                R.warnings.append(f"SP は流水検知装置を {len(parts)} 個とし、防火区画をまたがないように系統を分けました（"
                                  + "・".join(f"{a:,.0f}m2" for a in za) + f"。1個の警戒区域は {lim:,}m2 以下）。各系統の最も遠い枝管の先に末端試験弁を設けます。")
                if max(za) > rules.SP_ZONE_MAX:
                    R.warnings.append(f"落としどころ版: 流水検知装置1個の警戒区域が、消防本部の審査基準の目安 {rules.SP_ZONE_MAX:,}m2 を超えます（最大 {max(za):,.0f}m2）。"
                                      "過去の設備図（苫小牧錦岡は店舗(1)＋倉庫・通路で約4,000m2、富田林は約3,150m2）に合わせた数で、所轄消防の了解が要ります。")
            elif sysk == "SP" and sp_a > rules.SP_ZONE_MAX:
                R.warnings.append(f"SP の警戒区域が {sp_a:,.0f}m2 で {rules.SP_ZONE_MAX:,}m2 を超えます。流水検知装置を増やして系統を分けてください。")
            R.warnings.append(f"{sysk} は{src_nm}を起点としました。消火水槽と加圧送水装置はこの区画の外にあるので、建物全体の消火設備の図で、受け口の口径と圧力、流水検知装置の置き場所を確かめてください。" if fs else
                              f"{sysk} は{pump_room.name}（消火水槽・加圧送水装置）を起点としました。")
            continue
        elif (sysk in ("V", "DR") and cond.floors_above == 1 and cond.floors_below == 0
              and not any(r.use in ("ps", "ds") for r in plan.rooms)):
            # 平屋でPSがない: 1本の立管へ集めず、防火区画・外壁の面ごとに最寄りの外壁から外へ出す
            to_ = _ac_drain_to(cond, plan) if sysk == "DR" else ""
            gs = [(_outfall(plan, g), g) for g in _by_wall(plan, ts, 8000)] if sysk == "V" else _ac_drain_outlets(cond, plan, ts)
            for src, g in gs:
                if sysk == "V":       # 通気口（下水のにおい）は外気の取入口から離す
                    q, _ = _clear_point(plan, Point(src), [rt.source for rt in R.routes.get("OA", [])])
                    src = (q.x, q.y)
                _route_pipe(sysk, src, g, False,
                            "V 通気口（外壁・ベントキャップ）" if sysk == "V" else f"DR ドレン放流（外壁・{'汚水のトラップ桝' if to_ == 'sewer' else '雨水桝'}へ）")
            R.warnings.append(f"通気は {len(gs)} 系統に分け、最寄りの外壁の通気口で外へ出しました（窓・給気口の上端から600mm以上高くするか、"
                              "水平に3m以上離す）。" if sysk == "V" else
                              f"空調ドレンは {len(gs)} 系統に分け、最寄りの外壁から屋外の"
                              + ("汚水桝へ流しました（" + ("図面に空調ドレンの接続の指示がある" if not getattr(cond, "ac_drain_to", "") else "建物条件の指定") + "。"
                                 "下水のにおいが戻らないよう、つなぐ桝はトラップ付きにする。"
                                 if to_ == "sewer" else "雨水桝へ流しました（富田林の設備図は汚水のトラップ桝へつないでいた。行き先を下水道局の決まりと図面で確かめ、違うときは ac_drain_to で指定する。")
                              + "勾配1/100以上。天井内の下がりが大きい系統はドレンアップメカを使う）。")
            continue
        else:
            src = ps_xy if (ps_xy and sysk not in ("SP", "FH")) else _pick_shaft(plan, ts, R.warnings)
            groups = [(src, ts, False)]
        for src, ts, outside in groups:
            _route_pipe(sysk, src, ts, outside)
        grid.cold_pen = 0.0

    # ---------------- 冷媒（屋外機 → 室内機）
    if terms["R"] and getattr(cond, "existing_ac", False):
        # 既存空調の再利用（改修）: 室内機の位置は記号だけ示し、屋外機・冷媒配管は新設しない
        R.warnings.append(f"冷媒: 既存の空調（天井カセット・屋外機）を再利用する改修のため、屋外機・冷媒配管は新設しません"
                          f"（室内機 {len(terms['R'])} 台は位置の目安。既存機の能力・台数・撤去（フサギ）は現地調査で確認）。")
        R.routes["R"] = []
        R.existing_ac = True
        for d in R.designs:
            d.warnings = [("参考（既存空調を再利用するため新設しない）: " + w) if "空調は空冷パッケージ" in w else w
                          for w in d.warnings]
    elif terms["R"]:
        if cond.outdoor_unit_xy:
            p = Point(cond.outdoor_unit_xy)
        else:
            base = ps_xy or (plan.outline.centroid.x, plan.outline.centroid.y)
            p = plan.outline.exterior.interpolate(plan.outline.exterior.project(Point(base)))
            R.warnings.append("屋外機位置は外壁上に仮置きです。入力画面で屋外機の位置を指定できます。")
        # 室内機の合計が屋外機1台の上限（rules.OUTDOOR_UNIT_MAX_KW）を超えるときは系統を分ける。
        # 室内機を外壁への最寄り点の位置（外周に沿った距離）の順に並べ、上限までずつまとめて、
        # 各系統の屋外機をその室内機群に最も近い外壁上に置く（郡山八山田: 室内機計812kWを屋外機1台から
        # 樹状に配管していた。メーカーの容量・配管長の許容を超えるため）。
        total_kw = sum(t.load for t in terms["R"])
        roof_xy = set()
        store_pkg = (not owner_std.is_trial(cond)) and cond.fire_use == "4"
        if (owner_std.is_trial(cond) or store_pkg) and not cond.outdoor_unit_xy:
            # TRIAL標準（別途工事）: 室ごとの空冷パッケージ。売場など大きな室は室内機1組（同時ツイン）ごとに屋外機1台
            ext = plan.outline.exterior
            sb = getattr(cond, "site_boundary", None) or []
            site_ = Polygon(sb) if len(sb) >= 3 else None
            byroom = {}
            for t in terms["R"]:
                byroom.setdefault(t.room_id, []).append(t)
            gl = []
            fixed_r = []
            roof_xy = {(a["x"], a["y"]) for a in opt.ac_units if a.get("roof")}
            for rid, g in byroom.items():
                au = [a for a in opt.ac_units if a["room"] == plan.rooms[rid].name]
                if au and all(a.get("at") for a in au):          # 図面の室内機: 屋外機ごとの組をそのまま使う
                    it = iter(g)
                    fixed_r += [(Point(a["x"], a["y"]), [next(it) for _ in a["at"]]) for a in au]
                    continue
                if au and len(au) == len(g):
                    fixed_r += _ac_assign(au, g)
                    continue
                if len(g) > 2 or sum(t.load for t in g) > rules.OUTDOOR_UNIT_MAX_KW:
                    gl += [[t] for t in g]
                else:
                    gl.append(g)
            groups_r = []
            for g in gl:
                c_ = Point(sum(t.x for t in g) / len(g), sum(t.y for t in g) / len(g))
                if plan.party_walls and owner_std.is_trial(cond) and plan.rooms[g[0].room_id].use == "shop":      # 界壁のある区画の売場は屋上
                    c_ = _roof_spot(plan, c_, list(roof_xy))
                    roof_xy.add((c_.x, c_.y))
                    groups_r.append((c_, g))
                else:
                    groups_r.append((_ac_wall_point(plan, c_, site_), g))
            groups_r += fixed_r
            R.warnings[-1:] = [w for w in R.warnings[-1:] if not w.startswith("屋外機位置は外壁上に仮置き")]
            yard = getattr(cond, "outdoor_yard", None)
            if yard and len(yard) >= 2:
                # 図面で屋外機置場が決まっている（宮若宮田 土地利用計画: 「住宅に近いためポーチ上に冷設・室外機を置いています」）
                # → 置場の線上に、室内機群の位置の順に等間隔で並べる（正面を避ける決まりより図面を優先）
                yl = LineString([tuple(map(float, q)) for q in yard])
                cen = lambda g: Point(sum(t.x for t in g) / len(g), sum(t.y for t in g) / len(g))
                # 置場へ寄せるのは売場の系統と、置場が最寄りの外壁と大差ない（1.5倍以内）系統。
                # 奥の作業室・事務所まで置場から引き回さない（配管長の許容・施工性。作業室は後方の外壁）
                shop_ids = {r.id for r in plan.rooms if r.use == "shop"}
                to_yard = lambda g, wp: (g[0].room_id in shop_ids) or yl.distance(cen(g)) <= 1.5 * wp.distance(cen(g)) + 3000
                wall_pts = {id(g): q for q, g in groups_r}
                gs = sorted([g for g in gl if to_yard(g, wall_pts[id(g)])], key=lambda g: yl.project(cen(g)))
                rest = [(wall_pts[id(g)], g) for g in gl if not to_yard(g, wall_pts[id(g)])]
                n = len(gs)
                groups_r = [(yl.interpolate(yl.length * (i + 0.5) / n), g) for i, g in enumerate(gs)] + rest
                R.warnings.append(f"屋外機 {n} 台は図面の屋外機置場（{getattr(cond, 'outdoor_yard_note', '') or '建物条件 outdoor_yard'}）に"
                                  f"並べました（{yl.length / 1000:.0f}m に {n} 台、間隔 {yl.length / max(n, 1) / 1000:.1f}m）。"
                                  + (f"置場から遠い作業室・事務所等の {len(rest)} 台は、その室に最も近い外壁に置きました（客用出入口側は避ける）。" if rest else ""))
            if store_pkg:
                R.warnings.append(f"冷媒: 物販店舗のため室ごとの空冷パッケージ（本工事）とし、屋外機 {len(groups_r)} 台を室内機に最も近い外壁上に"
                                  "仮置きしました（客用出入口・風除室のある正面の外壁には置かない。ドリームホープ館 機械-04 PAC-1〜9：売場 25kW 同時ツイン、"
                                  "寿司作業室・生ごみ庫はルームエアコン、惣菜作業室は厨房用エアコン）。")
                R.ac_package_main = True
            else:
                R.ac_package_main = any(q[0] == "本工事" and re.search(q[1], "空調") for q in getattr(cond, "kubun", None) or [])
                R.warnings.append(f"冷媒: TRIAL標準により室ごとの空冷パッケージとし、屋外機 {len(groups_r)} 台を"
                                  + (f"置きました（{len(fixed_r)} 台は{getattr(cond, 'ac_units_note', '') or '平面図の屋外機の位置'}" + ("、残りは最寄りの外壁）。" if len(fixed_r) < len(groups_r) else "）。") if fixed_r else
                                     "室内機に最も近い外壁上に仮置きしました（客用出入口・風除室のある正面の外壁には置かない）。" if not yard else "図面の屋外機置場に置きました。")
                                  + (owner_std.AC_NOTE.replace("空調は別途工事。", "空調は本工事（関連工事区分表）。") if any(q[0] == "本工事" and re.search(q[1], "空調") for q in getattr(cond, "kubun", None) or []) else owner_std.AC_NOTE) + (owner_std.AC_NOTE_COLD if getattr(cond, "cold_region", False) else ""))
            R.ac_package = True
        elif cond.outdoor_unit_xy or total_kw <= rules.OUTDOOR_UNIT_MAX_KW:
            groups_r = [(p, terms["R"])]
        else:
            ext = plan.outline.exterior
            order = sorted(terms["R"], key=lambda t: ext.project(Point(t.x, t.y)))
            groups_r, cur, kw = [], [], 0.0
            for t in order:
                if cur and kw + t.load > rules.OUTDOOR_UNIT_MAX_KW:
                    groups_r.append(cur); cur, kw = [], 0.0
                cur.append(t); kw += t.load
            if cur:
                groups_r.append(cur)
            groups_r = [(ext.interpolate(ext.project(Point(sum(t.x for t in g) / len(g), sum(t.y for t in g) / len(g)))), g)
                        for g in groups_r]
            R.warnings[-1:] = [w for w in R.warnings[-1:] if not w.startswith("屋外機位置は外壁上に仮置き")]
            R.warnings.append(f"冷媒: 室内機の合計 {total_kw:.0f}kW を屋外機1台 {rules.OUTDOOR_UNIT_MAX_KW:.0f}kW 以下の"
                              f" {len(groups_r)} 系統に分け、各系統の屋外機を室内機群に最も近い外壁上に仮置きしました"
                              "（屋外機置場・犬走り・屋上の位置は空調設計で決める。冷媒配管長・高低差はメーカーの許容内を確認）。")
        R.routes["R"] = []
        for q, ts_r in groups_r:
            R.sources.setdefault((q.x, q.y), []).append("屋外機（屋上へ）" if (q.x, q.y) in roof_xy else "屋外機")
            # 屋外機置場が外壁から離れている（ポーチ上など）: 最寄りの外壁で建物へ入れ、置場から外壁までは屋外の直線
            ext_ = plan.outline.exterior
            qw = q if plan.outline.contains(q) or ext_.distance(q) < 150 else ext_.interpolate(ext_.project(q))
            parent, cells = tree("R", (qw.x, qw.y), ts_r, root_is_outside=not plan.outline.contains(qw))
            load = router.accumulate(parent, cells, ts_r)
            segs_r = router.segments(grid, parent, lambda c, load=load: "R " + sizing.refrigerant_size(load.get(c, 0)))
            if qw is not q:
                segs_r.append(((q.x, q.y), (qw.x, qw.y), "R " + sizing.refrigerant_size(sum(t.load for t in ts_r))))
            R.routes["R"].append(Route("R", (q.x, q.y), ts_r, segs_r))

    if terms.get("V") and getattr(cond, "vent", "pipe") == "auto":
        R.warnings.append(f"通気方式: {getattr(cond, '_vent_why', '')}としました。")
    if owner_std.is_trial(cond):
        R.warnings.append("施主標準: TRIAL標準（建物条件 owner_standard=\"trial\"）を当てています。図面の表題欄・特記仕様書・工事区分表で"
                          "TRIALの店舗か確かめてください（ドリームホープ館は物販店舗でもTRIAL標準ではなく、空調は本工事・売場に換気扇あり）。")
    elif cond.fire_use == "4":
        R.warnings.append("施主標準: 指定なし（一般の物販店舗として設計）。TRIALの店舗なら建物条件に owner_standard=\"trial\" を入れてください。")
    _given_items(R, cond)
    if owner_std.is_trial(cond) and opt.ventilation:
        store_air.place(R, plan, designs, getattr(cond, "supply_fans", None), opt.small, mode == modes.PRACTICE, getattr(cond, "shop_inlet_avoid", None),
                        store_in, opt.warm, cond, opt.cold_six)
    if owner_std.is_trial(cond) and getattr(cond, "cold_region", False):
        _cold_heaters(R, plan, opt.small)
    _place_extinguishers(R, plan, cond)
    if owner_std.is_trial(cond):
        _trial_kitchen_extinguishers(R, plan)
    if getattr(cond, "cold_region", False):
        _cold_notes(R, designs, cond)
    _find_penetrations(R, cond)
    _area_compartment_note(R, cond, plan)
    _check_section(R, cond, floor, drain_len)

    for d in designs:
        for w in d.warnings:
            R.warnings.append(f"[{d.room.name or '室' + str(d.room.id)}] {w}")
    selfcheck.run(R, cond)
    laws.run(R, cond)
    return R


def _given_items(R, cond):
    """図面に書かれた機器・配管（建物条件 given_points / given_pipes）をそのまま写す。"""
    pipes = getattr(cond, "given_pipes", None) or []
    pts = getattr(cond, "given_points", None) or []
    for g in pipes:
        q = [tuple(map(float, p)) for p in g["pts"]]
        R.routes.setdefault(g["sys"], []).append(Route(g["sys"], q[0], [], [(a, b, g["label"]) for a, b in zip(q[:-1], q[1:])]))
    for x, y, lab in pts:
        R.sources.setdefault((round(x), round(y)), []).append(lab)
    eh = [(x, y, l) for x, y, l in pts if l.startswith("EH ")]
    if eh:        # 図面に湯沸器の位置があれば、台数は図面に合わせる（室ごとの推定を使わない）
        room = lambda x, y: next((r.name for r in R.plan.rooms if r.poly.buffer(200).contains(Point(x, y))), "")
        R.local_heaters = [room(x, y) for x, y, l in eh if "瞬間" not in l]
        old = dict(getattr(R, "local_instant", None) or [])
        kw = lambda l: re.search(r"([\d.]+)kW", l)            # 図面に容量があれば図面を優先（今宿 惣菜は40kW。TRIALの実績は20kW）
        R.local_instant = [(room(x, y), f"電気湯沸器（瞬間式 {kw(l).group(1)}kW）" if kw(l) else old.get(room(x, y), "電気瞬間湯沸器（容量は機器表で確認）"))
                           for x, y, l in eh if "瞬間" in l]
    trunk = max([int(m) for rt in R.routes.get("D", []) for _, _, l in rt.segments for m in re.findall(r"D (\d+)A", l)] or [0])
    thin = [int(m) for g in pipes if g["sys"] == "D" and "取付管" in g["label"] for m in re.findall(r"φ(\d+)", g["label"])]
    if thin and min(thin) < trunk:
        R.warnings.append(f"図面の取付管 φ{min(thin)} が、上流の屋外汚水主管 {trunk}A より細くなっています。"
                          + ("公共桝で受けて取付管へつなぐ形とします（名古屋秋葉の設備図は主管125A→公共桝→取付管100A）。桝の下流で細くなるので、"
                             "排水量を示して下水道の管理者と確認してください。" if owner_std.is_trial(cond) and trunk <= owner_std.SEWER_MAIN_MIN else
                             "排水管は下流へ向かって細くできないため、"
                          f"取付管を {trunk}A 以上にするか、負荷を確かめて主管を細くするか、下水道の管理者と決めてください。"))
    if pipes or pts:
        R.warnings.append(f"図面に書かれた配管 {len(pipes)} 本・機器 {len(pts)} か所は、位置と管径を図面から写しました"
                          + (f"（{cond.given_note}）" if getattr(cond, "given_note", "") else "") + "。管径の計算はしていません。")


def _free_spot(line, c, used, pitch, ok=lambda q: True):
    """線 line の上で、used のどれからも pitch 以上離れ、条件 ok を満たす、c に最も近い点。"""
    s0 = line.project(c)
    return next((q for k in range(400) for s in ((s0 + k * 250, s0 - k * 250) if k else (s0,)) for q in [line.interpolate(s % line.length)]
                 if ok(q) and all(math.dist((q.x, q.y), u) >= pitch - 1 for u in used)), line.interpolate(s0))


def _roof_spot(plan, c, used):
    """屋上の屋外機の位置: 売場の外周の内側 1.5m の線の上で、室内機 c に最も近い空いた所（1.9m 間隔）。"""
    area = unary_union([r.poly for r in plan.rooms if r.use == "shop"]).buffer(50).buffer(-1550)
    return _free_spot(max(getattr(area, "geoms", [area]), key=lambda g: g.area).exterior, c, used, 1900)


def _beside_work(plan, opt, c, used):
    """図面の印より足した売場の屋外機の位置: 作業室側の外壁の、作業室の屋外機の並びの続き。正面・界壁と、排気の吹出口のそばは避ける。"""
    shops = {r.name for r in plan.rooms if r.use == "shop"}
    work = unary_union([r.poly for r in plan.rooms if r.use in ("workroom", "kitchen")])
    row = [Point(a["x"], a["y"]) for a in opt.ac_units if a.get("x") is not None and a["room"] not in shops]
    if row:
        start = min(row, key=lambda p: p.distance(c))
    else:
        start = _ac_wall_point(plan, work.centroid if not work.is_empty else c)
    front = store_air.front_test(plan)
    outs = [(v["x"], v["y"]) for v in opt.vent_units if v.get("x") is not None]
    return _free_spot(plan.outline.exterior, start, used, 1150, lambda q: not front(q) and not outdoor.on_party_wall(plan, q)
                      and all(math.dist((q.x, q.y), o) >= rules.OUTDOOR_UNIT_CLEAR for o in outs))


def _roof_units(plan, opt):
    """位置のない（x・y を書いていない）空調の屋外機の置き場所を決める。隣の店との界壁がある区画の売場は屋上（売場の外壁の内側 1.5m に 1.9m 間隔）、
    ほかは室内機に最も近い外壁の前（正面と界壁は避ける）。戻り値: 屋上の台数。"""
    shops = {r.name: r for r in plan.rooms if r.use == "shop"}
    used = [(a["x"], a["y"]) for a in opt.ac_units if a.get("x") is not None]
    out = []
    for a in opt.ac_units:
        if a.get("x") is None:
            r = next((r for r in plan.rooms if r.name == a["room"]), None)
            if r is None:
                raise ValueError(f"ac_units の室「{a['room']}」が平面図にありません。x・y を書いてください")
            pts = a.get("at") or [[r.poly.centroid.x, r.poly.centroid.y]]
            c = Point(sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
            roof = a.get("roof", bool(plan.party_walls) and a["room"] in shops)
            q = _roof_spot(plan, c, used) if roof else _beside_work(plan, opt, c, used) if a.get("beside_work") else _free_spot(plan.outline.exterior, _ac_wall_point(plan, c), used, 1150, lambda q: not outdoor.on_party_wall(plan, q))
            a = dict(a, x=q.x, y=q.y, roof=roof)
            used.append((q.x, q.y))
        out.append(a)
    opt.ac_units = out
    return sum(1 for a in out if a.get("roof"))


def _unit_number_gap(texts):
    """平面図の空調機の通し番号（001・002…の3桁）の欠番。10台以上が 001 から並び、欠番が3つ以下のときだけ返す。"""
    no = sorted({int(t) for t in (x.strip() for x in texts) if re.fullmatch(r"0\d\d", t) and int(t)})
    if len(no) < 10 or no[0] != 1:
        return []
    miss = [k for k in range(1, no[-1]) if k not in no]
    return [f"{k:03d}" for k in miss] if len(miss) <= 3 else []


def _ac_assign(units, ts):
    """図面の屋外機と室内機の組合せ: 総延長が最小になるように1台ずつ割り当てる。"""
    M = [[math.dist((t.x, t.y), (a["x"], a["y"])) for a in units] for t in ts]
    j = list(range(len(ts)))
    better = True
    while better:           # 2台ずつ入れ替えて短くなる間くり返す
        better = False
        for a in range(len(j)):
            for b in range(a + 1, len(j)):
                if M[a][j[b]] + M[b][j[a]] < M[a][j[a]] + M[b][j[b]] - 1:
                    j[a], j[b] = j[b], j[a]
                    better = True
    out = []
    for t, k in zip(ts, j):
        t.load, t.label = units[k]["kw"], f"{units[k]['kw']}kW"
        out.append((Point(units[k]["x"], units[k]["y"]), [t]))
    return out


def _ac_wall_point(plan, c, site=None):
    """屋外機の仮置き位置: 室内機群に最も近い外壁上の点。ただし客用出入口（風除室・ポーチ）のある正面の外壁は避ける
    （客の動線・駐車場側に屋外機を並べない。ドリームホープ館: 売場の屋外機が正面に出ていた）。"""
    ext = plan.outline.exterior
    q = ext.interpolate(ext.project(c))
    front = store_air.front_test(plan)
    # 敷地境界まで屋外機と点検の空き（OUTDOOR_UNIT_SITE_GAP）が取れない外壁も避ける
    tight = lambda p: site is not None and site.exterior.distance(p) < rules.OUTDOOR_UNIT_SITE_GAP
    if not front(q) and not tight(q) and not outdoor.on_party_wall(plan, q):
        return q
    side = [p for g in front.side for p in [g.interpolate(g.project(c))] if not tight(p) and not outdoor.on_party_wall(plan, p)] or [g.interpolate(g.project(c)) for g in front.side]
    return min(side, key=lambda p: p.distance(c)) if side else q


_GT_PAT = re.compile(r"^(ＧＴ|GT)(-?\d+)?$|グリストラップ|グリーストラップ|グリース阻集器")


def _gt_by_cold(plan, rooms):
    """TRIAL のグリース阻集器の置き場所: 同じ部門の冷蔵庫・冷凍庫（プレファブ）の壁のすぐ前の作業室の床。冷蔵庫と冷凍庫の境目に近い所にする。
    富田林・天理嘉幡・下関長府・桂川・関片倉・東水巻の答えとも、冷蔵庫・冷凍庫の壁から芯まで約0.4〜0.6m（人の動線と厨房機器の下を避け、壁際で点検できる）。"""
    ks = {k for r in rooms for k in ("鮮魚", "惣菜", "精肉") if k in (r.name or "")}
    cold = [r for r in plan.rooms if r.use == "cold" and any(k in (r.name or "") for k in ks)]
    best = None
    for w in rooms:
        near = [c for c in cold if c.poly.distance(w.poly) < 300]
        if not near:
            continue
        inner = w.poly.buffer(-owner_std.GT_COLD_OFFSET, join_style=2)
        face = [inner.exterior.intersection(c.poly.buffer(owner_std.GT_COLD_OFFSET + 300, join_style=2)) if inner.geom_type == "Polygon" and not inner.is_empty else None for c in near]
        face = [(c, f) for c, f in zip(near, face) if f is not None and f.length > 600]
        if not face:
            continue
        if len(face) > 1:                    # 2つの庫の境目
            (a, fa), (b, _) = sorted(face, key=lambda k: -k[1].length)[:2]
            q = min((p for p in _along(fa, 50)), key=lambda p: b.poly.distance(p))
        else:
            q = face[0][1].interpolate(0.5, normalized=True) if face[0][1].geom_type == "LineString" else max(face[0][1].geoms, key=lambda g: g.length).interpolate(0.5, normalized=True)
        L = sum(f.length for _, f in face)
        if best is None or L > best[0]:
            best = (L, (q.x, q.y))
    return best[1] if best else None


def _along(line, step):
    """線（折れ線の集まりでもよい）の上の点を step [mm] おきに返す。"""
    for g in getattr(line, "geoms", [line]):
        if g.geom_type == "LineString":
            for k in range(int(g.length // step) + 1):
                yield g.interpolate(k * step)


def _gt_outdoor(cond, plan, food_ids, R) -> bool:
    """GT を屋外1台にまとめるか（False=作業室ごとの室内型。最終の排水器具から3m以内）。上から順に決める。

    1. 建物条件の指定・図面の記載（2026-12-17 ユーザー決定: 図面を標準より優先）
    2. 寒冷地は室内型（油脂が冷えて固まり、凍結もする。北見の設計図、2026-12-16 ユーザー決定）
    3. 改修も室内型（屋外の排水管・桝を新設しにくい。伊勢崎の機器表 GT-1〜3 室内、2026-12-17）
    4. TRIAL は室内型（2026-12-23 ユーザー決定。寒冷地扱いでない店の設計図は室内9店・屋外3店）
    5. それ以外は rules.GT_MODE（屋外1台、2026-12-16 ユーザー決定）
    """
    if getattr(cond, "gt_outdoor", False):
        return True
    if getattr(cond, "gt_indoor", False) or _gt_in_drawings(cond, plan, food_ids, R):
        return False
    if getattr(cond, "cold_region", False) or (getattr(cond, "renovation", False) and not getattr(cond, "raised_floor", False)):
        return False
    if owner_std.is_trial(cond):
        if food_ids and getattr(cond, "gt_points", None):
            R.warnings.append(f"GT は建物条件で指定した {len(cond.gt_points)} か所（gt_points）に、作業室ごとの室内型で置きました。")
        elif food_ids:
            R.warnings.append("GT は図面に記載がないため、TRIAL の標準で作業室ごとの室内型としました（2026-12-23 決定）。"
                              "図面で屋外の1台と分かったら、建物条件に gt_outdoor=true を入れてください。")
        return owner_std.GT_MODE == "outdoor"
    return rules.GT_MODE == "outdoor"


def _gt_in_drawings(cond, plan, food_ids, R) -> bool:
    """図面に室内の GT の記載があるか（2026-12-17 ユーザー決定: 図面の記載を標準より優先）。

    平面図では作業室の中（＋1.5m）の「ＧＴ」等の文字、平面詳細図・機器表（cond.detail_plans）では文字があれば室内型とする。
    """
    import unicodedata
    hit = []
    rooms = [r for r in plan.rooms if r.id in food_ids]
    for t in list(plan.texts) + list(getattr(plan, "other_texts", [])):
        if _GT_PAT.search(unicodedata.normalize("NFKC", t.text.strip())) and \
                any(r.poly.buffer(1500).contains(Point(t.x, t.y)) for r in rooms):
            hit.append("平面図")
            break
    floor_paths = {os.path.basename(getattr(f, "path", "") or "") for f in (cond.floors or [])}
    for p in getattr(cond, "detail_plans", None) or []:
        if os.path.basename(p) in floor_paths:
            continue        # 入力の平面図そのもの: 上で文字の位置（作業室の中か）を見ている。凡例の「グリーストラップ蓋」だけでは室内にしない（グロッサリア館）
        try:
            from . import jww_reader as jr
            d = jr.read(p)
            if any(e.kind == "text" and _GT_PAT.search(unicodedata.normalize("NFKC", e.text.strip()))
                   for e in jr.explode(d)):
                hit.append(p.split("/")[-1])
        except Exception:
            continue
    if hit and not getattr(R, "_gt_note", False):
        R._gt_note = True
        R.warnings.append("GT は図面の記載（" + "・".join(hit) + "）に従い作業室ごとの室内型としました"
                          "（2026-12-17 決定: 図面の記載を標準より優先）。")
    return bool(hit)


def _split_kitchen_sheet(ksh):
    """複数室の JWW 厨房図を、室名の位置ごとの給排水図に分ける（同じ図に描かれた室はまとめて1回で位置合わせ）。
    ドリームホープ館 機械-25〜28: 惣菜・寿司・鮮魚は1つの図、産直は別の図 → 1回の位置合わせでは産直が合わなかった。"""
    path = ksh.get("path", "")
    labels = [x for x in ksh.get("room", "").split(",") if x]
    if not path or len(labels) < 2 or not (path.lower().endswith((".jww", ".jwc")) or open(path, "rb").read(8) == b"JwwData."):
        return [ksh]
    from . import kitchen_jww
    cen = kitchen_jww.room_centers(path, labels)
    if len(cen) < 2:
        return [ksh]
    groups = []
    for lab in labels:
        c = cen.get(lab)
        if c is None:
            continue
        g = next((g for g in groups if math.dist(g["c"], c) < 150), None)
        if g:
            g["labs"].append(lab)
        else:
            groups.append({"c": c, "labs": [lab]})
    if len(groups) < 2:
        return [ksh]
    return [dict(ksh, room=",".join(g["labs"]), _near=g["c"]) for g in groups]


def _add_kitchen(R, plan, ksh, terms, opt):
    """厨房の給排水設備図を読み、平面図へ位置合わせして、接続点を末端として追加する。"""
    import pymupdf
    from . import kitchen_reader as kr, align
    from .model import Terminal
    path = ksh.get("path", "")
    part = []
    if ksh.get("points") and not path:
        # 厨房図がまだ届いていない店: 平面図に描かれた給排水の印から拾った接続点だけで描く（天理嘉幡 A-10・A-11,12）
        from types import SimpleNamespace
        path, ks, k, page = "（建物条件の接続点）", SimpleNamespace(connections=[]), 1.0, 0
    elif path.lower().endswith((".jww", ".jwc")) or open(path, "rb").read(8) == b"JwwData.":
        # JWW の厨房図: 文字がそのまま読めるので注記と引出線から接続点を取る（kitchen_jww）
        from . import kitchen_jww
        ks, segs, _box = kitchen_jww.read(path, near=ksh.get("_near"))
        page = 0
        scale = ksh.get("scale") or ks.scale
        k = 25.4 / 72.0 * scale
        # 1枚に複数の室（例: 精肉作業室・売場・休憩室）が並ぶ厨房図: 「＜休憩室設置 貯湯式電気温水器＞」のような
        # 別の室の注記の近く（2.5m以内）にある接続点は、指定の室のものではないので使わない
        # （草津矢橋: 休憩室の電気温水器・売場の製氷機の接続点まで精肉作業室に重ねて位置合わせを誤っていた）
        lab0 = (ksh.get("room", "").split(",") or [""])[0]
        if lab0 and getattr(ks, "texts", None):
            others = []
            for t, x, y in ks.texts:
                m = re.search(r"[<＜]\s*(\S+?)設置", t)
                if m and not lab0.startswith(m.group(1)[:2]):
                    others.append((x, y))
            if others:
                keep = [c for c in ks.connections
                        if min(math.dist((c.x * k, c.y * k), (x * k, y * k)) for x, y in others) > 2500]
                if keep and len(keep) < len(ks.connections):
                    R.warnings.append(f"厨房図 {path.split('/')[-1]}: 別の室の機器（「＜○○設置＞」の注記の近く）の接続点 "
                                      f"{len(ks.connections) - len(keep)} 個は {lab0} に入れませんでした。")
                    ks.connections = keep
        # 接続点の注記がない厨房図（機器表に口径だけがある。関片倉）でも、建物条件の points があればその点で描く
        cxs = [c.x * k for c in ks.connections]
        cys = [-c.y * k for c in ks.connections]
        bx = (min(cxs) - 2500, min(cys) - 2500, max(cxs) + 2500, max(cys) + 2500) if cxs else None
        inb = lambda P: bx[0] <= P[0] <= bx[2] and bx[1] <= P[1] <= bx[3]
        for a, b in segs if bx else []:
            A, B = (a[0] * k, -a[1] * k), (b[0] * k, -b[1] * k)
            if math.dist(A, B) > 2000 and (abs(A[0] - B[0]) < 1 or abs(A[1] - B[1]) < 1) and inb(A) and inb(B):
                part.append((A, B))
        if not ks.connections and not ksh.get("points"):
            R.warnings.append(f"厨房図 {path.split('/')[-1]}: 給水・給湯・排水の接続注記が見つかりません。")
            return
    else:
        page = ksh.get("page")
        page = (page - 1) if page else kr.find_plumbing_page(path)
        if page is None:
            R.warnings.append(f"厨房図 {path}: 給水・給湯・排水設備図のページが見つかりません。")
            return
        scale = ksh.get("scale", 50)
        ks = kr.read_sheet(path, page, scale)
        pg = pymupdf.open(path)[page]
        k = 25.4 / 72.0 * scale
        H = pg.rect.height
        for a, b in kr._segments(pg):
            A, B = (a[0] * k, -a[1] * k), (b[0] * k, -b[1] * k)
            orth = abs(A[0] - B[0]) < 1 or abs(A[1] - B[1]) < 1
            if (math.dist(A, B) > 800 and orth and max(abs(a[0] - b[0]), abs(a[1] - b[1])) < 0.5 * H
                    and a[1] < 0.85 * H and b[1] < 0.85 * H and a[0] > 0.3 * pg.rect.width):
                part.append((A, B))
    pl = [(l.coords[0], l.coords[1]) for l in plan.walls + plan.raw_lines
          if l.length > 800 and (abs(l.coords[0][0] - l.coords[1][0]) < 1 or abs(l.coords[0][1] - l.coords[1][1]) < 1)]
    label = ksh.get("room", "")
    labels = [x for x in label.split(",") if x]          # 「鮮魚作業室,刺身作業室」のように1枚の厨房図が複数室にまたがる場合
    lab = next((t for t in plan.texts if labels and labels[0] in t.text), None)
    center = (lab.x, lab.y) if lab else None
    # 平面図側は指定の室のまわり（＋2m）の線だけを使う（売場の什器・隣の室の線に合わせないように）
    troom = [r.poly.buffer(2000) for r in plan.rooms if labels and any(r.name.startswith(x) for x in labels)]
    if troom:
        from shapely.ops import unary_union as _uu
        zone = _uu(troom)
        pl2 = [l for l in pl if zone.intersects(LineString(l))]
        if len(pl2) >= 4:
            pl = pl2
    _zone = None
    _tg = [r.poly.buffer(300) for r in plan.rooms if labels and any(r.name.startswith(x) for x in labels)]
    if _tg:
        from shapely.ops import unary_union as _uu2
        _zone = _uu2(_tg)
    if ksh.get("points"):
        tf = (0, 0.0, 0.0, 1.0)          # 接続点を平面図の座標で指定した図は、位置合わせをしない（下で差し替える）
    elif ksh.get("transform"):
        # 位置合わせの指定 [回転(90°単位), dx, dy]: 厨房図の向き・縮尺が平面図と違い自動で合わない図面用
        # （GR大野城: マルゼン図は平面図に対し90°回転。平面図に貼り込まれた厨房機器の線と端点の40%が一致する値）
        _r, _dx, _dy = ksh["transform"][:3]
        tf = (int(_r), float(_dx), float(_dy), 1.0)
    else:
        tf = align.align(part, pl, center, 15000 if center else 1e9,
                         points=[(c.x * k, -c.y * k) for c in ks.connections], zone=_zone)
    if tf is None:
        R.warnings.append(f"厨房図 {path}: 平面図への位置合わせができませんでした。")
        return
    n = {"CW": 0, "HW": 0, "D": 0}
    len0 = {k: len(v) for k, v in terms.items()}
    # 位置合わせの検証: 接続点の大半が指定の室（＋1.5m）に入らなければ、合わせ違いとして使わない
    tgt = [r.poly.buffer(1500) for r in plan.rooms if labels and any(r.name.startswith(x) for x in labels)]
    if tgt and ks.connections and not ksh.get("points"):
        inside = sum(any(g.contains(Point(*align.apply((c.x * k, -c.y * k), tf))) for g in tgt)
                     for c in ks.connections)
        if inside < 0.6 * len(ks.connections):
            R.warnings.append(f"厨房図 {path.split("/")[-1]}: 接続点 {len(ks.connections)} 個のうち {label} に入るのは "
                              f"{inside} 個だけで、位置合わせが合っていません。この厨房図は使わず、器具は室の大きさから推定します。")
            return
    import os as _os
    if _os.environ.get("KITCHEN_DEBUG"):
        for c in ks.connections:
            x, y = align.apply((c.x * k, -c.y * k), tf)
            r_ = next((r.name for r in plan.rooms if r.poly.contains(Point(x, y))), None)
            print("KC", c.kind, c.size, round(c.x), round(c.y), round(x), round(y), r_, c.text[:20])
        print("TF", tf)
    _out = 0
    strays = []
    if ksh.get("points"):
        # 建物条件で接続点を平面図の座標で指定（自動の読取りの代わり）
        from .kitchen_reader import Connection
        ks.connections = [Connection(kd, int(sz), float(x) / k, -float(y) / k, nt, indirect="間接" in nt, found_leader=True) for kd, sz, x, y, nt in ksh["points"]]
        tf = (0, 0.0, 0.0, 1.0)
        R.warnings.append(f"厨房図 {path.split('/')[-1]}: 接続点 {len(ks.connections)} か所は、建物条件で指定した平面図の位置を使いました"
                          + (f"（{ksh['points_note']}）。" if ksh.get("points_note") else "。"))
    for c in ks.connections:
        x, y = align.apply((c.x * k, -c.y * k), tf)
        if ksh.get("transform") and not plan.outline.buffer(300).contains(Point(x, y)):
            _out += 1          # 引出線の読み違い（隣の図・凡例に伸びた線）で建物の外に出た接続点は使わない（GR大野城）
            continue
        if _zone is not None and not ksh.get("points") and not _zone.contains(Point(x, y)):
            strays.append(f"{c.kind} {c.size}A ({x:.0f},{y:.0f})")
        rid = next((r.id for r in plan.rooms if r.poly.contains(Point(x, y))), None)
        if rid is None:
            rid = min(plan.rooms, key=lambda r: r.poly.distance(Point(x, y))).id
        if c.kind == "D":
            load = rules.KITCHEN_DFU_BY_SIZE.get(c.size, 4)
            note = "厨房排水" + ("・" + rules.INDIRECT_DRAIN_NOTE if c.indirect else "")
        else:
            load = rules.KITCHEN_FU_BY_SIZE.get(c.size, 3) * (0.75 if c.kind == "HW" else 1)
            note = "厨房" + ("給湯" if c.kind == "HW" else "給水")
        if c.kind == "HW" and not opt.hot_water:
            continue
        m_ = re.search(r"[×xX]\s*(\d)\s*[箇ヶか個]所", unicodedata.normalize("NFKC", c.text or ""))
        cnt = int(m_.group(1)) if m_ else 1          # 「排水 50A ×2箇所」は1つの引出線で2か所（今宿 精肉のシンク2台）。位置は1点にまとめ、負荷は数だけ入れる
        terms[c.kind].append(Terminal(c.kind, x, y, rid, load * cnt, note + (f"（{cnt}か所）" if cnt > 1 else ""), c.size))
        n[c.kind] += cnt
    if strays:
        # 大半は室に入っても一部が隣の室へずれることがある（日向日知屋 寿司: 左右勝手の図を合わせ違え、排水1点が通路に落ちた）
        R.warnings.append(f"厨房図 {path.split('/')[-1]}: {label} の外に出た接続点が {len(strays)} 個あります（{'・'.join(strays)}）。"
                          "位置合わせが合っているか、平面図のシンクの位置と見比べ、違うときは建物条件の points で指定してください。")
    # 厨房図の接続点が入った室では、室の大きさから推定した流し・手洗器を取り除く（二重計上を避ける）。
    # 床排水（集水桝）は厨房図に含まれない設備工事なので残す
    new_ = {k: terms[k][len0[k]:] for k in ("CW", "D")}
    cnt_ = lambda t: int((re.search(r"（(\d)か所）", t.label) or [0, 1])[1])
    got = {t.room_id for v in new_.values() for t in v}
    for d in R.designs:
        if d.room.id in got and any("室の大きさから推定" in w for w in d.warnings):
            est = {rules.FIXTURES[f.kind][0] for f in d.room.fixtures if f.kind != "sump"}
            for k in ("CW", "HW", "D", "V"):
                terms[k][:] = [t for t in terms[k] if not (t.room_id == d.room.id and t.label in est | {"通気"})]
            d.room.fixtures = [f for f in d.room.fixtures if f.kind == "sump"]
            d.warnings = [w for w in d.warnings if "室の大きさから推定" not in w]
            ncw = sum(cnt_(t) for t in new_["CW"] if t.room_id == d.room.id)
            nd_ = sum(cnt_(t) for t in new_["D"] if t.room_id == d.room.id)
            d.warnings.append(f"厨房図の接続点（給水{ncw}・排水{nd_}）を使い、推定した流し・手洗器は外しました"
                              "（床排水の集水桝は設備工事として残す）。")
    if _out:
        R.warnings.append(f"厨房図 {path.split('/')[-1]}: 建物の外に出た接続点 {_out} 個（引出線の読み違い）は使いませんでした。")
    R.kitchens.append(dict(path=path, page=page + 1, room=label, n=n,
                                                       rotation=tf[0] * 90, score=round(float(tf[3]), 2),
                                                       indirect=sum(c.indirect for c in ks.connections),
                            no_leader=sum(not c.found_leader for c in ks.connections)))
    if tf[3] < 0.4:
        R.warnings.append(f"厨房図 {path}: 位置合わせの一致度が低い（{tf[3]:.2f}）。配置を確認してください。")


def _trunk(cond):
    """屋外排水を1本の幹線（総延長最小）でまとめるか: 浄化槽（原水ポンプ槽付きで深さの制約が緩い）か、
    基礎梁の孔が指定されているとき（孔を外周順につなぐ）。公設桝の深さが決まっている下水道放流は従来どおり最短の向き。"""
    return bool(getattr(cond, "beam_sleeves", None)) or (bool(getattr(cond, "septic", False)) and not cond.sewer_depth)


def _sp_other_radius(plan, opt):
    """高感度型のヘッドの、もう一方の有効散水半径（2.6m ⇔ 2.8m）での個数 (r, 個数)。対象でなければ None。
    どちらの型になるかは意匠図では決まらない（桂川土居は意匠図2.8m→設備図2.6m、関片倉は途中2.8m→竣工2.6m、日向日知屋・須恵旅石・富田林は2.8m）ので、
    消火設備の機器表が届くまで両方の数を示す。"""
    r = opt.sp_radius
    if not opt.sprinkler or opt.sp_points or not any(abs(r - v) < 0.01 for v in rules.SP_HS_PAIR):
        return None
    alt = next(v for v in rules.SP_HS_PAIR if abs(r - v) >= 0.01)
    ds, _ = design.design_rooms(plan, dataclasses.replace(opt, sp_radius=alt))
    return alt, sum(d.sp_heads for d in ds)


def _under_beam(R, cond, outs):
    """梁下通し（建物条件 drain_under_beam）: 出口ごとの管の太さから、梁の下を通る管底の深さを決めて図と計算書に書く。
    戻り値: いちばん深い出口の管底 [m]（指定がなければ 0）。屋外の管の起点はこれより浅くしない。"""
    bottom = getattr(cond, "drain_under_beam", 0.0)
    if not bottom or not outs:
        return 0.0
    if getattr(cond, "beam_sleeves", None):
        from . import selfcheck
        if selfcheck.case_under_beam(R, cond):      # 孔で足りない冷ケースの系統だけに使う（_case_under_beam）
            return 0.0
        R.warnings.append("基礎梁の孔（beam_sleeves）と梁下通し（drain_under_beam）の両方が指定されています。排水は孔から外へ出し、梁下通しは使っていません。"
                          "どちらにするか構造図で確かめてください（要確認）。")
        return 0.0
    boxes = getattr(cond, "drain_under_beam_boxes", None) or []
    if boxes:
        outs = [(a, w) for a, w in outs if any(min(b[0], b[2]) <= a[0] <= max(b[0], b[2]) and min(b[1], b[3]) <= a[1] <= max(b[1], b[3]) for b in boxes)]
        if not outs:
            R.warnings.append("梁下通しの範囲（drain_under_beam_boxes）に、排水の出口がありません。範囲を確かめてください。")
            return 0.0
    gap, need = cond.drain_under_beam_gap, []
    for a, w in outs:
        at = [int(m.group(1)) for rt in R.routes.get("D", []) if math.dist(rt.source, a) < 1 for p, q, lab in rt.segments
              if min(math.dist(p, a), math.dist(q, a)) < 1 for m in [re.search(r"(\d+)A", lab)] if m]
        size = max(at) if at else sizing.drain_size(w, owner_std.DRAIN_MAIN_MIN)[0]
        d = outdoor.under_beam_depth(size, bottom, gap)
        need.append((d, size, a))
        k = (round(a[0]), round(a[1]))
        nm = f"外壁貫通（梁下通し {size}A 管底 GL-{d:.2f}m以深）"
        R.sources[k] = [v for v in R.sources.get(k, []) if v != "外壁貫通"] + [nm]
    top = max(need)[0]
    R.under_beam = {"need": need, "bottom": bottom, "gap": gap, "part": bool(boxes)}
    R.warnings.append(f"床下の排水 {len(outs)} 系統は、基礎梁に孔をあけず、梁の下を通して外へ出します（梁の下端 GL-{bottom:.2f}m、離れ {gap:.2f}m で、管の上端は GL-{bottom + gap:.2f}m 以深。"
                      f"いちばん太い出口 {max(s for _, s, _ in need)}A の管底は GL-{top:.2f}m 以深）。離れは捨てコンクリートと砕石の厚さの見込みです。"
                      "独立基礎・杭頭の位置と深さは見ていないので、出口がその真下に来ないか、基礎の下の地盤を緩めないかを、構造設計者に確認してください。")
    return top


def _case_gentle(R, cond):
    """落としどころ版の TRIAL の店: 冷ケースの横主管が 1/100 では床下の高さに収まらず、owner_std.CASE_GENTLE の勾配なら全部の系統が収まるとき、
    その勾配にして孔（起点の深さ）のまま外へ出す。1系統でも収まらなければ何もしない（梁の下を通す）。
    図面に汚水の中継ポンプ槽があり、基礎梁の孔の指定がない店は、外の桝を深くできるので 1/100 のままにする（新唐津 機械-04: 冷ケースを受ける桝は GL-1.02m と -1.30m）。
    梁下通し（_under_beam）で外へ出す系統は、起点を浅く保つ理由がないので 1/100 のままにする（御所の答えの桝は管底 GL-0.70〜-1.25m）。"""
    from . import selfcheck
    if not owner_std.is_trial(cond) or getattr(cond, "drawing_mode", "") != modes.PRACTICE:
        return
    if (getattr(cond, "site_points", None) or {}).get("sewer_relay") and not getattr(cond, "beam_sleeves", None):
        return
    beam = [a for *_, a in (getattr(R, "under_beam", None) or {}).get("need", [])]
    long_ = [q for q in selfcheck.case_deep(R, cond) if all(math.dist(q[0], a) >= 1 for a in beam)]
    s = next((s for s in owner_std.CASE_GENTLE if long_ and all(m * s <= selfcheck.case_rise(cond) + 0.005 for _, m, _ in long_)), None)
    if not s:
        return
    R.case_gentle = {a: s for a, *_ in long_}
    txt = outdoor.slope_text(s)
    for rt in R.routes["D"]:
        if rt.source in R.case_gentle:
            rt.segments = [(a, b, re.sub(r"\d+/100", txt, lab) if "冷ケース" in lab else lab) for a, b, lab in rt.segments]
    R.warnings.append(f"冷ケースの床下の横主管 {len(long_)} 系統（最長 {max(m for _, m, _ in long_):.0f}m）は、1/100 では床スラブの下に収まらないため {txt} にし、"
                      f"外壁での管底は GL-{cond.drain_start_depth or 0.45:.2f}m のままとしました（桜井粟殿・桂川土居の設備図は、同じくらい長い系統も浅いまま外へ出している）。"
                      "1/100 より緩いので、詰まりにくさ（掃除口の数、流量）と下水道の担当の扱いを確認してください（要確認）。")


def _case_under_beam(R, cond):
    """冷ケースの横主管が長く、基礎梁の孔では落差が足りない系統を、梁の下に通す（須恵旅石 機械-04「梁下」管底 GL-0.80〜-1.08m）。
    ほかの排水は孔のまま。戻り値 [(出口, 管底 m)] は、屋外の管の深さに使う。"""
    from . import selfcheck
    cu = []
    for a, m, d in selfcheck.case_under_beam(R, cond):
        size = max(int(re.search(r"(\d+)A", lab).group(1)) for rt in R.routes["D"] if rt.source == a for *_, lab in rt.segments if "冷ケース" in lab)
        floor_ = outdoor.under_beam_depth(size, cond.drain_under_beam, cond.drain_under_beam_gap) if cond.drain_under_beam else 0.0
        d = max(d, floor_)
        cu.append((a, d, floor_))
        R.sources.setdefault((round(a[0]), round(a[1])), []).append(f"外壁貫通（冷ケース 梁下通し {size}A 管底 GL-{d:.2f}m）")
        R.warnings.append(f"冷ケースの横主管 1系統（孔まで {m:.0f}m）は、1/100 で下げると基礎梁の孔より低くなるため、梁の下を通しました（管底 GL-{d:.2f}m。須恵旅石の設備図と同じ収まり）。"
                          + ("" if floor_ else "基礎梁の下端の深さが建物条件 drain_under_beam にないので、管が梁に当たらないかを構造図で確かめてください（要確認）。")
                          + "独立基礎・杭頭との当たりは見ていません。構造設計者に確認してください。")
    R.case_under = cu
    return [(a, d) for a, d, _ in cu]


def _depth_assumed(cond):
    """公共桝の深さ（sewer_depth）が図の値ではなく仮定か。建物条件 sewer_depth_assumed がなければ、仮定の説明 site_assumed の文から読む。"""
    given = getattr(cond, "sewer_depth_assumed", None)
    text = str(getattr(cond, "site_assumed", "") or "")
    says = any(re.search("(管底|深さ).*仮定", s) for s in re.split("[。\n]", text))
    if given is False and cond.sewer_depth and says and not re.search("測量|ふた|蓋|地盤", text):
        return True          # 深さが仮定なのに、浅いと言える根拠（人孔のふたの高さ・道路の地盤）が書かれていない（雲南加茂: 開発図の「場内管VUφ150」だけで自然流下と決め、答えはポンプだった）
    if given is not None:
        return bool(given)
    return bool(cond.sewer_depth) and says


def _given_holes(cond):
    """屋外の桝を置く目安にする基礎梁の孔: 構造図で決まっている孔だけ。設備側で提案した孔は、出口に使わなければあけない。"""
    return [] if getattr(cond, "beam_sleeves_proposed", False) else [tuple(s[:2]) for s in getattr(cond, "beam_sleeves", None) or []]


def _trap_pits(R, plan, groups):
    """TRIAL: 床排水・冷蔵庫のドレン・冷ケースだけの系統（器具のトラップがない）は、外壁の出口と外周の汚水桝の間に、トラップ付きの桝を別に置く。
    月寒 機械-02・03 の桝1・7・10・13・16・20・22・30・32・34、嬉野の冷ケースと日配の冷蔵庫の出口。外周の汚水桝だけだと、汚水管の臭いが室内へ戻る。
    月寒と同じ大きさの小型店だけに使う。滝沢・御所・十和田東・都農は、外周の汚水桝そのものをトラップ付きにしていて、別に置くと桝が増えすぎる（都農は 39 か所、答え 20）。"""
    dry = {rules.FIXTURES[k][0] for k in ("floor_drain", "sump", "cold_drain", "ice")}
    at = [src for src, g, _ in groups if g and all(t.label in dry for t in g)]
    for k, v in list(R.sources.items()):
        if any(n.startswith("トラップ付き桝（冷ケース排水") for n in v):
            at.append(k)
            R.sources[k] = [n for n in v if not n.startswith("トラップ付き桝（冷ケース排水")]
            if not R.sources[k]:
                del R.sources[k]
    n = 0
    for x, y in dict.fromkeys((round(a[0]), round(a[1])) for a in at):
        # 外壁の出口から外周の桝までの管（室の外の短い線）の途中に置く
        end = next((s[1] for rt in R.routes.get("D", []) for s in rt.segments if math.dist(s[0], (x, y)) < 2 and not plan.outline.contains(Point(s[1])) and math.dist(s[0], s[1]) > 400), None)
        if end:
            R.sources.setdefault((round((x + end[0]) / 2), round((y + end[1]) / 2)), []).append("屋外桝（トラップ付き・間接排水の出口）")
            n += 1
    if n:
        R.warnings.append(f"床排水・冷蔵庫のドレン・冷ケースだけの系統 {n} か所は、外壁の出口のすぐ外にトラップ付きの桝（封水150）を置き、そのあと外周の汚水桝へつなぎました（月寒・嬉野の設備図）。"
                          "器具にトラップのある系統とは分けます（二重トラップを避ける）。桝の数と、寒冷地での封水の凍結を確かめてください。")


def _by_room(plan, ts, dmax):
    """排水の出口を室ごとに分ける。各室からまっすぐ外壁へ出し、屋外の桝で合流させる（宮田 37桝・名古屋秋葉 22桝の設備図。
    室内の横引きが短くなり、詰まりが隣の室に及ばない）。便所は男・女・便房ごとに出し、掃除用具庫は隣の便所にまとめる
    （客用便所の並びの桝は 桜井粟殿3・滝沢3・御所4）。"""
    by, wet = {}, []
    for t in ts:
        r = plan.rooms[t.room_id] if 0 <= t.room_id < len(plan.rooms) else None
        if r is not None and (r.use == "toilet" or "掃除" in (r.name or "")):
            wet.append(t)
        else:
            by.setdefault(t.room_id, []).append(t)
    # プレハブ冷蔵・冷凍庫のドレンだけで外壁まで長く引かない。近く（8m以内）の作業室・倉庫の排水と同じ出口にまとめる（今宿 鮮魚冷凍庫・青果冷蔵庫）
    cold = [i for i in by if 0 <= i < len(plan.rooms) and plan.rooms[i].use == "cold"]
    warm = {i: list(g) for i, g in by.items() if i not in cold and plan.rooms[i].use != "shop"}
    gap = lambda a, b: min(math.dist((s.x, s.y), (t.x, t.y)) for s in a for t in b)
    for i in cold:
        j = min(warm, key=lambda k: gap(by[i], warm[k]), default=None)
        if j is not None and gap(by[i], warm[j]) <= 8000:
            by[j] = by[j] + by.pop(i)
    out = []
    for g in by.values():
        out += [q for c in _cluster(g, dmax * 2) for q in _split_long(c, rules.PERIM_SPAN * 1000)]
    for c in _cluster(wet, dmax):
        wc = {}
        for t in c:
            if plan.rooms[t.room_id].use == "toilet" and "掃除" not in (plan.rooms[t.room_id].name or ""):
                wc.setdefault(t.room_id, []).append(t)
        if len(wc) < 2:
            out.append(c)
            continue
        for t in c:
            if t.room_id not in wc:
                wc[min(wc, key=lambda i: gap([t], [s for s in wc[i] if s.room_id == i]))].append(t)
        out += wc.values()
    return out


def _split_long(ts, span):
    """器具の並びが span [mm] より長い群を、まん中に近い広いすき間で分ける（分けた群は、それぞれ最寄りの外壁へ出す）。"""
    k = max("xy", key=lambda a: max(getattr(t, a) for t in ts) - min(getattr(t, a) for t in ts))
    v = sorted(ts, key=lambda t: getattr(t, k))
    p = [getattr(t, k) for t in v]
    if p[-1] - p[0] <= span:
        return [ts]
    mid = (p[0] + p[-1]) / 2
    i = max(range(1, len(p)), key=lambda i: p[i] - p[i - 1] - 0.25 * abs((p[i] + p[i - 1]) / 2 - mid))
    return _split_long(v[:i], span) + _split_long(v[i:], span)


def _detail_hoods(cond, plan, opt):
    """平面詳細図に書かれた換気フードの寸法で排気量を決める（面速 0.3m/s）。換気扇の機種の風量より優先する。
    名古屋秋葉: 機種の合計 8,400 に対し、設備図は寸法から決めた 5,590＋天井扇ほか。"""
    out = []
    found = store_air.read_hoods(getattr(cond, "detail_plans", None))
    for nm, hs in found.items():
        q = sum(store_air.hood_m3h(h["w"], h["d"]) for h in hs)
        txt = "・".join(f"{h['w']:.0f}×{h['d']:.0f}" for h in hs)
        vu = [v for v in opt.vent_units if v["room"] == nm]
        used = [v for v in vu if v.get("hood")]
        # 建物条件に写したフードの寸法が詳細図と1つだけ違えば、詳細図の値に直す（御所 A-12: 1900×750 を 1120×850 と入れて、排気が約500m3/h 少なかった）
        size = lambda a, b: (min(a, b), max(a, b))
        ours = [(v, i, size(*wd)) for v in used for i, wd in enumerate(v["hood"] if isinstance(v["hood"][0], (list, tuple)) else [v["hood"]])]
        left = [size(h["w"], h["d"]) for h in hs]
        diff = []
        for o in ours:
            hit = next((z for z in left if abs(z[0] - o[2][0]) < 1 and abs(z[1] - o[2][1]) < 1), None)
            left.remove(hit) if hit else diff.append(o)
        if len(diff) == 1 and len(left) == 1:
            v, i, z = diff[0]
            v["hood"] = [list(w) for w in v["hood"]] if isinstance(v["hood"][0], (list, tuple)) else [list(v["hood"])]
            v["hood"][i] = list(left[0])
            out.append(f"[{nm}] 建物条件のフード {z[0]:.0f}×{z[1]:.0f} は平面詳細図にないので、詳細図の {left[0][0]:.0f}×{left[0][1]:.0f} に直して計算しました。")
        elif ours and not diff and len(left) == 1:
            # 詳細図にフードがあるのに換気扇の印が1つ足りない店は、ファンを足す。器具洗浄機のフードのファンは、機器表を見た過去の17店中15店にある（ないのは日南平野と雲南加茂。生ごみ庫が狭い型の店だが、同じ型の千代田・嬉野・敷戸・箕面森町・御所にはあり、図面からは見分けられない。山鹿の A-09 は印がなく、機器表は FEK-4 1,350m3/h）
            new = store_air.hood_fan(used, left[0], hs, getattr(getattr(plan, "outline", None), "exterior", None),
                                     next((r.poly for r in plan.rooms if r.name == nm), None))
            opt.vent_units.append(new)
            out.append(f"[{nm}] 平面詳細図のフード {left[0][0]:.0f}×{left[0][1]:.0f} に換気扇の印がないので、排気ファンを1台（{store_air.hood_m3h(*left[0]):,} m3/h）足しました。"
                       "過去の店は、ほとんどがフードごとに1台です（日南平野と雲南加茂は、器具洗浄機のフードにファンがなく3台）。フードと吐出口の位置は、詳細図の文字の位置からの仮定です（要確認）。")
        elif ours and (diff or left):
            out.append(f"[{nm}] 建物条件のフードの寸法が平面詳細図（{txt}）と合いません。建物条件 vent_units の hood を確かめてください。")
        for r in plan.rooms:
            if r.name == nm and not vu and not getattr(r, "hood_spec", None):
                r.hood_spec = hs
        if any(h["typo"] for h in hs):
            out.append(f"[{nm}] 平面詳細図のフード寸法に桁の誤記とみられるものがあります。長い辺を 1/10 にして計算しました（{txt}）。設計者に確認してください。")
        if vu and not used:
            out.append(f"[{nm}] 平面詳細図にフードの寸法があります（{txt}）。面速 0.3m/s なら計 {q:,} m3/h です。"
                       "図の換気扇は機種の風量のままなので、建物条件 vent_units の hood に寸法を入れて合わせてください。")
        else:
            out.append(f"[{nm}] フードの排気は、平面詳細図の寸法（{txt}）と面速 0.3m/s から計 {q:,} m3/h としました。")
    return out


def _perim_min(cond):
    # 取付管・公共桝が 150A より細いと分かっている店は、主管を負荷で足りる口径まで下げる（名古屋秋葉 機械-03: 主管125A→公共桝→100A）
    thin = [int(m) for g in getattr(cond, "given_pipes", None) or [] if g["sys"] == "D" and "取付管" in g["label"]
            for m in re.findall(r"φ(\d+)", g["label"])]
    if thin and min(thin) < rules.PERIM_MIN_STORE and owner_std.is_trial(cond):
        return owner_std.SEWER_MAIN_MIN
    if cond.fire_use == "4" and (cond.total_area or 0) >= rules.PERIM_STORE_AREA:
        return rules.PERIM_MIN_STORE
    return None


def _outdoor_tank(plan):
    """屋外の受水槽の位置（平面図の建物外に「受水槽」の文字、なければ配置図）。なければ None。
    建物条件 site_points.tank があれば、それを先に使う（平面図が配置図より古く、位置が違う店。嬉野）。"""
    if getattr(plan, "tank_given", None):
        return plan.tank_given
    if plan.outline is not None:
        for t in list(plan.texts) + list(getattr(plan, "other_texts", [])):
            if "受水槽" in t.text and not plan.outline.contains(Point(t.x, t.y)) and plan.outline.distance(Point(t.x, t.y)) < 20000:
                return (t.x, t.y)
    t = (getattr(plan, "site", None) or {}).get("tank")
    return tuple(t) if t else None


ICE_NEAR = 4000        # 製氷機の文字からこの距離 [mm] 以内に器具があれば、もう拾ってあるとみなす


def _ice_machines(plan) -> int:
    """平面図の「製氷機」の文字の位置に、器具 ice を足す（まだ拾っていないものだけ）。足した数を返す。"""
    n = 0
    for t in plan.texts:
        p = Point(t.x, t.y)
        if "製氷機" not in t.text or "詳細" in t.text:
            continue
        r = next((r for r in plan.rooms if r.poly.contains(p)), None)
        if r is None or any(f.kind == "ice" and math.dist((t.x, t.y), (f.x, f.y)) < ICE_NEAR for q in plan.rooms for f in q.fixtures):
            continue
        r.fixtures.append(FixtureInsert("ice", t.x, t.y, "製氷機（平面図の文字）"))
        n += 1
    return n


def _site_extra(cond):
    out = []
    for b in getattr(cond, "site_buildings", None) or []:
        if b.get("join"):
            w = float(b.get("dfu") or rules.SITE_BLDG_DFU_PER_M2 * float(b.get("area", 0)))
            out.append((tuple(b["join"]), w, b.get("name", "他棟")))
    return out


def _case_keep(plan, floor, cond):
    """空いている孔 free から、冷ケースの横主管が使う孔を返す関数。"""
    def keep(free):
        spec = getattr(floor, "case_drain", None)
        if not spec or spec.get("exits") or not owner_std.is_trial(cond):
            return []
        from . import case_drain
        cold = [f[:2] for f in getattr(floor, "fixture_points", None) or [] if f[2] == "cold_drain"]
        return case_drain.wanted_holes(plan, [p for p in case_drain.read(spec, plan) if all(math.dist(p, c) > 500 for c in cold)], free)
    return keep


def _drain_outlets(plan, groups, sleeves=None, keep=None):
    """器具群ごとの出口 [(点, 器具, True)]。基礎梁の孔は1つに1本とし、先に使った孔は次の群の候補から外す（おいらせ 機械-04: 孔ごとに桝）。
    残りの孔が遠い（最寄りより 8m 以上）群は、最寄りの孔を使う群とまとめる。"""
    if not sleeves:
        return [(_outfall_clear(plan, g), g, True) for g in groups]
    near = lambda g: min(math.hypot(sum(t.x for t in g) / len(g) - x, sum(t.y for t in g) / len(g) - y) for x, y in sleeves)
    inner = getattr(plan, "indoor_pits", None) or []       # 建物の床下の桝。孔を通らず、何本でもつなげる
    sleeves = [tuple(s) for s in sleeves] + inner
    free, out = list(sleeves), {}
    at = lambda s: outdoor.exit_at(plan, s)
    for g in sorted(groups, key=near):
        c = (sum(t.x for t in g) / len(g), sum(t.y for t in g) / len(g))
        p0 = _outfall_clear(plan, g, sleeves=sleeves)
        p = _outfall_clear(plan, g, sleeves=free) if free else p0
        if p != p0 and math.dist(p, c) > math.dist(p0, c) + 8000:
            p = p0
        out.setdefault(p, []).extend(g)
        free = [s for s in free if s in inner or math.dist(at(s), p) > 1]
    for p, g in list(out.items()):
        cut = _cut_aisle(plan, p, g, free, keep, used=[s for s in sleeves if s not in free and math.dist(at(s), p) > 1])
        if cut:
            out[p], (q, rest) = cut
            out.setdefault(q, []).extend(rest)
            free = [s for s in free if s in inner or math.dist(at(s), q) > 1]
    return [(p, g, p not in inner) for p, g in out.items()]


def _cut_aisle(plan, p, g, free, keep=None, used=()):
    """通路の床排水だけの群が遠い孔 p まで回るとき、並びの途中で分け、片方を空いている孔 free へ出す。いちばん遠い器具までの道のりが
    AISLE_CUT 以上短くなるときだけ分ける。戻り値 (p に残す器具, (孔, 移す器具)) か None。
    冷ケースの横主管が使う孔（keep）は取らない。ほかの室の排水が使う孔 used へまとめるのは、空いた孔よりさらに 8m 以上短くなるとき（_drain_outlets と同じ線）。
    間々田: 作業室前の通路の4つの床排水が倉庫の先の孔へ40m以上回り、近い孔が空いていた。"""
    if len(g) < 2 or any(getattr(t, "label", "") != rules.FIXTURES["floor_drain"][0] or not 0 <= t.room_id < len(plan.rooms)
                         or plan.rooms[t.room_id].use != "corridor" for t in g):
        return None
    kept = keep(free) if keep else []
    free = [s for s in free if all(math.dist(s[:2], w) > 700 for w in kept)]
    reach = lambda q, ts: max(abs(t.x - q[0]) + abs(t.y - q[1]) for t in ts)
    k = max("xy", key=lambda a: max(getattr(t, a) for t in g) - min(getattr(t, a) for t in g))
    v, best = sorted(g, key=lambda t: getattr(t, k)), None
    for i in range(1, len(v)):
        for stay, move in ((v[:i], v[i:]), (v[i:], v[:i])):
            for holes, more in ((free, 0), (used, 8000)):
                if holes:
                    q = _outfall_clear(plan, move, sleeves=holes)
                    far = max(reach(p, stay), reach(q, move) + more)
                    if best is None or far < best[0]:
                        best = (far, stay, (q, move))
    return best[1:] if best and best[0] <= reach(p, g) - rules.AISLE_CUT * 1000 else None


def _off_back_wall(plan, p, c, clear):
    """TRIAL の平屋: 作業室・従業員便所・冷蔵庫の排水の出口 p が裏の壁（客用便所のある正面の反対側）に当たるとき、倉庫の床下をまっすぐ通して側面の壁へ出す点。なければ None。
    日向日知屋・関片倉・滝沢・天理嘉幡・おいらせ・苫小牧錦岡・花巻・十和田・桜井粟殿の設備図は、裏の壁のほうが近くても側面へ出し、裏の壁の外には器具の汚水桝がない。"""
    if not getattr(plan, "no_back_exit", False):
        return None
    wc = [r.poly for r in plan.rooms if r.use == "toilet" and "従業員" not in (r.name or "")]
    if not wc:
        return None
    cs = list(plan.outline.exterior.simplify(300).coords)
    faces = [LineString(k) for k in zip(cs[:-1], cs[1:]) if math.dist(*k) >= 3000]
    turn = 1 if plan.outline.exterior.is_ccw else -1
    out = lambda g: ((g.coords[1][1] - g.coords[0][1]) / g.length * turn, (g.coords[0][0] - g.coords[1][0]) / g.length * turn)     # 外向きの向き
    front = out(min(faces, key=lambda g: min(g.distance(w) for w in wc)))
    dot = lambda a, b: a[0] * b[0] + a[1] * b[1]
    if dot(out(min(faces, key=lambda g: g.distance(Point(p)))), front) > -0.9:
        return None
    best = None
    for g in faces:
        q = g.interpolate(g.project(Point(c)))
        d = math.dist((q.x, q.y), c)
        if abs(dot(out(g), front)) < 0.3 and dot(out(g), (q.x - c[0], q.y - c[1])) > 0.9 * d and d <= rules.SIDE_EXIT_MAX * 1000 \
                and not outdoor.on_party_wall(plan, q) and clear(q) and (best is None or d < best[0]):
            best = (d, (q.x, q.y))
    return best and best[1]


def _outfall_clear(plan, ts, sleeves=None):
    """器具群から外壁への出口。冷凍庫・冷蔵庫・屋外扱いの室を横切らない最寄りの外壁上の点を選ぶ。
    sleeves（基礎梁の貫通孔の位置）があれば、出口はその孔に限る（ドリームホープ館 S13: 特記以外の梁貫通孔は不可）。"""
    from shapely.geometry import LineString
    cx = sum(t.x for t in ts) / len(ts)
    cy = sum(t.y for t in ts) / len(ts)
    ext = plan.outline.exterior
    # 冷凍庫・冷蔵庫の下（凍上・点検不能）、売場の下（長い埋設・床の掘削）、機械室・屋外扱いの室は通さない。
    # 防火区画も横断しない（貫通処理を減らす）
    avoid = [r.poly.buffer(-150) for r in plan.rooms if r.use in ("cold", "outdoor", "machine", "shop")]
    avoid = [a for a in avoid if not a.is_empty] + list(plan.fire_lines)
    n = max(40, int(ext.length / 1000))
    if sleeves:
        sl = [Point(outdoor.exit_at(plan, s)) for s in sleeves]
        sl = sorted(sl, key=lambda p: math.hypot(p.x - cx, p.y - cy))
        for p in sl:
            ln = LineString([(cx, cy), (p.x, p.y)])
            if not any(ln.intersects(a) for a in avoid):
                return (p.x, p.y)
        if sl:
            return (sl[0].x, sl[0].y)
    caps = getattr(plan, "pile_caps", None) or []
    cands = sorted((p for p in (ext.interpolate(i / n, normalized=True) for i in range(n)) if not outdoor.on_party_wall(plan, p)
                    and not outdoor.on_cap(caps, (p.x, p.y), rules.CAP_EXIT_GAP)),
                   key=lambda p: math.hypot(p.x - cx, p.y - cy))
    clear = lambda p: not any(LineString([(cx, cy), (p.x, p.y)]).intersects(a) for a in avoid)
    for p in cands[:60]:
        if clear(p):
            return _off_back_wall(plan, (p.x, p.y), (cx, cy), clear) or (p.x, p.y)
    return _outfall(plan, ts)


def _perimeter_drain(R, plan, outlets, gt=False, offset=None, label="排水"):
    """平屋の屋外排水: 各出口を建物外周（外壁から1m外）の排水管でつなぎ、放流先（道路側）の最終桝へ流す。

    桝は起点・合流点・屈曲点と、直線部で管径の120倍以内ごとに設ける（下水道法施行令8条の考え方）。
    """
    from shapely.geometry import Point as P
    if not outlets:
        return
    poly = plan.outline.buffer((offset or rules.PERIM_OFFSET) * 1000, join_style=2).simplify(400)
    # 小さな凹凸を除いた外周（1m未満の出入りは直線とみなす: 面のクロージング＋オープニング）
    sm = poly.buffer(500, join_style=2).buffer(-1000, join_style=2).buffer(500, join_style=2)
    if sm.geom_type == "MultiPolygon":
        sm = max(sm.geoms, key=lambda g: g.area)
    ring = sm.exterior if (sm.geom_type == "Polygon" and not sm.is_empty and sm.area > 0.9 * poly.area) \
        else poly.exterior
    L = ring.length
    pos = [(ring.project(P(xy)), w) for xy, w in outlets]
    # 放流先: 図面の「道路境界線」の文字に最も近い外周上の点。なければ全出口からの合計延長が最小の点
    road = [t for t in list(plan.texts) + list(getattr(plan, "other_texts", [])) if "道路境界" in t.text]
    def _arc(a, b):
        d = abs(a - b)
        return min(d, L - d)
    site = getattr(plan, "site", None) or {}
    if site.get("sewer"):
        sD = ring.project(P(site["sewer"]))
        why = "公設汚水桝（配置図）側"
    elif road:
        rx = sum(t.x for t in road) / len(road); ry = sum(t.y for t in road) / len(road)
        sD = ring.project(P(rx, ry))
        why = "道路境界線側"
    else:
        sD = min((s for s, _ in pos), key=lambda s0: sum(w * _arc(s0, s) for s, w in pos))
        why = "外周延長が最小となる位置（放流先は配置図で確認）"
    # 区間ごとの下流負荷
    def _dirs(s):
        fwd = (sD - s) % L
        return fwd <= L - fwd
    cs = list(ring.coords[:-1])
    verts = []
    for i, c in enumerate(cs):        # 屈曲点（30°以上向きが変わる頂点）
        a, b = cs[i - 1], cs[(i + 1) % len(cs)]
        v1 = (c[0] - a[0], c[1] - a[1]); v2 = (b[0] - c[0], b[1] - c[1])
        n1, n2 = math.hypot(*v1), math.hypot(*v2)
        if n1 > 1 and n2 > 1 and (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2) < math.cos(math.radians(30)):
            verts.append(ring.project(P(c)))
    brk = sorted({s for s, _ in pos} | {sD} | set(verts) | {0.0})
    brk.append(L)
    load = []
    for a, b in zip(brk[:-1], brk[1:]):
        if b - a < 1:
            continue
        mid = (a + b) / 2
        w = 0.0
        for s, ws in pos:
            fwd = _dirs(s)
            # 出口 s から sD まで（短い向き）の弧に mid が含まれるか
            if fwd:
                inside = (mid - s) % L <= (sD - s) % L
            else:
                inside = (s - mid) % L <= (s - sD) % L
            w += ws if inside else 0.0
        if w > 0:
            load.append((a, b, w))
    segs, pits = [], {}
    for a, b, w in load:
        size, slope = sizing.drain_size(w, rules.PERIM_MIN)
        pa, pb = ring.interpolate(a), ring.interpolate(b)
        segs.append(((pa.x, pa.y), (pb.x, pb.y), f"D {size}A {slope}"))
        # 直線部の中間桝（管径×120 以内）
        step = size / 1000 * 120 * 1000
        k = int((b - a) // step)
        for i in range(1, k + 1):
            q = ring.interpolate(a + (b - a) * i / (k + 1))
            pits[(round(q.x), round(q.y))] = 1
    for s in [s for s, _ in pos] + [v for v in verts if any(a <= v <= b for a, b, _ in load)]:
        q = ring.interpolate(s)
        pits[(round(q.x), round(q.y))] = 1
    for (xy, w), (s, _) in zip(outlets, pos):     # 外壁の出口 → 外周の桝
        q = ring.interpolate(s)
        size, slope = sizing.drain_size(w, 75)
        segs.append((xy, (q.x, q.y), f"D {size}A {slope}"))
    pD = ring.interpolate(sD)
    gt_note = ""
    if gt:
        # 油脂を含む排水（作業室の雑排水）だけの系統: 屋外のグリース阻集器1台を通してから最終桝へ。
        # 両側から流れてくる場合は最終桝の手前（合流後）に、片側だけなら最も下流の出口のすぐ下流に置く。
        sides = {_dirs(s) for s, _ in pos}
        if len(sides) == 2:
            s_gt = sD
            out = ring.interpolate(sD)
            c = plan.outline.centroid
            d = math.hypot(out.x - c.x, out.y - c.y) or 1.0
            gxy = (out.x, out.y)
            pD = P(out.x + (out.x - c.x) / d * rules.GT_OUT_OFFSET * 1000, out.y + (out.y - c.y) / d * rules.GT_OUT_OFFSET * 1000)
            segs.append((gxy, (pD.x, pD.y), "D 100A 1/100"))
        else:
            fwd = sides.pop()
            rem = (lambda s: (sD - s) % L) if fwd else (lambda s: (s - sD) % L)
            s_last = min((s for s, _ in pos), key=rem)
            step = min(rules.GT_OUT_OFFSET * 1000, rem(s_last))
            q = ring.interpolate((s_last + step) % L if fwd else (s_last - step) % L)
            gxy = (q.x, q.y)
        R.sources.setdefault((round(gxy[0]), round(gxy[1])), []).append("GT グリース阻集器（屋外・埋込形）")
        gt_note = (f"作業室の油脂を含む排水（{len(outlets)} 系統）は便所等の汚水と別の屋外排水管で集め、"
                   "屋外のグリース阻集器 1 台を通してから最終桝へ流しました（昭50建告1597号第2第四号。"
                   "汚水は阻集器に入れない。容量は SHASE-S217 により器具・使用状況から選定）。")
    for xy in pits:
        R.sources.setdefault(xy, []).append("屋外桝")
    R.sources.setdefault((pD.x, pD.y), []).append(
        f"最終桝（{label}）→" + ("浄化槽へ" if getattr(plan, "septic", False) else "公共汚水桝へ"))
    if site.get("sewer"):
        segs.append(((pD.x, pD.y), tuple(site["sewer"]), "D 接続"))
        R.sources.setdefault(tuple(round(v) for v in site["sewer"]), []).append(
            "合併浄化槽（配置図）" if getattr(plan, "septic", False) else "公設汚水桝（配置図）")
    tot = sum(w for _, w in outlets)
    R.routes.setdefault("D", []).append(Route("D", (pD.x, pD.y), [], segs))
    R.warnings.append(f"{label}は平屋のため器具群ごとに最寄りの外壁から屋外へ出し（外壁貫通 {len(outlets)} 箇所、"
                      f"冷凍庫・冷蔵庫の下は通さない）、外周の屋外排水管（{rules.PERIM_MIN}A以上・桝 {len(pits) + 1} 箇所）で"
                      f"{why}の最終桝へ集めました（合計 {tot:.0f} DFU）。公共汚水桝の位置・放流先は配置図で確認してください。")
    if gt_note:
        R.warnings.append(gt_note)


def _vent_mode(cond):
    """通気方式: cond.vent が "auto" なら機械設備図（器具表・換気機器表・配置図）の文字から判別する。
    「通気弁・BAV・ドルゴ・通気金物」があれば通気弁、なければ通気管（利府=通気管、吉岡=通気弁）。"""
    v = getattr(cond, "vent", "pipe")
    if v != "auto":
        return v
    if getattr(cond, "_vent_auto", None):
        return cond._vent_auto
    import re as _re
    mode, why = "pipe", "機械設備図に通気弁の指定がないため通気管"
    for pth in (cond.fixture_table, cond.site_plan, cond.vent_table, getattr(cond, "mech_spec", "")):
        if not pth or not pth.lower().endswith((".jww", ".jwc")):
            continue
        try:
            from . import jww_reader as jr
            doc = jr.read(pth)
            if any(e.kind == "text" and _re.search(r"通気弁|BAV|ドルゴ|通気金物", e.text) for e in jr.entities_mm(doc)):
                mode, why = "aav", "機械設備図に通気弁（通気金物）の指定があるため通気弁"
                break
        except Exception:
            pass
    if not any((cond.fixture_table, cond.site_plan, cond.vent_table, getattr(cond, "mech_spec", ""))):
        why = "機械設備図がないため標準の通気管"
    cond._vent_auto = mode
    cond._vent_why = why
    return mode


def _cold_heaters(R, plan, small=0):
    """TRIAL標準（寒冷地）: 便所・ポンプ室に凍結防止を兼ねた電気ヒーターを置く（おいらせ 機械-10 EH-1〜6）。"""
    out = []
    for r in plan.rooms:
        if r.area_m2 >= 3 and "前" not in (r.name or "") and any(k in (r.name or "") for k in owner_std.COLD_HEATER_ROOMS):
            kw = next((v for k, v in (owner_std.COLD_HEATER_SMALL2 if small == 2 else ()) + owner_std.COLD_HEATER_FIX if k in (r.name or "")), None) or max(1.0, round(owner_std.COLD_HEATER_KW_M2 * r.area_m2 * 4) / 4)
            p = r.poly.buffer(-400).representative_point() if not r.poly.buffer(-400).is_empty else r.poly.representative_point()
            R.sources.setdefault((round(p.x), round(p.y)), []).append(f"電気ヒーター {kw:g}kW（暖房・凍結防止）")
            out.append((r.name, kw))
    R.cold_heaters = out
    if out:
        R.warnings.append("寒冷地: 便所・ポンプ室に電気ヒーターを置きました（" + "・".join(f"{n} {k:g}kW" for n, k in out)
                          + ("。空調と同じ別途工事。札幌屯田・月寒の空調機器表）。" if small == 2 else f"。{owner_std.COLD_HEATER_KW_M2}kW/m2。空調と同じ別途工事。おいらせ 機械-10、花巻 機械-11）。"))


def _cold_notes(R, designs, cond):
    """寒冷地: 暖房のない部分（冷蔵庫・風除室・倉庫・荷捌き・庇下）の水配管は凍結する。"""
    cold = lambda r: r.use in ("cold", "outdoor", "eave") or "風除" in r.name or (r.use == "storage" and r.area_m2 >= 100)
    sp = sorted({d.room.name for d in designs if cold(d.room) and getattr(d, "sp_heads", 0)})
    if sp:
        R.warnings.append("寒冷地: 暖房のない部分（" + "・".join(sp) + "。暖房の有無は空調設計で確認）のSPは凍結のおそれがあるため、"
                          "不凍液充填（冷蔵・冷凍庫）または乾式・予作動式とし、横引き管は暖房区域を通すか保温＋"
                          "凍結防止ヒーターとします（所轄消防と協議）。")
    fr = getattr(cond, "water_depth", 0.0) or getattr(cond, "frost_depth", 0.0)
    R.warnings.append("寒冷地: 給水の屋外埋設管は" + ("図面の深さ" if getattr(cond, "water_depth", 0.0) else "凍結深度")
                      + (f" {fr:.2f}m" if fr else "（建物条件に未入力。所轄の水道事業者・建築指導課の値を確認）") + " 以深とし"
                      + (f"、排水は {_frost_drain(cond):.2f}m 以深とし" if _frost_drain(cond) and _frost_drain(cond) != fr else "")
                      + "ます。外壁貫通部・暖房のない室を通る給水管は"
                      "保温＋凍結防止ヒーター、器具の給水には水抜栓を設けます。屋外の換気口・ファンは防雪フード付き。通気管の大気開口部は霜で閉塞しないよう管径を1サイズ上げる（75A以上）か屋内に通気弁を設けます（寒冷地の通気管末端の凍結閉塞対策）。")


def _ground_notes(R, cond, plan, fire_tank=False, pit=None):
    """地下水位・軟弱地盤（地盤調査報告書）から、埋設の槽・管に要る対策を注記する（宮田: 地下水位 GL-1.05〜1.95、軟弱粘土）。"""
    gw = float(getattr(cond, "groundwater_gl", 0) or 0)
    if gw > 0:
        deep = []
        m = next((re.search(r"流入管底は GL-([\d.]+)m", w) for w in R.warnings if "流入管底は GL-" in w), None)
        if m and float(m.group(1)) > gw:
            deep.append(f"浄化槽（流入管底 GL-{m.group(1)}m。槽の底はさらに深い）")
        elif getattr(cond, "septic", False):
            deep.append("浄化槽")
        if fire_tank:
            deep.append("消火水槽（ポンプ室下部のピット）")
        if pit:
            deep.append("トラックヤード排水ピット PD-1（深さ 約1.0m）")
        if any("冷ケース" in w and "立上り" in w for w in R.warnings):
            deep.append("冷ケースピット")
        R.warnings.append(f"地下水位は GL-{gw:g}m（地盤調査報告書）です。これより深い槽（" + "・".join(deep or ["埋設の槽"]) +
                          "）は、空のとき地下水の浮力で浮き上がらないこと（槽の重さ＋上の土・コンクリート＞浮力。足りなければ"
                          "浮上防止金具・底版の張出し・アンカー）と止水を確認してください。埋設配管・槽の掘削は水替え（釜場排水）を見込みます。")
    if getattr(cond, "soft_ground", False):
        R.warnings.append("軟弱地盤（地盤改良・杭で支える建物と、支えのない屋外の地盤で沈下量が違う）のため、建物から出る排水管・"
                          "給水の引込み・送水口の配管など、外壁・基礎を貫通して屋外の埋設管につながる所には可とう継手（伸縮可とう管）を"
                          "設け、屋外の埋設管は沈下を見込んだ勾配（最小勾配に余裕）とし、建物際の桝で縁を切ります。")


def _frost_drain(cond):
    v = getattr(cond, "frost_depth_drain", -1.0)
    return v if v is not None and v >= 0 else getattr(cond, "frost_depth", 0.0)


def _trial_kitchen_extinguishers(R, plan):
    """TRIAL標準: 作業室（厨房）の中と、すぐ外（3m以内）の消火器を強化液 3L にする。本数は床全体で数えた本数のまま。
    火を使う調理の室の1本は _extinguisher_points が先に置く。"""
    works = [r for r in plan.rooms if r.use == "workroom"]
    if not works:
        return
    n = 0
    abc = "消火器 ABC10型"
    for k in list(R.sources):
        if abc in R.sources[k] and min(w.poly.distance(Point(k)) for w in works) <= 3000:
            R.sources[k] = [owner_std.EXT_KITCHEN if v == abc else v for v in R.sources[k]]
            n += 1
    R.warnings.append(f"消火器のうち作業室の中とすぐ外の {n} 本は強化液 3L としました（油火災と再燃への対応。TRIAL標準）。"
                      "消防の指示で全部を強化液とした店もあります（名古屋秋葉: 延べ面積/100/2 本以上）。所轄に確認してください。")


def _extinguisher_points(rooms, walk):
    """消火器の位置 [mm]。床の各部分（1m 間隔の点）から、縦横に直角に歩いて walk 以内に必ず1本あるように選ぶ。
    候補は初めから壁際の位置にし、置く位置そのもので範囲を数える（床の中で数えてから壁へ寄せると、寄せた分だけ届かない床ができる）。
    火を使う調理の室には、室の中に先に1本置く（消防法施行規則6条5項の「多量の火気を使用する場所」に営業用の厨房を含める所轄がある）。"""
    import numpy as np
    import shapely
    floor_ = unary_union([r.poly for r in rooms])
    minx, miny, maxx, maxy = floor_.bounds

    def grid(g):
        X, Y = np.meshgrid(np.arange(minx + g / 2, maxx, g), np.arange(miny + g / 2, maxy, g))
        X, Y = X.ravel(), Y.ravel()
        m = shapely.contains_xy(floor_, X, Y)
        return np.c_[X[m], Y[m]]
    P = grid(1000.0)
    if not len(P):
        return []
    C = np.r_[grid(2000.0), P[::7]]
    own = np.full(len(C), -1)
    for i, r in enumerate(rooms):
        idx = np.where((own < 0) & shapely.contains_xy(r.poly, C[:, 0], C[:, 1]))[0]
        own[idx] = i
        for k in idx:
            q = r.poly.boundary.interpolate(r.poly.boundary.project(Point(C[k])))
            d = math.hypot(q.x - C[k][0], q.y - C[k][1])
            if 300 < d < 6000:          # 壁から 6m 以上離れた所（売場の中）は柱・棚の端に置くので寄せない
                C[k] += (np.array([q.x, q.y]) - C[k]) * (1 - 300 / d)
    near = np.abs(C[:, None, :] - P[None, :, :]).sum(-1) <= walk
    todo = np.ones(len(P), bool)
    chosen = []

    def put(ks):
        gain = (near[ks] & todo).sum(1)
        k = ks[int(gain.argmax())]
        chosen.append(k)
        todo[near[k]] = False
        return gain.max()
    fixed = 0
    for i, r in enumerate(rooms):
        ks = np.where(own == i)[0]
        if r.use in ("workroom", "kitchen") and any(k in (r.name or "") for k in rules.EXT_FIRE_ROOMS) and len(ks):
            put(ks)
            fixed += 1
    every = np.arange(len(C))
    while todo.any():
        if not put(every):              # どの候補からも届かない床の端: その点に置く
            chosen.pop()
            i = int(todo.argmax())
            C, near = np.r_[C, P[i:i + 1]], np.r_[near, (np.abs(P - P[i]).sum(-1) <= walk)[None]]
            chosen.append(len(C) - 1)
            todo[near[-1]] = False
    for k in reversed(chosen[fixed:]):  # 後から置いた分で要らなくなったものを外す
        rest = [j for j in chosen if j != k]
        if rest and near[rest].any(0).all():
            chosen = rest
    return [(float(C[k][0]), float(C[k][1])) for k in chosen]


def _place_extinguishers(R, plan, cond):
    """消火器（消防法施行規則6条6項: 防火対象物の各部分から歩行距離20m以下）。
    売場は棚の間を縦横に歩くので、直角に歩く距離 rules.EXT_WALK_PLAN 以内で床の各部分を覆うよう壁際に置く。"""
    rooms = [r for r in plan.rooms if r.use not in ("outdoor", "eave", "void")]
    if not rooms:
        return
    walk = rules.EXT_WALK_PLAN_WARM if owner_std.is_warm_large(cond) and modes.check(cond) != modes.LAW else rules.EXT_WALK_PLAN
    if owner_std.is_trial(cond) and owner_std.small_tier(cond.total_area) == 2 and modes.check(cond) != modes.LAW:
        walk = rules.EXT_WALK_PLAN_SMALL2
    out = _extinguisher_points(rooms, walk * 1000)
    if not out:
        return
    for x, y in out:
        R.sources.setdefault((round(x), round(y)), []).append("消火器 ABC10型")
    n_e, el = 0, list(getattr(cond, "elec_points", None) or [])
    if modes.check(cond) == modes.PRACTICE and owner_std.is_warm_large(cond) and len(el) == 1 and "キュービクル" in (el[0][2] if len(el[0]) > 2 else ""):
        el.append([el[0][0], el[0][1] - 1500, el[0][2]])        # 温暖地の大きい店は屋外に2本（日向日知屋・下関長府・桂川土居 機械-09）
    for p in el:
        # 屋外のキュービクル・発電機のそば（花巻 機械-10: 建物の外に2本）
        out.append((p[0], p[1]))
        R.sources.setdefault((round(p[0]), round(p[1])), []).append("消火器 ABC10型（" + (p[2] if len(p) > 2 else "電気設備") + "用・屋外格納箱）")
        n_e += 1
    R.extinguishers = out
    if n_e:
        R.warnings.append(f"屋外の設備（" + "・".join(dict.fromkeys(p[2] if len(p) > 2 else "電気設備" for p in el)) + f"）のそばに消火器 {n_e} 本を置きました（花巻・今宿の消火器の図にならう。要否と種類は所轄に確認）。")
    R.warnings.append(f"消火器（ABC10型）{len(out) - n_e} 本を、床の各部分から歩行距離20m以下（消防法施行規則6条6項）となるよう"
                      f"配置しました。図の上で縦横に歩く距離を {walk:g}m 以内とし、残りの {rules.EXT_WALK - walk:g}m を棚・壁の回り込みの余裕に見ています"
                      "（扉の位置は計算に入れていないので、回り込みが長い室は実際の動線で確かめて追加）。")


def _downspouts(cond, plan):
    """屋根伏図（JWW）の「竪樋」の文字位置を平面図に重ねて外壁上の点にする。4本未満なら None（仮定配置）。"""
    if getattr(cond, "downspouts", None):
        ext = plan.outline.exterior
        pts = []
        for x, y in cond.downspouts:
            q = ext.interpolate(ext.project(Point(x, y)))
            if all(math.dist((q.x, q.y), r) > 1000 for r in pts):
                pts.append((q.x, q.y))
        return pts
    # 平面図そのものに「竪樋」の引出し文字がある（ドリームホープ館 A-16: 14 か所）→ 外壁上の最寄り点
    ext = plan.outline.exterior if plan.outline is not None else None
    if ext is not None:
        pts = []
        for t in list(plan.texts) + list(getattr(plan, "other_texts", [])):
            if ("竪樋" in t.text or "たてどい" in t.text) and plan.outline.distance(Point(t.x, t.y)) < 3000:
                q = ext.interpolate(ext.project(Point(t.x, t.y)))
                if all(math.dist((q.x, q.y), r) > 1000 for r in pts):
                    pts.append((q.x, q.y))
        if len(pts) >= 4:
            plan.downspout_how = "平面図の「竪樋」の位置"
            return pts
    if not getattr(cond, "roof_plan", ""):
        return None
    try:
        from . import jww_reader as jr, site_reader
        doc = jr.read(cond.roof_plan)
        T = [(e.text.strip(), (e.data[0], e.data[1])) for e in jr.entities_mm(doc) if e.kind == "text" and e.text.strip()]
        off, n = site_reader._offset(T, [(t.text, (t.x, t.y)) for t in list(plan.texts) + list(getattr(plan, "other_texts", []))])
        if off is None:
            return None
        ext = plan.outline.exterior
        pts = []
        for t, (x, y) in T:
            if "竪樋" in t or "たてどい" in t:
                q = ext.interpolate(ext.project(Point(x - off[0], y - off[1])))
                if all(math.dist((q.x, q.y), r) > 1000 for r in pts):   # 同じ竪樋の文字が別レイヤに重複
                    pts.append((q.x, q.y))
        if any("落雪" in t for t, _ in T):
            # 多雪地の落雪屋根: 主屋根に軒樋・竪樋を設けない（雪で壊れるため）。竪樋は庇・ポーチの分だけ
            plan.snow_drop_roof = True
            return pts
        return pts if len(pts) >= 4 else None
    except Exception:
        return None


def _outlets(R, designs):
    """外へ空気を出す位置（排気ダクトの吐出口・壁付換気扇・図面の指定の EA）。"""
    return ([rt.source for rt in R.routes.get("EA", [])]
            + [(v["x"], v["y"]) for d in designs for v in getattr(d, "vent_units", None) or [] if v.get("wall")])


def _air_wall(plan):
    """給排気口を付けられる外壁の線。荷捌き（トラックヤード）のように屋根だけで外に開いた所は屋外とみなし、建物側の壁に付ける
    （おいらせ A-10: 作業室のフードの排気の矢印は、荷捌きに面した壁に付いている）。"""
    open_ = [r.poly.buffer(300, join_style=2) for r in getattr(plan, "rooms", None) or [] if r.use == "outdoor"]
    if not open_:
        return plan.outline.exterior
    from shapely.ops import unary_union
    body = plan.outline.difference(unary_union(open_)).buffer(300, join_style=2).intersection(plan.outline)
    body = max(getattr(body, "geoms", [body]), key=lambda g: g.area)
    return body.exterior if body.area > plan.outline.area * 0.5 else plan.outline.exterior


def _spaced(p, plan, others):
    """外壁上で、ほかの排気口 others から VENT_OUTLET_PITCH 以上離れた、p に最も近い点。"""
    ext, pitch = _air_wall(plan), owner_std.VENT_OUTLET_PITCH
    s0 = ext.project(p)
    for k in range(0, 200):
        for s in ((s0 + k * 100, s0 - k * 100) if k else (s0,)):
            q = ext.interpolate(s % ext.length)
            if all(math.dist((q.x, q.y), o) >= pitch - 1 for o in others) and not outdoor.on_party_wall(plan, q):
                return q
    return p


def _clear_point(plan, p, avoid, units=()):
    """外壁上で、avoid のどの点からも AIR_INTAKE_CLEAR 以上、屋外機 units から OUTDOOR_UNIT_CLEAR 以上離れた、p に最も近い点。15m以内になければ (p, False)。"""
    ok = lambda q: all(math.dist((q.x, q.y), a) >= rules.AIR_INTAKE_CLEAR for a in avoid) and \
        all(math.dist((q.x, q.y), a) >= rules.OUTDOOR_UNIT_CLEAR for a in units)
    if ok(p):
        return p, True
    ext = _air_wall(plan)
    s0 = ext.project(p)
    for k in range(1, 61):
        for s in (s0 + k * 250, s0 - k * 250):
            q = ext.interpolate(s % ext.length)
            if ok(q):
                return q, True
    return p, False


def _ac_drain_to(cond, plan):
    """空調ドレンの行き先。建物条件 ac_drain_to、なければ図面の「空調ドレン接続用」の指示（富田林 A-10）。浄化槽の店は浄化槽へ入れない。"""
    to = getattr(cond, "ac_drain_to", "") or ""
    if to not in ("", "sewer", "rain"):
        raise ValueError(f"ac_drain_to は sewer か rain です: {to}")
    if to:
        return to
    said = any("空調ドレン接続" in t.text for t in list(plan.texts) + list(getattr(plan, "other_texts", None) or []))
    return "sewer" if said and not getattr(cond, "septic", False) else "rain"


def _ac_drain_outlets(cond, plan, ts):
    """空調ドレンを外へ出す点 [(外壁の点, 末端)]。汚水桝の位置が分かっていて、最寄りの外壁の近くに桝がなければ、桝のそばの外壁まで天井内で運ぶ
    （屋外の管が建物の下を斜めに横切らないようにする）。"""
    out, ext = [], plan.outline.exterior
    pits = [tuple(p["xy"]) for p in getattr(cond, "sewer_pits", None) or []] if _ac_drain_to(cond, plan) == "sewer" else []
    core = plan.outline.buffer(-300)
    for g in _by_wall(plan, ts, 16000):
        p = _outfall(plan, g)
        if pits and LineString([p, min(pits, key=lambda k: math.dist(k, p))]).intersects(core):
            see = []
            for k in pits:
                e = ext.interpolate(ext.project(Point(k)))
                if not LineString([(e.x, e.y), k]).intersects(core):
                    see.append((math.dist(p, (e.x, e.y)), (e.x, e.y)))
            p = min(see)[1] if see else p
        out.append((p, g))
    return out if pits or not owner_std.is_trial(cond) else _gather_outlets(out)


AC_DRAIN_OUTLETS = 4         # TRIAL の空調ドレンの出口の数の目安
AC_DRAIN_REACH = 40000       # 出口どうしをまとめる距離の上限 [mm]。勾配1/100 で 0.4m 下がる（東水巻は約47mで「勾配の確保が困難」と図に注記）


def _gather_outlets(outs):
    """空調ドレンの出口 [(外壁の点, 末端)] を、近いものどうしから順にまとめて、4か所までに減らす。まとめた出口は、末端の多い方の位置に置く。
    設備図は、売場の天井内に 50A の主管を通して少ない出口へ集める（千代田 3か所、新唐津・下関長府・雲南加茂 4か所、日向日知屋 5か所。
    まとめる前の図は 7〜9か所）。遠くて下がりが大きくなる出口はまとめない。"""
    outs = [(p, list(g)) for p, g in outs]
    dist = lambda i, j: abs(outs[i][0][0] - outs[j][0][0]) + abs(outs[i][0][1] - outs[j][0][1])
    while len(outs) > AC_DRAIN_OUTLETS:
        d, i, j = min((dist(i, j), i, j) for i in range(len(outs)) for j in range(i + 1, len(outs)))
        if d > AC_DRAIN_REACH:
            break
        a, b = outs[i], outs[j]
        outs[i] = ((a if len(a[1]) >= len(b[1]) else b)[0], a[1] + b[1])
        outs.pop(j)
    return outs


def _by_wall(plan, ts, gap):
    """末端を、防火区画と最寄りの外壁の面ごとにまとめる。面に沿って gap [mm] より離れた所で分ける。"""
    cs = list(plan.outline.simplify(300).exterior.coords)
    walls = [LineString([a, b]) for a, b in zip(cs[:-1], cs[1:]) if math.dist(a, b) >= 3000]
    if getattr(plan, "party_walls", None):          # 界壁の側には出口を作れないので、残りの外壁の面だけで分ける
        free = [outdoor.free_wall(plan, w) for w in walls]
        walls = [g for f in free for g in getattr(f, "geoms", [f]) if g.length >= 3000]
    if not walls:
        return [ts]
    out = []
    for part in _by_compartment(plan, ts):
        by = {}
        for t in part:
            i = min(range(len(walls)), key=lambda k: walls[k].distance(Point(t.x, t.y)))
            by.setdefault(i, []).append(t)
        for i, g in by.items():
            g.sort(key=lambda t: walls[i].project(Point(t.x, t.y)))
            cur = [g[0]]
            for a, b in zip(g[:-1], g[1:]):
                if walls[i].project(Point(b.x, b.y)) - walls[i].project(Point(a.x, a.y)) > gap:
                    out.append(cur)
                    cur = []
                cur.append(b)
            out.append(cur)
    return out


def _cluster(ts, dmax):
    """末端を室ごとにまとめ、近い室どうし（dmax以内）を同じ屋外桝系統にする。"""
    groups = []
    for t in ts:
        g = next((g for g in groups if any(math.dist((t.x, t.y), (u.x, u.y)) <= dmax for u in g)), None)
        if g is None:
            groups.append([t])
        else:
            g.append(t)
    merged = True
    while merged:
        merged = False
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                if any(math.dist((a.x, a.y), (b.x, b.y)) <= dmax for a in groups[i] for b in groups[j]):
                    groups[i] += groups.pop(j)
                    merged = True
                    break
            if merged:
                break
    return groups


def _outfall(plan, ts):
    """末端群に最も近い外壁上の点（屋外桝への排水出口）。"""
    cx = sum(t.x for t in ts) / len(ts)
    cy = sum(t.y for t in ts) / len(ts)
    p = nearest_points(outdoor.free_wall(plan, plan.outline.exterior), Point(cx, cy))[0]
    return (p.x, p.y)


def _compartments(plan):
    """防火区画線で建物外形を分けた区画（区画線がなければ外形1つ）。

    まず外形と区画線（両端を少し延ばす）をつないで面に分ける。L字・T字の区画線は1本ずつでは外形を横切らないため
    （宮田 A-12、郡山八山田 A〜E）。面に分けられないときだけ、1本ずつ外形を切る。"""
    from shapely.ops import polygonize, split as _split, unary_union as _uu
    from shapely.geometry import LineString as _LS
    fire = getattr(plan, "fire_lines", None) or []
    if not fire:
        return [plan.outline]
    # 区画線の両端を延ばして、外形か隣の区画線に届かせる。ふつうは 1.2m（ドリームホープ館: 外形が下屋の線で 0.95m 外）。
    # それで何にも当たらない端だけ、外形まで最大 6m 延ばす（郡山八山田: 外形が庇・ポーチの線で区画線の端より 3〜5.5m 外）
    edge = plan.outline.exterior

    def reach(p, u, me):
        near = _LS([p, (p[0] + u[0] * 1200, p[1] + u[1] * 1200)])
        if near.intersects(edge) or any(o is not me and near.intersects(o) for o in fire):
            return 1200
        far = _LS([p, (p[0] + u[0] * 6000, p[1] + u[1] * 6000)])
        return far.intersection(edge).distance(Point(p)) + 10 if far.intersects(edge) else 1200

    ext, corner = [], []
    for ls in fire:
        p0, p1 = ls.coords[0], ls.coords[-1]
        d = math.hypot(p1[0] - p0[0], p1[1] - p0[1]) or 1.0
        u = ((p1[0] - p0[0]) / d, (p1[1] - p0[1]) / d)
        a, b = reach(p0, (-u[0], -u[1]), ls), reach(p1, u, ls)
        ls_ = _LS([(p0[0] - u[0] * a, p0[1] - u[1] * a), (p1[0] + u[0] * b, p1[1] + u[1] * b)])
        ext.append(ls_)
        # 外形の入隅の角で終わる線は、延ばしても壁の厚さの分だけ外形の内側を平行に通り過ぎる（千代田: 0.2m。
        # 店舗(2)と倉庫が1つの区画になり、流水検知装置が3個でなく2個になっていた）。端から近い外形へ短い線でつなぐ
        for p in (p0, p1):
            q = edge.interpolate(edge.project(Point(p)))
            g = q.distance(Point(p))
            tip = _LS([p, ls_.coords[0 if p is p0 else -1]])
            if 1 < g < 600 and not tip.intersects(edge) and not any(o is not ls and tip.intersects(o) for o in fire):
                corner.append(_LS([p, (p[0] + (q.x - p[0]) * (g + 10) / g, p[1] + (q.y - p[1]) * (g + 10) / g)]))
    polys = [g.intersection(plan.outline) for g in polygonize(_uu([plan.outline.exterior] + ext + corner))
             if plan.outline.contains(g.representative_point())]
    polys = [g for g in polys if g.area > 1e6]
    # 区画線の先の短い「ひげ」や二重線の間でできた小片は隣の大きい面に足す（面積 50m2 未満）
    big = [g for g in polys if g.area >= 5e7]
    if len(big) >= 2:
        for g in polys:
            if g.area < 5e7:
                j = max(range(len(big)), key=lambda i: big[i].intersection(g.buffer(10)).area)
                big[j] = big[j].union(g)
        return big
    parts = [plan.outline]
    for ls in ext:
        out = []
        for p in parts:
            try:
                out += [g for g in _split(p, ls).geoms if g.area > 1e6]
            except Exception:
                out.append(p)
        parts = out
    return parts


def _area_compartment_note(R, cond, plan):
    """面積区画（令112条1項）: 耐火・準耐火の建物は 1,500m2 以内ごとに区画。スプリンクラー等の自動消火設備を設けた部分は
    その床面積の1/2を除いて数える（宮田: 店舗(2) 2,244m2 の区画は SP があって初めて 1,500m2 以下になる）。"""
    if cond.structure not in ("fireproof", "quasi") or not getattr(plan, "fire_lines", None):
        return
    parts = sorted((p.area / 1e6 for p in _compartments(plan)), reverse=True)
    big = [a for a in parts if a > 1500]
    if not big:
        return
    if "SP" in R.routes and big[0] > 3000:
        R.warnings.append("面積区画（令112条1項）: 防火区画の中で " + "・".join(f"{a:,.0f}m2" for a in big if a > 3000) +
                          " の区画は、スプリンクラーを設けた部分の床面積の1/2を除いても 1,500m2 を超えます（区画 3,000m2 まで）。"
                          "区画線の読み落としがないか確認し、なければ区画の追加が要ります。")
    elif "SP" in R.routes:
        R.warnings.append("面積区画（令112条1項）: 防火区画の中で " + "・".join(f"{a:,.0f}m2" for a in big) +
                          " の区画が 1,500m2 を超えますが、スプリンクラーを設けた部分は床面積の1/2を除いて数えるため 1,500m2 以下に収まります。"
                          "SP は消防法では不要（平屋）でも、この区画の緩和のために建築基準法上は外せません（外すなら区画の追加が要る）。")
    else:
        R.warnings.append("面積区画（令112条1項）: 防火区画の中で " + "・".join(f"{a:,.0f}m2" for a in big) +
                          " の区画が 1,500m2 を超えています。区画を追加するか、スプリンクラー等の自動消火設備（面積の1/2を除ける）が要ります。")


SP_SYSTEMS_RE = r"末端試験(?:弁|装置)[^0-9０-９]{0,6}([0-9０-９]+)\s*系統"
SP_FRONT = "風除室|客用|便房|トイレ前|授乳"          # 風除室の系統に入れる室（売場の正面側に並ぶ室）


def sp_systems(cond, plan):
    """図面に書いてあるスプリンクラーの系統（流水検知装置）の数と、その根拠。建物条件 sp_systems、なければ平面図の「末端試験弁（４系統）」の文字。なければ (0, "")。
    新唐津は面積と防火区画から3系統だったが、A-09 の文字と設備図は4系統（倉庫・通路／店舗(2)／店舗(1)／風除室）。"""
    import unicodedata
    n = int(getattr(cond, "sp_systems", 0) or 0)
    if n:
        return n, "建物条件の指定"
    for t in list(plan.texts) + list(getattr(plan, "other_texts", None) or []):
        m = re.search(SP_SYSTEMS_RE, t.text)
        if m:
            return int(unicodedata.normalize("NFKC", m.group(1))), f"平面図の「{t.text.strip()}」"
    return 0, ""


def _split_front(plan, parts, want):
    """系統の数が図面より少ないとき、風除室と、それに並ぶ正面側の室のヘッドを1系統に分ける。分けても足りなければ、それ以上は分けない。"""
    out = [list(g) for g in parts]
    nm = lambda t: plan.rooms[t.room_id].name or "" if t.room_id >= 0 else ""
    for g in sorted(out, key=len, reverse=True):
        front = [t for t in g if re.search(SP_FRONT, nm(t))]
        if len(out) < want and any("風除室" in nm(t) for t in front) and len(front) < len(g):
            g[:] = [t for t in g if not any(t is f for f in front)]
            out.append(front)
    return out


def _pack_zones(plan, groups, limit=rules.SP_ZONE_MAX, own=0.0):
    """防火区画ごとの組を、1個の流水検知装置の警戒区域（3,000m2）に収まる範囲でまとめ、装置の数を最も少なくする。
    花巻 機械-08 は 3区画を2系統（店舗(1)・風除室と、店舗(2)・倉庫・通路）、おいらせは 3系統。
    大きい区画から順に、隣り合っていて面積が入る組へ足す（離れた区画をまとめると、別の区画を管が横切る。上熊本は 4系統のまま）。
    own [m2] 以上の区画はほかとまとめず、区画ごとに1個とする（九州の店。owner_std.sp_own_zone）。"""
    area = lambda g: sum(plan.rooms[i].area_m2 for i in {t.room_id for t in g} if i >= 0)
    poly = lambda g: unary_union([plan.rooms[i].poly for i in {t.room_id for t in g} if i >= 0])
    bins = []
    for g in sorted(groups, key=lambda q: -area(q)):
        alone = own and area(g) >= own
        fit = [] if alone else [b for b in bins if area(b) + area(g) <= limit and poly(b).distance(poly(g)) < 600]
        if fit:
            max(fit, key=area).extend(g)
        else:
            bins.append(list(g))
    return bins


def _by_compartment(plan, ts):
    """器具（端末）を防火区画ごとに分ける。区画が1つなら1組。"""
    parts = _compartments(plan)
    if len(parts) <= 1:
        return [ts]
    groups = {}
    for t in ts:
        pt = Point(t.x, t.y)
        i = min(range(len(parts)), key=lambda k: parts[k].distance(pt))
        groups.setdefault(i, []).append(t)
    return list(groups.values())


def _find_penetrations(R: Result, cond: BuildingConditions):
    """防火区画線（DXFの区画レイヤ）と、竪穴区画（PS/DS/EPS/階段の外周）の貫通箇所を求める。"""
    plan = R.plan
    # 外壁に沿う区画線（面を閉じるために外壁上へ延ばした線。郡山八山田の区画A南側）は区画の壁ではないので、貫通を数えない
    skin = plan.outline.exterior.buffer(700)
    barriers = [(ls, "防火区画") for ls in plan.fire_lines if not skin.contains(ls)]
    # 令112条11項: 地階または3階以上の階に居室がある建築物は竪穴区画（PS・階段等）
    if cond.floors_above >= 3 or cond.floors_below >= 1:
        for r in plan.rooms:
            if r.use in ("ps", "ds", "eps", "stair"):
                barriers.append((LineString(r.poly.exterior.coords), "竪穴区画"))
    if not barriers:
        return
    seen = set()
    # 地上1階で地下なし → 排水は床下埋設（_route の「最下階のため排水は床下埋設」）
    buried_drain = getattr(R.floor, "level", 1) <= 1 and cond.floors_below == 0
    for s, routes in R.routes.items():
        treat = rules.PEN_SMOKE if s == "SE" else rules.PEN_DUCT if s in DUCT_SYSTEMS else rules.PEN_PIPE
        for rt in routes:
            for a, b, lab in rt.segments:
                # 最下階の床下（土中）・屋外埋設の管は区画の壁・床を貫通しない（基礎の下を通る）。赤穂細野のズレ点検
                if ("床下" in lab or "埋設" in lab or (s == "D" and buried_drain)):
                    continue
                seg = LineString([a, b])
                for ls, kind in barriers:
                    x = seg.intersection(ls)
                    if x.is_empty:
                        continue
                    pts = [x] if x.geom_type == "Point" else [g.centroid for g in getattr(x, "geoms", [x])]
                    for p in pts:
                        key = (s, round(p.x / 100), round(p.y / 100))
                        if key in seen:
                            continue
                        seen.add(key)
                        R.penetrations.append(Penetration(p.x, p.y, s, kind, treat))


def _check_section(R: Result, cond: BuildingConditions, floor: FloorInfo, drain_len):
    """天井内の納まりチェック（ダクト高さ vs 梁下、排水勾配による下がり）。"""
    H = floor.floor_height
    plenum = H - cond.ceiling_h - cond.slab_t - rules.CEILING_BOARD          # スラブ下〜天井下地
    under_beam = H - cond.ceiling_h - cond.beam_depth - rules.CEILING_BOARD   # 梁下〜天井下地
    R.section_summary = [
        f"階高 {H:.2f}m − 天井高 {cond.ceiling_h:.2f}m − スラブ {cond.slab_t:.2f}m − 天井下地 {rules.CEILING_BOARD:.2f}m"
        f" = 天井内有効 {plenum*1000:.0f}mm",
        f"梁せい {cond.beam_depth:.2f}m（スラブ上端から）→ 梁下有効 {under_beam*1000:.0f}mm",
        "梁の位置: " + ("DXFの梁レイヤから取得" if R.plan.beam_lines else "梁レイヤなし（交差判定は行わず、梁下有効高さで一律チェック）"),
    ]
    # 内部仕上表の天井高が室ごとに分かる場合は、その室の天井高で天井内の高さを求める
    rooms_h = [r for r in R.plan.rooms if r.ceiling_h or r.direct_ceiling]
    if rooms_h:
        hs = sorted({r.ceiling_h for r in rooms_h if r.ceiling_h})
        R.section_summary.append(
            f"室ごとの天井高（内部仕上表等）: {len(rooms_h)}室、CH {hs[0]:.2f}〜{hs[-1]:.2f}m" if hs else "室ごとの天井高: 直天のみ")
        nd = [r.name for r in rooms_h if r.direct_ceiling]
        if nd:
            R.section_summary.append("直天（天井なし）の室: " + "・".join(nd) + " → 露出配管・ダクト（天井内の高さ制限なし、梁下で納める）")
    from shapely.geometry import Point as _P

    def _room_at(x, y):
        for r in rooms_h:
            if r.poly.contains(_P(x, y)):
                return r
        return None

    beams = R.plan.beam_lines
    for s in DUCT_SYSTEMS:
        for rt in R.routes.get(s, []):
            for a, b, lab in rt.segments:
                if any(t.label == "給気口" for t in rt.terminals):
                    continue            # 壁の給気口（天井より下の開口）。天井内を通るダクトではない
                h = _duct_h_mm(lab) / 1000 + (rules.INSULATION if s != "SE" else 0)
                mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                rm = _room_at(*mid)
                if rm is not None:
                    ch = 0.0 if rm.direct_ceiling else rm.ceiling_h
                    plenum = H - ch - cond.slab_t - (0 if rm.direct_ceiling else rules.CEILING_BOARD)
                    under_beam = H - ch - cond.beam_depth - (0 if rm.direct_ceiling else rules.CEILING_BOARD)
                else:
                    plenum = H - cond.ceiling_h - cond.slab_t - rules.CEILING_BOARD
                    under_beam = H - cond.ceiling_h - cond.beam_depth - rules.CEILING_BOARD
                if h > plenum:
                    R.section.append(SectionIssue(s, *mid,
                        f"{lab}: 高さ{h*1000:.0f}mm > 天井内有効{plenum*1000:.0f}mm（扁平化または経路変更が必要）"))
                    continue
                if h <= under_beam:
                    continue
                if not beams:
                    R.section.append(SectionIssue(s, *mid,
                        f"{lab}: 保温込み{h*1000:.0f}mm > 梁下有効{under_beam*1000:.0f}mm。梁と交差する箇所は梁貫通が必要"))
                    continue
                seg = LineString([a, b])
                for bl in beams:
                    x = seg.intersection(bl)
                    if x.is_empty:
                        continue
                    sleeve = cond.beam_depth * rules.BEAM_SLEEVE_RATIO
                    p = x if x.geom_type == "Point" else x.centroid
                    R.section.append(SectionIssue(s, p.x, p.y,
                        f"{lab}: 梁下{under_beam*1000:.0f}mm を超えるため梁貫通が必要"
                        + (f"（スリーブ≦梁せい/3={sleeve*1000:.0f}mm で可。構造設計者の承認要）" if h <= sleeve else
                           f"（梁せい/3={sleeve*1000:.0f}mm 超のため不可。扁平化・経路変更要）")))
    # 最下階（地下なし）の排水は土間・基礎下の埋設配管 → 天井内・梁の検討は不要、埋設深さを確認
    buried = floor.level == min(f.level for f in cond.floors) and cond.floors_below == 0
    if buried:
        for t, L in drain_len:
            a, slope = sizing.drain_size(t.load, t.min_size)
            depth = rules.BURIED_COVER + L / 1000 / float(slope.split("/")[1]) + a / 1000
            if depth > rules.BURIED_DEPTH_MAX:
                R.section.append(SectionIssue("D", t.x, t.y,
                    f"{t.label}: 埋設排水 管長{L/1000:.1f}m×{slope} → 管底深さ{depth*1000:.0f}mm > {rules.BURIED_DEPTH_MAX*1000:.0f}mm"
                    "（屋外桝の追加・地中梁貫通位置を検討）"))
        return
    # 排水が梁を横断する箇所（梁貫通スリーブ）
    if beams:
        for rt in R.routes.get("D", []):
            for a, b, lab in rt.segments:
                seg = LineString([a, b])
                for bl in beams:
                    x = seg.intersection(bl)
                    if x.is_empty:
                        continue
                    p = x if x.geom_type == "Point" else x.centroid
                    dia = int(re.search(r"(\d+)A", lab).group(1))
                    ok = dia / 1000 + 0.05 <= cond.beam_depth * rules.BEAM_SLEEVE_RATIO
                    R.section.append(SectionIssue("D", p.x, p.y,
                        f"{lab}: 梁横断。勾配配管のため梁貫通スリーブ{'（径≦梁せい/3で可・構造承認要）' if ok else '不可（経路変更要）'}"))
    # 排水: 最遠器具からの勾配による下がり（下階天井内で納める）
    for t, L in drain_len:
        a, slope = sizing.drain_size(t.load, t.min_size)
        k = 1 / float(slope.split("/")[1])
        drop = rules.DRAIN_FITTING + L / 1000 * k + a / 1000
        if drop > plenum:
            R.section.append(SectionIssue("D", t.x, t.y,
                f"{t.label}: 管長{L/1000:.1f}m×{slope}+接続{rules.DRAIN_FITTING}m → 下がり{drop*1000:.0f}mm > 天井内有効{plenum*1000:.0f}mm"
                "（立管の追加・床上配管・スラブ下げを検討）"))
        elif drop > under_beam and not beams:
            R.section.append(SectionIssue("D", t.x, t.y,
                f"{t.label}: 排水の下がり{drop*1000:.0f}mm > 梁下{under_beam*1000:.0f}mm（梁と交差する場合は梁貫通スリーブが必要）"))


# ====================================================================== 建物全体
@dataclass
class BuildingResult:
    cond: BuildingConditions
    floors: list            # list[Result]（上階→下階の順）
    risers: list = field(default_factory=list)   # 階ごとの立管サイズ
    warnings: list = field(default_factory=list)
    spec: object = None


def _read_area_table(path) -> dict:
    """面積表（法チェックリスト A-04 等）の「室名 … 計算式 … 面積」の行から室ごとの床面積 [m2] を読む。
    同じ行の右側にある小数（例: 51.9200）を採る。同じ室名が2行以上あれば読まない（どれか決められない）。"""
    import unicodedata
    from . import jww_reader as jr
    T = [(re.sub(r"\s", "", unicodedata.normalize("NFKC", e.text)), e.data[0], e.data[1], max(e.data[5], 1.0))
         for e in jr.entities_mm(jr.read(path)) if e.kind == "text" and e.text.strip()]
    num = re.compile(r"^[0-9,]+\.[0-9]{2,4}$")
    out, seen = {}, {}
    for t, x, y, h in T:
        if not (2 <= len(t) <= 12) or analyze.classify_use(t) == "unknown" or num.match(t):
            continue
        row = sorted((xx - x, float(tt.replace(",", ""))) for tt, xx, yy, hh in T
                     if num.match(tt) and abs(yy - y) < h * 0.6 and 0 < xx - x < 60000)
        if row:
            seen[t] = seen.get(t, 0) + 1
            out[t] = row[0][1]
    return {k: v for k, v in out.items() if seen[k] == 1 and 0.5 <= v <= 20000}


def _read_checklist(cond) -> list:
    """法規チェックリストの記載から排煙・換気の方針を読み取り、建物条件に反映する。"""
    from . import jww_reader as jr
    try:
        if cond.law_checklist.lower().endswith((".jww", ".jwc")):
            texts = [e.text for e in jr.entities_mm(jr.read(cond.law_checklist)) if e.kind == "text"]
        else:
            import ezdxf
            texts = [e.dxf.text for e in ezdxf.readfile(cond.law_checklist).modelspace().query("TEXT")]
    except Exception as ex:
        return [f"法規チェックリストを読めませんでした: {ex}"]
    t = "\n".join(texts)
    t = re.sub(r"[ \u3000]", "", t)    # 「有 効 排 煙 面 積」のような字間の空白を除く
    notes = []
    n1436 = t.count("1436")
    if "全館避難安全検証" in t and "排煙機" not in t and "機械排煙" not in t:
        # 令129条の2（全館避難安全性能）を確かめた建築物は令126条の2・3（排煙設備）を適用しない
        cond.smoke_natural = True
        cond.evac_verified = True
        cond.force_basis.setdefault("SE", "法規チェックリスト（全館避難安全検証法）")
        notes.append("法規チェックリスト: 売場は全館避難安全検証法（令129条の2）により排煙設備の規定を適用除外、"
                     "作業室等は自然排煙（有効開口）の方針 → 機械排煙は作図しません")
        if "機械換気" in t:
            notes.append(f"法規チェックリスト: 換気は機械換気（{t.count('機械換気')}室）→ 全居室に機械換気を作図")
        return notes
    if ("排煙機" not in t and "機械排煙" not in t) and (n1436 or "自然排煙" in t or "排煙上有効" in t):
        cond.smoke_natural = True
        cond.force_basis.setdefault("SE", "法規チェックリスト")
        notes.append(f"法規チェックリスト: 排煙は告示1436号による免除（{n1436}室）と自然排煙（有効開口）の方針 → 機械排煙は作図しません")
    if "機械換気" in t:
        notes.append(f"法規チェックリスト: 換気は機械換気（{t.count('機械換気')}室）→ 全居室に機械換気を作図")
    return notes


def _align_floors(floors, load_kw):
    """通り芯の符号（X1,X2…/Y1,Y2… や 1,2…/A,B…）で各階の原点を最下階に合わせる。"""
    notes = []
    grids = {}
    for f in floors:
        if getattr(f, "offset", None):
            continue
        try:
            p = io_input.load(f.path, **load_kw)
        except Exception:
            continue
        if getattr(p, "grid", None) and (p.grid["x"] or p.grid["y"]):
            grids[f.name] = (f, p.grid)
    if len(grids) < 2:
        return notes
    base_f, base_g = min(grids.values(), key=lambda v: v[0].level)
    for f, g in grids.values():
        if f is base_f:
            continue
        o = io_input.grid_offset(base_g, g)
        if o and (abs(o[0]) > 1 or abs(o[1]) > 1):
            f.offset = (o[0], o[1])
            notes.append(f"{f.name}: 通り芯の符号 {o[2]} 本で {base_f.name} に位置合わせ（移動 {o[0]:.0f}, {o[1]:.0f} mm）")
        elif not o:
            notes.append(f"{f.name}: {base_f.name} と共通の通り芯符号がなく、位置合わせできませんでした。")
    return notes


def run_building(cond: BuildingConditions, res: float = 200.0, **load_kw) -> BuildingResult:
    spec = None
    if cond.spec_pdf:
        from . import spec_reader
        spec = spec_reader.read_spec(cond.spec_pdf, [p - 1 for p in cond.spec_pages] or None)
        spec_reader.apply_to_conditions(spec, cond)
    floors = sorted([f for f in cond.floors if f.path], key=lambda f: -f.level)
    align_notes = _align_floors(floors, load_kw)
    if owner_std.is_trial(cond) and cond.cold_region and cond.frost_depth_drain < 0 and cond.frost_depth >= owner_std.COLD_WATER_DEPTH:
        # 給水の深さ（1.2m）を排水にも当てると、起点が GL-1.35m と深くなり、公共桝や基礎梁の孔に合わなくなる
        cond.frost_depth_drain = owner_std.COLD_DRAIN_DEPTH
        align_notes.append(f"屋外の排水管の凍結深度は {owner_std.COLD_DRAIN_DEPTH}m としました（建物条件 frost_depth は {cond.frost_depth:g}m で、給水の深さとして使います。"
                           "過去の寒冷地の店の図の注記は、滝沢 0.5m と 0.3m、郡山八山田・おいらせ 0.3m）。下水道の担当の基準があれば、建物条件 frost_depth_drain に入れてください。")
    if cond.water_depth > 0 and owner_std.is_trial(cond) and cond.cold_region and cond.water_depth < owner_std.COLD_WATER_DEPTH:
        align_notes.append(f"屋外の給水管の深さは {owner_std.COLD_WATER_DEPTH}m としました。図面は {cond.water_depth:g}m（{cond.water_depth_note or '根拠は未入力'}）ですが、"
                           "寒冷地の過去の店の配置図は 1.2m（郡山八山田・おいらせ・花巻）で、凍結しない深い方を採ります。水道の事業者に確認してください。")
        if cond.frost_depth_drain < 0:
            cond.frost_depth_drain = cond.frost_depth
        cond.water_depth, cond.water_depth_note = owner_std.COLD_WATER_DEPTH, "寒冷地の過去の店の配置図"
        cond.frost_depth = max(cond.frost_depth, owner_std.COLD_WATER_DEPTH)
    elif cond.water_depth > 0:
        align_notes.append(f"屋外の給水管の深さは、図面の {cond.water_depth:g}m としました（{cond.water_depth_note or '根拠は未入力'}）。"
                           + (f"寒冷地の過去の店は {owner_std.COLD_WATER_DEPTH:g}m 以上で、これより浅いので、凍結しない深さかを水道の事業者に確認してください。"
                              if cond.cold_region and cond.water_depth < owner_std.COLD_WATER_DEPTH else ""))
    elif owner_std.is_trial(cond) and cond.cold_region and cond.frost_depth < owner_std.COLD_WATER_DEPTH:
        if cond.frost_depth_drain < 0:
            cond.frost_depth_drain = cond.frost_depth       # 排水は入力の深さのまま（流れて残らないので給水より浅い）
        align_notes.append(f"寒冷地のため、屋外の給水管の深さを {owner_std.COLD_WATER_DEPTH}m にしました（建物条件は {cond.frost_depth:g}m。"
                           "郡山八山田 1.0〜1.2m、おいらせ 1.2〜1.5m。水道事業者の最低の深さと、凍結深度の深い方を採る）。")
        cond.frost_depth = owner_std.COLD_WATER_DEPTH
    if cond.law_checklist:
        align_notes += _read_checklist(cond)
    cond._vent = None
    if getattr(cond, "vent_table", ""):
        from . import vent_table
        try:
            cond._vent = vent_table.read(cond.vent_table)
            align_notes += cond._vent.notes
            align_notes.append(f"換気機器表: {len(cond._vent.items)}台の換気扇・ファンを読み取りました")
        except Exception as ex:
            align_notes.append(f"換気機器表を読めませんでした: {ex}")
    cond._fixtures = None
    if getattr(cond, "fixture_table", ""):
        from . import fixture_table
        try:
            cond._fixtures = fixture_table.read(cond.fixture_table)
            align_notes += cond._fixtures.notes
            align_notes.append(f"器具表: {len(cond._fixtures.rooms)}室分の器具を読み取りました")
        except Exception as ex:
            align_notes.append(f"器具表を読めませんでした: {ex}")
    cond._finish = None
    if cond.finish_table:
        from . import finish_table
        try:
            cond._finish = finish_table.read(cond.finish_table)
            align_notes.append(f"内部仕上表: {len(cond._finish.rows)}室の天井高を読み取りました"
                               f"（直天 {sum(r.direct for r in cond._finish.rows)}室）")
        except Exception as ex:
            align_notes.append(f"内部仕上表を読めませんでした: {ex}")
    if not cond.total_area:
        # 延べ面積の推定には全階の床面積が必要なので、先に室認識だけ行う
        tot = 0
        for f in floors:
            p = io_input.load(f.path, **load_kw)
            analyze.detect_rooms(p, default_use=MAIN_USE.get(cond.fire_use))
            tot += sum(r.area_m2 for r in p.rooms)
        n_missing = max(0, cond.total_floors - len(floors))
        cond.total_area = tot + (tot / max(1, len(floors))) * n_missing
    # 下の階から順に処理し、PSのない階は他の階のPS位置にそろえる（結果は上階から並べ直す）
    cond._ps_hints = []
    results = []
    for f in sorted(floors, key=lambda f: f.level):
        r = run_floor(f.path, cond, f, res=res, **load_kw)
        if r.stack_xy and not any("外壁際" in w for w in r.warnings):
            cond._ps_hints.append(r.stack_xy)
        results.append(r)
    results.sort(key=lambda r: -r.floor.level)
    # 受水槽階の給水: 上階の給水負荷が出そろってから、立管までの給水管径を決め直す
    for r in results:
        fn = getattr(r, "_cw_relabel", None)
        if fn:
            fn(sum(x.floor_loads.get("CW", 0) for x in results if x.floor.level > r.floor.level))
    B = BuildingResult(cond, results)
    B.warnings[:0] = align_notes
    B.spec = spec
    xs = [r.stack_xy for r in results if r.stack_xy]
    for r in results[1:]:
        if xs and r.stack_xy and math.dist(r.stack_xy, xs[0]) > 1500:
            B.warnings.append(f"{r.floor.name}: PSの位置が最上階と{math.dist(r.stack_xy, xs[0])/1000:.1f}mずれています。"
                              "立管のオフセット（横引き）が必要です。")
    cum = defaultdict(float)
    has_wc = False
    fv = any(f.kind == "wc_fv" for r in results for rm in r.plan.rooms for f in rm.fixtures)
    for r in results:
        for k, v in r.floor_loads.items():
            cum[k] = max(cum[k], v) if k == "SE" else cum[k] + v
        has_wc |= any(f.kind.startswith("wc") for rm in r.plan.rooms for f in rm.fixtures)
        row = {"階": r.floor.name}
        if cum["CW"]:
            row["給水立管"] = f"{sizing.water_size(cum['CW'], fv)[0]}A ({cum['CW']:.0f}FU)"
        if cum["HW"]:
            row["給湯立管"] = f"{sizing.water_size(cum['HW'], False)[0]}A"
        if cum["D"]:
            a = next((s for s, mx in rules.DRAIN_STACK_MAX if cum["D"] <= mx and (not has_wc or s >= 100)),
                     rules.DRAIN_STACK_MAX[-1][0])
            row["排水立管"] = f"{a}A ({cum['D']:.0f}DFU)"
            row["通気立管"] = f"{sizing.vent_size(a)}A"
        if cum["SP"]:
            row["SP立管"] = f"{sizing.sprinkler_size(int(cum['SP']))}A"
        if cum["FH"]:
            row["消火栓立管"] = f"{rules.FH_RISER_MIN['1']}A以上"
        if cum["SE"]:
            row["排煙立ダクト"] = f"{cum['SE']:.0f}m3/min"
        B.risers.append(row)
    for r in results:
        B.warnings += [f"[{r.floor.name}] {w}" for w in r.warnings]
    return B


def run(path: str, opt=None, res: float = 200.0, **load_kw) -> Result:
    """第1版互換: 1フロアを既定条件で処理する。"""
    return run_floor(path, BuildingConditions(), None, res=res, **load_kw)
