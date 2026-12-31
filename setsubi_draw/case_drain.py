"""冷ケース（ショーケース）排水の読取りと床下ルート。

冷ケースの排水はピット（床の掘込み）内で受け、売場の床下を通して外壁から屋外の排水管へ出す
（吉岡・北見の意匠図: 「排水 VP65A ピット内」）。油脂を含まないのでグリース阻集器は通さない。
"""
from __future__ import annotations
import math
from shapely.geometry import Point, LineString
from shapely.ops import unary_union

from . import rules, sizing
from .model import Route


def read(spec: dict, plan) -> list:
    """ピット掘込図の排水点（指定層の半径 r の小円）を平面図の座標で返す。points があれば、その位置を使う。"""
    from . import jww_reader as jr, site_reader
    if spec.get("points"):                      # ピット掘込図が届いていない店: 平面図の冷ケースの並びから仮定した位置
        pts = [(float(x), float(y)) for x, y in spec["points"]]
        out = [p for p in pts if not plan.outline.contains(Point(p))]
        if out:
            raise ValueError("case_drain の points に建物の外の点があります: " + "・".join(f"({x:.0f}, {y:.0f})" for x, y in out))
        return pts
    if spec.get("marker") == "star":
        return _read_stars(spec, plan)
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
    # 立上りの高さ: 冷ケース図・ピット図の注記「排水 VP65A FL+40」から読む（ドリームホープ館 機械-38: FL+40。
    # TRIAL標準は FL+100）。複数あれば最も多いもの
    import re as _re, unicodedata as _ud
    hs = []
    for t, _p in T + [(x.text, None) for x in list(plan.texts) + list(getattr(plan, "other_texts", []))]:
        m = _re.search(r"VP\s*65\s*A.*?FL\s*[+＋]\s*([0-9]{2,3})", _ud.normalize("NFKC", t))
        if m:
            hs.append(int(m.group(1)))
    for extra in spec.get("sheets", []) or []:
        try:
            for e in jr.explode(jr.read(extra)):
                if e.kind == "text":
                    m = _re.search(r"VP\s*65\s*A.*?FL\s*[+＋]\s*([0-9]{2,3})", _ud.normalize("NFKC", e.text))
                    if m:
                        hs.append(int(m.group(1)))
        except Exception:
            pass
    spec["_riser_fl"] = max(set(hs), key=hs.count) if hs else None
    pts = []
    for e in E:
        if e.kind == "arc" and f"{getattr(e, 'topgroup', e.group):X}-{e.layer:X}" in lays and abs(e.data[2] - r0) < 1:
            p = (e.data[0] - off[0], e.data[1] - off[1])
            if plan.outline.contains(Point(p)) and all(math.dist(p, q) > 50 for q in pts):
                pts.append(p)
    return pts


def _read_stars(spec: dict, plan) -> list:
    """排水点が「＊」印（短い線の交差）で描かれた図面（宮若宮田 A-12: 冷設図グループの層 A-7、
    引出線の先に＊、文字「排水 VP65A FL+40」）。平面図と同じ座標の図面に限る（offset で補正可）。"""
    from . import jww_reader as jr
    import re as _re, unicodedata as _ud
    lays = {x.strip() for x in str(spec.get("layer", "")).split(",")}
    off = spec.get("offset") or (0.0, 0.0)
    E = list(jr.entities_mm(jr.read(spec["path"])))
    hs = []
    for e in E:
        if e.kind == "text":
            m = _re.search(r"VP\s*65\s*A.*?FL\s*[+＋]\s*([0-9]{2,3})", _ud.normalize("NFKC", e.text))
            if m:
                hs.append(int(m.group(1)))
    spec["_riser_fl"] = max(set(hs), key=hs.count) if hs else None
    lim = float(spec.get("star_size", 500))
    mids = [((e.data[0] + e.data[2]) / 2, (e.data[1] + e.data[3]) / 2) for e in E
            if e.kind == "line" and f"{getattr(e, 'topgroup', e.group):X}-{e.layer:X}" in lays
            and math.dist(e.data[:2], e.data[2:4]) < lim]
    groups = []
    for m in mids:
        g = next((g for g in groups if math.dist(g[0], m) < lim * 0.3), None)
        (g.append(m) if g else groups.append([m]))
    pts = []
    for g in groups:
        if len(g) < 2:        # ＊は2本以上の短い線が同じ中心で交わる
            continue
        p = (sum(q[0] for q in g) / len(g) - off[0], sum(q[1] for q in g) / len(g) - off[1])
        if plan.outline.contains(Point(p)):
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


def _l(a, b, inside=None, caps=()):
    """床下の管は通り芯に沿わせる（直角に折る）。建物の外形 inside があれば、外へ出ない折り方を選ぶ（都農: L字の建物で、管がトラックヤードの下へ出た）。
    柱の基礎・杭頭 caps があれば、その次に、当たる数の少ない折り方を選ぶ。"""
    if abs(a[0] - b[0]) < 1 or abs(a[1] - b[1]) < 1:
        return [(a, b)]
    ms = [(b[0], a[1]), (a[0], b[1])]
    m = min(ms, key=lambda m: (round(_outside([a, m, b], inside)), _cap_hits([a, m, b], caps))) if inside is not None else ms[0]
    return [(a, m), (m, b)]


def _cap_hits(pts, caps):
    """折れ線が当たる柱の基礎・杭頭 [(x, y, 半径)] の数。"""
    return sum(LineString(pts).distance(Point(c[:2])) < c[2] + rules.CAP_GAP for c in caps)


def _outside(pts, inside):
    """折れ線のうち、建物の外形の外に出る長さ [mm]。"""
    return LineString(pts).difference(inside).length


# 横主管の出口を外壁に取るときの探し方
EXIT_STEP = 500          # 出口の候補を外壁に沿って試す間隔 [mm]
EXIT_REACH = 4000        # 排水点の並びの端から、出口をずらしてよい範囲 [mm]
EXIT_BACK_MIN = 3000     # 売場から外壁までに通る倉庫・通路・作業室の長さの下限 [mm]。これより短い外壁は売場に面した外壁とみて使わない
EXIT_RUN_W = 1.5         # 床下の長さの重み。屋外の管は桝で掃除できるが、床下の管は掘り返せないので、床下を短くする方を重く見る
EXIT_ROOM_W = 2.0        # 作業室・冷蔵庫・便所などの床下を横切る長さの重み（倉庫と通路の床下は数えない）
CAP_SLIDE = 3000         # 柱の基礎を避けるために、出口をずらしてよい範囲 [mm] ★
CAP_SLIDE_STEP = 100     # そのときに試す間隔 [mm]
OUT_W = 100.0            # 床下の管が建物の外形の外（トラックヤードなど）へ出る長さの重み。ほかに道がないとき以外は選ばない
BACK_USES = ("workroom", "storage", "corridor", "cold", "kitchen")
CROSS_USES = ("workroom", "cold", "kitchen", "machine", "elec", "rest", "office", "toilet")


def _longest(far, g):
    """点 far から順につないだ横主管の、最も遠い点までの長さ [mm]（route のつなぎ方と同じ）。"""
    d, rest = {far: 0.0}, [p for p in g if p != far]
    while rest:
        p, c = min(((p, c) for p in rest for c in d), key=lambda pc: math.dist(*pc))
        d[p] = d[c] + abs(p[0] - c[0]) + abs(p[1] - c[1])
        rest.remove(p)
    return max(d.values())


def back_exit(plan, g, ring_d):
    """横主管1系統の出口を、作業室・倉庫の並ぶ側の外壁に取る。戻り値 (つなぐ排水点, 曲がりの点, 外壁の点)。取れなければ None。
    TRIAL の設備図は、売場の冷ケースの横主管を倉庫か通路の床下に通し、作業室側の外壁のトラップ付き桝へ出している（御所・天理嘉幡・日向日知屋・
    関片倉・桂川土居・滝沢の 機械-04）。客用出入口のある正面と、売場に面した外壁には出さない。"""
    from .store_air import front_test
    rooms = [r for r in getattr(plan, "rooms", None) or [] if r.poly is not None]
    shop = unary_union([r.poly for r in rooms if r.use == "shop"]).buffer(300)
    back = unary_union([r.poly for r in rooms if r.use in BACK_USES])
    cross = unary_union([r.poly for r in rooms if r.use in CROSS_USES])
    if shop.is_empty or back.is_empty:
        return None
    ext, front = plan.outline.exterior, front_test(plan)
    x0, y0, x1, y1 = plan.outline.bounds
    reach = (x1 - x0) + (y1 - y0)
    g = [tuple(p) for p in g]
    run = {}
    best = None
    for ax in (0, 1):                                 # 0: 横向きに出す、1: 縦向きに出す
        lo, hi = min(p[1 - ax] for p in g), max(p[1 - ax] for p in g)
        for i in range(int((hi - lo + 2 * EXIT_REACH) // EXIT_STEP) + 1):
            s = lo - EXIT_REACH + i * EXIT_STEP
            for sg in (1, -1):
                for p in {max(g, key=lambda q: sg * q[ax]), min(g, key=lambda q: abs(q[1 - ax] - s))}:
                    m = (p[0], s) if ax == 0 else (s, p[1])
                    if not shop.contains(Point(m)):
                        continue
                    e = (m[0] + sg * reach, m[1]) if ax == 0 else (m[0], m[1] + sg * reach)
                    hit = LineString([m, e]).intersection(ext)
                    hs = [(q.x, q.y) for q in getattr(hit, "geoms", [hit]) if q.geom_type == "Point"]
                    if not hs:
                        continue
                    w = min(hs, key=lambda q: math.dist(m, q))
                    ln = LineString([m, w])
                    if front(Point(w)) or ln.intersection(back).length < EXIT_BACK_MIN:
                        continue
                    if p not in run:
                        run[p] = _longest(p, g)
                    c = EXIT_RUN_W * (run[p] + math.dist(p, m) + ln.length) + EXIT_ROOM_W * ln.intersection(cross).length + ring_d(w)
                    if best is None or c < best[0]:
                        best = (c, p, m, w)
    return best and _off_caps(plan, best[1:], shop, cross, ext)


def _off_caps(plan, hit, shop, cross, ext):
    """横主管の出口か、曲がりから外壁までの管が柱の基礎・杭頭（建物条件 pile_caps）に当たるとき、管を平行にずらす。戻り値は back_exit と同じ形。
    養父の図は通り芯の真上を通り、外壁の基礎2か所と室内の柱に当たっていた。答えは2系統とも、通り芯から 0.7m 売場側へずらして出している。
    作業室などの床下 cross を横切る長さが増える向きへはずらさない（ほかの室の排水がある）。空いた所がなければ元のまま返し、計算書の点検で知らせる。"""
    from .outdoor import on_cap
    caps = getattr(plan, "pile_caps", None) or []
    p, m, w = hit
    if not caps or not on_cap(caps, w, rules.CAP_EXIT_GAP) and not _cap_hits([m, w], caps):
        return hit
    k = 1 if abs(m[1] - w[1]) < 1 else 0                 # ずらす向き（横向きの管なら y）
    under = lambda a, b: LineString([a, b]).intersection(cross).length
    found, most = [], under(m, w) + 1
    for i in range(1, int(CAP_SLIDE // CAP_SLIDE_STEP) + 1):
        for d in (i * CAP_SLIDE_STEP, -i * CAP_SLIDE_STEP):
            m2, w2 = (tuple(v + d * (j == k) for j, v in enumerate(q)) for q in (m, w))
            if ext.distance(Point(w2)) < 1 and shop.contains(Point(m2)) and under(m2, w2) <= most and not on_cap(caps, w2, rules.CAP_EXIT_GAP):
                found.append((_cap_hits([m2, w2], caps), i, m2, w2))
    return (p, *min(found, key=lambda f: f[:2])[2:]) if found else hit


CASE_SPLIT_RUN = 60000   # 床下の横主管がこれより長い組は、別々の孔へ出す2系統に分ける [mm]（1/100 で 0.6m の落差）
CASE_SHARE_RUN = 75000   # 室の排水が使った孔を冷ケースと取り合ってまで分けるのは、1系統の床下がこれより長いときだけ [mm]
                         #   （伊勢: 図の計算は 74mで、答えは分けずに倉庫の床下へまっすぐ抜いていた。91m の箕面森町は、作業室側の孔を冷ケース専用にして2系統）


def split_long(g, slv, used=()):
    """孔の指定がある店で、1つにまとまった排水点の組の横主管が長すぎるとき、いちばん間のあいた所で2つに分ける。戻り値 [組, ...]。
    箕面森町の答えは北の孔と作業室側の孔の2系統で、図は1系統91mだった。嬉野・桜井粟殿・桂川土居も2系統、御所は3系統。
    分けた組が別々の孔に当たり、長い方が元より2割以上短くなるときだけ分ける。
    used は室の排水が先に使った孔。空いた孔だけでは CASE_SHARE_RUN より長いままのときに限り、これも出口の候補に入れる（route が割り当ての見直しを知らせる）。"""
    run = lambda k, hs: (lambda p, h: _longest(tuple(p), [tuple(q) for q in k]) + abs(p[0] - h[0]) + abs(p[1] - h[1]))(*_near_hole(k, hs))
    L = run(g, slv)
    if used and L <= CASE_SHARE_RUN:
        return [g]
    slv = list(slv) + list(used)
    if len(slv) < 2 or len(g) < 4 or L <= CASE_SPLIT_RUN:
        return [g]
    best = None
    for ax in (0, 1):
        s = sorted(g, key=lambda p: p[ax])
        i = max(range(2, len(s) - 1), key=lambda i: s[i][ax] - s[i - 1][ax])
        a, b = s[:i], s[i:]
        if _near_hole(a, slv)[1] != _near_hole(b, slv)[1]:
            m = max(run(a, slv), run(b, slv))
            if m <= 0.8 * L and (best is None or m < best[0]):
                best = (m, a, b)
    return [best[1], best[2]] if best else [g]


def back_holes(plan, holes):
    """基礎梁の孔のうち、作業室・倉庫の並ぶ側の外壁にある物。正面と、売場に面した外壁の孔は冷ケースの出口に使わない
    （構造図に孔の指定がある嬉野も、2系統とも東の作業室側へ出していた。正面にも孔があったのに使っていない）。1つもなければ全部を返す。"""
    from .store_air import front_test
    ext, front = plan.outline.exterior, front_test(plan)
    back = unary_union([r.poly for r in getattr(plan, "rooms", None) or [] if r.poly is not None and r.use in BACK_USES])
    ok = []
    inner = getattr(plan, "indoor_pits", None) or []       # 建物の床下の桝は、いつも作業室・倉庫の側にある
    for h in holes:
        if tuple(h[:2]) in inner:
            ok.append(h)
            continue
        w = ext.interpolate(ext.project(Point(h[:2])))
        if not back.is_empty and back.distance(w) < 700 and not front(w):
            ok.append(h)
    return ok or holes


JOIN_FEW = 2             # この数以下の排水点しかない系統は、近くの系統につなぐ
JOIN_REACH = 12000       # つなぐ相手までの距離の上限 [mm]


def _join_small(groups, max_run=None):
    """排水点が1〜2か所だけの系統は、単独で作業室の床下を横切らせず、近くの系統へつなぐ
    （日南平野: 売場の壁際に1か所だけ離れた冷ケースを、8.9m 先の系統へ壁沿いにつなぎ、全体で2系統）。
    max_run [mm] があれば、つないだ系統の端から端までがそれを超えるときはつながない（床下の落差が取れない）。"""
    groups = [list(g) for g in groups]
    for g in sorted(groups, key=len):
        if len(g) > JOIN_FEW:
            break
        near = [(min(math.dist(p, q) for p in g for q in h), i) for i, h in enumerate(groups) if h is not g]
        if near and min(near)[0] <= JOIN_REACH:
            h = groups[min(near)[1]]
            k = [tuple(p) for p in h + g]
            if max_run and min(_longest(p, k) for p in k) > max_run:
                continue
            h.extend(g)
            groups = [k for k in groups if k is not g]
    return groups


def _near_hole(g, holes):
    """排水点の組 g から直角に曲がって届く長さが最も短い (排水点, 孔)。"""
    return min(((p, h) for p in g for h in holes), key=lambda t: abs(t[0][0] - t[1][0]) + abs(t[0][1] - t[1][1]))


def _by_hole(groups, slv):
    """床下で1本にまとめる系統ごとの排水点 {出口の孔: [排水点, ...]}。"""
    by = {}
    for g in _join_small(groups):
        by.setdefault(_near_hole(g, slv)[1], []).extend(g)
    return by


def wanted_holes(plan, pts, holes):
    """空いている基礎梁の孔 holes のうち、冷ケースの横主管が出口に使う孔。室の排水を後から分けるときに、先に取らないための物。"""
    slv = back_holes(plan, [tuple(p) for p in holes]) if holes and pts else []
    if not slv:
        return []
    return sorted({_near_hole(k, slv)[1] for g in _by_hole(_cluster(pts, rules.CASE_CLUSTER * 1000), slv).values() for k in split_long(g, slv)})


def route(R, plan, pts, sleeves=None, riser_fl=None, main_min=None, proposed=False, used=()):
    """排水点を近いものどうし床下横主管にまとめ、最寄りの外壁から屋外へ出す。戻り値 [(外壁の出口, 負荷)]。
    sleeves（構造図の基礎梁貫通孔）があれば、外壁の出口はその孔に限る（ドリームホープ館: 冷ケースの横主管は
    1通り・B通りの孔から屋外の桝へ。孔の外の桝はトラップ付き）。"""
    ext, inside = plan.outline.exterior, plan.outline.buffer(300)
    caps = [tuple(c) for c in getattr(plan, "pile_caps", None) or []]
    outs = []
    vp = main_min or rules.CASE_DRAIN_MIN      # main_min: 主管の最小（TRIAL 100A。立上りは施主標準の印があるので重ねて描かない）
    slv = [tuple(p) for p in (sleeves or [])]
    if slv and main_min:
        slv = back_holes(plan, slv)
    n_back = 0                                 # 作業室・倉庫側の外壁へ出した系統の数
    groups = _cluster(pts, rules.CASE_CLUSTER * 1000)
    if slv and main_min:                       # 同じ孔から出る系統は、床下で1本にまとめる（嬉野の設備図は北側と南側の2系統）
        by = _by_hole(groups, slv)
        used = [h for h in back_holes(plan, slv + [tuple(p) for p in used]) if h not in slv] if used else []
        groups = []
        for g in by.values():
            ks, hs = split_long(g, slv), slv
            if len(ks) == 1 and len(split_long(g, slv, used)) > 1:
                ks, hs = split_long(g, slv, used), slv + used
            groups += [(k, hs) for k in ks]
        both = sorted({h for k, hs in groups for h in [_near_hole(k, hs)[1]] if h in used})
        if both:
            R.warnings.append(f"冷ケースの横主管を1系統にすると床下が {CASE_SPLIT_RUN // 1000}m を超えるので、系統を分けました。出口の孔 {'・'.join(f'({x:.0f}, {y:.0f})' for x, y in both)} は、室の排水にも割り当てた孔です。"
                              "1つの孔に2本は通せないので、室の排水を隣の孔か屋内の合流にまとめて孔を空けるか、孔を足すかを、構造設計者と決めてください（箕面森町の設備図は、作業室側の孔1つを冷ケース専用にしていた）。")
    else:
        if main_min:                           # 孔の指定がない店も、離れた1〜2か所は近くの系統へつなぐ（大町・都農の設備図は2系統で、図は4系統だった）
            groups = _join_small(groups, CASE_SPLIT_RUN)
        groups = [(g, slv) for g in groups]
    all_ = slv
    for g, slv in groups:
        # 外壁に最も近い点から出す。放流先（公設桝）が分かっていれば、床下の横主管＋外周の屋外管の合計が短くなる外壁から出す
        # （鳥取大杙 機械-04: 売場の冷ケース横主管は床下でバックヤードを横切り、公設桝のある西側の外壁へ出ている）
        far = min(g, key=lambda p: ext.distance(Point(p)))
        q = ext.interpolate(ext.project(Point(far)))
        wall, bend = (q.x, q.y), None
        site = getattr(plan, "site", None) or {}
        sew = site.get("sewer_relay") or site.get("sewer")      # 中継ポンプ槽のある店は、外周の管は公共桝ではなく槽へ流れる（新唐津 機械-04: 2系統とも槽のある作業室側の外壁へまっすぐ出る）
        if sew:
            Lr = ext.length
            ss = ext.project(Point(sew))
            def ring_d(pt):
                d_ = abs(ext.project(Point(pt)) - ss)
                return min(d_, Lr - d_)
            best = None
            for p in g:
                for qq in (ext.interpolate(ext.project(Point(p))), ext.interpolate(ss)):
                    w_ = (qq.x, qq.y)
                    c = abs(p[0] - w_[0]) + abs(p[1] - w_[1]) + ring_d(w_) + OUT_W * sum(_outside(s, inside) for s in _l(p, w_, inside))
                    if best is None or c < best[0]:
                        best = (c, p, w_)
            far, wall = best[1], best[2]
            hit = None if slv else back_exit(plan, g, ring_d)
            if hit:
                far, bend, wall = next(p for p in g if tuple(p) == hit[0]), hit[1], hit[2]
                n_back += 1
        if slv:
            far, wall = _near_hole(g, slv)
            from .outdoor import exit_at
            wall = exit_at(plan, wall)
            if main_min:                        # 外壁（基礎梁）に沿って長く走らせず、孔へまっすぐ当てる（嬉野・御所の設備図は売場の端で縦に集め、作業室の間を横へ抜く）
                d = 100.0
                along_x = any(abs(ext.distance(Point(wall[0] + s_ * d, wall[1]))) < 1 for s_ in (1, -1))
                m = (wall[0], far[1]) if along_x else (far[0], wall[1])
                if _outside([tuple(far), m, wall], inside) < 1:
                    bend = m
        # 外壁に近い順に、すでにつながった点の最寄りへ枝をつなぐ（最小全域木）
        done, segs = [far], []
        rest = [p for p in g if p is not far]
        load = {tuple(far): rules.CASE_DRAIN_DFU}
        while rest:
            p, c = min(((p, c) for p in rest for c in done), key=lambda pc: math.dist(*pc))
            sz, sl = sizing.drain_size(rules.CASE_DRAIN_DFU, vp if len(g) > 1 else rules.CASE_DRAIN_MIN)
            segs += [(a, b, f"D 冷ケース {sz}A {sl} 床下") for a, b in _l(p, c, inside, caps)]
            done.append(p); rest.remove(p)
        tot = rules.CASE_DRAIN_DFU * len(g)
        sz, sl = sizing.drain_size(tot, vp)
        segs += [(a, b, f"D 冷ケース {sz}A {sl} 床下") for a, b in ([(a, b) for a, b in ((far, bend), (bend, wall)) if math.dist(a, b) > 1] if bend else _l(far, wall, inside, caps))]
        R.routes.setdefault("D", []).append(Route("D", wall, [], segs))
        lab = f"冷ケース排水立上り VP65A FL+{riser_fl}（ピット内）" if riser_fl else "冷ケース排水（ピット内）"
        for p in g if not main_min else []:
            R.sources.setdefault((round(p[0]), round(p[1])), []).append(lab)
        if slv or main_min:        # 屋外の桝はトラップ付き（日向日知屋 機械-04 の桝17・18・30）
            R.sources.setdefault((round(wall[0]), round(wall[1])), []).append("トラップ付き桝（冷ケース排水・臭気止め）")
        outs.append((wall, tot))
    R.warnings.append(f"冷ケースの排水 {len(pts)} 箇所（ピット内 VP{rules.CASE_DRAIN_MIN}A）を近いものどうし"
                      f"床下の横主管 {len(outs)} 系統にまとめ、"
                      + ("倉庫か通路の床下を通して作業室・倉庫側の外壁から" if n_back == len(outs) else "作業室・倉庫側の外壁の孔（正面と売場側の孔は使わない）から" if all_ and main_min and len(all_) < len(sleeves) else "放流先までの合計が短くなる外壁から") + "屋外の排水管へ出しました"
                      "（油脂を含まないのでグリース阻集器は通さない。冷ケースのトラップ・間接排水は機器側で確認）。"
                      + (f"立上りは冷ケース図の記載どおり VP65A FL+{riser_fl} です。" if riser_fl and not main_min else "")
                      + ("外壁の出口は" + ("設備側で提案した孔" if proposed else "構造図の基礎梁貫通孔") + "に限り、孔の外の桝はトラップ付きとしました（ドリームホープ館 機械-12 の「T」桝）。" if slv else ""))
    return outs


def risers(R, pts, riser_fl=None, main=False):
    """施主標準（TRIAL）: 売場内の冷ケース1次側排水は別途工事。設備工事は立上り（VP65A キャップ止め FL+100）まで。
    高さは設備図の FL+100 に合わせる。冷ケース図の FL+40 等は冷ケース工事側の寸法（宮田・名古屋秋葉とも、冷ケース図 FL+40 に対し設備図は FL+100）。"""
    from . import owner_std
    h = 100
    lab = owner_std.CASE_RISER_LABEL
    for p in pts:
        R.sources.setdefault((round(p[0]), round(p[1])), []).append(lab)
    R.warnings.append(f"冷ケースの排水立上り {len(pts)} 箇所を VP65A キャップ止め（FL+{h}{f'。冷ケース図は FL+{riser_fl}' if riser_fl and riser_fl != h else ''}）としました。売場内の冷ケース1次側排水管"
                      + ("は別途工事です。床下の横主管は屋外の桝まで描きました（上熊本・おいらせ・日向日知屋・下関長府・桂川土居の設備図）。" if main else
                         "（床下横主管・屋外への接続）は別途工事のため作図していません（TRIAL標準。草津矢橋・郡山八山田の設備図）。"))
