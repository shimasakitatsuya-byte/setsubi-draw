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
from shapely.ops import nearest_points, unary_union

from . import modes, owner_std, rules
from .model import Route, Terminal

# 「1250x1150xH600」のほか、「W1900xD750xH700」のように幅・奥行の記号が付く書き方もある（御所 A-12）
_DIM = re.compile(r"(\d{3,5})\s*[x×X]\s*D?\s*(\d{3,5})(?:\s*[x×X]\s*H?\s*(\d{3,4}))?")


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
        out.setdefault(r, []).append({"room": r, "w": a, "d": b, "typo": typo, "x": hx, "y": hy})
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


def hood_fan(used, size, hoods, wall=None, room=None):
    """平面詳細図にフードの寸法があるのに、意匠図に換気扇の印がない1つ分のファンを作る。
    フードの位置は、同じ詳細図のほかのフードとの位置の差から出す（詳細図と平面図は原点だけが違い、縮尺と向きは同じ）。
    詳細図の文字は引出し線の先にあり、フードから 2m ほどずれることがあるので、室 room の外に出たら、フードが壁に付いて収まる所へ戻す。
    吐出口は、いちばん近いフードの吐出口から外壁 wall に沿って HOOD_OUTLET_PITCH ずつずらした空いた所に置く。"""
    key = lambda a, b: (min(a, b), max(a, b))
    want = next(h for h in hoods if key(h["w"], h["d"]) == size)
    shifts = []
    for v in used:
        hs, at = v["hood"], v.get("at")
        if not at:
            continue
        hs, at = (hs if isinstance(hs[0], (list, tuple)) else [hs]), (at if isinstance(at[0], (list, tuple)) else [at])
        for wd, p in zip(hs, at) if len(hs) == len(at) else ():
            h = next((h for h in hoods if key(h["w"], h["d"]) == key(*wd)), None)
            if h and h.get("x") is not None:
                shifts.append((p[0] - h["x"], p[1] - h["y"]))
    at = None
    if shifts and want.get("x") is not None:
        mid = lambda q: sorted(q)[len(q) // 2]
        at = [[want["x"] + mid([d[0] for d in shifts]), want["y"] + mid([d[1] for d in shifts])]]
    if at and room is not None:
        inner = room.buffer(-min(size) / 2)
        if not inner.is_empty and not inner.contains(Point(at[0])):
            q = nearest_points(inner, Point(at[0]))[0]
            at = [[q.x, q.y]]
    base = min(used, key=lambda v: math.dist((v["x"], v["y"]), at[0])) if at else used[0]
    x, y = base["x"], base["y"]
    if wall is not None:
        s0, busy = wall.project(Point(x, y)), [(v["x"], v["y"]) for v in used]
        x, y = next(((q.x, q.y) for k in range(1, 40) for s in (k, -k)
                     for q in [wall.interpolate((s0 + s * owner_std.HOOD_OUTLET_PITCH) % wall.length)]
                     if all(math.dist((q.x, q.y), u) > owner_std.HOOD_OUTLET_PITCH - 50 for u in busy)), (x, y))
    return dict({"room": base["room"], "x": x, "y": y, "m3h": 0, "hood": list(size), "label": f"フード {size[0]:.0f}×{size[1]:.0f}（意匠図に換気扇の印なし）"},
                **({"at": at} if at else {}))


def split_hoods(vu, wall=None):
    """1台のファンにまとめて書かれた複数のフードを、1つずつ別のファンと別のダクトに分ける（TRIAL標準。天理嘉幡・関片倉の機器表 FEK-1〜5、
    東水巻の換気図とも、スチコンと焼物器は別系統）。2つ目からの吐出口は、外壁 wall に沿って HOOD_OUTLET_PITCH ずつずらす。"""
    out, used = [], [(v["x"], v["y"]) for v in vu]
    for v in vu:
        hs, at = v.get("hood") or [], v.get("at") or []
        if v.get("wall") or not (hs and isinstance(hs[0], (list, tuple))) or len(hs) < 2 or len(at) != len(hs) or not isinstance(at[0], (list, tuple)):
            out.append(v)
            continue
        head, _, tail = v["label"].partition(" ")
        names = tail.split("・")
        for i, (h, a) in enumerate(zip(hs, at)):
            x, y = v["x"], v["y"]
            if i and wall is not None:
                s0 = wall.project(Point(x, y))
                x, y = next(((q.x, q.y) for k in range(1, 40) for s in (k, -k)
                             for q in [wall.interpolate((s0 + s * owner_std.HOOD_OUTLET_PITCH) % wall.length)]
                             if all(math.dist((q.x, q.y), u) > owner_std.HOOD_OUTLET_PITCH - 50 for u in used)), (x, y))
                used.append((x, y))
            out.append(dict(v, x=x, y=y, hood=list(h), at=[list(a)], m3h=0,
                            label=f"{head} {names[i]}" if len(names) == len(hs) else f"{v['label']}-{i + 1}"))
    return out


def unit_m3h(v):
    """図面の換気扇1台の風量。フード寸法があれば面速から、カタログの開放風量なら静圧のかかった風量に直す。"""
    if v.get("hood"):
        hs = v["hood"] if isinstance(v["hood"][0], (list, tuple)) else [v["hood"]]
        return float(sum(hood_m3h(w, d) for w, d in hs))
    if v.get("open_air"):
        k = owner_std.OPEN_AIR_WALL if v.get("wall") else owner_std.OPEN_AIR_CEILING
        return float(round((v.get("m3h") or 0) * k / 10) * 10)
    return float(v.get("m3h") or 0)


def blank_shop_m3h(area_m2, small=0, assumed=False):
    """風量が図になく、m3h が 0 か未記入（None）の、TRIAL の売場の有圧換気扇1台の風量 [m3/h]。area_m2 は売場の合計。
    設計側で足した換気扇（assumed）は機器表の最大の値、意匠図に印のある換気扇は1人毎時20m3 の量から決める。"""
    if assumed:
        return float(owner_std.SHOP_EA_SMALL_M3H if small else owner_std.SHOP_EA_MAX_M3H)
    return float(owner_std.small_shop_fans(area_m2)[1] if small else modes.shop_fan_m3h(area_m2))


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


def _supply_fans(R, plan, designs, fans):
    """売場の給気ファン（建物条件 supply_fans）を R に加え、必要量と比べる。"""
    from . import sizing
    ids = {r.name: r.id for r in plan.rooms}
    for f in fans:
        if f["room"] not in ids:
            raise ValueError(f"supply_fans の室名 {f['room']} が図にありません")
        t = Terminal("OA", f["to"][0], f["to"][1], ids[f["room"]], f["m3h"], f.get("label", "FS") + " 給気ファン")
        pts = [(f["x"], f["y"])] + [tuple(p) for p in f.get("via", [])] + [tuple(f["to"])]
        lab = "OA " + sizing.duct_size(f["m3h"], True)
        R.routes.setdefault("OA", []).append(Route("OA", pts[0], [t], [(a, b, lab) for a, b in zip(pts[:-1], pts[1:])]))
    Q = sum(f["m3h"] for f in fans)
    R.shop_oa_m3h = Q
    by = {}
    for f in fans:
        by.setdefault(f["room"], []).append(f["m3h"])
    R.warnings.append(f"売場に給気ファン {len(fans)} 台（計 {Q:.0f} m3/h）を設けました: "
                      + "・".join(f"{k} {len(v)}台 {sum(v):.0f}" for k, v in by.items())
                      + "。取入口はフィルター・ウェザーカバー・防虫網付きとし、火災信号で止めます。CO2 濃度で台数や風量を絞れるようにすると、冷暖房の無駄が減ります。")
    for d in designs:
        if d.room.use == "shop" and sum(by.get(d.room.name, [0])) < d.vent_req_m3h - 1:
            R.warnings.append(f"[{d.room.name}] 給気ファン {sum(by.get(d.room.name, [0])):.0f} m3/h は必要な外気 {d.vent_req_m3h:.0f} m3/h より少ない。")
        if d.room.use == "shop":
            d.warnings = [w for w in d.warnings if not w.startswith("売場には換気扇・ダクトを設けません")]
            if not d.exhaust_m3h:
                d.exhaust_basis = f"給気ファン {sum(by.get(d.room.name, [0])):.0f} m3/h を入れ、隣の売場の排気扇とバックヤードのパスへ流す"


def front_test(plan):
    """客用出入口（風除室・ポーチ）のある正面の外壁にある点か、を返す関数。出入口から 8m 以内の外壁の辺と、同じ直線上（ずれ 1.5m 以内）の辺を正面とみる。"""
    ents = [r.poly.representative_point() for r in plan.rooms if re.search(r"風除室|ポーチ|エントランス|客用出入口", r.name or "")]
    cs = list(plan.outline.exterior.coords)
    segs = [LineString([a, b]) for a, b in zip(cs[:-1], cs[1:]) if a != b]
    fr = [g for g in segs if any(g.distance(e) < 8000 for e in ents)]

    def on_line(g):
        (x1, y1), (x2, y2) = g.coords
        for f in fr:
            (a1, b1), (a2, b2) = f.coords
            L = math.hypot(a2 - a1, b2 - b1) or 1.0
            if abs((x2 - x1) * (b2 - b1) - (y2 - y1) * (a2 - a1)) / L < 0.05 * max(1.0, g.length) and abs((a2 - a1) * (b1 - y1) - (b2 - b1) * (a1 - x1)) / L < 1500:
                return True
        return False
    bad = [g for g in segs if on_line(g)]
    ok = [g for g in segs if g.length > 2000 and not on_line(g)]

    def test(p):
        return any(g.distance(p) < 700 for g in bad) and not any(g.distance(p) < 1 for g in ok)
    test.side = ok
    return test


def _along_side(plan, shops, n, fans, inset=2500):
    """小型店のエアー搬送ファン: 排気扇のない側の長い外壁に沿って、売場の全長に等間隔で並べる（今宿 機械-10: 西の壁沿いに3台）。"""
    cs = list(plan.outline.simplify(300).exterior.coords)
    best = None
    for a, b in zip(cs[:-1], cs[1:]):
        ln = LineString([a, b])
        if ln.length < 6000 or any(ln.distance(Point(f[:2])) < 1500 for f in fans):
            continue
        ux, uy = (b[1] - a[1]) / ln.length * inset, (a[0] - b[0]) / ln.length * inset
        pts = [Point(p.x + s * ux, p.y + s * uy) for d in range(500, int(ln.length), 500) for p in [ln.interpolate(d)] for s in (1, -1)]
        pts = [p for p in pts if any(r.poly.contains(p) for r in shops)]
        if len(pts) >= 2 * n and (best is None or len(pts) > len(best)):
            best = pts
    return [(p.x, p.y) for p in (best[int((i + 0.5) / n * len(best))] for i in range(n))] if best else []


def fill_shop_exhaust(plan, designs, terms, opt, warnings, store_in=0.0):
    """法令順守版: 売場の外気が1人毎時30m3 の指標に足りなければ、売場の壁の有圧換気扇を足す（外気は、排気した分だけ給気口から入る）。
    天井内の換気扇は暑い時だけ動くので数えない。倉庫の給気口から入る分（store_in）は、作業室へ回るので売場の外気に数えない。"""
    shops = [d for d in designs if d.room.use == "shop"]
    old = [(d, v) for d in shops for v in getattr(d, "vent_units", None) or [] if v.get("wall")]
    need = sum(d.vent_req_m3h for d in shops)
    short = need - (sum(d.exhaust_m3h for d in designs) - sum(t.load for t in terms["OA"]) - store_in)
    if short <= 1:
        return
    if not old:
        warnings.append(f"法令順守版: 売場の外気が {short:.0f} m3/h 足りませんが、売場の壁の換気扇の位置が図面にないため足していません。建物条件 vent_units か supply_fans に入れてください。")
        return
    q = max(v["m3h"] for _, v in old)
    ext = plan.outline.exterior
    d0, v0 = old[-1]
    used = [Point(v["x"], v["y"]) for _, v in old]
    s0, n = ext.project(used[-1]), math.ceil(short / q)
    ux = [p for k in range(6, 200) for p in (ext.interpolate((s0 + k * 500) % ext.length), ext.interpolate((s0 - k * 500) % ext.length))]
    add = []
    for p in ux:
        if len(add) == n:
            break
        d = next((d for d in shops if d.room.poly.distance(p) < 1500), None)
        if d and all(p.distance(o) >= 3000 for o in used + add):
            add.append(p)
            d.vent_units = list(getattr(d, "vent_units", None) or []) + [
                {"room": d.room.name, "x": p.x, "y": p.y, "m3h": q, "label": "有圧換気扇（法令順守版で追加）", "wall": True, "assumed": True}]
            d.exhaust_m3h += q
            d.exhaust_basis += f"・有圧換気扇 {q:.0f} m3/h を追加（1人毎時30m3 の指標）"
    warnings.append(f"法令順守版: 図面の換気では売場の外気が1人毎時30m3 の指標（{need:.0f} m3/h）に {short:.0f} m3/h 足りないため、有圧換気扇 {q:.0f} m3/h を {len(add)} 台足しました。")


# 温暖地の大きい店の、売場の有圧換気扇と給気口の並び。倉庫のある面の角からの距離 [m]。
#   売場の端の壁: 排気扇4台（富田林 2.2・7.5・13.9・21.4、天理嘉幡 3.9・11.3・16.9・20.7）、続けて給気口5か所（天理嘉幡 26.3〜43.1）
#   倉庫と同じ面の壁: 排気扇2台（富田林 2.4・19.4、天理嘉幡 3.9・11.4）
WARM_END_FANS = (3.5, 9.5, 15.5, 21.0)
WARM_SIDE_FANS = (3.5, 11.5)
WARM_INLETS = (27.0, 31.0, 35.0, 39.0, 43.0)
WARM_INLET_GAP = 8.0
#   倉庫が裏の壁の真ん中より先まで広がる店は、給気口が端の壁の正面側に寄る。正面側の角からの距離 [m]
#   （富田林 2.9〜17.1、桂川土居 約3〜17、橿原豊田 約2〜19、日南平野 5.6〜20.4。間隔は 3.55〜4.1m）
FRONT_INLETS = (4.0, 7.6, 11.2, 14.8, 18.4)
SIDE_SHOP_MIN = 14000.0          # 倉庫と同じ面の壁とみるのに要る、売場に面した長さ [mm]（排気扇2台を置ける長さ）
STORE_INLET_PITCH = 2700.0
STORE_INLET_START = 1100.0
STORE_INLET_SIDE = 1500.0        # キュービクル・受水槽から離す距離 [mm]
OUT_UNIT_HALF = 2500.0           # キュービクル・受水槽の大きさの半分の見込み [mm]


def _walls(plan):
    cs = list(plan.outline.simplify(300).exterior.coords)
    return [LineString([a, b]) for a, b in zip(cs[:-1], cs[1:]) if math.dist(a, b) > 6000]


def _same_line(g, h, tol=1500):
    """2つの外壁が、ほぼ同じ直線の上にあるか。"""
    (a, b), (c, d) = g.coords, h.coords
    L = g.length
    off = lambda p: abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) / L
    return off(c) < tol and off(d) < tol


def _shop_end(plan, alone=False):
    """売場の端の壁（作業室から最も遠い外壁）と、倉庫のある面の壁、その角。取れなければ None。
    alone=True なら、倉庫のある面に売場の外壁がない店（月寒）でも、端の壁と角だけ返す（2番目は None）。"""
    shops, works = [r for r in plan.rooms if r.use == "shop"], [r for r in plan.rooms if r.use == "workroom"]
    st = max((r for r in plan.rooms if r.use == "storage"), key=lambda r: r.area_m2, default=None)
    if not shops or not works or st is None:
        return None
    W = unary_union([w.poly for w in works]).centroid
    front = front_test(plan)
    own = [g for g in _walls(plan) if any(g.interpolate(0.5, normalized=True).distance(r.poly) < 600 for r in shops)
           and not front(g.interpolate(0.5, normalized=True))]
    if not own:
        return None
    end = max(own, key=lambda g: g.interpolate(0.5, normalized=True).distance(W))
    corner = Point(min(end.coords, key=lambda p: Point(p).distance(st.poly)))
    side = [g for g in own if g is not end and g.distance(corner) < 600]
    if not side:
        # 倉庫が同じ面の壁の真ん中まで広がる店（日南平野: 裏の壁 86m のうち売場は角から 37m）は、壁の中ほどが倉庫になる。角から売場が続く長さで見る
        shop = unary_union([r.poly for r in shops]).buffer(600)
        side = [g for g in _walls(plan) if not g.equals(end) and g.distance(corner) < 600 and not front(g.interpolate(0.5, normalized=True))
                and g.intersection(shop).length >= SIDE_SHOP_MIN]
    return (end, side[0] if side else None, corner, st) if side or alone else None


def _toward(corner, g):
    """壁 g の両端を、角に近い方から並べる。"""
    a, b = g.coords
    return (b, a) if Point(a).distance(corner) > Point(b).distance(corner) else (a, b)


def _from(corner, g, m):
    """角から壁 g に沿って m [m] の点。"""
    a, b = _toward(corner, g)
    k = m * 1000 / g.length
    return a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k


def _more_end_fans(corner, end, marked, n):
    """意匠図の印が6台に足りない店で、足す排気扇の位置。端の壁の印の続き（倉庫の角と反対側）に、印と同じくらいの間隔で置く。
    日向日知屋: 端の壁の印は角から 3.8・10.6・18.1m、設備図は続けて 25.5m にもう1台。"""
    at = lambda v: LineString(_toward(corner, end)).project(Point(v["x"], v["y"])) / 1000
    ms = sorted(at(v) for v in marked if end.distance(Point(v["x"], v["y"])) < 1500)
    gap = min(max((ms[-1] - ms[0]) / (len(ms) - 1), 5.5), 7.5) if len(ms) > 1 else 6.0
    pos = [(ms[-1] if ms else WARM_END_FANS[0] - gap) + gap * (i + 1) for i in range(n)]
    return [_from(corner, end, m) for m in pos if m <= end.length / 1000 - 1.0]


def _end_inlets(corner, end, fans, boxes, front=False):
    """売場の端の壁の、排気扇の続きに並べる給気口5か所。過去の店の並び（WARM_INLETS）が排気扇から3m以上取れないとき、または
    shop_inlet_avoid の範囲に入るときは、別の壁へ移さず、同じ壁の空いた所へずらす（日向日知屋: 角から 41.8〜58.0m、間に屋外機5台をはさむ）。
    front=True なら、正面側の角から FRONT_INLETS の並びを先に試す。"""
    shut = lambda p: any(min(b[0], b[2]) <= p[0] <= max(b[0], b[2]) and min(b[1], b[3]) <= p[1] <= max(b[1], b[3]) for b in boxes)
    ok = lambda p: all(math.dist(p, f) >= rules.AIR_INTAKE_CLEAR for f in fans) and not shut(p)
    if front:
        inl = [_from(corner, end, end.length / 1000 - m) for m in reversed(FRONT_INLETS)]
        if all(ok(p) for p in inl):
            return inl
    inl = [_from(corner, end, m) for m in WARM_INLETS]
    if all(ok(p) for p in inl):
        return inl
    # 排気扇が端の壁の奥まで並ぶ店は、最後の排気扇から離して始める（下関長府: 排気扇 26.1m → 給気口 35.1〜50.6m）
    last = max((LineString(_toward(corner, end)).project(Point(f)) / 1000 for f in fans if end.distance(Point(f)) < 1500), default=0.0)
    first = max(WARM_INLETS[0], last + WARM_INLET_GAP) if last >= 24.0 else WARM_INLETS[0]
    free = [m / 2 for m in range(int(first * 2), int(end.length / 500) - 1) if ok(_from(corner, end, m / 2))]
    for gap in (WARM_INLETS[1] - WARM_INLETS[0], 3.0, 2.0):
        sel = []
        for m in free:
            if not sel or m - sel[-1] >= gap:
                sel.append(m)
        if len(sel) >= len(WARM_INLETS):
            return [_from(corner, end, m) for m in sel[:len(WARM_INLETS)]]
    return None


AC_HOT_GAP = 1500      # 端の壁しか売場に面しない店で、給気口を屋外機の芯から離す寸法 [mm] ★


def warm_layout(plan, cond, opt, mode):
    """温暖地の大きい店で、意匠図に売場の換気扇の印がないとき、過去の2店（富田林・天理嘉幡）と同じ並びで排気扇を置く。
    落としどころ版では、倉庫の外壁の給気口も自動で付ける。戻り値は警告の一覧。
    意匠図が2019年までの寒冷地の店（滝沢・十和田東）も、給気口は排気扇と同じ端の壁に並ぶ。排気扇を2台にまとめる店は trim_shop_exhaust が減らす。"""
    plan.warm_inlets = [tuple(p[:2]) for p in getattr(cond, "shop_inlets", None) or []] or None
    if not mode or not (opt.warm or opt.cold_early) or not opt.ventilation or getattr(cond, "supply_fans", None):
        return []
    out = []
    shops = [r for r in plan.rooms if r.use == "shop"]
    q = modes.warm_shop_air(sum(r.area_m2 for r in shops))
    names = {r.name for r in shops}
    marked = [v for v in opt.vent_units if v.get("wall") and v["room"] in names]
    plan.desiccant = mode == modes.PRACTICE and _has_desiccant(plan, cond, marked)
    if plan.desiccant:
        if cond.store_inlets:
            out.append("デシカント空調のある店ですが、建物条件 store_inlets に倉庫の給気口があるので、そのとおりに置きます。竣工で中止になった例があります（須恵旅石）。")
        opt.store_inlets, opt.store_transfer, plan.store_auto = bool(cond.store_inlets), False, False
        return out + ["落としどころ版: 外気を取り入れるデシカント空調があるため、売場の給気口は1か所とし、倉庫の給気口・作業室の天井内の換気扇・売場から倉庫への送風機は置きませんでした"
                      "（須恵旅石の竣工図。途中の図では給気口5・倉庫4・天井内3だったが、竣工で中止になった。1店だけの根拠なので、換気の機器表で確かめてください）。"]
    e = _shop_end(plan) if q else None
    only_end = opt.warm and q and not e and _shop_end(plan, alone=True)      # 裏の壁が全部倉庫と事務室の店（養父）: 端の壁だけが売場に面する
    if e and e[0].length >= 45000 and e[1].length >= 14000:
        end, side, corner, _ = e
        if not marked:
            for p in [_from(corner, end, m) for m in WARM_END_FANS] + [_from(corner, side, m) for m in WARM_SIDE_FANS]:
                r = min(shops, key=lambda r_: r_.poly.distance(Point(p)))
                opt.vent_units = list(opt.vent_units) + [{"room": r.name, "x": p[0], "y": p[1], "m3h": q, "label": "有圧換気扇（位置・台数は仮定）",
                                                          "wall": True, "design_model": True, "unmarked": True}]
            out.append(f"意匠図に売場の換気扇の印がないため、作業室と反対の端の壁に4台、倉庫と同じ面の壁に2台を仮に置きました（各 {q} m3/h。富田林・天理嘉幡の2店と同じ並び）。"
                       "位置は立面図の看板・ガラリと合わせて確かめてください。")
        elif mode == modes.PRACTICE and (opt.warm or opt.cold_six) and modes.SHOP_FANS < len(marked) < modes.WARM_FANS and all(v.get("design_model") for v in marked):
            add = _more_end_fans(corner, end, marked, modes.WARM_FANS - len(marked))
            for p in add:
                r = min(shops, key=lambda r_: r_.poly.distance(Point(p)))
                opt.vent_units = list(opt.vent_units) + [dict(marked[0], room=r.name, x=p[0], y=p[1], m3h=q, label="有圧換気扇（印のない分。位置は仮定）", added=True)]
            if add:
                out.append(f"落としどころ版: 意匠図の売場の換気扇の印は {len(marked)} 台ですが、過去の温暖地の大きい店の設備図は6台なので（富田林・日向日知屋とも、意匠図5台→設備図6台）、"
                           f"売場の端の壁に {len(add)} 台足しました（位置は仮定）。")
        fans = [(v["x"], v["y"]) for v in opt.vent_units if v.get("wall") and v["room"] in names]
        if not plan.warm_inlets:
            past_mid = all(side.interpolate(0.5, normalized=True).distance(r.poly) >= 600 for r in shops)      # 裏の壁の真ん中が倉庫
            plan.warm_inlets = _end_inlets(corner, end, fans, getattr(cond, "shop_inlet_avoid", None) or [], front=past_mid)
    elif only_end and only_end[0].length >= 45000:
        end, _, corner, _ = only_end
        if not marked:
            for p in _more_end_fans(corner, end, [], modes.WARM_FANS):
                r = min(shops, key=lambda r_: r_.poly.distance(Point(p)))
                opt.vent_units = list(opt.vent_units) + [{"room": r.name, "x": p[0], "y": p[1], "m3h": q, "label": "有圧換気扇（位置・台数は仮定）",
                                                          "wall": True, "design_model": True, "unmarked": True}]
            out.append(f"意匠図に売場の換気扇の印がなく、裏の壁に売場の外壁もないため、作業室と反対の端の壁に {modes.WARM_FANS} 台を仮に置きました（各 {q} m3/h。養父の設備図と同じ並び。1店だけの根拠）。")
        fans = [(v["x"], v["y"]) for v in opt.vent_units if v.get("wall") and v["room"] in names]
        if not plan.warm_inlets:      # 屋外機の熱い風を吸わないよう、屋外機の前も避ける
            hot = [(x - AC_HOT_GAP, y - AC_HOT_GAP, x + AC_HOT_GAP, y + AC_HOT_GAP) for x, y in getattr(plan, "ground_units", None) or []]
            plan.warm_inlets = _end_inlets(corner, end, fans, (getattr(cond, "shop_inlet_avoid", None) or []) + hot, front=True)
    elif q and not marked:
        out.append("意匠図に売場の換気扇の印がなく、売場の端の壁の形が過去の店と違うため、仮の位置を決められません。建物条件 vent_units に入れてください。")
    # 寒冷地の店は、倉庫の専用の給気口を設けない（滝沢・花巻・おいらせ・苫小牧錦岡）
    opt.store_inlets = bool(cond.store_inlets) or (opt.warm and cond.store_inlets is None and mode == modes.PRACTICE and bool(_store_spots(plan, cond)))
    plan.store_auto = opt.store_inlets and not cond.store_inlets
    return out


# 小型店の売場の端の壁（作業室の反対側）の並び。倉庫のある面の角からの距離 [m]（月寒 機械-14: 排気扇 6.4・10.2・14.3、給気口 22.4〜42.6 を約4.05m おき）
SMALL_FAN_START, SMALL_PITCH = 6.3, 4.05


def small_layout(plan, cond, opt, mode):
    """小型店で、意匠図に売場の換気扇の印がないとき、月寒の設備図と同じ並びで排気扇を置く。仮定で入れた排気口が正面の外壁にあれば、作業室側の外壁へ移す。
    戻り値は警告の一覧。"""
    if not opt.small or not mode or not opt.ventilation or getattr(cond, "supply_fans", None):
        return []
    out, shops = [], [r for r in plan.rooms if r.use == "shop"]
    names = {r.name for r in shops}
    e = _shop_end(plan, alone=True)
    A = sum(r.area_m2 for r in shops)
    if A and not any(v.get("wall") and v["room"] in names for v in opt.vent_units):
        n, q = owner_std.small_shop_fans(A)
        if e and e[0].length / 1000 >= SMALL_FAN_START + SMALL_PITCH * n + WARM_INLET_GAP:
            for i in range(n):
                p = _from(e[2], e[0], SMALL_FAN_START + SMALL_PITCH * i)
                r = min(shops, key=lambda r_: r_.poly.distance(Point(p)))
                opt.vent_units = list(opt.vent_units) + [{"room": r.name, "x": p[0], "y": p[1], "m3h": q, "label": "有圧換気扇（位置・台数は仮定）",
                                                          "wall": True, "unmarked": True}]
            if getattr(cond, "store_transfer", None) is None:
                opt.store_transfer = False
            out.append(f"意匠図に売場の換気扇の印がないため、作業室と反対の端の壁に {n} 台（各 {q} m3/h）を仮に置きました（小型店。今宿 3,000×2、月寒 2,710×3 の設備図と合う決め方: 売場の1人毎時20m3 の量を、1台 3,000m3/h までで割る）。"
                       "この壁が隣地境界線に近ければ、延焼のおそれのある部分の防火ダンパーの要否も確かめてください。")
        else:
            out.append("意匠図に売場の換気扇の印がなく、売場の端の壁の形が過去の小型店と違うため、仮の位置を決められません。建物条件 vent_units に入れてください。")
    if e and not plan.warm_inlets and mode == modes.PRACTICE:
        at = LineString(_toward(e[2], e[0]))
        last = max((at.project(Point(v["x"], v["y"])) / 1000 for v in opt.vent_units if v.get("wall") and v["room"] in names and e[0].distance(Point(v["x"], v["y"])) < 1500), default=0.0)
        if last:
            plan.small_inlets = [_from(e[2], e[0], last + WARM_INLET_GAP + SMALL_PITCH * i) for i in range(12) if last + WARM_INLET_GAP + SMALL_PITCH * i <= at.length / 1000 - 1.0]
    # 仮定で入れた排気口（図面に印がないもの）は、客の来る正面の外壁に出さない
    front, works = front_test(plan), [r.poly for r in plan.rooms if r.use == "workroom"]
    side = [g for s in front.side for g in getattr(s, "geoms", [s]) if works and g.distance(unary_union(works)) < 5000]
    move = [v for v in opt.vent_units if v.get("assumed") and not v.get("wall") and front(Point(v["x"], v["y"]))]
    # 客用便所から作業室側の外壁までの道に、フードのある惣菜作業室があれば、便所は正面のままにする（札幌屯田 機械-13。大きい店12店の客用便所もすべて正面）。
    #   今宿・月寒の道には惣菜作業室がない。休憩室・事務室・喫煙室は、これまでどおり作業室側へ出す
    hoods = [r.poly for r in plan.rooms if r.use == "workroom" and "惣菜" in (r.name or "")]
    if side and move and hoods:
        def crosses(v):
            p = Point(v["at"]) if v.get("at") and not isinstance(v["at"][0], (list, tuple)) else Point(v["x"], v["y"])
            g = min(side, key=lambda k: k.distance(p))
            return LineString([p, g.interpolate(g.project(p))]).intersects(unary_union(hoods))
        wc = [v for v in move if any(k in (v["room"] or "") for k in ("トイレ", "便所", "便房"))]
        if wc and any(crosses(v) for v in wc):          # 並んだ便所は、同じ向きにそろえる
            move = [v for v in move if v not in wc]
            out.append("・".join(dict.fromkeys(v["room"] for v in wc)) + " の排気口は正面の外壁としました（作業室側へ出すと、フードのダクトが通る惣菜作業室を横切るため。札幌屯田の設備図と同じ。"
                       "FL+4,000以上とし、客の出入口・給気口から離してください）。")
    if side and move:
        used = [Point(v["x"], v["y"]) for v in opt.vent_units if v not in move]
        new = {}
        for v in move:
            to = Point(v["at"]) if v.get("at") and not isinstance(v["at"][0], (list, tuple)) else Point(v["x"], v["y"])
            g = min(side, key=lambda k: k.distance(to))
            s0 = g.project(to)
            spots = [g.interpolate(s) for k in range(200) for s in (s0 + k * 100, s0 - k * 100) if 300 <= s <= g.length - 300]
            p = next((p for p in spots if all(p.distance(o) >= owner_std.VENT_OUTLET_PITCH for o in used)), None)
            if p is not None:
                used.append(p)
                new[id(v)] = dict(v, x=p.x, y=p.y)
        opt.vent_units = [new.get(id(v), v) for v in opt.vent_units]
        out.append("・".join(dict.fromkeys(v["room"] for v in move)) + " の排気口は、正面ではなく作業室側の外壁へ出しました（小型店の今宿・月寒の換気図と同じ。月寒は約25mのダクト。換気扇の静圧が足りるか確かめてください）。")
    return out


def _has_desiccant(plan, cond, marked):
    """外気を取り入れるデシカント空調があり、売場の換気をそれに任せている店か（売場の有圧換気扇の印が1台以下）。"""
    given = getattr(cond, "desiccant", None)
    if given is not None:
        return given
    texts = [t.text for t in list(getattr(plan, "texts", [])) + list(getattr(plan, "other_texts", []))]
    return len(marked) == 1 and any("デシカント" in unicodedata.normalize("NFKC", t) for t in texts)


def _store_spots(plan, cond, avoid=()):
    """倉庫の外壁の給気口（ふつう4か所、店の時期と延べ面積で3か所）の仮の位置。売場と同じ面の壁を優先し、発電機と排気口（avoid）から離す。"""
    st = max((r for r in plan.rooms if r.use == "storage"), key=lambda r: r.area_m2, default=None)
    if st is None or st.area_m2 < 100:
        return []
    n = owner_std.store_inlet_n(getattr(cond, "total_area", 0), getattr(cond, "design_date", ""), modes.STORE_INLET_N)
    ext, need = plan.outline.exterior, STORE_INLET_START * 2 + STORE_INLET_PITCH * (n - 1)
    shops = [r for r in plan.rooms if r.use == "shop"]
    W = _walls(plan)
    shop_w = [g for g in W if any(g.buffer(600).intersection(r.poly).area > 3e6 for r in shops)]
    cand = []
    for g in W:
        ln = g.intersection(st.poly.buffer(600))
        ln = max(getattr(ln, "geoms", [ln]), key=lambda k: k.length) if not ln.is_empty else ln
        if ln.length >= need:
            cand.append((any(_same_line(g, h) for h in shop_w), ln.length, ln))
    if not cand:
        return []
    _, _, ln = max(cand, key=lambda c: c[:2])
    S = unary_union([r.poly for r in shops]).centroid
    a, b = ln.coords[0], ln.coords[-1]
    if Point(a).distance(S) < Point(b).distance(S):        # 売場から遠い端から並べる
        a, b = b, a
    el = [(Point(p[0], p[1]), p[2] if len(p) > 2 else "") for p in getattr(cond, "elec_points", None) or []]
    gen = [p for p, n in el if "発電機" in n]
    # 壁に余裕があれば、キュービクル・受水槽の前も避ける（橿原豊田: 北の壁の、機器のない所に4か所）。余裕がなければ今までどおり。
    #   冷凍機の置場の前は避けない（桂川土居の設備図は置場の前に並ぶ）
    big = [p.buffer(OUT_UNIT_HALF) for p, n in el if "キュービクル" in n]
    big += [Point(t.x, t.y).buffer(OUT_UNIT_HALF) for t in list(getattr(plan, "texts", [])) + list(getattr(plan, "other_texts", []))
            if "受水槽" in t.text and not plan.outline.contains(Point(t.x, t.y))]
    open_ = lambda r: all(g.distance(Point(p)) >= STORE_INLET_SIDE for g in big for p in r)
    at = lambda s: (a[0] + (b[0] - a[0]) * s / ln.length, a[1] + (b[1] - a[1]) * s / ln.length)
    rows = [[at(s + i * STORE_INLET_PITCH) for i in range(n)] for s in range(int(STORE_INLET_START), int(ln.length - need + STORE_INLET_START) + 1, 500)]
    clear = lambda r: all(g.distance(Point(p)) >= rules.AIR_INTAKE_CLEAR for g in gen for p in r)
    away = lambda r: clear(r) and all(math.dist(p, a) >= rules.AIR_INTAKE_CLEAR for a in avoid for p in r)
    return next((r for r in rows if away(r) and open_(r)), next((r for r in rows if away(r)), next((r for r in rows if clear(r)), rows[0])))


def store_inlet_list(plan, designs, cond):
    """倉庫の給気口 [[x, y, 風量], ...]。自動のときの風量は、売場側（排気扇・客用トイレ・便房）を除く排気と天井内の換気扇の合計を給気口の数で割った値
    （富田林 機械-13「OA（FE-5〜17,FEK-4用）」・天理嘉幡で機器表と合う）。"""
    if not getattr(plan, "store_auto", False):
        return list(cond.store_inlets or [])
    q = sum(d.exhaust_m3h for d in designs if d.room.use != "shop" and not re.search("客用|便房|福祉", d.room.name or ""))
    q += math.prod(owner_std.work_ceiling(cond, plan.rooms, True))
    spots = _store_spots(plan, cond)
    unit = math.ceil(q / max(len(spots), 1) / 10) * 10
    return [[x, y, unit] for x, y in spots]


def _shop_wc(designs):
    """売場の側から排気する客用トイレ・便房の排気の合計 [m3/h]。"""
    return sum(d.exhaust_m3h for d in designs if d.room.use == "toilet" and re.search("客用|便房|福祉", d.room.name or ""))


def trim_shop_exhaust(plan, designs, warnings, small=False, cold=False, store_in=0.0, early=False, dated=False, cond=None):
    """落としどころ版: 意匠図の売場の有圧換気扇の印が3か所以上あっても、寒冷地と小型店の設備図では2台になる（おいらせ・苫小牧錦岡とも 6か所→2台）。
    温暖地の大きい店は減らない（名古屋秋葉 6台。印が5台の富田林・日向日知屋は6台。足すのは warm_layout）。store_in は倉庫の給気口の合計 [m3/h]。
    early は意匠図が2019年10月までの寒冷地の店（滝沢: 意匠図・設備図とも6台、2,720×6）で、温暖地の大きい店と同じ式にする。
    風量は、給気口の合計と建物全体の排気が釣り合うように決める。仮定で足した換気扇（assumed）と、風量まで図面にある店は触らない。"""
    shops = [d for d in designs if d.room.use == "shop"]
    old = [v for d in shops for v in getattr(d, "vent_units", None) or [] if v.get("wall")]
    if getattr(plan, "desiccant", False) and old and all(v.get("design_model") for v in old):
        # 1台の風量は、台数が減ってもほかの店と同じ6台割りの値（須恵旅石: 途中の図は 3,150×6、竣工は 3,150×1）
        q = modes.shop_fan_m3h(sum(d.room.area_m2 for d in shops))
        for d in shops:
            if any(v.get("wall") for v in getattr(d, "vent_units", None) or []):
                d.vent_units = [dict(v, m3h=q) if v.get("wall") else v for v in d.vent_units]
                d.exhaust_m3h = sum(v["m3h"] for v in d.vent_units)
                d.exhaust_basis = "落としどころ版: 意匠図の印の台数のまま、1台の風量はほかの店と同じ式（1人毎時20m3 の量÷6）"
        warnings.append(f"落としどころ版: 売場の有圧換気扇は意匠図の印のとおり {len(old)} 台、1台 {q:.0f} m3/h（1人毎時20m3 の量÷6）としました。残りの換気はデシカント空調が受け持つ前提です。")
        return
    if len(old) <= modes.SHOP_FANS or not all(v.get("design_model") for v in old):
        return
    merge = modes.merge_shop_fans(cold and not early, small)
    n_keep = max(modes.SHOP_FANS, owner_std.small_shop_fans(sum(d.room.area_m2 for d in shops))[0]) if small else modes.SHOP_FANS     # 月寒は3台
    if len(old) <= n_keep and merge:
        return
    keep = modes.keep_shop_fans(old, plan, n_keep) if merge else old
    n, unit = modes.shop_inlets(sum(d.room.area_m2 for d in shops), owner_std.SHOP_OA_SMALL_M3H if small else owner_std.SHOP_OA_M3H)
    hood = sum(hood_m3h(w, h) for d in designs if "惣菜" in (d.room.name or "") for v in getattr(d, "vent_units", None) or [] if v.get("hood")
               for w, h in (v["hood"] if isinstance(v["hood"][0], (list, tuple)) else [v["hood"]]))        # 惣菜のフードは同量を給気する
    # 天井内の換気扇の分も給気口の合計に入っている（おいらせ 2,160・花巻 2,100 はこの式で合う。苫小牧錦岡だけは 3,700 と大きい）
    #   倉庫の給気口がある店は、惣菜のフードにも給気ファンがないので、フードの分は引かずに倉庫の給気口の分を引く
    rest = sum(d.exhaust_m3h for d in designs) - sum(v["m3h"] for v in old) - (store_in or hood) + (0 if small else math.prod(owner_std.work_ceiling(cond, plan.rooms, not cold)))
    q = min(modes.SHOP_FAN_MAX, max(old[0]["m3h"], math.ceil((n * unit - rest) / len(keep) / 10) * 10))
    more = sum(1 for v in old if v.get("added"))          # 印に足りない分として足した換気扇（warm_layout）
    q_w = None if (cold and not early) or small else modes.warm_shop_air(sum(d.room.area_m2 for d in shops))
    wc = _shop_wc(designs) if q_w and owner_std.shop_fans_take_wc(cond) else 0
    if wc:
        q = modes.shop_fan_m3h(sum(d.room.area_m2 for d in shops), wc, len(keep))
    elif q_w:
        q = math.ceil(q_w * modes.WARM_FANS / len(keep) / 10) * 10
    for d in shops:
        vu = getattr(d, "vent_units", None) or []
        if not any(v.get("wall") for v in vu):
            continue
        d.vent_units = [v for v in vu if not v.get("wall")] + [dict(v, m3h=q) for v in vu if any(v is k for k in keep)]
        d.exhaust_m3h = sum(v["m3h"] for v in d.vent_units)
        # 室の設計で書いた台数と風量を、まとめた後の値に直す
        d.warnings = [re.sub(r"有圧換気扇 \d+ 台（計 \d+ m3/h）", f"有圧換気扇 {len(d.vent_units)} 台（計 {d.exhaust_m3h:.0f} m3/h）", w) for w in getattr(d, "warnings", None) or []]
        d.exhaust_basis = (f"落としどころ版: 意匠図の印 {len(old)} か所のうち {len(d.vent_units)} 台（寒冷地と小型店の過去5店は売場の有圧換気扇が2台）" if merge else
                           f"落としどころ版: 意匠図の印 {len(old) - more} 台に {more} 台足して6台（富田林・日向日知屋とも、印5台→設備図6台）" if more else
                           f"落としどころ版: 意匠図の印のとおり {len(d.vent_units)} 台" + ("（意匠図が2019年10月までの寒冷地の店。滝沢も印6台のまま 2,720×6）" if early else "（温暖地の大きい店は減らない。富田林・名古屋秋葉）"))
    guess = all(v.get("unmarked") for v in old)          # 意匠図に印がなく、台数と位置を過去の店から仮定した店（天理嘉幡）
    if not merge and guess:
        for d in shops:
            if getattr(d, "vent_units", None):
                d.exhaust_basis = f"落としどころ版: 意匠図に印がないため、過去の温暖地の大きい店（富田林・名古屋秋葉）と同じ {len(d.vent_units)} 台と仮定"
    if not merge:
        warnings.append(f"落としどころ版: 売場の有圧換気扇は、{'意匠図に印がないため、過去の店の台数から仮定した' if guess else f'意匠図の印に {more} 台足した' if more else '意匠図の印のとおり'} {len(keep)} 台（各 {q:.0f} m3/h）としました。"
                        + (f"風量は、売場の1人毎時20m3 の量に客用トイレ・便房の排気 {wc:.0f} m3/h を足し、台数で割った値です（意匠図が2019年1月15日までの玉津 3,010×6・新唐津 3,320×5 の機器表と合う。その翌日からの伊勢・雲南加茂ほかの店は足さない）。" if wc else
                           "風量は、売場の1人毎時20m3 の量を台数で割った値です（6台のとき、富田林・天理嘉幡の機器表と合う）。" if q_w else "風量は給気口の合計と釣り合う量です。")
                        + ("寒冷地でも、意匠図が2019年9月までの滝沢は台数が減りませんでした（1店だけの根拠）。2019年11月からの意匠図の4店（十和田東・苫小牧錦岡・花巻・おいらせ）は2台です。換気の機器表で確かめてください。" if early else
                           "温暖地の大きい店は台数が減りません（名古屋秋葉6台、富田林・日向日知屋は意匠図5台に対し設備図6台）。換気の機器表で確かめてください。"))
        return
    warnings.append(f"落としどころ版: 売場の有圧換気扇は、意匠図の印 {len(old)} か所ではなく {len(keep)} 台（各 {q:.0f} m3/h）としました（おいらせ・苫小牧錦岡とも、意匠図の6か所が設備図で2台になった。"
                    "十和田東・花巻・今宿も2台）。風量は給気口の合計と釣り合う量です。"
                    + ("意匠図が2019年9月までの寒冷地の店（滝沢）は、印の6台のまま 2,720×6 でした。意匠図のいちばん新しい日付を、建物条件 design_date に入れてください。" if cold and not small and not dated else ""))


def _store_inlets(R, plan, designs, pts):
    """倉庫の外壁の給気口（建物条件 store_inlets）。送風機のない開口で、作業室の排気に引かれて入る。"""
    if not pts:
        return
    st = [d.room for d in designs if d.room.use == "storage"]
    if not st:
        raise ValueError("store_inlets を付ける倉庫が図にありません")
    ext, c = plan.outline.exterior, Point(plan.outline.centroid)
    for x, y, q in pts:
        p = ext.interpolate(ext.project(Point(x, y)))
        r = min(st, key=lambda r_: r_.poly.distance(p))
        if r.poly.distance(p) > 900:
            raise ValueError(f"store_inlets の点 ({x:.0f}, {y:.0f}) が倉庫の外壁にありません")
        L = max(p.distance(c), 1.0)
        near = min((Point(p.x + dx, p.y + dy) for dx, dy in ((900, 0), (-900, 0), (0, 900), (0, -900))),
                   key=lambda k: (not r.poly.buffer(-50).contains(k), k.distance(c) / L))
        a = grille(q, 1.25)
        t = Terminal("OA", near.x, near.y, r.id, q, "倉庫の給気口")
        R.routes.setdefault("OA", []).append(Route("OA", (p.x, p.y), [t], [((p.x, p.y), (near.x, near.y), f"OA {a}x{a}")]))
    Q, need = sum(p[2] for p in pts), sum(getattr(d, "pass_m3h", 0) for d in designs)
    R.warnings.append(f"倉庫の外壁に給気口 {len(pts)} か所（計 {Q:,.0f} m3/h）を設け、通路を通して作業室へ外気を入れました（富田林 4,120×4・天理嘉幡 4,070×4・下関長府 3,500×4、間々田 5,790×3 と同じ考え方）。"
                      f"売場から倉庫への送風機は置きません。惣菜のフードの給気ファン（排気と同量・連動）は店で分かれます（富田林・天理嘉幡・関片倉・日向日知屋・御所はなし、下関長府・桂川土居・須恵旅石・桜井粟殿・滝沢はあり）。この図には描いていないので、換気の機器表の FS の有無を確かめてください。作業室のパスで受ける量は {need:,.0f} m3/h です。"
                      + ("給気口の量が足りません。" if Q < need else "")
                      + "倉庫と通路の扉・シャッターを閉めても空気が通る開口を確かめてください。発電機の排気や車の排気を吸わない位置かどうかも確認します。")


def _two_ceiling_fans(aisles, others, front, clear):
    """天井内の換気扇が2台の店の置き場所: 作業室側の側面の外壁で、正面側の端の通路に1台、そこから約15m 奥（惣菜・鮮魚のあたり）に1台。
    7店の答えは、2台の間が 13〜18m（箕面森町 16.8・嬉野 15.9・山鹿 15.0・千代田 12.9・三田 12.9・雲南加茂 17.8・敷戸 約15）。置けなければ空の一覧。
    aisles = 通路の外壁の点、others = 作業室・段ボール置場・生ごみ庫の外壁の点、front(点) = 正面の外壁か、clear(点, 先に置いた点) = 給排気口との離れ。"""
    fr = [p for p in aisles + others if front(p)]
    side = [p for p in aisles + others if not front(p)]
    if not side or not fr:
        return []
    to_front = lambda p: min(math.dist((p.x, p.y), (q.x, q.y)) for q in fr)
    lo = min(map(to_front, side))
    near = lambda ps: [p for p in ps if not front(p) and to_front(p) <= lo + owner_std.WORK_CEILING_FRONT * 1000]
    a = min(near(aisles) or near(others), key=lambda p: (clear(p, []) < 1000, to_front(p)))
    d1, d2, best = (v * 1000 for v in owner_std.WORK_CEILING_SPAN)
    dist = lambda p: math.dist((p.x, p.y), (a.x, a.y))
    far = [p for p in side if d1 <= dist(p) <= d2 and to_front(p) > to_front(a)]
    if not far:
        return []
    b = min(far, key=lambda p: (clear(p, [(a.x, a.y)]) < 1000, abs(dist(p) - best)))
    return [(a.x, a.y), (b.x, b.y)]


def place(R, plan, designs, supply_fans=None, small=False, practice=False, inlet_avoid=None, store_inlets=None, warm=False, cond=None, early=False):
    """パス・売場の給気口・天井内換気・エアー搬送ファンを R に加える。"""
    c_n, c_ea = owner_std.work_ceiling(cond, plan.rooms, warm)
    put = lambda p, s: R.sources.setdefault((round(p.x), round(p.y)), []).append(s)
    ext = plan.outline.exterior
    if getattr(plan, "store_auto", False) and store_inlets:      # 排気の経路が決まった後で、排気口から離れた所に選び直す
        outs = [rt.source for rt in R.routes.get("EA", [])] + [k for k, v in R.sources.items() if any(n.startswith("EA ") or "通気口" in n for n in v)]
        store_inlets = [[x, y, store_inlets[0][2]] for x, y in _store_spots(plan, cond, outs)]
        # 桂川土居の答えは、冷凍機の置場の前の壁に FL+4,000 以上で並ぶ。位置は動かさず、熱い空気を吸うおそれを知らせる
        hot = sum(any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in inlet_avoid or []) for x, y, _ in store_inlets)
        if hot:
            R.warnings.append(f"倉庫の給気口 {hot} か所が、冷凍機の置場など（建物条件 shop_inlet_avoid）の前にあります。過去の店（桂川土居）も同じ並びですが、"
                              "屋外機の温かい空気を吸うと倉庫と作業室の温度が上がるので、FL+4,000以上とし、屋外機の吹出しの向きを確かめてください。")
    _store_inlets(R, plan, designs, store_inlets)
    # ---- パス
    n_pass, q_pass, alone = 0, 0.0, []
    if store_inlets:
        # 喫煙室の排気は休憩室から流れ込む空気でまかなうので、休憩室のパスに足す（富田林・天理嘉幡・関片倉とも 休憩220＋喫煙800＝1,020、450×450）
        for d in designs:
            if "喫煙" in (d.room.name or "") and d.exhaust_m3h:
                t = min((o for o in designs if getattr(o, "pass_m3h", 0) and "休憩" in (o.room.name or "") and o.room.poly.distance(d.room.poly) < 500),
                        key=lambda o: o.room.poly.distance(d.room.poly), default=None)
                if t:
                    t.pass_m3h += d.exhaust_m3h
    # 倉庫から外気を入れる店は通路側から。段ボール置場や風除室より、通路を先に選ぶ（富田林・天理嘉幡・関片倉）
    aisle = lambda r: r.use == "corridor" and not any(k in (r.name or "") for k in ("風除", "ポーチ"))
    is_shop, inner = (lambda r: r.use == "shop"), (lambda r: r.use in ("corridor", "storage"))
    for d in designs:
        q = getattr(d, "pass_m3h", 0)
        if not q:
            continue
        s = None
        for hit in ((aisle, inner, is_shop) if store_inlets else (is_shop, aisle, inner)):
            s = s or _shared(d.room, [r for r in plan.rooms if hit(r) and r.id != d.room.id])
        if s is None:
            alone.append(d.room.name or "")
            continue
        fd = any(l.distance(s[1]) < 600 for l in getattr(plan, "fire_lines", None) or [])
        a = grille(q)
        put(s[1], f"パス {a}×{a} {q:.0f}m3/h（{s[2].name}から）" + ("・FD付" if fd else ""))
        n_pass += 1
        q_pass += q
    if n_pass and store_inlets:
        R.warnings.append(f"作業室・事務室・休憩室の給気は、倉庫の給気口から通路を通って入る外気を、パス {n_pass} か所（計 {q_pass:.0f} m3/h）で受けます。防火区画を通るパスは防火ダンパー付きとします。")
    elif n_pass:
        R.warnings.append(f"作業室・事務室・休憩室の給気は、室ごとの外気取入口ではなく、売場・通路からのパス {n_pass} か所（計 {q_pass:.0f} m3/h）としました"
                          "（TRIAL標準。草津矢橋・郡山八山田・宮田・名古屋秋葉の換気設備図）。防火区画を通るパスは防火ダンパー付きとします。")
    if alone:
        R.warnings.append("売場・通路に接していないためパスを置けない室: " + "・".join(alone) + "。給気の取り方を決めてください。")
    # ---- 売場 → 倉庫の送風機
    for d in designs:
        if not getattr(d, "transfer", None):
            continue
        n_t, q_t = d.transfer
        walls = [(d.room.poly.exterior.intersection(r.poly.buffer(400)), r) for r in plan.rooms if r.use == "shop"]
        walls = [(max(getattr(g, "geoms", [g]), key=lambda k: k.length), r) for g, r in walls if g.length > 600]
        if not walls:
            R.warnings.append(f"[{d.room.name}] 売場に接していないため、売場から送る送風機の位置を決められません。")
            continue
        ln, shop = max(walls, key=lambda w: w[0].length)
        fd = any(l.distance(ln) < 600 for l in getattr(plan, "fire_lines", None) or [])
        for i in range(n_t):
            put(ln.interpolate((i + 0.5) / n_t, normalized=True), f"FE 送風機 {q_t:.0f}m3/h（{shop.name}→{d.room.name}）" + ("・防火ダンパー付" if fd else ""))
        R.warnings.append(f"[{d.room.name}] 外からの給気ファンではなく、{shop.name}の空気を送風機 {n_t} 台（各 {q_t:.0f} m3/h）で送り、壁の有圧換気扇 "
                          f"{d.exhaust_m3h:.0f} m3/h で出します（TRIAL標準。名古屋秋葉・上熊本の換気設備図）。" + ("防火区画を通るので防火ダンパー付きとします。" if fd else ""))
    # ---- 作業室の天井内換気
    # 作業室ごとに1台。惣菜の給気の取入口など、外気取入口から3m以内になる所は避け、足りない分は通路・小さい倉庫の外壁に置く
    #   （花巻 機械-15: 3台とも作業室の並びの外壁で、惣菜の分は隣の段ボール置場の壁）
    hot = []
    intake = [rt.source for rt in R.routes.get("OA", [])]
    busy = intake + [rt.source for rt in R.routes.get("EA", [])]
    gap = lambda c, pts: min([math.dist((c.x, c.y), q) for q in pts] or [1e9])

    def wall_points(room):
        ln = ext.intersection(room.poly.buffer(900))
        g = max(getattr(ln, "geoms", [ln]), key=lambda s: s.length) if not ln.is_empty else None
        cand = [g.interpolate(i / 20, normalized=True) for i in range(1, 20)] if g is not None and g.length >= 1500 else []
        return [c for c in cand if gap(c, intake) >= rules.AIR_INTAKE_CLEAR]

    desic = getattr(plan, "desiccant", False)
    works = [] if desic else [d.room for d in designs if d.room.use == "workroom" and "検収" not in (d.room.name or "")]
    ea = {}                       # 位置 → 風量（店の大きさで変わる）
    if small and works:
        # 小型店: 作業室に近い倉庫・冷蔵庫・作業室の外壁に2台、離れたもう1つの倉庫の外壁に1台。正面（客用出入口）の外壁は避ける
        front = front_test(plan)
        back = [d.room for d in designs if d.room.use in ("storage", "cold", "workroom", "corridor") and "風除" not in (d.room.name or "")]
        near_w = lambda r: min(w.poly.distance(r.poly) for w in works)
        far_st = [r for r in back if r.use == "storage" and r.area_m2 >= 40 and near_w(r) >= 6000]
        for grp, q, k_ in ((([r for r in back if near_w(r) < 4000]), (owner_std.WORK_CEILING_SMALL2 if small == 2 else owner_std.WORK_CEILING_SMALL)[0], 2), (far_st, owner_std.WORK_CEILING_SMALL[1], 0 if small == 2 else 1)):
            cand = [p for r in grp for p in wall_points(r) if not front(p)]
            if small == 2:          # 倉庫が長い店で、作業室から離れた壁を選ばない（月寒の2台は、作業室の並びの外の通路の外壁）
                cand = [p for p in cand if min(w.poly.distance(p) for w in works) < 4000] or cand
            for _ in range(k_):
                cand = [p for p in cand if gap(p, hot) >= 5000]
                if not cand:
                    break
                p = max(cand, key=lambda c: min(gap(c, busy + hot), 12000))
                hot.append((p.x, p.y))
                ea[hot[-1]] = q
    given = [] if small or desic else [ext.interpolate(ext.project(Point(p[0], p[1]))) for p in getattr(cond, "work_ceiling_fans", None) or []]
    hot += [(p.x, p.y) for p in given]          # 図面に印がある位置（関片倉 A-10）
    front = front_test(plan) if works else None
    if works and not small and not given and c_n == owner_std.WORK_CEILING_FEW:
        near_w = lambda r: [p for p in wall_points(r) if min(w.poly.distance(p) for w in works) < 4000]
        aisles = [p for d in designs if d.room.use == "corridor" and "風除" not in (d.room.name or "") for p in near_w(d.room)]
        rest_ = [p for d in designs if d.room in works or re.search("段ボール|生ごみ|生ゴミ", d.room.name or "") for p in near_w(d.room)]
        hot += _two_ceiling_fans(aisles, rest_, front, lambda c, h: gap(c, busy + h))
    only_front = []               # 正面にしか面しない作業室の壁。ほかに置く所がないときだけ使う（敷戸の2台は、通路(2)と生ごみ庫の側面の外壁）
    for r in [] if small or given else works:
        cand = wall_points(r)
        only_front += [c for c in cand if front(c)]
        cand = [c for c in cand if not front(c) and gap(c, hot) >= 5000]          # 正面にも側面にも面する角の作業室（青果）は、側面の外壁に置く（三田の答えは作業室側の外壁だけ）
        if cand and len(hot) < c_n:
            p = max(cand, key=lambda c: gap(c, busy + hot))
            hot.append((p.x, p.y))
    if works and not small:
        near = [p for d in designs if (d.room.use == "corridor" and "風除" not in (d.room.name or "")) or re.search("段ボール|生ごみ|生ゴミ", d.room.name or "") for p in wall_points(d.room)
                if min(w.poly.distance(p) for w in works) < 4000]
        near = [p for p in near if not front(p)] or near
        while not given and len(hot) < c_n:
            near = [p for p in near if gap(p, hot) >= 5000]
            if not near:
                break
            p = max(near, key=lambda c: gap(c, busy + hot))
            hot.append((p.x, p.y))
        while not given and len(hot) < c_n:
            only_front = [p for p in only_front if gap(p, hot) >= 5000]
            if not only_front:
                break
            p = max(only_front, key=lambda c: gap(c, busy + hot))
            hot.append((p.x, p.y))
    for x, y in hot:
        put(Point(x, y), f"EA 作業室天井内 有圧換気扇 {ea.get((x, y), c_ea)}m3/h（温度で運転）")
    k = len(hot)
    q_hot = sum(ea.get(p, c_ea) for p in hot)
    if k and small:
        R.warnings.append(f"作業室の天井内の熱を抜く有圧換気扇を {k} 台（" + "・".join(f"{ea[p]:,}" for p in hot) + " m3/h、温度で運転）、作業室と倉庫の側面の外壁に置きました"
                          "（小型店の TRIAL標準。今宿 1,490×2＋1,000×1、月寒 2,490×2）。天井内への空気は、倉庫の壁の開口（金網付き）から吸います。")
    if k and not small:
        # 吸込みのパス: 倉庫の壁 → 通路の天井内（花巻 機械-15 制気口リスト: 倉庫 VHS 600×600・通路 HS 600×600 各3か所）
        st = [d.room for d in designs if d.room.use == "storage" and d.room.area_m2 >= 100]
        s = _shared(max(st, key=lambda r: r.area_m2), [r for r in plan.rooms if r.use == "corridor" and "風除" not in (r.name or "")]) if st else None
        g = owner_std.WORK_CEILING_GRILLE_WARM if warm else owner_std.WORK_CEILING_GRILLE
        if s:
            put(s[1], f"パス {g}×{g} {c_ea}m3/h×{k}（{max(st, key=lambda r: r.area_m2).name}→通路の天井内）")
        R.warnings.append(f"作業室の天井内の熱を抜く有圧換気扇を {k} 台（{c_ea} m3/h・25℃で運転・24時間換気対応）、作業室の外壁に置きました"
                          "（TRIAL標準。おいらせ・花巻 1,920×3、富田林・天理嘉幡 2,080×3、関片倉は同じ型番で 2,540×3。意匠図が2019年10月までで延べ5,500m2未満の店は2台が多い: 千代田 2,080×2、嬉野 2,180×2、箕面森町 2,390×2、敷戸 1,460×2。ほかの店は 草津矢橋 1,000×4、郡山八山田 2,600×4、宮田 870×1、名古屋秋葉 480〜780×7）。"
                          + (f"空気は倉庫の壁の制気口（{g}×{g}・フィルター付き {k} か所）から通路の天井内を通して吸います。" if s else ""))
    # ---- 売場の給気口
    fans = [(v["x"], v["y"], v["m3h"]) for d in designs if d.room.use == "shop" for v in getattr(d, "vent_units", None) or [] if v.get("wall")]
    if supply_fans:
        _supply_fans(R, plan, designs, supply_fans)
    elif fans:
        q_out = sum(d.exhaust_m3h for d in designs)
        q_in = sum(t.load for rt in R.routes.get("OA", []) for t in rt.terminals)      # 惣菜のフードなどの給気ファン
        # 天井内の換気扇は 25℃ 以上のときだけ動くので、必要な外気の量には数えない。仮定で足した排気扇は、天井内の換気扇が動く間その分を止める
        base = q_out - q_in
        extra = [f for d in designs if d.room.use == "shop" for f in getattr(d, "vent_units", None) or [] if f.get("wall") and f.get("assumed")]
        n_stop = min(len(extra), math.ceil(q_hot / extra[0]["m3h"])) if extra and q_hot else 0
        Q = max(base, base + q_hot - n_stop * (extra[0]["m3h"] if extra else 0))
        n = max(1, math.ceil(Q / owner_std.SHOP_OA_M3H))
        if practice:
            unit = owner_std.SHOP_OA_SMALL_M3H if small else owner_std.SHOP_OA_M3H
            A_ = sum(d.room.area_m2 for d in designs if d.room.use == "shop")
            n, unit = modes.shop_inlets(A_, unit)
            as_warm = warm or early          # 意匠図が2019年10月までの寒冷地の店も、売場の給気口は温暖地の大きい店と同じ（滝沢: 端の壁に5か所）
            if as_warm and modes.warm_shop_air(A_) and len(fans) >= modes.WARM_FANS - 1:      # 売場が3,000m2前後でも5か所（下関長府）。排気扇の少ない店（須恵旅石の竣工）は除く
                n = modes.SHOP_INLET_N
            wc = _shop_wc(designs)
            by_fan = n == modes.SHOP_INLET_N and as_warm and modes.warm_shop_air(A_)
            if by_fan and owner_std.shop_fans_take_wc(cond):      # 排気扇の風量に客用トイレ・便房の分が入っている店は、給気口で2度数えない（玉津 3,610×5・新唐津 2,770×6 は、どちらも排気扇だけの合計と同じ）
                wc = 0
            if by_fan:                         # 給気口は売場側の排気（FE-1〜4: 排気扇＋客用トイレ・便房）と釣り合う
                unit = round((sum(f[2] for f in fans) + wc) / n / 10) * 10
            side = sum(f[2] for f in fans) + wc
            if desic:                          # 売場の外気はデシカント空調が入れるので、給気口は排気扇の分の1か所だけ
                n, unit = 1, math.ceil(side / 10) * 10
                R.warnings.append(f"落としどころ版: 売場の給気口は、売場側の排気（排気扇＋客用トイレ・便房 {side:.0f} m3/h）と釣り合う {unit} m3/h × 1 か所としました。"
                                  "ほかの外気はデシカント空調から入ります。")
            guided = not desic and bool(store_inlets) and not by_fan and n * unit > 1.5 * side
            if guided:                         # 作業室の外気を倉庫から入れ、排気扇が少ない店: 売場の給気口は売場側の排気の分しか入らない（須恵旅石 A-09 は排気扇1台＋デシカント空調）
                n = max(1, math.ceil(side / unit))
                unit = math.ceil(side / n / 10) * 10
                R.warnings.append(f"落としどころ版: 売場の排気扇が {len(fans)} 台と少なく、作業室の外気は倉庫の給気口から入るため、売場の給気口は売場側の排気"
                                  f"（排気扇＋客用トイレ・便房 {side:.0f} m3/h）と釣り合う {unit} m3/h × {n} か所としました。1人毎時20m3 の量は入りません。"
                                  "外気を取り入れる空調（デシカント空調など）がある店は、その外気の風量を機器表で確かめてください。")
            # 小型店の寒冷地で意匠図が2019年までの店（月寒・札幌屯田）: 給気口は建物の排気の全部を受ける6か所（2,690×6 ＝ 排気の合計 16,160÷6）
            whole = small == 2 and getattr(cond, "cold_region", False) and "" < str(getattr(cond, "design_date", "") or "") < owner_std.COLD_EARLY_UNTIL
            if whole:
                n = owner_std.SMALL_COLD_INLETS
                unit = round((base + q_hot * owner_std.WORK_CEILING_SMALL2_PASS / owner_std.WORK_CEILING_SMALL2[0]) / n / 10) * 10
                R.warnings.append(f"落としどころ版: 売場の給気口は {unit} m3/h × {n} か所としました。建物全体の排気（給気ファンの分は引く）を受ける量で、天井内の換気扇は1台 {owner_std.WORK_CEILING_SMALL2_PASS:,} m3/h と数えます（月寒・札幌屯田の設備図 2,690×6 と同じ決め方）。天井内の換気扇の能力 {owner_std.WORK_CEILING_SMALL2[0]:,} m3/h との差は、扉やすき間から入ります。")
            Q = n * unit
            if not whole and not guided and not desic:
                R.warnings.append(f"落としどころ版: 売場の給気口は、排気の合計ではなく1人毎時20m3（{modes.SHOP_OA_PER_PERSON * A_ / modes.SHOP_PEOPLE_M2:.0f} m3/h）から決め、{unit:.0f} m3/h × {n} か所としました"
                              + (f"（数は秋葉・上熊本・おいらせ・花巻・今宿・苫小牧錦岡と同じ決め方。1か所の風量は、売場の排気扇{f'と客用トイレ・便房 {wc:.0f} m3/h ' if wc else ''}の合計÷{n}。"
                                 + ("富田林 3,580・天理嘉幡 3,620・桂川土居 3,480・下関長府 2,540 と合う）。" if wc else "玉津 3,610 と合う）。") if by_fan else
                                 "（秋葉・上熊本・おいらせ・花巻・今宿・苫小牧錦岡の6店の数と同じ決め方）。")
                              + (f"いつもの排気 {base:.0f} m3/h との差は、扉やすき間から入ります。" if base > Q else ""))
        avoid = [rt.source for k in ("EA", "V") for rt in R.routes.get(k, [])] + [f[:2] for f in fans] + hot
        units = [k for k, v in R.sources.items() if "屋外機" in v]
        shops = [d.room for d in designs if d.room.use == "shop"]
        shut = inlet_avoid or []
        near_unit = lambda p: any(math.dist((p.x, p.y), a) < rules.OUTDOOR_UNIT_CLEAR for a in units)
        ok = lambda p, over=False: (any(r.poly.distance(p) < 600 for r in shops) and all(math.dist((p.x, p.y), a) >= rules.AIR_INTAKE_CLEAR for a in avoid)
                        and (over or not near_unit(p))
                        and not any(min(b[0], b[2]) <= p.x <= max(b[0], b[2]) and min(b[1], b[3]) <= p.y <= max(b[1], b[3]) for b in shut))
        best = None                       # 1つの外壁の面で、排気扇から離れて取れる所が最も長い面
        cs = list(plan.outline.simplify(300).exterior.coords)
        for a, b in zip(cs[:-1], cs[1:]):
            ln = LineString([a, b])
            cand = [ln.interpolate(s) for s in range(1000, int(ln.length) - 500, 500)]
            ux, uy = (b[1] - a[1]) / ln.length * 1200, (a[0] - b[0]) / ln.length * 1200
            # 壁の内側が売場の中になる所だけ（隣の倉庫の壁に付けない）
            cand = [p for p in cand if ok(p) and any(r.poly.buffer(-400).contains(Point(p.x + s * ux, p.y + s * uy)) for r in shops for s in (1, -1))]
            if cand and (best is None or len(cand) > len(best)):
                best, (nx, ny) = cand, ((b[1] - a[1]) / ln.length, (a[0] - b[0]) / ln.length)
        mark = [Point(p[0], p[1]) for p in getattr(cond, "shop_inlets", None) or []]
        fixed = bool(mark) and bool(getattr(cond, "shop_inlets_fixed", False))
        if fixed and any(ext.distance(p) > 900 for p in mark):
            raise ValueError("shop_inlets の点が外壁の近くにありません")
        if fixed and len(mark) != n:
            n_calc, n = n, (len(mark) if practice else max(n, len(mark)))
            R.warnings.append(f"図面の売場の給気口の印は {len(mark)} か所、計算では {n_calc} か所です。図面を優先して印の位置に置き、"
                              + (f"合計の風量 {Q:.0f} m3/h を {n} か所で分けました。" if n == len(mark)
                                 else f"足りない {n - len(mark)} か所を印のない外壁に足しました（法令順守版）。"))
        elif mark and len(mark) != n:
            R.warnings.append(f"図面の売場の給気口の印は {len(mark)} か所ですが、計算では {n} か所です。位置は自動で決めました。数を確かめてください。")
        elif mark and any(ext.distance(p) > 900 for p in mark):
            raise ValueError("shop_inlets の点が外壁の近くにありません")
        pref = [Point(p) for p in getattr(plan, "warm_inlets", None) or []] if practice or mark else []
        if not pref and len(getattr(plan, "small_inlets", None) or []) >= n:
            pref = [Point(p) for p in plan.small_inlets[:n]]
        pref = [ext.interpolate(ext.project(p)) for p in pref]
        if len(pref) == n and best and all(ok(p, over=True) for p in pref):
            over = sum(near_unit(p) for p in pref)
            if over:                     # 天理嘉幡の答えも、地上の屋外機の上（FL+4,000以上）に給気口が並ぶ
                R.warnings.append(f"売場の給気口 {over} か所は、平面では屋外機のすぐ上に重なります（過去の店と同じ並び。給気口は FL+4,000 以上）。夏に屋外機の熱い風を吸わないよう、吹出しの向きか位置をずらせるか確かめてください。")
            (x0, y0), (x1, y1) = (pref[0].x, pref[0].y), (pref[-1].x, pref[-1].y)
            if n == 1:                   # 1か所だけの店は、その点がある外壁の面の向きを使う
                x0, y0, x1, y1 = [c for p in min((LineString(k) for k in zip(cs[:-1], cs[1:])), key=lambda g: g.distance(pref[0])).coords for c in p]
            nx, ny = (y1 - y0) / math.dist((x0, y0), (x1, y1)), (x0 - x1) / math.dist((x0, y0), (x1, y1))
        else:
            pref = []
        if fixed:
            pref = [ext.interpolate(ext.project(p)) for p in mark]
            near = [p for p in pref if not ok(p, over=True)]
            if near:
                R.warnings.append(f"図面の印の給気口 {len(near)} か所は、排気口から {rules.AIR_INTAKE_CLEAR / 1000:g}m 以上離れていないか、売場の外壁から外れています。位置を設計者に確かめてください。")
            for p in sorted(best or [], key=lambda p: -min(math.dist((p.x, p.y), f[:2]) for f in fans)):
                if len(pref) >= n:
                    break
                if all(p.distance(o) >= 1500 for o in pref):
                    pref.append(p)
            n = len(pref)
        if best or pref:
            far = sorted(best or [], key=lambda p: -min(math.dist((p.x, p.y), f[:2]) for f in fans))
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
            sel = pref or sel
            a = grille(Q / n, 1.25)
            c = Point(plan.outline.centroid)
            for p in sel:
                if fixed:                # 印と足した所が別の壁になることがあるので、点ごとに外壁の面の向きを使う
                    sg = min((LineString(k) for k in zip(cs[:-1], cs[1:])), key=lambda g: g.distance(p))
                    (x0, y0), (x1, y1) = sg.coords
                    nx, ny = (y1 - y0) / sg.length, (x0 - x1) / sg.length
                q = min((Point(p.x + sx * 700 * nx, p.y + sx * 700 * ny) for sx in (1, -1)), key=lambda k: k.distance(c))
                rid = min(shops, key=lambda r: r.poly.distance(p)).id
                t = Terminal("OA", q.x, q.y, rid, Q / n, "給気口")
                R.routes.setdefault("OA", []).append(Route("OA", (p.x, p.y), [t], [((p.x, p.y), (q.x, q.y), f"OA {a}x{a}")]))
            if practice and store_inlets:      # 作業室の分と天井内の換気扇の分は倉庫の給気口から入るので、売場に入るのは売場側の排気の分
                base = min(base + q_hot, sum(f[2] for f in fans) + wc)
                R.store_inlet_hot = q_hot
            R.shop_oa_m3h, R.shop_oa_max = (min(base, Q), Q) if practice else (base, Q)
            if desic and base > Q:
                R.desiccant_need = base - Q
                R.warnings.append(f"建物の排気と釣り合わせるには、デシカント空調から外気が {base - Q:.0f} m3/h 以上入る必要があります。風量は図面に見当たらないため、デシカント空調の機器表で確かめてください（要確認）。")
            side_of = "排気扇。客用トイレ・便房の分は、排気扇の風量に入っています" if owner_std.shop_fans_take_wc(cond) else "排気扇＋客用トイレ・便房"
            R.warnings.append(f"売場の排気扇から3m以上離れた外壁に、給気口 {len(sel)} か所（各 {Q / n:.0f} m3/h、{a}×{a}・フィルター付き・外部はウェザーカバー、{owner_std.shop_oa_height(getattr(plan, 'shop_ceiling_h', 0))}）を並べました。"
                              + (f"量は、売場側の排気（{side_of}）{base:.0f} m3/h です。作業室の排気と天井内の換気扇の分は、倉庫の給気口から入ります" if practice and store_inlets else
                                 f"量は、建物全体の排気 {q_out:.0f}−給気ファン {q_in:.0f} ＝ {base:.0f} m3/h、作業室の天井内の換気扇 {q_hot:.0f} m3/h が動く暑い時は {base + q_hot - n_stop * (extra[0]['m3h'] if extra else 0):.0f} m3/h です")
                              + (f"（その間は、仮定で足した売場の排気扇を {n_stop} 台止める連動とします）" if n_stop else "")
                              + "（給気ファンは使わず、排気で吸い込む。名古屋秋葉 2,810×6、上熊本 3,010×8、おいらせ・花巻 3,200×5）。")
            need = sum(d.vent_req_m3h for d in designs if d.room.use == "shop")
            spare = sorted(v["m3h"] for d in designs if d.room.use == "shop" for v in getattr(d, "vent_units", None) or [] if v.get("wall") and v.get("assumed"))
            cut = next((i for i in range(len(spare), 0, -1) if base - sum(spare[:i]) >= need), 0)
            if cut:
                R.warnings.append(f"売場の仮定の排気扇は {cut} 台減らしても、1人毎時30m3 の必要量 {need:.0f} m3/h を満たします（今は {base:.0f} m3/h）。台数を見直してください。")
            if base < need:
                R.warnings.append(f"売場の外気 {base:.0f} m3/h（天井内の換気扇が止まっている時）は、1人毎時30m3 の指標による必要量 {need:.0f} m3/h に {need - base:.0f} m3/h 足りません"
                                  f"（{owner_std.SHOP_EA_MAX_M3H} m3/h の有圧換気扇なら、あと {math.ceil((need - base) / owner_std.SHOP_EA_MAX_M3H)} 台）。図面の排気扇の能力で決まる量のため、換気扇と給気口を増やすか、指標を下げてよいかを設計者と確認してください"
                                  "（名古屋秋葉の設備図の給気は 16,860 m3/h で、令20条の2 の1人毎時20m3 に見合う量）。")
            if len(sel) < n:
                R.warnings.append(f"売場の給気口は {n} か所要りますが、排気口・屋外機から離して置ける所が {len(sel)} か所しかありません。給気ファンの併用を検討してください。")
    # ---- カゴ付SUS排水桝 DT-1（魚の身・ごみを受ける）: 鮮魚・寿司・生ごみ庫の床排水（伊勢崎・郡山八山田・宮田の設備図で共通）
    n = 0
    for r in plan.rooms:
        if any(k in (r.name or "") for k in owner_std.DT_ROOMS) and r.use not in owner_std.SP_SKIP_USES:
            for f in r.fixtures:
                if f.kind == "sump":
                    put(Point(f.x, f.y), "DT-1 カゴ付SUS排水桝")
                    n += 1
    if n:
        R.warnings.append(f"鮮魚・寿司・生ごみ庫の床排水 {n} か所は、カゴ付SUS排水桝 DT-1 としました（TRIAL標準。伊勢崎・郡山八山田・宮田）。")
    n2 = 0
    for r in plan.rooms:
        if r.use not in owner_std.DT2_USES or any(k in (r.name or "") for k in owner_std.DT_ROOMS):
            continue
        for f in r.fixtures:
            if f.kind == "sump":
                put(Point(f.x, f.y), "DT-2 カゴ付SUS排水桝")
                n2 += 1
    if n2:
        R.warnings.append(f"ほかの作業室の床排水 {n2} か所も、カゴ付SUS排水桝 DT-2 としました（おいらせ 7か所・花巻 10か所の機器表。苫小牧錦岡は同じ位置を「排水桝（建築工事）」としたので、工事区分を区分表で確認。作業室の冷蔵庫にも1か所ずつあるので、厨房図で位置を確認）。")
    # ---- 売場のエアー搬送ファン
    shops = [d.room for d in designs if d.room.use == "shop" and d.room.area_m2 >= 300]
    A = sum(r.area_m2 for r in shops)
    if shops:
        n = owner_std.air_movers(A, warm)
        works = [d.room.poly for d in designs if d.room.use == "workroom"]
        s0 = min(shops, key=lambda r: min([r.poly.distance(w) for w in works] or [0]))
        lines = [s0.poly.exterior.intersection(w.buffer(800)) for w in works]
        ys = [p for ln in lines if not ln.is_empty for g in getattr(ln, "geoms", [ln]) if g.length > 500 for p in (g.interpolate(0.5, normalized=True),)]
        c = s0.poly.centroid
        base = ys or [s0.poly.exterior.interpolate(i / 8, normalized=True) for i in range(8)]
        x0, x1 = min(p.x for p in base), max(p.x for p in base)
        y0, y1 = min(p.y for p in base), max(p.y for p in base)
        if math.dist((x0, y0), (x1, y1)) < 2000 * n:
            # 売場に接する作業室が1室だけの店（間に通路がある。滝沢）は、同じ点に重なる → 作業室に向いた売場の辺の全長に並べる（滝沢の答えも作業室側の壁沿い）
            e_ = list(s0.poly.simplify(300).exterior.coords)
            W_ = unary_union(works).centroid if works else c
            a_, b_ = min(((p, q) for p, q in zip(e_[:-1], e_[1:]) if math.dist(p, q) > 10000), default=((x0, y0), (x1, y1)),
                         key=lambda g: LineString(g).distance(W_))
            (x0, y0), (x1, y1) = a_, b_
        drawn = [tuple(p[:2]) for p in getattr(cond, "air_movers", None) or []]        # 図面に描かれた位置
        n = len(drawn) or n
        spots = drawn or (_along_side(plan, shops, n, fans) if small == 1 else [])      # 月寒は大きい店と同じく、作業室側の壁沿い
        for x, y in spots:
            put(Point(x, y), f"エアー搬送ファン {owner_std.AIR_MOVER_M3H}m3/h")
        for i in range(0 if spots else n):
            f = (i + 0.5) / n
            x, y = x0 + (x1 - x0) * f, y0 + (y1 - y0) * f
            L = max(math.dist((x, y), (c.x, c.y)), 1.0)
            p = Point(x + (c.x - x) / L * 2500, y + (c.y - y) / L * 2500)
            inner = s0.poly.buffer(-2500)
            if not s0.poly.contains(p) and not inner.is_empty:        # 作業室が売場に食い込む形の店（今宿）で、作業室の中に落ちないようにする
                p = inner.exterior.interpolate(inner.exterior.project(p)) if inner.geom_type == "Polygon" else inner.representative_point()
            put(p, f"エアー搬送ファン {owner_std.AIR_MOVER_M3H}m3/h")
        R.warnings.append(f"売場にエアー搬送ファン（{owner_std.AIR_MOVER_M3H} m3/h）を {n} 台置きました（" + ("台数と位置は平面図のとおり、風量は過去の店の値" if drawn else "TRIAL標準") + "。空気を混ぜるだけで換気量には数えません。位置は現場で調整）。")
