"""全体の処理フロー: 読込 → 室解析 → 設計値・機器配置 → ルーティング → サイズ決定。"""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass, field

from shapely.geometry import Point

from . import io_input, analyze, design, router, sizing, rules
from .model import Plan, Route


@dataclass
class Result:
    plan: Plan
    designs: list
    routes: dict = field(default_factory=dict)        # system -> list[Route]
    warnings: list = field(default_factory=list)
    sources: dict = field(default_factory=dict)       # (x, y) -> [系統]


def _pick_ps(plan: Plan, terms, warnings, kind="ps"):
    ps = [r for r in plan.rooms if r.use == kind] or [r for r in plan.rooms if r.use in ("ps", "ds", "machine")]
    if not terms:
        return None
    cx = sum(t.x for t in terms) / len(terms)
    cy = sum(t.y for t in terms) / len(terms)
    if ps:
        r = min(ps, key=lambda r: r.poly.centroid.distance(Point(cx, cy)))
        p = r.poly.representative_point()
        return (p.x, p.y)
    p = plan.outline.exterior.interpolate(plan.outline.exterior.project(Point(cx, cy)))
    warnings.append(f"PS（パイプシャフト）が図面にありません。立管位置を外壁際 ({p.x:.0f},{p.y:.0f}) に仮置きしました。")
    return (p.x, p.y)


def run(path: str, opt: design.Options | None = None, res: float = 200.0, **load_kw) -> Result:
    opt = opt or design.Options()
    plan = io_input.load(path, **load_kw)
    analyze.detect_rooms(plan)
    designs, terms = design.design_rooms(plan, opt)
    R = Result(plan, designs)
    grid = router.Grid(plan, res=res)

    def tree(system, root_xy, ts, root_is_outside=False):
        if root_is_outside:
            roots = grid.outside_cells_near(grid.cell(*root_xy))
        else:
            roots = {grid.cell(*root_xy)}
        parent, cells, failed = router.build_tree(grid, roots, ts, next(iter(roots)))
        for t in failed:
            R.warnings.append(f"[{system}] 末端 ({t.x:.0f},{t.y:.0f}) への経路が見つかりません。")
        return parent, cells

    # ---------------- 給水・給湯・排水・通気・ドレン・SP（PSを起点とする系統）
    ps_xy = _pick_ps(plan, terms["CW"] + terms["D"], R.warnings)
    fv = any(f.kind == "wc_fv" for r in plan.rooms for f in r.fixtures)
    for sysk in ["CW", "HW", "D", "V", "DR", "SP"]:
        ts = terms[sysk]
        if not ts:
            continue
        src = ps_xy if sysk != "SP" else _pick_ps(plan, ts, R.warnings)
        if src is None:
            src = _pick_ps(plan, ts, R.warnings)
        R.sources.setdefault(src, []).append(sysk)
        parent, cells = tree(sysk, src, ts)
        load = router.accumulate(parent, cells, ts)
        mins = router.accumulate(parent, cells, [type(t)(t.system, t.x, t.y, t.room_id, t.min_size) for t in ts], "max")

        def label(c, sysk=sysk, load=load, mins=mins):
            L, m = load.get(c, 0), int(mins.get(c, 0))
            if sysk in ("CW", "HW"):
                a, q = sizing.water_size(L, fv and sysk == "CW", max(m, 15))
                return f"{sysk} {a}A"
            if sysk == "D":
                a, s = sizing.drain_size(L, max(m, 40))
                return f"D {a}A {s}"
            if sysk == "V":
                return f"V {max(m, rules.VENT_MIN)}A"
            if sysk == "DR":
                return f"DR {sizing.drain_ac_size(L)}A"
            if sysk == "SP":
                return f"SP {sizing.sprinkler_size(int(L))}A"
        rt = router.segments(grid, parent, label)
        R.routes.setdefault(sysk, []).append(Route(sysk, src, ts, rt))

    # 排水管サイズに応じて通気管径を補正（排水管径の1/2以上）
    # （系統図での立管・通気立管の検討は別途）

    # ---------------- 冷媒（屋外機 → 室内機）
    if terms["R"]:
        base = ps_xy or (plan.outline.centroid.x, plan.outline.centroid.y)
        p = plan.outline.exterior.interpolate(plan.outline.exterior.project(Point(base)))
        R.sources.setdefault((p.x, p.y), []).append("屋外機")
        parent, cells = tree("R", (p.x, p.y), terms["R"], root_is_outside=True)
        load = router.accumulate(parent, cells, terms["R"])
        rt = router.segments(grid, parent, lambda c: "R " + sizing.refrigerant_size(load.get(c, 0)))
        R.routes["R"] = [Route("R", (p.x, p.y), terms["R"], rt)]
        R.warnings.append("屋外機位置は外壁上に仮置きです。屋上/バルコニー等の設置場所を指定してください。")

    # ---------------- 換気ダクト（室ごとに外壁へ）
    for sysk in ("OA", "EA"):
        by_room = defaultdict(list)
        for t in terms[sysk]:
            by_room[t.room_id].append(t)
        for rid, ts in by_room.items():
            room = plan.rooms[rid]
            c = room.poly.centroid
            p = plan.outline.exterior.interpolate(plan.outline.exterior.project(c))
            parent, cells = tree(sysk, (p.x, p.y), ts, root_is_outside=True)
            load = router.accumulate(parent, cells, ts)
            total = sum(t.load for t in ts)
            rt = router.segments(grid, parent,
                                 lambda c, load=load, total=total: f"{sysk} {sizing.duct_size(load.get(c, 0), load.get(c, 0) >= total * 0.99)}")
            R.routes.setdefault(sysk, []).append(Route(sysk, (p.x, p.y), ts, rt))

    for d in designs:
        for w in d.warnings:
            R.warnings.append(f"[{d.room.name or '室' + str(d.room.id)}] {w}")
    return R
