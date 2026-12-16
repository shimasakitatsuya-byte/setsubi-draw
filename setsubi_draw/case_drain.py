"""冷ケース（ショーケース）排水の読取りと床下ルート。

冷ケースの排水はピット（床の掘込み）内で受け、売場の床下を通して外壁から屋外の排水管へ出す
（吉岡・北見の意匠図: 「排水 VP65A ピット内」）。油脂を含まないのでグリース阻集器は通さない。
"""
from __future__ import annotations
import math
from shapely.geometry import Point, LineString

from . import rules, sizing
from .model import Route


def read(spec: dict, plan) -> list:
    """ピット掘込図の排水点（指定層の半径 r の小円）を平面図の座標で返す。"""
    from . import jww_reader as jr, site_reader
    doc = jr.read(spec["path"])
    lays = {x.strip() for x in str(spec.get("layer", "")).split(",")}   # 複数層は "1-4,1-C"
    r0 = float(spec.get("radius", 100))
    E = list(jr.entities_mm(doc))
    T = [(e.text.strip(), (e.data[0], e.data[1])) for e in E if e.kind == "text" and e.text.strip()]
    off = spec.get("offset")
    if off is None:
        off, _ = site_reader._offset(T, [(t.text, (t.x, t.y)) for t in list(plan.texts) + list(getattr(plan, "other_texts", []))])
    if off is None:
        return []
    pts = []
    for e in E:
        if e.kind == "arc" and f"{getattr(e, 'topgroup', e.group):X}-{e.layer:X}" in lays and abs(e.data[2] - r0) < 1:
            p = (e.data[0] - off[0], e.data[1] - off[1])
            if plan.outline.contains(Point(p)) and all(math.dist(p, q) > 50 for q in pts):
                pts.append(p)
    return pts


def _cluster(pts, dmax):
    groups = []
    for p in pts:
        hit = [g for g in groups if any(math.dist(p, q) <= dmax for q in g)]
        for g in hit:
            groups.remove(g)
        groups.append(sum(hit, []) + [p])
    return groups


def _l(a, b):
    """床下の管は通り芯に沿わせる（直角に折る）。"""
    if abs(a[0] - b[0]) < 1 or abs(a[1] - b[1]) < 1:
        return [(a, b)]
    m = (b[0], a[1])
    return [(a, m), (m, b)]


def route(R, plan, pts):
    """排水点を近いものどうし床下横主管にまとめ、最寄りの外壁から屋外へ出す。戻り値 [(外壁の出口, 負荷)]。"""
    ext = plan.outline.exterior
    outs = []
    for g in _cluster(pts, rules.CASE_CLUSTER * 1000):
        # 外壁に最も近い点から出す
        far = min(g, key=lambda p: ext.distance(Point(p)))
        q = ext.interpolate(ext.project(Point(far)))
        wall = (q.x, q.y)
        # 外壁に近い順に、すでにつながった点の最寄りへ枝をつなぐ（最小全域木）
        done, segs = [far], []
        rest = [p for p in g if p is not far]
        load = {tuple(far): rules.CASE_DRAIN_DFU}
        while rest:
            p, c = min(((p, c) for p in rest for c in done), key=lambda pc: math.dist(*pc))
            sz, sl = sizing.drain_size(rules.CASE_DRAIN_DFU, rules.CASE_DRAIN_MIN)
            segs += [(a, b, f"D 冷ケース {sz}A {sl} 床下") for a, b in _l(p, c)]
            done.append(p); rest.remove(p)
        tot = rules.CASE_DRAIN_DFU * len(g)
        sz, sl = sizing.drain_size(tot, rules.CASE_DRAIN_MIN)
        segs += [(a, b, f"D 冷ケース {sz}A {sl} 床下") for a, b in _l(far, wall)]
        R.routes.setdefault("D", []).append(Route("D", wall, [], segs))
        for p in g:
            R.sources.setdefault((round(p[0]), round(p[1])), []).append("冷ケース排水（ピット内）")
        outs.append((wall, tot))
    R.warnings.append(f"冷ケースの排水 {len(pts)} 箇所（ピット内 VP{rules.CASE_DRAIN_MIN}A）を近いものどうし"
                      f"床下の横主管 {len(outs)} 系統にまとめ、最寄りの外壁から屋外の排水管へ出しました"
                      "（油脂を含まないのでグリース阻集器は通さない。冷ケースのトラップ・間接排水は機器側で確認）。")
    return outs
