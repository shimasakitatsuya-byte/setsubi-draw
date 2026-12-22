"""店舗の空気の通り道（TRIAL の設備図の答え合わせから）。

草津矢橋・郡山八山田・宮田・名古屋秋葉の換気設備図に共通する組み立て:
- 作業室・事務室・休憩室は室ごとの外気取入口を設けず、売場・通路からのパス（天井の制気口）で補う
- 惣菜のフードは、排気と同じ量を給気する
- 作業室の天井内に、温度で動く有圧換気扇を置く
- 売場にエアー搬送ファンを置く（空気を混ぜるだけで換気量には数えない）
- 売場に壁付の排気扇がある店は、離れた外壁に給気口を並べる（名古屋秋葉 機械-15・16: 2,810m3/h × 6か所）
"""
from __future__ import annotations

import math
import re
import unicodedata

from shapely.geometry import LineString, Point

from . import owner_std, rules
from .model import Route, Terminal

_DIM = re.compile(r"(\d{3,5})\s*[x×X]\s*(\d{3,5})(?:\s*[x×X]\s*H?\s*(\d{3,4}))?")


def hood_dims(texts):
    """平面詳細図の文字 [(x, y, 文字)] から、室名ごとの換気フードの寸法を読む。
    「換気フード」の近くの「幅x奥行xH高さ」を組にし、最も近い作業室の室名に割り当てる。
    辺の比が 5 を超えるものは桁の誤記とみて長い辺を 1/10 にし、typo=True とする（名古屋秋葉 A-12 の 650x5500 は 650x550）。"""
    nz = [(x, y, unicodedata.normalize("NFKC", t).strip()) for x, y, t in texts]
    # テナントの「厨房」も室名として数える（数えないと、そのフードが離れた作業室の分になる。上熊本 ベーカリー厨房）
    rooms = [(x, y, t) for x, y, t in nz if t.endswith(("作業室", "厨房"))]
    marks = [(x, y) for x, y, t in nz if "換気フード" in t or t == "排気フード"]
    dims = [(x, y, m) for x, y, t in nz for m in [_DIM.search(t)] if m]
    out = {}
    for hx, hy in marks:
        near = [(math.dist((hx, hy), (x, y)), m) for x, y, m in dims if math.dist((hx, hy), (x, y)) < 1000]
        if not near or not rooms:
            continue
        m = min(near, key=lambda q: q[0])[1]
        a, b = float(m.group(1)), float(m.group(2))
        typo = max(a, b) / min(a, b) > 5
        if typo:
            a, b = (a / 10, b) if a > b else (a, b / 10)
        r = min(rooms, key=lambda q: math.dist((hx, hy), q[:2]))[2]
        out.setdefault(r, []).append({"room": r, "w": a, "d": b, "typo": typo})
    return out


def read_hoods(paths):
    from . import jww_reader as jr
    out = {}
    for p in paths or []:
        try:
            es = list(jr.entities_mm(jr.read(p)))
        except Exception:
            continue
        for r, hs in hood_dims([(e.data[0], e.data[1], e.text) for e in es if e.kind == "text"]).items():
            out.setdefault(r, []).extend(hs)
    return out


def hood_m3h(w, d):
    """面速 0.3m/s × 開口面積（mm）の排気量 [m3/h]。10 m3/h 単位に切り上げる。"""
    return math.ceil(w * d / 1e6 * rules.HOOD_FACE_V * 3600 / 10) * 10


def unit_m3h(v):
    """図面の換気扇1台の風量。フード寸法があれば面速から、カタログの開放風量なら静圧のかかった風量に直す。"""
    if v.get("hood"):
        hs = v["hood"] if isinstance(v["hood"][0], (list, tuple)) else [v["hood"]]
        return float(sum(hood_m3h(w, d) for w, d in hs))
    if v.get("open_air"):
        k = owner_std.OPEN_AIR_WALL if v.get("wall") else owner_std.OPEN_AIR_CEILING
        return float(round(v["m3h"] * k / 10) * 10)
    return float(v["m3h"])


def grille(q, v=1.5):
    """風量に合う正方形の制気口の一辺 [mm]（面風速 v m/s、50mm 単位）。"""
    return max(150, math.ceil(math.sqrt(q / 3600 / v) * 1000 / 50) * 50)


def _shared(room, others):
    """隣の室との境の中央の点と、その室。最も長く接する室を選ぶ。"""
    best = None
    for o in others:
        ln = room.poly.exterior.intersection(o.poly.buffer(400))
        L = ln.length
        if L > 600 and (best is None or L > best[0]):
            g = max(getattr(ln, "geoms", [ln]), key=lambda k: k.length)
            best = (L, g.interpolate(0.5, normalized=True), o)
    return best


def place(R, plan, designs):
    """パス・売場の給気口・天井内換気・エアー搬送ファンを R に加える。"""
    put = lambda p, s: R.sources.setdefault((round(p.x), round(p.y)), []).append(s)
    ext = plan.outline.exterior
    # ---- パス
    n_pass, q_pass, alone = 0, 0.0, []
    for d in designs:
        q = getattr(d, "pass_m3h", 0)
        if not q:
            continue
        s = None
        for uses in (("shop",), ("corridor", "storage")):
            s = s or _shared(d.room, [r for r in plan.rooms if r.use in uses and r.id != d.room.id])
        if s is None:
            alone.append(d.room.name or "")
            continue
        fd = any(l.distance(s[1]) < 600 for l in getattr(plan, "fire_lines", None) or [])
        a = grille(q)
        put(s[1], f"パス {a}×{a} {q:.0f}m3/h（{s[2].name}から）" + ("・FD付" if fd else ""))
        n_pass += 1
        q_pass += q
    if n_pass:
        R.warnings.append(f"作業室・事務室・休憩室の給気は、室ごとの外気取入口ではなく、売場・通路からのパス {n_pass} か所（計 {q_pass:.0f} m3/h）としました"
                          "（TRIAL標準。草津矢橋・郡山八山田・宮田・名古屋秋葉の換気設備図）。防火区画を通るパスは防火ダンパー付きとします。")
    if alone:
        R.warnings.append("売場・通路に接していないためパスを置けない室: " + "・".join(alone) + "。給気の取り方を決めてください。")
    # ---- 売場の給気口
    fans = [(v["x"], v["y"], v["m3h"]) for d in designs if d.room.use == "shop" for v in getattr(d, "vent_units", None) or [] if v.get("wall")]
    if fans:
        q_toilet = sum(d.exhaust_m3h for d in designs if d.room.use == "toilet" and "客用" in (d.room.name or ""))
        Q = sum(f[2] for f in fans) + q_toilet + q_pass
        n = max(1, math.ceil(Q / owner_std.SHOP_OA_M3H))
        avoid = [rt.source for k in ("EA", "V") for rt in R.routes.get(k, [])] + [f[:2] for f in fans]
        units = [k for k, v in R.sources.items() if "屋外機" in v]
        shops = [d.room for d in designs if d.room.use == "shop"]
        ok = lambda p: (any(r.poly.distance(p) < 600 for r in shops) and all(math.dist((p.x, p.y), a) >= rules.AIR_INTAKE_CLEAR for a in avoid)
                        and all(math.dist((p.x, p.y), a) >= rules.OUTDOOR_UNIT_CLEAR for a in units))
        best = None                       # 1つの外壁の面で、排気扇から離れて取れる所が最も長い面
        cs = list(plan.outline.simplify(300).exterior.coords)
        for a, b in zip(cs[:-1], cs[1:]):
            ln = LineString([a, b])
            cand = [ln.interpolate(s) for s in range(1000, int(ln.length) - 500, 500)]
            cand = [p for p in cand if ok(p)]
            if cand and (best is None or len(cand) > len(best)):
                best, (nx, ny) = cand, ((b[1] - a[1]) / ln.length, (a[0] - b[0]) / ln.length)
        if best:
            far = sorted(best, key=lambda p: -min(math.dist((p.x, p.y), f[:2]) for f in fans))
            sel = []
            for gap in (2500, 1500, 1000):
                sel = []
                for p in far:
                    if all(p.distance(o) >= gap for o in sel):
                        sel.append(p)
                    if len(sel) == n:
                        break
                if len(sel) == n:
                    break
            a = grille(Q / n, 1.25)
            c = Point(plan.outline.centroid)
            for p in sel:
                q = min((Point(p.x + sx * 700 * nx, p.y + sx * 700 * ny) for sx in (1, -1)), key=lambda k: k.distance(c))
                rid = min(shops, key=lambda r: r.poly.distance(p)).id
                t = Terminal("OA", q.x, q.y, rid, Q / n, "給気口")
                R.routes.setdefault("OA", []).append(Route("OA", (p.x, p.y), [t], [((p.x, p.y), (q.x, q.y), f"OA {a}x{a}")]))
            R.shop_oa_m3h = Q
            R.warnings.append(f"売場の排気扇から3m以上離れた外壁に、給気口 {len(sel)} か所（各 {Q / n:.0f} m3/h、{a}×{a}・フィルター付き・外部はウェザーカバー、FL+4,000以上）を並べました。"
                              f"量は、売場の排気扇 {sum(f[2] for f in fans):.0f}＋客用トイレ {q_toilet:.0f}＋パス {q_pass:.0f} の合計 {Q:.0f} m3/h です"
                              "（名古屋秋葉 機械-16: 2,810m3/h × 6か所）。")
            need = sum(d.vent_req_m3h for d in designs if d.room.use == "shop")
            if Q < need:
                R.warnings.append(f"売場の外気 {Q:.0f} m3/h は、1人毎時30m3 の指標による必要量 {need:.0f} m3/h に {need - Q:.0f} m3/h 足りません。"
                                  "図面の排気扇の能力で決まる量のため、換気扇と給気口を増やすか、指標を下げてよいかを設計者と確認してください"
                                  "（名古屋秋葉の設備図の給気は 16,860 m3/h で、令20条の2 の1人毎時20m3 に見合う量）。")
            if len(sel) < n:
                R.warnings.append(f"売場の給気口は {n} か所要りますが、排気口・屋外機から離して置ける所が {len(sel)} か所しかありません。給気ファンの併用を検討してください。")
    # ---- 作業室の天井内換気
    k = 0
    for d in designs:
        if d.room.use != "workroom":
            continue
        ln = ext.intersection(d.room.poly.buffer(900))
        if ln.is_empty or ln.length < 1500:
            continue
        g = max(getattr(ln, "geoms", [ln]), key=lambda s: s.length)
        busy = [rt.source for s in ("EA", "OA") for rt in R.routes.get(s, [])]
        cand = [g.interpolate(i / 20, normalized=True) for i in range(1, 20)]
        p = max(cand, key=lambda c: min([math.dist((c.x, c.y), b) for b in busy] or [1e9]))
        put(p, f"EA 作業室天井内 有圧換気扇 {owner_std.WORK_CEILING_EA}m3/h（温度で運転）")
        k += 1
    if k:
        R.warnings.append(f"作業室の天井内の熱を抜く有圧換気扇を {k} 台（{owner_std.WORK_CEILING_EA} m3/h・25℃で運転・24時間換気対応）、作業室の外壁に置きました"
                          "（TRIAL標準。台数と風量は店で違い、草津矢橋 1,000×4、郡山八山田 2,600×4、宮田 870×1、名古屋秋葉 480〜780×7）。")
    # ---- 売場のエアー搬送ファン
    shops = [d.room for d in designs if d.room.use == "shop" and d.room.area_m2 >= 300]
    A = sum(r.area_m2 for r in shops)
    if shops:
        n = max(2, round(A / owner_std.AIR_MOVER_AREA))
        works = [d.room.poly for d in designs if d.room.use == "workroom"]
        s0 = min(shops, key=lambda r: min([r.poly.distance(w) for w in works] or [0]))
        lines = [s0.poly.exterior.intersection(w.buffer(800)) for w in works]
        ys = [p for ln in lines if not ln.is_empty for g in getattr(ln, "geoms", [ln]) if g.length > 500 for p in (g.interpolate(0.5, normalized=True),)]
        c = s0.poly.centroid
        base = ys or [s0.poly.exterior.interpolate(i / 8, normalized=True) for i in range(8)]
        x0, x1 = min(p.x for p in base), max(p.x for p in base)
        y0, y1 = min(p.y for p in base), max(p.y for p in base)
        for i in range(n):
            f = (i + 0.5) / n
            x, y = x0 + (x1 - x0) * f, y0 + (y1 - y0) * f
            L = max(math.dist((x, y), (c.x, c.y)), 1.0)
            put(Point(x + (c.x - x) / L * 2500, y + (c.y - y) / L * 2500), f"エアー搬送ファン {owner_std.AIR_MOVER_M3H}m3/h")
        R.warnings.append(f"売場にエアー搬送ファン（{owner_std.AIR_MOVER_M3H} m3/h）を {n} 台置きました（TRIAL標準。空気を混ぜるだけで換気量には数えません。位置は現場で調整）。")
