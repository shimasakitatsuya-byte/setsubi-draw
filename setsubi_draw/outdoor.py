"""平屋の屋外配管（外周の排水・雨水・給水引込み）。

2026-12-16 利府店の設計図との答え合わせで分かったことを反映:
- 外周を自然流下させると、遠い系統は公設汚水桝より深くなる → 桝ごとに管底深さを計算し、
  届かない系統は屋外の汚水ポンプ槽（PU）に集めて圧送する（利府 PU-1×2、圧送管75A）。
- グリース阻集器は作業室の雑排水を集めた位置（作業室の近く）に置き、その下流を汚水と合流させる（利府 TZ-1 東側）。
- 雨水は竪樋から外周の雨水管・雨水桝で公設雨水桝（または側溝）へ（利府 A01〜A33）。
- 給水は量水器から建物外周を地中で回し、器具群の近くで引き込む（売場の天井・防火区画を通さない）。
"""
from __future__ import annotations

import math
import re

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import substring, unary_union

from . import modes, owner_std, rules, sizing
from .model import Route


RELAY_AWAY = 3000.0         # 中継ポンプ槽の位置が外周の管からこれより離れていれば、槽までの管を足す [mm]


def _off(plan, key, default):
    """外壁からの離れ [m]。建物条件（敷地境界が近い店）があればそれを使う。"""
    return getattr(plan, key, 0) or default


def ring_of(plan, offset_m):
    """外壁から offset_m 外側の外周線（1m未満の凹凸はならす）。"""
    from shapely.validation import make_valid
    wall = make_valid(plan.outline)
    # 外へ突き出た薄い塀（トラックヤードの目隠し壁など。厚さ 1m 未満）は外周に数えない。管は塀の先を回らず付け根を通す（草津矢橋 機械-04 の桝21の先）
    core = wall.buffer(-500, join_style=2).buffer(500, join_style=2)
    if core.geom_type == "Polygon" and not core.is_empty and core.area > 0.97 * wall.area:
        wall = core
    poly = wall.buffer(offset_m * 1000, join_style=2).simplify(400)
    if poly.geom_type == "MultiPolygon":
        poly = max(poly.geoms, key=lambda g: g.area)
    # 幅 10m 以下の切欠き（トラックヤード・荷捌の凹み等）は埋めて、その下（屋外の舗装下）を通す。
    # 鳥取大杙: 外周線がトラックヤードの凹みに沿って入り込み、汚水管が約50m遠回りしてポンプ槽が必要と判定していた
    # （機械-04 では西側の汚水主管はトラックヤード脇を直線で通り、全て自然流下）
    cl = poly.buffer(5000, join_style=2).buffer(-5000, join_style=2)
    if cl.geom_type == "Polygon" and not cl.is_empty and poly.area <= cl.area < poly.area * 1.15:
        poly = cl.simplify(400)
    sm = poly.buffer(500, join_style=2).buffer(-1000, join_style=2).buffer(500, join_style=2)
    if sm.geom_type == "MultiPolygon":
        sm = max(sm.geoms, key=lambda g: g.area)
    if sm.geom_type == "Polygon" and not sm.is_empty and sm.area > 0.9 * poly.area:
        return sm.exterior
    return poly.exterior


class Ring:
    def __init__(self, ring):
        self.r = ring
        self.L = ring.length
        self.units = []                   # 管の向きを決めるときに避ける屋外機 [(x, y)]。中継ポンプ槽の位置を決めるときに unit_row を入れる（_relay_point）
        self.unit_row = []
        cs = list(ring.coords[:-1])
        self.verts = []
        for i, c in enumerate(cs):        # 屈曲点（30°以上向きが変わる頂点）
            a, b = cs[i - 1], cs[(i + 1) % len(cs)]
            v1 = (c[0] - a[0], c[1] - a[1]); v2 = (b[0] - c[0], b[1] - c[1])
            n1, n2 = math.hypot(*v1), math.hypot(*v2)
            if n1 > 1 and n2 > 1 and (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2) < math.cos(math.radians(30)):
                self.verts.append(ring.project(Point(c)))

    def proj(self, xy):
        return self.r.project(Point(xy))

    def pt(self, s):
        q = self.r.interpolate(s % self.L)
        return (q.x, q.y)

    def fwd(self, s, t):
        """s から t へ進む向き（True = 座標の増える向き）と距離（短い方）。"""
        f = (t - s) % self.L
        return (f <= self.L - f), min(f, self.L - f)

    def arc_pts(self, s, t, fwd):
        """s→t の弧上の点列（向き指定）。"""
        L = self.L
        if fwd:
            e = s + ((t - s) % L)
        else:
            e = s - ((s - t) % L)
        lo, hi = min(s, e), max(s, e)
        pts = []
        # 2周分の線上で切り出す
        k0 = math.floor(lo / L)
        for k in range(k0, math.floor(hi / L) + 1):
            a, b = max(lo, k * L), min(hi, (k + 1) * L)
            if b - a < 1:
                continue
            g = substring(self.r, a - k * L, b - k * L)
            cs = list(g.coords) if g.geom_type == "LineString" else [g.coords[0]]
            if pts and cs and math.dist(pts[-1], cs[0]) < 1:
                cs = cs[1:]
            pts += cs
        if not fwd:
            pts = pts[::-1]
        return pts

    def on_arc(self, x, s, t, fwd):
        """x が s→t の弧（向き fwd）上にあるか。"""
        L = self.L
        if fwd:
            return (x - s) % L <= (t - s) % L + 1e-6
        return (s - x) % L <= (s - t) % L + 1e-6


def on_cap(caps, p, gap=0.0):
    """点 p が柱の基礎・杭頭 caps [(x, y, 半径)] の円から gap [mm] 以内にあるか。"""
    return any(math.dist(p, c[:2]) < c[2] + gap for c in caps)


def rain_way(rg, s, t, yards):
    """雨水の主管を竪樋 s から放流先 t へ回す向きと距離（Ring.fwd と同じ形）。設計GLより低い荷受場を横切る向きは、反対に回れるなら使わない
    （雲南加茂: 裏の右端の竪樋1本が、GL-0.85m のトラックヤードを浅い管で横切っていた）。"""
    f = (t - s) % rg.L
    ways = [(True, f), (False, rg.L - f)]
    if yards:
        hit = lambda w: any(LineString(q).intersects(box(*y["box"])) for y in yards for q in [rg.arc_pts(s, t, w[0])] if len(q) > 1)
        ways = [w for w in ways if not hit(w)] or ways
    return min(ways, key=lambda w: w[1])


def along_wall(plan, p, qs):
    """点 p から、点 qs のうちいちばん近いものまでの、外周の管に沿った長さ [mm]。"""
    rg = Ring(ring_of(plan, _off(plan, "sewer_offset", rules.PERIM_OFFSET)))
    return min(rg.fwd(rg.proj(p), rg.proj(q))[1] for q in qs)


def _pits_on(rg, a, b, fwd, size, gap_m=0.0):
    """弧 a→b に置く中間桝（管径×120以内。gap_m があればその間隔以内）と屈曲点の桝。"""
    d = ((b - a) % rg.L) if fwd else ((a - b) % rg.L)
    out = []
    step = min(size * 120, gap_m * 1000) if gap_m else size * 120
    k = int(d // step)
    for i in range(1, k + 1):
        out.append(rg.pt(a + (d * i / (k + 1)) * (1 if fwd else -1)))
    for v in rg.verts:
        if rg.on_arc(v, a, b, fwd) and abs((v - a) % rg.L) > 1 and abs((b - v) % rg.L) > 1:
            out.append(rg.pt(v))
    return out


def _gap_score(rg, a, glen, obstacles):
    """空き区間の評価: 長さ。隣地境界線・冷凍機置場などの文字が区間の近く（10m以内）にあれば、そこは管を敷きにくい
    （境界との離れが取れない・機器基礎がある）ので2倍に評価して空き区間に選ばれやすくする（ドリームホープ館の東側）。"""
    if rg.units and sum((rg.proj(u) - a) % rg.L <= glen for u in rg.units) >= UNIT_ROW:
        return glen * UNIT_WEIGHT
    if obstacles and glen > 0:
        n = max(4, int(glen / 2000))
        for i in range(n + 1):
            p = rg.pt(a + glen * i / n)
            if any(math.dist(p, q) <= 10000 for q in obstacles):
                return glen * 2
    return glen


UNIT_ROW = 6             # 空き区間に屋外機がこの台数以上並ぶときは、管を敷きにくい所とみる
UNIT_WEIGHT = 3          # そのときの空き区間の評価の倍率。1か所をよければ済むキュービクルなどの文字（2倍）より重く見る（伊勢は、キュービクルのある裏の左の角へ集めていた）
UNIT_NEAR = 3000         # 外周の管から屋外機までがこの距離以内なら、管の上に並んでいるとみる [mm]


def _unit_row(rg, plan):
    """外周の管のすぐ前の地面に並ぶ、空調の屋外機 [(x, y)]。"""
    return [u for u in getattr(plan, "ground_units", None) or [] if rg.r.distance(Point(u)) <= UNIT_NEAR]


def _trunk_dirs(rg, sink, outlets, obstacles=None):
    """外周に沿った管の総延長が最小になる流れの向き: 出口と放流先を外周順に並べ、いちばん長い空き区間（管を
    敷かない区間）を切り、各出口はその区間を通らない向きに流す（ドリームホープ館 機械-12: 北→西→南と回る1本の
    幹線で全ての孔を拾い、出口のない東側には管を敷かない）。"""
    ss = sorted({s for s, _ in outlets} | {sink})
    if len(ss) < 2:
        return [(s, w, *rg.fwd(s, sink)) for s, w in outlets]
    gaps = [(((ss[(i + 1) % len(ss)] - ss[i]) % rg.L) or rg.L, ss[i]) for i in range(len(ss))]
    glen, g0 = max(gaps, key=lambda g: _gap_score(rg, g[1], g[0], obstacles))
    gmid = (g0 + glen / 2) % rg.L
    out = []
    for s, w in outlets:
        fwd = not rg.on_arc(gmid, s, sink, True)
        d = ((sink - s) % rg.L) if fwd else ((s - sink) % rg.L)
        out.append((s, w, fwd, d))
    return out


def _relay_point(rg, pos, sink, trunk, obst):
    """中継ポンプ槽の位置。出口がどれも同じ向きに流れるときは、最後に流れ込む桝のすぐ下流に置き、残りは圧送する（山鹿・須恵旅石・嬉野の設備図）。
    両側から流れ込むときは近くの建物の角、最後の桝から公共桝側の端までが近いときは、これまでどおり端に置く（関片倉）。
    外壁の前に屋外機が並ぶ面には、圧送管も自然流下の管も通さない向きを選ぶ（掘り返せなくなるため）。伊勢の設備図は、屋外機13台が並ぶ右の壁を避け、
    公共桝（裏の右の角）と反対の裏の左の角に槽を置き、裏の壁に沿って圧送していた。右の壁を回る方が約25m短い（1店だけの根拠）。"""
    rg.units = rg.unit_row
    dirs = _trunk_dirs(rg, sink, pos, obst) if trunk else [(s, w, *rg.fwd(s, sink)) for s, w in pos]
    s, _, fwd, d = min(dirs, key=lambda q: q[3], default=(sink, 0, True, 0.0))
    step = rules.RELAY_AFTER * 1000
    if len({q[2] for q in dirs}) > 1:           # 両側から流れ込む: 建物の角が近ければ、2つの壁の管が出会う角に置く（雲南加茂: 桝1〜10 と 11〜22 が右前の角の桝23で出会い、すぐ下流にポンプ槽）
        c = min(rg.verts, key=lambda v: rg.fwd(sink, v)[1], default=None)
        ok = c is not None and rg.fwd(sink, c)[1] <= rules.RELAY_CORNER * 1000 and not any(math.dist(rg.pt(c), o) < step for o in obst or [])
        return rg.pt(c if ok else sink)
    if d < 3 * step:
        return rg.pt(sink)
    p = rg.pt(s + step if fwd else s - step)
    return rg.pt(sink) if any(math.dist(p, o) < step for o in obst or []) else p


def _spare_holes(rg, holes, used):
    """排水の出口にしていない基礎梁の孔の、外周上の位置。PIT_HOLE_MERGE 以内に並ぶ孔は1つの桝で受け、出口の桝のすぐ脇の孔は
    その桝で受ける（苫小牧錦岡: 構造図 S-21 で 0.8〜0.9m 間隔の孔2つに、機械-04 の桝は1つ）。"""
    near = lambda a, b: min((a - b) % rg.L, (b - a) % rg.L) <= rules.PIT_HOLE_MERGE * 1000
    out = []
    for s in sorted(rg.proj(h) for h in holes):
        if not any(near(s, u) for u in list(used) + out):
            out.append(s)
    return out


def slope_text(s):
    """勾配の計算値を図の文字にする: 0.01 → 1/100、1/150 → 1/150、0.017 → 1.7/100。"""
    n = round(1 / s)
    return f"1/{n}" if abs(s * n - 1) < 1e-3 else f"{s * 100:g}/100"


def gravity_net(R, rg, sink, outlets, label_prefix="D", trunk=False, obstacles=None, min_size=None, pit_gap=0.0, holes=None, slope_set=0.0):
    """outlets = [(s, w)] を弧に沿って sink（位置 s）へ自然流下で集める。区間ごとに負荷を積み上げて管径を決める。
    trunk=True なら、出口ごとの最短の向きではなく、外周の管の総延長が最小になる向き（1本の幹線）で流す。
    holes = 出口にしていない基礎梁の孔の位置 [s]。管がその前を通る孔にだけ桝を置く（管は延ばさない）。
    戻り値: (区間リスト, 桝座標リスト, 最大延長[m])"""
    segs, pits = [], []
    if not outlets:
        return segs, pits, 0.0
    dirs = _trunk_dirs(rg, sink, outlets, obstacles) if trunk else [(s, w, *rg.fwd(s, sink)) for s, w in outlets]
    holes = set(holes or [])
    brk = sorted({s for s, _ in outlets} | {sink} | set(rg.verts) | holes)
    brk = brk + [brk[0] + rg.L]
    maxlen = max(d for _, _, _, d in dirs) / 1000
    for a, b in zip(brk[:-1], brk[1:]):
        if b - a < 1:
            continue
        mid = (a + b) / 2 % rg.L
        w = 0.0
        fw_any = None
        for s, ws, fwd, _ in dirs:
            if rg.on_arc(mid, s, sink, fwd):
                w += ws
                fw_any = fwd
        if w <= 0:
            continue
        size, slope = sizing.drain_size(w, min_size or rules.PERIM_MIN)
        if slope_set:
            slope = slope_text(slope_set)      # 建物条件 outdoor_drain_slope。深さの計算と同じ勾配を書く
        elif min_size and size == min_size:
            slope = "1/100"      # 屋外の主管は 1/100（宅地内。答えの 150φ も 1/100）
        pts = rg.arc_pts(a % rg.L, b % rg.L, True)
        for p, q in zip(pts[:-1], pts[1:]):
            segs.append((p, q, f"{label_prefix} {size}A {slope}"))
        pa, pb = (a, b) if fw_any else (b, a)
        pits += _pits_on(rg, pa % rg.L, pb % rg.L, fw_any, size, pit_gap)
        if pa % rg.L in holes:          # 上流側の端が孔（管の末端の先の孔には置かない）
            pits.append(rg.pt(pa))
    pits += [rg.pt(s) for s, _ in outlets]
    return segs, pits, maxlen


def _pipe_at(R, xy):
    """外壁の出口 xy まで室内を来た排水管の太さ [A]。なければ 0。
    出口が建物の入隅にあると、室内の管の端が格子に合わせて数百mmずれる。そのときは、この出口から出る系統のいちばん太い管とする（嬉野の倉庫の角: 100Aの先が75Aになっていた）。"""
    sizes = lambda near: max((int(m.group(1)) for rt in R.routes.get("D", []) for p, q, lab in rt.segments
                if near(rt, p, q) for m in [re.search(r"(\d+)A", lab)] if m), default=0)
    return sizes(lambda rt, p, q: min(math.dist(p, xy), math.dist(q, xy)) < 1) or sizes(lambda rt, p, q: math.dist(rt.source, xy) < 1)


TANK_DRAIN = "受水槽の水抜き・オーバーフロー"


PICK_PIT_DEEP = 1.2       # 候補の人孔・桝の、ふたから管底までの深さの仮定 [m]


def pick_sewer(plan, cond):
    """建物条件 sewer_candidates から公共桝の位置を選ぶ。戻り値 ((x, y), 管底の深さ [m], 説明)。候補がないか、sewer が決まっていれば None。
    荷受場のある倉庫の側に近い順に見て、建物の外周の半分と候補までの長さを 1/100 で下げて届く、最初の物。どれも届かなければ、いちばん深い物。"""
    c = [(float(v[0]), float(v[1]), float(v[2]), v[3] if len(v) > 3 else "人孔") for v in getattr(cond, "sewer_candidates", None) or []]
    if not c or (cond.site_points or {}).get("sewer") or getattr(plan, "outline", None) is None:
        return None
    back = [r.poly for r in plan.rooms if r.use in ("workroom", "storage", "corridor", "cold")]
    store = [r.poly for r in plan.rooms if r.use == "storage"]          # 荷受場（トラック出入口）は倉庫の側にある
    m = unary_union(store or back).centroid if store or back else plan.outline.centroid
    ring = plan.outline.exterior
    need = lambda v: 0.45 + (ring.length / 2 + ring.distance(Point(v[:2]))) / 1000 / 100
    c.sort(key=lambda v: m.distance(Point(v[:2])))
    ok = [v for v in c if PICK_PIT_DEEP - v[2] >= need(v)]
    x, y, gl, nm = ok[0] if ok else min(c, key=lambda v: v[2])
    d = PICK_PIT_DEEP - gl
    return (x, y), round(d, 2), (f"公共桝の位置がどの図にもないため、現況測量図の候補 {len(c)} か所から、倉庫（荷受場）に近く自然流下で届く「{nm}」（ふた GL{gl:+.2f}m、管底 GL-{d:.2f}m と仮定）を選びました。"
                                 + ("" if ok else "どの候補も自然流下では届かない計算です。") + "下水道の台帳で位置と深さを確かめてください。")


def drain(R, plan, outlets, grease=None, label="汚水・雑排水", sewer_depth=None, frost_depth=0.0, septic=False, slope=0.0,
          existing=False, trunk=False, extra=None, perim_min=None, start_depth=0.0, start_note="", pit_gap=0.0, holes=None, deep=None):
    """平屋の屋外排水。deep = ほかより深い出口 [((x, y), 管底 m)]。outlets / grease = [((x, y) 外壁の出口, 負荷DFU)]。
    grease（油脂を含む作業室の雑排水）は作業室の近くの屋外GTに集め、GTの出口を汚水系に合流させる。"""
    S = slope or rules.OUT_SLOPE          # 屋外汚水管の勾配（配置図の注記があればその値。郡山八山田 1.7/100）
    if not outlets and not grease:
        return
    rg = Ring(ring_of(plan, _off(plan, "sewer_offset", rules.PERIM_OFFSET)))
    rg.unit_row = _unit_row(rg, plan)
    notes = []
    pump_a = owner_std.RELAY_PIPE if getattr(plan, "single_relay", False) else rules.PUMP_PIPE
    site = getattr(plan, "site", None) or {}
    road = [t for t in list(plan.texts) + list(getattr(plan, "other_texts", [])) if "道路境界" in t.text]
    pos = [(rg.proj(xy), w) for xy, w in outlets]
    # 同じ敷地の他の建物の排水が合流する点（建物条件 site_buildings の join）。外周の管に負荷を足す
    for xy, w, nm in (extra or []):
        q = rg.pt(rg.proj(xy))
        pos.append((rg.proj(xy), w))
        R.routes.setdefault("D", []).append(Route("D", tuple(xy), [], [(tuple(xy), q, f"D {nm}排水管 合流")]))
        if nm == TANK_DRAIN:
            R.sources.setdefault((round(xy[0]), round(xy[1])), []).append(f"トラップ付き桝（{nm}・間接排水）")
            notes.append(f"屋外の{nm}は、排水口空間をとった間接排水で受け、そばのトラップ付き桝から外周の汚水管へつなぎました（橿原豊田の設備図の桝1と同じ形。1店だけの根拠）。"
                         "雨水へ流してよいかと、桝の位置を確認してください。")
            continue
        R.sources.setdefault((round(xy[0]), round(xy[1])), []).append(f"{nm}からの排水（合流 {w:.0f} DFU）")
        notes.append(f"同じ敷地の {nm} の排水（{w:.0f} DFU）を外周の排水管に合流させ、管径に含めました（建物条件 site_buildings）。")
    for xy, w in list(outlets) + list(grease or []):     # 外壁の出口 → 外周の桝
        q = rg.pt(rg.proj(xy))
        size, sl = sizing.drain_size(w, max(75, _pipe_at(R, xy)))        # 室内から来た管より細くしない（排水は下流で細くしない）
        R.routes.setdefault("D", []).append(Route("D", xy, [], [(xy, q, f"D {size}A {sl}")]))
    # ---- グリース阻集器: 油脂系統を作業室の近く（負荷の重心の出口）に集める
    if grease:
        gp = sorted([(rg.proj(xy), w) for xy, w in grease])
        # 屋外1台にまとめる（2026-12-16 ユーザー決定）。集める管が GT_COLLECT_MAX を超える場合は注意を出す
        if len(gp) > 1:
            gaps = [((gp[(i + 1) % len(gp)][0] - gp[i][0]) % rg.L, i) for i in range(len(gp))]
            st = (max(gaps)[1] + 1) % len(gp)
            gp = gp[st:] + gp[:st]
        groups, cur = [], []
        for q in gp:
            cur.append(q)
        if cur:
            groups.append(cur)
        mlen = 0
        for grp in groups:
            sc = min((s_ for s_, _ in grp), key=lambda c: sum(w * rg.fwd(s_, c)[1] for s_, w in grp))
            segs, pits, ml = gravity_net(R, rg, sc, [(s_, w) for s_, w in grp if abs(s_ - sc) > 1], slope_set=slope)
            mlen = max(mlen, ml)
            R.routes.setdefault("D", []).append(Route("D", rg.pt(sc), [], segs))
            for p in pits:
                R.sources.setdefault((round(p[0]), round(p[1])), []).append("屋外桝（雑排水）")
            gxy = rg.pt(sc)
            R.sources.setdefault((round(gxy[0]), round(gxy[1])), []).append("GT グリース阻集器（屋外・埋込形）")
            pos.append((sc, sum(w for _, w in grp)))
        notes.append(f"作業室の油脂を含む排水（{len(grease)} 系統）は作業室の近くの屋外グリース阻集器 {len(groups)} 台に集め"
                     f"（集める管の最長 {mlen:.0f}m）、阻集器を出てから汚水系に合流させました（昭50建告1597号第2第四号。"
                     "汚水は阻集器に入れない。容量は SHASE-S217 により器具・使用状況から選定）。")
        if mlen > rules.GT_COLLECT_MAX:
            notes.append(f"油脂系統を阻集器へ集める屋外管が {mlen:.0f}m と長く（目安 {rules.GT_COLLECT_MAX:.0f}m）、"
                         "管内で油脂が冷えて固まるおそれがあります。勾配を確保し掃除口を増やすか、"
                         "作業室のまとまりごとに阻集器を分ける案も検討してください。")
    # ---- 放流先
    via = [tuple(map(float, v)) for v in site.get("sewer_via") or []]     # 最終桝から公共桝までに通る点（隣地をよける店。天理嘉幡）
    way = lambda p: list(zip([p] + via, via + [tuple(site["sewer"])]))
    if site.get("sewer"):
        sD = rg.proj(via[0] if via else site["sewer"]); why = "浄化槽（配置図）" if septic else f"公設汚水桝（仮。{site['assumed']}）" if site.get("assumed") else "公設汚水桝（配置図）"
    elif road:
        rx = sum(t.x for t in road) / len(road); ry = sum(t.y for t in road) / len(road)
        sD = rg.proj((rx, ry)); why = "道路境界線側の最終桝"
    elif site.get("roads"):
        # 配置図の道路境界線のうち、器具群からの外周延長の合計が最小になる側に最終桝（公設桝は前面道路にある）
        cands = [rg.proj(xy) for xy in site["roads"]]
        sD = min(cands, key=lambda c: sum(w * rg.fwd(s, c)[1] for s, w in pos))
        why = "道路境界線側（配置図）の最終桝"
    else:
        sD = min((s for s, _ in pos), key=lambda c: sum(w * rg.fwd(s, c)[1] for s, w in pos))
        why = ("仮の最終桝（接続先の既設排水桝の位置が資料にないため外周延長が最小の位置に仮置き。既設桝の位置・管底を現地・既存図で確認するまで確定しない）"
               if existing else
               "仮の最終桝（公設汚水桝の位置が資料にないため外周延長が最小の位置に仮置き。下水道台帳・配置図で位置と深さを確認するまで確定しない）")
    # ---- 深さの照合: 起点の管底 + 勾配×延長 が公設桝の管底より深くなる出口は、ポンプで圧送する
    # 起点の管底: 標準 0.6m。寒冷地は管の上端が凍結深度より深くなるよう 凍結深度＋0.15m（100A管＋余裕）
    start = max(rules.PIT_START_DEPTH, (frost_depth or 0) + 0.15, start_depth or 0)
    R.sewer_profile = (start, S)       # 自動の点検で、屋外の管の途中の深さを出すのに使う
    if start_depth and start_note:
        notes.append(f"屋外排水の起点の管底は設計GL-{start:.2f}m としました（{start_note}）。")
    # 浄化槽（大型の合併浄化槽）は原水ポンプ槽を内蔵するので、流入の深さで建物側の汚水ポンプを決めない
    # （伊達保原 浄化槽設備図: ダイカン DTR-D2 480人槽 原水ポンプ槽付き、流入管底 GL-1.53）
    given = sewer_depth or site.get("sewer_depth")
    known = None if septic else given
    depth = known or 99.0          # 公設桝の深さが分からないときはポンプを決めず、必要な深さを報告する
    conn = 0.0
    if known and site.get("sewer"):
        # 最終桝から公設桝までの接続管（取付管）も同じ勾配で下がる分を差し引く
        conn = sum(math.dist(a, b) for a, b in way(rg.pt(sD))) / 1000
        depth = known - S * conn
    # 冷ケースの梁下通しのように起点より深い出口は、深い分だけ届く延長が短い {外周の位置: 短くなる延長 mm}
    lost = {}
    for a_, d_ in deep or []:
        k_ = rg.proj(a_)
        lost[k_] = max(lost.get(k_, 0.0), (d_ - start) / S * 1000, 0.0)
    R.sewer_deep = [(rg.pt(k_), start + S * v_ / 1000) for k_, v_ in lost.items() if v_ > 0]      # 自動の点検で、荷受場を通る管の深さに数える
    obst = [(t.x, t.y) for t in list(plan.texts) + list(getattr(plan, "other_texts", []))
            if any(k in t.text for k in ("隣地境界", "冷凍機置場", "室外機置場", "キュービクル"))]
    # 冷凍機の基礎など、上から掘り返せない範囲を避ける（都農の答え: 建物の角の先を回って浄化槽へ入れ、冷凍機置場の下を通さない）
    around = None                          # 避ける範囲を回った道の全長 [mm]（いちばん遠い出口から放流先まで）
    if getattr(plan, "sewer_avoid", None) and site.get("sewer") and not via and not site.get("sewer_relay"):
        got = _avoiding(plan, rg, pos, tuple(site["sewer"]), sD, lost, trunk, obst)
        if got:
            around = got[2]
            if got[0] != sD or got[1]:
                sD, via = got[:2]
                notes.append("最終桝から放流先までの管は、冷凍機置場などの避ける範囲（建物条件 sewer_avoid）と建物の下を通らない、いちばん短い道にしました（都農の設備図と同じ考え方）。")
                if known:
                    conn = sum(math.dist(a, b) for a, b in way(rg.pt(sD))) / 1000
                    depth = known - S * conn
        else:
            notes.append("最終桝から放流先までの管は、避ける範囲（建物条件 sewer_avoid）を通らない道が見つからないため、まっすぐ引きました（要確認）。")
    # 平面図・配置図に「汚水ポンプ槽」が描かれていれば、その位置を中継点として使う（郡山八山田 A-101/A-09: 北・南の2か所）。
    # 各出口は外周延長で最も近い行き先（最終桝またはポンプ槽）へ自然流下し、ポンプ槽からは圧送管で最終桝へ送る。
    import unicodedata
    drawn = []
    if not septic:
        for t in list(plan.texts) + list(getattr(plan, "other_texts", [])):
            if "汚水ポンプ槽" in unicodedata.normalize("NFKC", t.text) and \
                    all(math.dist((t.x, t.y), q) > 3000 for q in drawn):
                drawn.append((t.x, t.y))
    pumps = []
    segs, pits = [], []
    mlen_p = 0.0
    # 中継ポンプ槽1台: 外周の汚水を全部1か所へ自然流下で集め、そこから公共桝まで圧送する（関片倉・須恵旅石の答え）。
    #   位置は建物条件 site_points.sewer_relay。なければ、TRIAL の店で公共桝が浅くて届かないときに、外周の下流の端に置く
    relay = None if septic or drawn or not site.get("sewer") else site.get("sewer_relay")
    near_pit, thin = sD, None               # thin = 自然流下をやめた理由になった余裕 [m]
    # TRIAL の店で、公共桝に最も近い最終桝では届かないとき: ポンプを置く前に、建物の角などへ最終桝を移して自然流下で届くかを見る（桜井粟殿 機械-04）
    if not relay and known and site.get("sewer") and not septic and not drawn and (around or not via) and getattr(plan, "single_relay", False):
        soft = getattr(plan, "gentle_sewer", False) and not slope
        if around:                         # 避ける範囲を回る道は、もう最も短い所を選んである → 勾配だけを見る
            got = next(((sD, t, trunk) for t in ((S, owner_std.SEWER_GENTLE) if soft else (S,)) if around / 1000 * t <= known - start + 0.005), None)
        else:
            got = _final_pit(rg, pos, site["sewer"], sD, lost, trunk, obst, known - start, S, soft)
        if got:
            s_, t_, trunk = got
            if s_ != sD:
                notes.append("最終桝は、公共桝にいちばん近い所では自然流下で届かないため、管の全長が短くなる所（建物の角など）に移しました（桜井粟殿の設備図と同じ考え方）。")
            if t_ != S:
                notes.append(f"屋外の汚水管は、1/100 では公共桝の深さ GL-{known:.2f}m に届かないため、{slope_text(t_)} の自然流下にしました"
                             "（桜井粟殿・下関長府・今宿の設備図の注記と同じ勾配）。法令は1/100以上が原則なので、下水道の担当に確認してください（要確認）。認められないときは中継ポンプ槽が要ります。")
                lost = {k: v * S / t_ for k, v in lost.items()}
                S = slope = t_
                R.sewer_profile, R.sewer_gentle = (start, S), True
            sD = s_
            conn = sum(math.dist(a, b) for a, b in way(rg.pt(sD))) / 1000
            depth = known - S * conn
    lmax = (depth - start) / S * 1000      # 自然流下で届く延長 [mm]

    def relay_sink():
        """中継ポンプ槽にすると決まったときの、最終桝の位置と放流先までの点。避ける範囲を回る店は、梁の下や低い地盤へ出る深い出口の分を数えずに選び直す。
        深い分は槽の深さで受けるので、自然流下で公共桝へ届かせるための選び方のままだと、槽が公共桝から遠い側へ寄る（玉津: 荷受場の横になったが、設備図は正面側の角）。"""
        got = around and lost and _avoiding(plan, rg, pos, tuple(site["sewer"]), near_pit, {}, trunk, obst)
        return got[:2] if got else (near_pit, via)

    if not relay and known and site.get("sewer") and not septic and not drawn and getattr(plan, "single_relay", False) \
            and any(rg.fwd(s, sD)[1] + lost.get(s, 0.0) > lmax for s, _ in pos):
        sD, via = relay_sink()
        relay, thin = _relay_point(rg, pos, sD, trunk, obst), None
    elif not relay and pos and site.get("sewer") and not septic and not drawn and getattr(plan, "single_relay", False):
        ask = getattr(plan, "sewer_pump", False)
        if ask or (known and not slope and getattr(plan, "gentle_sewer", False)):
            dirs_ = _trunk_dirs(rg, sD, pos, obst) if trunk else [(s, w, *rg.fwd(s, sD)) for s, w in pos]
            room = (lmax - max(d_ + lost.get(s, 0.0) for s, _, _, d_ in dirs_)) / 1000 * S
            guess = getattr(plan, "sewer_depth_assumed", False)
            line = rules.RELAY_MARGIN_ASSUMED if guess else rules.RELAY_MARGIN
            # 公共桝の深さが図にある店は、余裕が小さいだけでは自然流下をやめない。途中で側溝などの下をくぐり、すき間が足りないときだけ圧送にする
            # （橿原豊田 0.13m は側溝の下で約0.28m しか離れず中継ポンプ槽。岩出市西野 0〜0.07m・敷戸 0.18m は交わる物がなく自然流下）
            end = depth - room
            tight = guess or any(g is not None and g < rules.SEWER_CROSS_GAP for g in
                                 (_crossing_gap([rg.pt(sD)] + [q for _, q in way(rg.pt(sD))], c, end, S, max(perim_min or 0, rules.PERIM_MIN_STORE))
                                  for c in getattr(plan, "sewer_crossings", None) or []))
            if ask or (room < line and tight):
                thin = None if ask else max(room, 0.0)
                sD, via = relay_sink()      # 圧送管は勾配が要らないので、最終桝を移さず、公共桝に近い所へ送る
                relay = _relay_point(rg, pos, sD, trunk, obst)
    spare = _spare_holes(rg, holes or [], [s for s, _ in pos] + [sD])

    def deep_run(sink, outs_):
        """梁の下を通すなど深い出口から sink までの下がりを、起点の深さからの延長 [m] に直した値（深い出口がなければ 0）。"""
        if not (lost or drops) or not outs_:
            return 0.0
        dirs = _trunk_dirs(rg, sink, outs_, obst) if trunk else [(s, w, *rg.fwd(s, sink)) for s, w in outs_]
        return max([d + lost.get(s, 0.0) for s, _, _, d in dirs] + [v + far_ for v, far_ in drops.values()]) / 1000

    # 設計GLより低い荷受場の床下を通る管: 起点から深くせず、荷受場の手前の落差桝で必要な深さまで落とす（滝沢の設備図: 桝12で GL-1.55m → -2.10m、起点は GL-0.59m のまま）
    drops = {}                             # 外周の位置 → (起点からの延長に直した深さ mm, 行き先までの延長 mm)
    if not drawn and pos and getattr(plan, "low_yards", None):
        sk = rg.proj(relay) if relay else sD
        dirs_ = _trunk_dirs(rg, sk, pos, obst) if trunk else [(s, w, *rg.fwd(s, sk)) for s, w in pos]
        for y in plan.low_yards:
            nm_, need_ = y.get("name", "荷受場"), -y["gl"] + rules.YARD_COVER + max(perim_min or 0, rules.PERIM_MIN_STORE) / 1000
            for e, up_, far_ in _yard_entries(rg, y["box"], sk, dirs_, lost):
                if start + S * up_ / 1000 >= need_ - 0.005:
                    continue
                if not relay and known and need_ + S * far_ / 1000 > depth + 0.005:
                    notes.append(f"{nm_}の床下を通る汚水管は、床から深さを取るには GL-{need_:.2f}m 以深が要りますが、そこまで落とすと公共桝へ自然流下で届きません。"
                                 "管が床の下に収まるかを、荷受場の床の高さと合わせて確認してください（要確認）。")
                    continue
                drops[e] = ((need_ - start) / S * 1000, far_)
                R.sewer_drops = getattr(R, "sewer_drops", []) + [(rg.pt(e), need_)]
                R.sources.setdefault(tuple(round(v) for v in rg.pt(e)), []).append(f"落差桝（管底 GL-{need_:.2f}m へ落とす）")
                notes.append(f"{nm_}の床が低いので、手前に落差桝を置き、管底を GL-{start + S * up_ / 1000:.2f}m から GL-{need_:.2f}m へ落としました（滝沢の設備図と同じ形。起点は GL-{start:.2f}m のまま）。")
        spare = spare + [e for e in drops if e not in spare]

    relay_away = False
    if relay:
        d = rg.proj(relay)
        mdeep = deep_run(d, pos)
        segs, pits, mlen_p = gravity_net(R, rg, d, pos, trunk=trunk, obstacles=obst, min_size=perim_min, pit_gap=pit_gap, holes=spare, slope_set=slope)
        pxy = rg.pt(d)
        # 槽が外周の管から離れて描かれている店（日南平野 A-10: 建物から約15m 先のマンホール）は、外周の端から槽まで自然流下でつなぎ、槽から圧送する
        relay_away = bool(site.get("sewer_relay")) and math.dist(pxy, relay) > RELAY_AWAY
        relay_at = tuple(map(float, relay)) if relay_away else pxy
        R.sources.setdefault((round(relay_at[0]), round(relay_at[1])), []).append("PU 汚水の中継ポンプ槽（屋外・水中ポンプ2台交互）")
        lead = math.dist(pxy, relay_at) / 1000
        if relay_away:
            size = max((int(m.group(1)) for *_, lab in segs for m in [re.search(r"(\d+)A", lab)] if m), default=rules.PERIM_MIN)
            n_l = max(1, math.ceil(lead * 1000 / min(size * 120, pit_gap * 1000 or 1e9)))
            pts = [(pxy[0] + (relay_at[0] - pxy[0]) * i / n_l, pxy[1] + (relay_at[1] - pxy[1]) * i / n_l) for i in range(n_l + 1)]
            segs += [(p, q, f"D {size}A {slope_text(S)}") for p, q in zip(pts[:-1], pts[1:])]
            pits += pts[:-1]
        else:
            at_corner = len({q[2] for q in _trunk_dirs(rg, d, pos, obst)} if trunk else {rg.fwd(s, d)[0] for s, _ in pos}) > 1      # 両側の管が出会う角の槽: 圧送管は外周の自然流下の管と重ねず、槽から直に公共桝へ向ける
            relay_away = at_corner and any(rg.fwd(d, v)[1] < 1 for v in rg.verts) and rg.fwd(d, sD)[1] > 1
            pts = rg.arc_pts(d, sD, rg.fwd(d, sD)[0]) if abs(d - sD) > 1 and not relay_away else []
            segs += [(p, q, f"D 圧送 {pump_a}A") for p, q in zip(pts[:-1], pts[1:])]
        near = far = []
        need = start + S * (max(mlen_p, mdeep) + lead)
        notes.append(f"外周の汚水は、屋外の中継ポンプ槽1台に自然流下で集め、公共桝まで圧送管 {pump_a}A で送ります。槽までの最長は {mlen_p + lead:.0f}m で、"
                     f"流入の管底は GL-{need:.2f}m 程度です（勾配だけの計算。桝ごとに1〜2cmの落差を付けると、日南平野の設備図は同じ条件の計算より約0.5m深い GL-1.99m でした。槽の深さは桝リストを作って決める）。{owner_std.SEWER_RELAY}。槽の大きさとポンプの量・揚程は流入量から選びます。"
                     + ("" if site.get("sewer_relay") else "槽の位置は、" + ("公共桝に近い外周の端" if abs(d - sD) <= 1 else "最後に流れ込む桝のすぐ下流")
                        + "に仮に置きました（建物条件 site_points.sewer_relay で指定できます）。"))
        if thin is not None:
            notes.append(f"1/100 の自然流下でも計算では公共桝に届きますが、余裕が約{thin:.2f}m と {line:g}m より小さいので、中継ポンプ槽にしました"
                         + (f"（公共桝の深さ GL-{known:.2f}m は仮定。同じように仮定した山鹿・間々田・雲南加茂の設備図は、余裕 0.4〜0.7m の計算でも中継ポンプ槽で、間々田の公共桝は仮定より0.65m浅い GL-1.95m だった）。"
                            if guess else "（途中で側溝などの下をくぐり、管とのすき間も足りないため。橿原豊田の設備図と同じ選び方）。")
                         + "公共桝の管底を実測して十分深ければ、自然流下にできます（法令順守版は自然流下で描く。要確認）。")
    elif drawn:
        dps = [rg.proj(q) for q in drawn]
        dest = {}
        for s_, w in pos:
            cands = [(rg.fwd(s_, sD)[1], -1)] + [(rg.fwd(s_, d)[1], i) for i, d in enumerate(dps)]
            dest.setdefault(min(cands)[1], []).append((s_, w))
        near = dest.get(-1, [])
        far = []
        for i, d in enumerate(dps):
            grp = dest.get(i, [])
            if not grp:
                continue
            g2, p2, ml2 = gravity_net(R, rg, d, [q for q in grp if abs(q[0] - d) > 1], slope_set=slope)
            segs += g2; pits += p2
            mlen_p = max(mlen_p, ml2)
            pxy = rg.pt(d)
            pumps.append((d, sum(w for _, w in grp)))
            R.sources.setdefault((round(pxy[0]), round(pxy[1])), []).append(
                "PU 汚水ポンプ槽（平面図の記載位置・水中ポンプ2台交互）")
            side = rg.fwd(d, sD)[0]
            pts = rg.arc_pts(d, sD, side)
            segs += [(p, q, f"D 圧送 {pump_a}A") for p, q in zip(pts[:-1], pts[1:])]
        notes.append(f"平面図・配置図の汚水ポンプ槽 {len(drawn)} か所を中継点とし、外周延長で近い出口をポンプ槽へ自然流下で集め、"
                     f"圧送管 {pump_a}A で最終桝へ送りました（ポンプ槽に集めた出口 {sum(len(v) for k, v in dest.items() if k >= 0)} 系統、"
                     f"最終桝へ直接 {len(near)} 系統）。圧送管の行き先（公設桝）は設計図で確認してください。")
    else:
        near = [(s, w) for s, w in pos if rg.fwd(s, sD)[1] + lost.get(s, 0.0) <= lmax]
        far = [(s, w) for s, w in pos if rg.fwd(s, sD)[1] + lost.get(s, 0.0) > lmax]
    g0, p0, mlen = gravity_net(R, rg, sD, near, trunk=trunk, obstacles=obst, min_size=perim_min, pit_gap=pit_gap, holes=spare, slope_set=slope)
    if not relay:
        mdeep = deep_run(sD, near)
    on_hole = [q for q in (rg.pt(s) for s in spare) if any(math.dist(q, p) < 1 for p in p0)]
    if on_hole:
        notes.append(f"構造図の基礎梁の孔のうち、排水の出口にしなかった孔でも、屋外の管がその前を通る {len(on_hole)} か所に桝を置きました"
                     "（過去の店の設備図は孔ごとに桝がある）。つなぐ排水（通路・冷蔵庫の床排水、冷ケースの主管など）は決めていないので、"
                     "孔の用途を構造図・設備図で確かめ、使わない孔の桝は消してください。")
    if perim_min and perim_min < rules.PERIM_MIN_STORE:
        notes.append(f"屋外の汚水主管は {perim_min}A 以上・勾配{slope_text(S)} としました（取付管・公共桝が 150A より細いため、負荷 "
                     f"{sum(w for _, w in pos):.0f} DFU で足りる口径まで下げた。名古屋秋葉 機械-03 と同じ）。")
    elif perim_min and perim_min > rules.PERIM_MIN:
        notes.append(f"屋外の汚水主管は {perim_min}A・勾配{slope_text(S)} としました（物販店舗の大型の屋外主管。ドリームホープ館 機械-12 の桝1〜22 は全て150φ、"
                     "小口径塩ビ桝200φ。負荷単位では100Aに収まっても、冷ケース・作業室の連続した排水と他棟の合流を見込む）。")
    if trunk and len(near) > 1:
        notes.append("屋外の排水は、出口（基礎梁の孔）を外周順につなぐ1本の幹線とし、出口のない区間には管を敷かない向きに流しました"
                     "（外周の管の総延長が最小。ドリームホープ館 機械-12 の桝1〜22）。桝は各出口・曲がり・管径の120倍以内に置きます。")
    segs += g0; pits += p0
    if far:
        # 向きごとに、遠い出口を延長 lmax 以内のまとまりに分け、まとまりの最下流にポンプ槽を置く。
        #   公共桝が浅いと lmax が短いか 0 以下になる（御所 開発図11: 桝の管底 GL-1.15m・接続管 約73m）。ポンプ槽の深さは公共桝で決まらないので、
        #   集める長さは rules.PUMP_GROUP_MIN を下回らせない（0 以下のままだと、まとまりが空になって終わらない）
        span = max(lmax * 0.9, rules.PUMP_GROUP_MIN * 1000)
        for side in (True, False):
            fs = sorted([(s, w) for s, w in far if rg.fwd(s, sD)[0] == side], key=lambda q: rg.fwd(q[0], sD)[1])
            while fs:
                head = fs[0]
                grp = [q for q in fs if rg.fwd(head[0], q[0])[1] <= span]
                fs = [q for q in fs if q not in grp]
                d0 = rg.fwd(head[0], sD)[1]
                sp = (head[0] + (2000 if side else -2000)) % rg.L if d0 > 2000 else head[0]
                g2, p2, _ = gravity_net(R, rg, sp, grp, slope_set=slope)
                segs += g2; pits += p2
                pxy = rg.pt(sp)
                pumps.append((sp, sum(w for _, w in grp)))
                R.sources.setdefault((round(pxy[0]), round(pxy[1])), []).append("PU 汚水ポンプ槽（屋外・水中ポンプ2台交互）")
                pts = rg.arc_pts(sp, sD, side)
                segs += [(p, q, f"D 圧送 {pump_a}A") for p, q in zip(pts[:-1], pts[1:])]
    pD = rg.pt(sD)
    conn_drop = 0.0                        # 接続管の途中の落差桝で深くなる分 [m]
    for p in pits:
        R.sources.setdefault((round(p[0]), round(p[1])), []).append("屋外桝")
    pL = rg.pt(rg.proj(relay)) if relay else pD      # 自然流下の末端（中継ポンプ槽の店は槽の所）
    R.sources.setdefault((round(pL[0]), round(pL[1])), []).append(f"最終桝（{label}）")
    if site.get("sewer"):
        # 接続管にも桝を管径の120倍以内ごとに置く（下水道法施行令8条8号）
        size = max((int(m.group(1)) for *_, lab in segs if "圧送" not in lab for m in [re.search(r"(\d+)A", lab)] if m), default=rules.PERIM_MIN)
        gap_c = min(size * 120, pit_gap * 1000 or 1e9)          # TRIAL は外周と同じ間隔（過去の店は120倍より細かい）
        mids = [pD]
        for p_, need_, nm_ in [] if relay else _connection_drops(plan, [pD] + [q for _, q in way(pD)], start + S * max(mlen, mdeep), S, perim_min, known):
            R.sewer_drops = getattr(R, "sewer_drops", []) + [(p_, need_)]
            R.sources.setdefault(tuple(round(v) for v in p_), []).append(f"落差桝（屋外桝。管底 GL-{need_:.2f}m へ落とす）")
            pits.append(p_)
            conn_drop = need_ + S * _rest(p_, [pD] + [q for _, q in way(pD)]) - (start + S * max(mlen, mdeep) + S * sum(math.dist(a, b) for a, b in way(pD)) / 1000)
            notes.append(f"最終桝から放流先までの管が通る{nm_}の地盤が低いので、手前に落差桝を置き、管底を GL-{need_:.2f}m まで落としました（管の上の土かぶり {rules.YARD_COVER:g}m）。")
        if relay_away:
            mids = [relay_at]
        for q0, q1 in way(mids[0]):
            n_c = max(1, math.ceil(math.dist(q0, q1) / gap_c))
            n_c = 1 if relay else n_c
            mids += [(q0[0] + (q1[0] - q0[0]) * i / n_c, q0[1] + (q1[1] - q0[1]) * i / n_c) for i in range(1, n_c + 1)]
        recv = None
        if relay and not septic and len(mids) > 1 and math.dist(mids[-2], mids[-1]) > 2 * rules.RELAY_RECEIVE * 1000:
            # 圧送管は公共桝へ直接入れず、手前の桝で受けて、そこから自然流下で入れる（山鹿・御所・間々田・雲南加茂の設備図）
            (ax_, ay_), (bx_, by_) = mids[-2], mids[-1]
            t_ = 1 - rules.RELAY_RECEIVE * 1000 / math.dist(mids[-2], mids[-1])
            recv = (ax_ + (bx_ - ax_) * t_, ay_ + (by_ - ay_) * t_)
            mids.insert(len(mids) - 1, recv)
            R.sources.setdefault((round(recv[0]), round(recv[1])), []).append("屋外桝（圧送を受ける桝）")
            pits.append(recv)
            notes.append("圧送管は、公共桝の手前の桝で受け、そこから公共桝までは自然流下としました（山鹿・御所・間々田・雲南加茂の設備図と同じ形）。"
                         "受ける桝の管底は公共桝の管底より高くし、水はねと臭いを防ぐ桝（密閉ぶた）を選んでください。")
        segs += [(a, b, f"D 圧送 {pump_a}A" if relay and a != recv else f"D {size}A 接続" + (f" {slope_text(S)}" if slope else "")) for a, b in zip(mids[:-1], mids[1:])]
        for p in [] if relay else mids[1:-1]:
            R.sources.setdefault((round(p[0]), round(p[1])), []).append("屋外桝")
            pits.append(p)
        R.sources.setdefault(tuple(round(v) for v in site["sewer"]), []).append(
            "合併浄化槽（配置図）" if septic else "公設汚水桝（位置は仮）" if site.get("assumed") else "公設汚水桝（配置図）")
    R.routes.setdefault("D", []).append(Route("D", pL, [], segs))
    tot = sum(w for _, w in pos)
    if mdeep > max(mlen, mlen_p) and not drops:
        notes.append(f"{'中継ポンプ槽へ入る管' if relay else '最終桝'}の管底は、梁の下を通す排水で決まります（起点 GL-{start:.2f}m より深く出るため、延長 {mdeep:.0f}m に相当する下がり）。")
    msg = (f"{label}は平屋のため器具群ごとに最寄りの外壁から屋外へ出し（外壁貫通 {len(outlets) + len(grease or [])} 箇所、"
           f"冷凍庫・冷蔵庫・売場の下は、冷ケースの床下の主管のほかは通さない）、外周の屋外排水管（{rules.PERIM_MIN}A以上）で{why}へ集めました"
           f"（合計 {tot:.0f} DFU、屋外桝 約{len(set(pits)) + 1} 箇所）。")
    fr = f"（凍結深度 {frost_depth:.2f}m 以深）" if frost_depth else ""
    if septic and known:
        msg += (" 下水道処理区域外のため放流先は敷地内の合併浄化槽です。雨水は浄化槽に入れない（浄化槽法・構造基準）。"
                "処理水の放流先（側溝・水路）と放流同意は浄化槽設備図で確認してください。")
    if septic and not known:
        need = start + S * max(mlen, mdeep) + (S * sum(math.dist(a, b) for a, b in way(pD)) / 1000 + conn_drop if site.get("sewer") else 0)
        msg += (f" 下水道処理区域外のため放流先は敷地内の合併浄化槽です。浄化槽は原水ポンプ槽付き（大型の合併浄化槽の標準）とし、"
                f"建物側の屋外排水は全て自然流下（建物側に汚水ポンプなし）。起点 {start:.2f}m{fr}＋勾配{S * 100:g}/100×最長 {mlen:.0f}m"
                f"（接続管を含む）から、浄化槽の流入管底は GL-{need:.2f}m 程度です（浄化槽の選定条件として設計者・メーカーへ渡す）"
                + (f"。建物条件の流入深さ GL-{given:.2f}m より深くなるので、原水ポンプ槽の深さを確認してください" if given and need > given + 0.05 else "")
                + "。"
                "雨水は浄化槽に入れない（浄化槽法・構造基準）。処理水の放流先（側溝・水路）と放流同意は浄化槽設備図で確認してください。")
    elif relay:
        pass                           # 深さは上の注記に書いた
    elif known:
        msg += (f" 管底深さの照合: 起点 {start:.2f}m{fr}＋勾配{S * 100:g}/100×延長で、"
                + ("浄化槽の流入管底（機種の嵩上げで取れる深さの目安）" if septic else "公設汚水桝の管底")
                + f" {depth:.2f}m までに自然流下で届く延長は {lmax / 1000:.0f}m です"
                f"（自然流下の最長 {mlen:.0f}m"
                + (f"、最終桝から{'浄化槽' if septic else '公設桝'}までの接続管 約{conn:.0f}m の下がりを差し引き済み" if conn else "") + "）。")
    elif drawn:
        need = start + S * max(mlen, mlen_p)
        msg += (f" ポンプ槽（または最終桝）までの自然流下の最長は {max(mlen, mlen_p):.0f}m で、起点 {start:.2f}m{fr}＋勾配"
                f"{S * 100:g}/100 から流入管底は GL-{need:.2f}m 程度です（ポンプ槽の深さの目安）。")
    else:
        need = start + S * max(mlen, mdeep)
        tgt = "接続先の既設排水桝" if existing else "公設汚水桝"
        if site.get("sewer"):
            R.sewer_arrival = need + conn_drop + S * sum(math.dist(a, b) for a, b in way(pD)) / 1000     # 自動の点検で、公共桝の深さと比べるよう促す
        msg += (f" {tgt}の管底深さが資料にないため全て自然流下としました。起点 {start:.2f}m{fr}＋勾配"
                f"{S * 100:g}/100×最長 {mlen:.0f}m で、最終桝の管底は GL-{need:.2f}m 程度になります。"
                + (f"{tgt}までの接続管 約{sum(math.dist(a, b) for a, b in way(pD)) / 1000:.0f}m を加えると、{tgt}に入る管底は"
                   f" GL-{need + conn_drop + S * sum(math.dist(a, b) for a, b in way(pD)) / 1000:.2f}m 程度です。" if site.get("sewer") else "")
                + f"{tgt}がこれより浅い場合は汚水ポンプ槽で圧送が必要です（"
                + ("既存図・現地で既設桝の深さを確認）。" if existing else "下水道課で既設桝の深さを確認）。"))
    if pumps and not drawn:
        msg += (f" それより遠い {sum(1 for _ in far)} 系統は屋外の汚水ポンプ槽 {len(pumps)} 箇所に集め、"
                f"圧送管 {pump_a}A で最終桝へ送ります（汚水・汚物用水中ポンプ、2台交互運転。容量は流入量から選定）。")
    if known and not septic and not relay and not drawn and not pumps and site.get("sewer") and getattr(plan, "single_relay", False):
        run_m = max(mlen, mdeep)
        spare_m = depth - start - S * run_m - conn_drop
        for c in getattr(plan, "sewer_crossings", None) or []:
            gap = _crossing_gap([rg.pt(sD)] + [q for _, q in way(rg.pt(sD))], c, start + S * run_m, S, max(perim_min or 0, rules.PERIM_MIN_STORE))
            if gap is not None and gap < rules.SEWER_CROSS_GAP:
                notes.append(f"最終桝から公共桝までの管は{c.get('name', '側溝')}の下をくぐりますが、管の上端と底との離れは約{gap:.2f}m で、目安の{rules.SEWER_CROSS_GAP:g}m より小さいです。"
                             f"公共桝までの余裕 約{max(spare_m, 0):.2f}m の範囲で手前の桝を深くするか、中継ポンプ槽にするかを決めてください（要確認。橿原豊田の設備図は中継ポンプ槽）。")
        if spare_m < rules.SEWER_MARGIN:
            notes.append(f"公共桝へ自然流下で届きますが、余裕は約{max(spare_m, 0):.2f}m しかありません（最終桝から公共桝まで約{conn:.0f}m）。過去の店は、同じくらいの条件でも分かれました: "
                         "橿原豊田（0.13m、側溝の下をくぐる）と山鹿（0.66m、公共桝の深さは仮定）は中継ポンプ槽と圧送100A、岩出市西野（0〜0.07m）・敷戸（0.18m）・今宿・上熊本（約0.3m）・花巻（0.59m）・桜井粟殿は自然流下。公共桝の管底の実測と、途中で交わる側溝・雨水管の深さを確かめて決めてください（要確認）。"
                         "ポンプにするときは、建物条件 sewer_pump を true にすると描き直せます（槽の位置は site_points.sewer_relay でも指定できます）。")
    R.warnings.append(msg)
    R.warnings += notes
    R.pumps = getattr(R, "pumps", []) + pumps


def trackyard_gravity(R, pit, ditch, low=0.0):
    """トラックヤードの排水ピットから側溝まで、ポンプを使わず自然流下で流す（都農 機械-04: 200φ）。
    pit・ditch は建物条件 site_points の trackyard_pit・trackyard_ditch。low = ヤードの床の低さ [m]（設計GLから）。"""
    d = rules.TRACKYARD_DRAIN
    L = math.dist(pit, ditch) / 1000
    R.routes.setdefault("RD", []).append(Route("RD", tuple(pit), [], [(tuple(pit), tuple(ditch), f"RD {d}A 1/100 トラックヤード排水")]))
    R.sources.setdefault((round(pit[0]), round(pit[1])), []).append("トラックヤードの排水ピット（建築工事）")
    R.warnings.append(f"トラックヤードの排水は、ピットから側溝へ {d}A の自然流下で流しました（延長 {L:.0f}m、1/100。都農の設備図と同じ形。ポンプ槽なし）。"
                      f"側溝の水面が GL-{low + 0.3 + L / 100:.2f}m（ピットの管底をヤードの床から 0.3m 下とした場合）より低いときだけ成り立ちます。"
                      "側溝の底の高さと大雨のときの水位を外構図で確かめ、足りなければ排水ポンプ槽 PD-1 にしてください（要確認）。"
                      "雨水の側溝へ流すので、油や洗浄水が混じる使い方なら汚水系に変えます。")


def _rest(p, path):
    """折れ線 path の上の点 p から終点までの延長 [m]。"""
    ln = LineString(path)
    return (ln.length - ln.project(Point(p))) / 1000


def _crossing_gap(path, crossing, depth0, S, size):
    """最終桝（管底 depth0 [m]）から放流先までの管 path が crossing の下をくぐる所の、管の上端と底との離れ [m]（底より上なら負）。横切らなければ None。"""
    ln = LineString(path)
    x = ln.intersection(LineString(crossing["line"]))
    if x.is_empty:
        return None
    return depth0 + S * ln.project(x.centroid) / 1000 - size / 1000 - crossing["bottom"]


def _connection_drops(plan, path, depth0, S, perim_min, known):
    """最終桝から放流先までの管が低い地盤（low_yards）を通るとき、手前に置く落差桝 [(点, 管底 m, 名前)]。放流先が浅くて落とせない所には置かない。"""
    ln, out, add = LineString(path), [], 0.0
    if ln.length < 1:
        return out
    hits = []
    for y in getattr(plan, "low_yards", None) or []:
        x = ln.intersection(box(*y["box"]))
        if not x.is_empty and x.length >= 100:
            hits.append((min(ln.project(Point(c)) for g in getattr(x, "geoms", [x]) for c in g.coords), y))
    for a, y in sorted(hits, key=lambda h: h[0]):
        need = -y["gl"] + rules.YARD_COVER + max(perim_min or 0, rules.PERIM_MIN_STORE) / 1000
        at = max(a - 1000, 0.0)
        have = depth0 + S * at / 1000 + add
        if have >= need - 0.005 or known and need + S * (ln.length - at) / 1000 > known + 0.005:
            continue
        p = ln.interpolate(at)
        out.append(((p.x, p.y), need, y.get("name", "荷受場")))
        add += need - have
    return out


def _around(plan, a, b, inner, boxes):
    """点 a（外周の桝）から放流先 b まで、建物 inner と避ける範囲 boxes を通らない最も短い折れ線。なければ None。
    b が中にある範囲（浄化槽を置く用地など）と a が中にある範囲は、避けようがないので数えない。"""
    obs = [inner] + [o for o in (box(*x) for x in boxes) if not o.contains(Point(b)) and not o.contains(Point(a))]
    sb = getattr(plan, "site_boundary", None) or []
    land = Polygon(sb).buffer(0) if len(sb) >= 3 else None
    if land is not None and not (land.contains(Point(a)) and land.contains(Point(b))):
        land = None                            # 放流先が道路にある店は、境界を越えないと届かない
    pts = [tuple(a), tuple(b)] + [c[:2] for o in obs for c in o.buffer(AVOID_GAP, join_style=2).simplify(300).exterior.coords[:-1]]
    ok = lambda p, q: not any(LineString([p, q]).intersects(o) for o in obs) and (land is None or land.covers(LineString([p, q])))
    dist, prev, todo = {0: 0.0}, {}, set(range(len(pts)))
    while todo:
        i = min(todo, key=lambda k: dist.get(k, 1e18))
        if i not in dist:
            return None
        if i == 1:
            break
        todo.discard(i)
        for j in todo:
            d = dist[i] + math.dist(pts[i], pts[j]) + AVOID_BEND
            if d < dist.get(j, 1e18) and ok(pts[i], pts[j]):
                dist[j], prev[j] = d, i
    out, k = [pts[1]], 1
    while k in prev:
        k = prev[k]
        out.append(pts[k])
    return out[::-1]


AVOID_GAP = 1000.0       # 避ける範囲の縁から管までの離れ [mm]
AVOID_BEND = 500.0       # 折れ1か所（桝1つ）を、この長さの管と同じに数える [mm]


def _avoiding(plan, rg, pos, sewer, sD, lost, trunk, obst):
    """放流先までの管が避ける範囲（建物条件 sewer_avoid）を通らない、最終桝の位置と経路。戻り値 (外周の位置, 途中の点, 全長 mm) か None。
    候補は、いまの最終桝・外周の角・出口。いちばん遠い出口からの延長と、放流先までの長さの合計が最も短いものを選ぶ。"""
    inner, best = Polygon(rg.r).buffer(-100), None
    for c in [sD] + sorted({*rg.verts, *(s for s, _ in pos)}):
        dirs = _trunk_dirs(rg, c, pos, obst) if trunk else [(s, w, *rg.fwd(s, c)) for s, w in pos]
        run = max((d + lost.get(s, 0.0) for s, _, _, d in dirs), default=0.0)
        if best and run >= best[0]:
            continue
        path = _around(plan, rg.pt(c), sewer, inner, plan.sewer_avoid)
        if path and (best is None or run + LineString(path).length < best[0]):
            best = (run + LineString(path).length, c, path[1:-1])
    return best and (best[1], best[2], best[0])


def _yard_entries(rg, bx, sink, dirs, lost):
    """外周の管が範囲 bx に入る点（行き先と逆側の端の手前）。[(外周の位置, 上流の最長の延長 mm（深い出口の分を含む）, 行き先までの延長 mm)]"""
    x = rg.r.intersection(box(*bx))
    out = []
    for g in getattr(x, "geoms", [x]):
        if g.is_empty or g.length < 100:
            continue
        a, b = rg.proj(g.interpolate(0.5)), rg.proj(g.interpolate(g.length - 0.5))
        for fwd in (True, False):
            use = [(s, d) for s, _, f, d in dirs if f == fwd]
            dist = lambda p: (sink - p) % rg.L if fwd else (p - sink) % rg.L
            e = max((a, b), key=dist)                  # 上流側の端
            if min(dist(a), dist(b)) + g.length + 100 < dist(e):
                continue                               # 行き先（ポンプ槽）が範囲の中にある
            e = (e - 1000 if fwd else e + 1000) % rg.L
            up = [d - dist(e) + lost.get(s, 0.0) for s, d in use if d > dist(e)]
            if up:
                out.append((e, max(up), dist(e)))
    return out


def _final_pit(rg, pos, sewer, sD, lost, trunk, obst, drop, S, gentle):
    """公共桝まで自然流下で届く最終桝の位置を探す。戻り値 (外周の位置, 勾配, 1本の幹線にするか)。届く所がなければ None。

    いちばん遠い出口からの延長＋公共桝までの接続管が最も短い所を、外周の角と出口から選ぶ。接続管が建物を横切る所は使わない。
    drop = 公共桝の管底 − 起点の管底 [m]。gentle = 1/100 で届かないとき、owner_std.SEWER_GENTLE まで緩めてよいか。"""
    inner = Polygon(rg.r).buffer(-100)

    def run(c, tr):
        dirs = _trunk_dirs(rg, c, pos, obst) if tr else [(s, w, *rg.fwd(s, c)) for s, w in pos]
        return max((d + lost.get(s, 0.0) * k for s, _, _, d in dirs), default=0.0) + math.dist(rg.pt(c), sewer)

    for t in (S, owner_std.SEWER_GENTLE) if gentle else (S,):
        k = S / t                       # 深い出口の余分な下がりは、緩い勾配ほど長い延長に当たる
        for near in (True, False) if t == S else (False,):       # 緩い勾配を使うときは、少しでも短くなる所を選ぶ
            cs = [sD] if near else [sD] + [v for v in {*rg.verts, *(s for s, _ in pos)} if not LineString([rg.pt(v), sewer]).intersects(inner)]
            best = min(((run(v, tr), not tr, v) for v in cs for tr in ({trunk, False})), default=None)
            if best and best[0] / 1000 * t <= drop + 0.005:
                return best[2], t, not best[1]
    return None


def under_beam_depth(size, beam_bottom, gap):
    """梁下通しの管の下端の深さ [m]（設計GLから）: 基礎梁の下端 + 離れ + 管の外径。"""
    od = next((v for k, v in rules.PIPE_OD.items() if k >= size), size * 1.1)
    return beam_bottom + gap + od / 1000


def skip_yard_pits(pits, yards, holes):
    """低い荷受場の床下を汚水管が通らないように、荷受場より上流の桝をやめる。戻り値 (残す桝, 残す基礎梁の孔, やめた桝の番号)。

    嬉野: 配置図 A-09 の汚水管は倉庫の外を回って荷受場の下（排水ポンプ槽の位置）を通っていたが、設備図はその3つの桝をやめ、
    倉庫の床下を通して荷受場より下流の桝へ出していた。やめた桝にいちばん近い孔は、出口に使わない。
    荷受場より下流に桝がない店と、桝リストに管底がある店（設備図の写し）では何もしない。"""
    P = {p["no"]: p for p in pits}
    if any(p.get("inv") is not None for p in pits):
        return pits, holes, []
    drop = set()
    for n, p in P.items():
        q = P.get(p["to"])
        if q and any(LineString([p["xy"], q["xy"]]).intersection(box(*y["box"])).length >= 100 for y in yards):
            drop.add(n)
    while True:                       # その上流の桝もやめる
        up = {n for n, p in P.items() if p["to"] in drop} - drop
        if not up:
            break
        drop |= up
    keep = [p for p in pits if p["no"] not in drop]
    left = [h for h in holes if P[min(P, key=lambda k: math.dist(P[k]["xy"], h[:2]))]["no"] not in drop]
    if not drop or not keep or (holes and not left):
        return pits, holes, []
    return keep, left, sorted(drop)


def indoor_pits(plan, pits):
    """図面の汚水桝（建物条件 sewer_pits）のうち、建物の床下にある桝の位置 [(x, y)]（三田 開発図: 倉庫の床下を汚水の主管が通り、桝 M1〜M6 がその上にある）。
    外壁の線の近く（1m以内）の桝は、図の誤差で内側に見えることがあるので含めない。"""
    inner = plan.outline.buffer(-1000)
    return [tuple(map(float, p["xy"])) for p in pits or [] if inner.contains(Point(p["xy"]))]


def low_ground_exits(plan, grounds, outlets, frost_depth=0.0):
    """設計GLより低い屋外の地盤（建物条件 low_grounds）へ出る出口の管底 [(出口, 管底 m, 名前)]。その地盤から起点の深さをとる。"""
    rg = Ring(ring_of(plan, _off(plan, "sewer_offset", rules.PERIM_OFFSET)))
    cover = max(rules.PIT_START_DEPTH, (frost_depth or 0) + 0.15)
    out = []
    for a in outlets:
        q = Point(rg.pt(rg.proj(a)))
        g = max((y for y in grounds or [] if box(*y["box"]).intersects(q)), key=lambda y: -y["gl"], default=None)
        if g:
            out.append((a, cover - g["gl"], g.get("name", "低い地盤")))
    return out


def exit_at(plan, s):
    """床下の排水の出口の位置。基礎梁の孔 s は外壁の線の上に寄せ、建物の床下の桝はその位置のまま返す。"""
    s = tuple(map(float, s[:2]))
    if s in (getattr(plan, "indoor_pits", None) or []):
        return s
    p = plan.outline.exterior.interpolate(plan.outline.exterior.project(Point(s)))
    return p.x, p.y


def _pit_arrival(P, to, beg, sewer, slope):
    """桝の管底の深さ beg から勾配 slope で流したとき、公設桝に着く深さ [m]。"""
    worst = 0.0
    for n in P:
        d, k = beg[n], n
        while k != "sewer":
            q = tuple(sewer) if to[k] == "sewer" else P[to[k]]
            d += slope * math.dist(P[k], q) / 1000
            k = to[k]
            if k != "sewer":
                d = max(d, beg[k])
        worst = max(worst, d)
    return worst


def drain_pits(R, pits, sewer, outlets, main=0, sewer_depth=None, frost_depth=0.0, as_drawn=False, exit_depth=0.0, deep=None, septic=False,
               relay=None, via=(), yards=()):
    """配置図・屋外排水図の汚水桝のつながり（建物条件 sewer_pits）のとおりに屋外の汚水管を引く（花巻 A-09 の桝1〜27）。

    出口はいちばん近い桝へつなぐ。上流から負荷と管底の深さを積み上げ、公設桝の管底と比べる。地面は水平とみなす。
    deep = 冷ケースの梁下通しのように、ほかより深い出口 [(出口, 管底 m)]。
    exit_depth = 建物の出口の管底の最小の深さ（梁下通し。設計GLから）。
    relay = 配置図に描かれた中継ポンプ槽の位置。行き先が "sewer" の桝はこの槽へ自然流下で入れ、槽から via を通って公設桝まで圧送する（嬉野 A-09）。
    yards = 設計GLより低い荷受場（low_yards）。桝の間の管がその床下を通るときは、手前の桝で床下まで落とす。"""
    P = {p["no"]: tuple(map(float, p["xy"])) for p in pits}
    to = {p["no"]: p["to"] for p in pits}
    for n, t in to.items():
        seen, k = set(), n
        while k != "sewer":
            if k in seen or k not in to:
                raise ValueError(f"sewer_pits の桝{n} が公設桝までつながっていません（桝{k}）")
            seen.add(k)
            k = to[k]
    S = rules.OUT_SLOPE
    start = max(rules.PIT_START_DEPTH, (frost_depth or 0) + 0.15)
    # 桝リストに管底があれば、図面でいちばん浅い桝の深さを起点にする。凍結深度からの仮の深さだと、実際より深く着いて「届かない」と誤って出る
    #   （苫小牧錦岡 機械-03: 起点 0.45m、「排水管は凍結深度300以上」。浄化槽の流入管 GL-2.20m に 1/100 で届く）
    drawn = [float(p.get("gl", 0.0)) - p["inv"] for p in pits if p.get("inv") is not None]
    if drawn:
        start = min(start, max(min(drawn), 0.3))
    # 桝の天端の高さ gl（設計GLからの m）が分かれば、その地面から start だけ掘った所を起点にする
    beg = {p["no"]: start - float(p.get("gl", 0.0)) for p in pits}
    # 法令順守版: 桝リストの管底は、建物の出口の深さに合わせた値なので、深い方をとる。1/100 以上で流して公設桝に届く店だけ
    #   （三田 開発図: 桝M4 は床から0.68m。起点の深さだけで計算すると 0.30m になり、床下の管が桝より低くなる）
    listed = {p["no"]: max(beg[p["no"]], -p["inv"]) for p in pits if p.get("inv") is not None}
    if len(listed) == len(P) and not as_drawn and sewer_depth and not relay \
            and _pit_arrival(P, to, listed, sewer, S) <= sewer_depth + 0.005:
        beg = listed
    load, dep, segs, far = dict.fromkeys(P, 0.0), dict(beg), [], 0.0
    for xy, w in outlets:
        n = min(P, key=lambda k: math.dist(P[k], xy))
        beg[n] = max([beg[n]] + ([exit_depth] if exit_depth else []) + [d_ for a_, d_ in deep or [] if math.dist(a_, xy) < 1])
        size, slope = sizing.drain_size(w, max(75, _pipe_at(R, xy)))
        segs.append((tuple(xy), P[n], f"D {size}A {slope}"))
        load[n] += w
        dep[n] = max(dep[n], beg[n] + S * math.dist(P[n], xy) / 1000)
        far = max(far, math.dist(P[n], xy) / 1000)
    inv_ = {p["no"]: p.get("inv") for p in pits}
    order, left = [], set(P)
    while left:                       # 上流に残りの桝がないものから順に流す
        up = {to[k] for k in left}
        now = sorted(left - up)
        order += now
        left -= set(now)
    need, over = 0.0, []
    for n in order:
        t = to[n]
        q = tuple(map(float, relay or sewer)) if t == "sewer" else P[t]
        size, _ = sizing.drain_size(load[n], main or rules.PERIM_MIN)
        if main and size > main:
            over.append((n, size))
        for y in yards or [] if inv_[n] is None else []:
            low = -y["gl"] + rules.YARD_COVER + size / 1000
            if dep[n] < low - 0.005 and LineString([P[n], q]).intersection(box(*y["box"])).length >= 100:
                R.warnings.append(f"図面の桝{n}から次の桝までの管が{y.get('name', '荷受場')}の低い床（GL{y['gl']:+.2f}m）の下を通るため、桝{n}を落差桝とし、管底を GL-{dep[n]:.2f}m から "
                                  f"GL-{low:.2f}m へ落としました（管の上の土かぶり {rules.YARD_COVER:g}m）。配置図の線の位置と、排水ポンプ槽との当たりを確かめてください（要確認）。")
                R.sources.setdefault((round(P[n][0]), round(P[n][1])), []).append(f"落差桝（管底 GL-{low:.2f}m へ落とす）")
                dep[n] = low
        d = dep[n] + S * math.dist(P[n], q) / 1000
        g = modes.pit_slope({p["no"]: p for p in pits}, n, math.dist(P[n], q), sewer_depth) if as_drawn else None
        if g is None:
            segs.append((P[n], q, f"D {size}A 1/{round(1 / S)}"))
        else:                          # 落としどころ版: 桝リストの管底のまま。1/100 に足りない所に印を付ける（10mm 単位の丸めは見逃す）
            segs.append((P[n], q, f"D {size}A " + (f"1/{round(g[0])}" if g[0] else f"逆勾配{g[1]}mm" if g[1] else "勾配なし")))
            if not g[0] or math.dist(P[n], q) / g[0] < math.dist(P[n], q) / 100 - 5:
                m_ = ((P[n][0] + q[0]) / 2, (P[n][1] + q[1]) / 2)
                R.marks.append((*m_, "D", "汚水の" + (f"逆勾配 {g[1]}mm" if g[1] else f"勾配 約1/{round(g[0])}" if g[0] else "勾配なし") + "（図面のまま）"))
        if t == "sewer":
            need = max(need, d)
        else:
            load[t] += load[n]
            dep[t] = max(dep[t], d)
        R.sources.setdefault((round(P[n][0]), round(P[n][1])), []).append("屋外桝")
    R.sources.setdefault(tuple(round(v) for v in sewer), []).append("合併浄化槽（配置図）" if septic else "公設汚水桝（配置図）")
    if relay:
        R.sources.setdefault(tuple(round(v) for v in relay), []).append("PU 汚水の中継ポンプ槽（配置図・水中ポンプ2台交互）")
        ways = [tuple(map(float, q)) for q in (relay, *(via or []), sewer)]
        segs += [(a, b, f"D 圧送 {owner_std.RELAY_PIPE}A") for a, b in zip(ways[:-1], ways[1:])]
        R.warnings.append(f"図面の中継ポンプ槽へ自然流下で集め、公設桝まで圧送管 {owner_std.RELAY_PIPE}A（約{sum(math.dist(a, b) for a, b in zip(ways[:-1], ways[1:])) / 1000:.0f}m）で送ります。"
                          f"槽に入る管底は GL-{need:.2f}m です。{owner_std.SEWER_RELAY}。槽の大きさとポンプの量・揚程は流入量から選びます。")
    R.routes.setdefault("D", []).append(Route("D", tuple(sewer), [], segs))
    R.pit_table = [(n, to[n], round(load[n], 1), round(dep[n], 2)) for n in sorted(P)]
    if as_drawn:
        inv = {p["no"]: p.get("inv") for p in pits}
        R.pit_table = [(n, t, w, d if inv[n] is None else -inv[n]) for n, t, w, d in R.pit_table]
    gap = max((math.dist(P[n], (relay or sewer) if to[n] == "sewer" else P[to[n]]) / 1000 for n in P), default=0.0)
    R.warnings.append(f"屋外の汚水管は、図面の汚水桝 {len(P)} か所のつながりのとおりに引きました（合計 {sum(w for _, w in outlets):.0f} DFU、"
                      f"建物の出口 {len(outlets)} か所は最寄りの桝へ、最長 {far:.1f}m。桝の間隔は最大 {gap:.1f}m）。")
    if sewer_depth and not relay:
        R.warnings.append(f"管底の深さの照合: 起点は地面から {start:.2f}m{"（桝の天端の高さは図面の桝リスト）" if any("gl" in p for p in pits) else ""}＋勾配 {S * 100:g}/100 で、{"浄化槽" if septic else "公設汚水桝"}に入る管底は GL-{need:.2f}m です。"
                          + (f"公設桝の管底 GL-{sewer_depth:.2f}m より浅いので、自然流下で届きます。" if need <= sewer_depth else
                             f"公設桝の管底 GL-{sewer_depth:.2f}m より {need - sewer_depth:.2f}m 深く、このままでは自然流下で届きません（要確認）。"))
    if over:
        R.warnings.append(f"図面の汚水主管 {main}A では、桝" + "・".join(str(n) for n, _ in over) + f" の下流で計算上の口径（最大 {max(s for _, s in over)}A）より"
                          "細くなります。作図は計算した口径としました。設計者に確認してください（要確認）。")


def rain_size(area):
    """雨水横管の管径 [A]: 受け持つ屋根面積 [m2] から（勾配 rules.RAIN_SLOPE、降雨強度 rules.RAIN_INTENSITY）。"""
    kk = (rules.RAIN_SLOPE / 0.01) ** 0.5      # 表は勾配 1/100 の値。満流流量は √勾配 に比例（マニング式）
    a = area * rules.RAIN_INTENSITY / 100.0
    return next((d for d, mx in rules.RAIN_PIPE_AREA if a <= mx * kk), rules.RAIN_PIPE_AREA[-1][0])


def _inside_site(plan, p, q, margin=300):
    """雨水桝 q が敷地境界の外（または境界まで margin mm 未満）なら、竪樋 p の側へ寄せて敷地内に収める。"""
    sb = getattr(plan, "site_boundary", None) or []
    if len(sb) < 3:
        return q
    inner = Polygon(sb).buffer(-margin)
    if inner.contains(Point(q)) or not inner.contains(Point(p)):
        return q
    for k in range(19, 0, -1):
        t = (p[0] + (q[0] - p[0]) * k / 20, p[1] + (q[1] - p[1]) * k / 20)
        if inner.contains(Point(t)):
            return t
    return q


PARTY_WALL_TOL = 700.0      # 界壁の線からこの距離 [mm] 以内の外壁は、界壁とみなす


def on_party_wall(plan, p):
    """外壁上の点 p が、隣の区画との界壁（建物条件 party_walls）にあるか。"""
    return any(w.distance(p) <= PARTY_WALL_TOL for w in getattr(plan, "party_walls", None) or [])


def free_wall(plan, line):
    """外壁の線 line から界壁の部分を除いた線。全部が界壁なら line のまま返す。"""
    party = getattr(plan, "party_walls", None) or []
    rest = line.difference(unary_union([w.buffer(PARTY_WALL_TOL) for w in party])) if party else line
    return line if rest.is_empty else rest


RAIN_PIT_CLEAR = 200                        # 雨水桝の芯から敷地境界まで残す距離 [mm]


def _rain_ring(plan, downspouts):
    """外周の雨水管の道と、敷地境界が近いので寄せたか。標準の離れ（rules.RAIN_OFFSET）だと桝が敷地境界の外に出る店は、境界の近い側だけ外壁へ寄せる
    （敷戸: 境界まで約1.5m の壁で、設備図の主管は外壁から約0.8〜1.1m）。建物条件 rain_offset があればそのまま。"""
    ring = ring_of(plan, _off(plan, "rain_offset", rules.RAIN_OFFSET))
    sb = getattr(plan, "site_boundary", None) or []
    if len(sb) < 3 or getattr(plan, "rain_offset", 0) or not downspouts:
        return ring, False
    inner, rg = Polygon(sb).buffer(-RAIN_PIT_CLEAR), Ring(ring)
    if all(inner.contains(Point(rg.pt(rg.proj(p)))) for p in downspouts if inner.contains(Point(p))):
        return ring, False
    cut = Polygon(ring).intersection(inner)
    if cut.geom_type != "Polygon" or cut.area < plan.outline.area:       # 敷地境界が資料の範囲だけの店など
        return ring, False
    return cut.exterior, True


def rain(R, plan, downspouts=None, roof_area=None, outfall=None, septic=False, how=None, ditch=False, cold=False, main_note="", direct_boxes=None):
    """雨水: 竪樋（なければ長辺の外壁に間隔 DOWNSPOUT_SPACING で仮定）から外周の雨水管で放流先へ。
    ditch=True: 外周管でまとめず、竪樋ごとに雨水桝を経て最寄りの側溝へ短く接続する（郡山八山田 機械-03）。"""
    ring_, tight = (ring_of(plan, _off(plan, "rain_offset", rules.RAIN_OFFSET)), False) if ditch else _rain_ring(plan, downspouts)
    rg = Ring(ring_)
    A = roof_area or plan.outline.area / 1e6
    how = how or "屋根伏図の竪樋"
    snow = getattr(plan, "snow_drop_roof", False)
    if snow:
        # 落雪屋根: 主屋根の雨水・融雪水は落雪スペースの地表へ。竪樋は庇・ポーチの分（屋根面積は庇下の面積）
        eave = sum(r.area_m2 for r in plan.rooms if r.use == "eave")
        A = roof_area or max(eave, 20.0 * max(1, len(downspouts or [])))
        R.warnings.append("屋根は落雪式（屋根伏図に落雪スペース）のため、主屋根には軒樋・竪樋を設けません"
                          "（多雪地では雪荷重で樋が壊れるため）。屋根の雨水・融雪水は落雪スペースの地表から"
                          "構内の集水桝・側溝へ流します（外構工事・配置図の集水桝で確認）。雨水管はポーチ・庇の竪樋"
                          f" {len(downspouts or [])} 本分だけ作図しました。")
        if not downspouts:
            return
    read_note = ""
    if downspouts and A / len(downspouts) > rules.DOWNSPOUT_MAX_AREA:
        # 屋根伏図の「竪樋」が代表の数本だけ（鳥取大杙 A-10 4本→機械-03 約30本、赤穂細野 屋根伏図 4本）:
        # 1本あたりが雨水立て管 100A の許容屋根面積（SHASE-S206, 100mm/h で約470m²）を超えるなら代表の記載とみなす
        read_note = (f"屋根伏図の竪樋 {len(downspouts)} 本では1本あたり {A / len(downspouts):.0f}m² と過大なため代表の記載とみなし、")
        marked, downspouts = list(downspouts), None
    else:
        marked = []
    if not downspouts:
        how = f"竪樋の位置が読めないため、長辺の外壁に {rules.DOWNSPOUT_SPACING:.0f}m 間隔で仮定"
        ext = plan.outline.minimum_rotated_rectangle.exterior
        cs = list(ext.coords)
        sides = sorted([(math.dist(cs[i], cs[i + 1]), cs[i], cs[i + 1]) for i in range(4)], reverse=True)[:2]
        downspouts = []
        grid = getattr(plan, "grid_lines", None)
        for L, a, b in sides:
            # 通り芯があれば柱ごと（TRIAL の設計図: 鳥取大杙 機械-03 は軒側の柱ごとに竪樋 計30本、1本あたり約160m²）
            horiz = abs(b[0] - a[0]) >= abs(b[1] - a[1])
            lines = (grid[0] if horiz else grid[1]) if grid and grid[0] and grid[1] else []
            lo, hi = sorted((a[0], b[0]) if horiz else (a[1], b[1]))
            on = [v for v in lines if lo + 500 < v < hi - 500]
            if len(on) >= 2:
                for v in on:
                    p = Point(v, a[1] + (b[1] - a[1]) * (v - a[0]) / (b[0] - a[0])) if horiz else \
                        Point(a[0] + (b[0] - a[0]) * (v - a[1]) / (b[1] - a[1]), v)
                    q = plan.outline.exterior.interpolate(plan.outline.exterior.project(p))
                    downspouts.append((q.x, q.y))
                how = (read_note or "竪樋の位置が読めないため、") + "長辺（軒側）の外壁の柱ごと（通り芯の位置）に仮定"
                continue
            n = max(2, int(L / 1000 // rules.DOWNSPOUT_SPACING) + 1)
            for i in range(n):
                t = (i + 0.5) / n
                p = Point(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                q = plan.outline.exterior.interpolate(plan.outline.exterior.project(p))
                downspouts.append((q.x, q.y))
        if marked:
            # 図面にある竪樋はその位置のまま残し、仮定した竪樋のうち、すぐ近くのものだけ除く
            near = rules.DOWNSPOUT_SPACING * 500
            downspouts = [tuple(m) for m in marked] + [p for p in downspouts if all(math.dist(p, m) > near for m in marked)]
        if getattr(plan, "party_walls", None):
            keep = [p for i, p in enumerate(downspouts) if i < len(marked) or not on_party_wall(plan, Point(p))]
            if keep and len(keep) < len(downspouts):
                how += f"（隣の区画との界壁に当たる {len(downspouts) - len(keep)} 本は置かない）"
                downspouts = keep
    w = A / len(downspouts)                     # 竪樋1本あたりの屋根面積 [m2]
    site = getattr(plan, "site", None) or {}
    # 竪樋から桝・側溝までの横引きも横管なので、竪樋1本の屋根面積で選ぶ（郡山八山田: 424m2/本 → 150A・1/200。答えの150φと一致）
    stub = max(100, rain_size(w))
    near_ditch = list(downspouts) if ditch else [p for p in downspouts if any(box(*b).intersects(Point(p)) for b in direct_boxes or [])]
    if near_ditch:
        segs = []
        for p in near_ditch:
            q = _inside_site(plan, p, rg.pt(rg.proj(p)))
            segs.append((tuple(p), q, f"RD {stub}A"))
            R.sources.setdefault((round(p[0]), round(p[1])), []).append("竪樋")
            R.sources.setdefault((round(q[0]), round(q[1])), []).append("雨水桝（泥だめ150以上）→ 側溝へ接続")
            R.routes.setdefault("RD", []).append(Route("RD", q, [], [segs[-1]]))
    if near_ditch and not ditch:
        R.warnings.append(f"側溝がすぐ外にある壁の竪樋 {len(near_ditch)} 本は、竪樋ごとに雨水桝を経て側溝へ {stub}A で直結しました（建物条件 rain_ditch_boxes。敷戸の設備図は、この形と外周の主管を壁ごとに使い分けている）。")
        downspouts = [p for p in downspouts if p not in near_ditch]
        if not downspouts:
            return
    if ditch:
        R.warnings.append(f"雨水は{how}（{len(downspouts)} 本、1本あたり屋根 {w:.0f}m²）から、竪樋ごとに雨水桝を経て最寄りの側溝へ"
                          f"{stub}A（勾配1/{round(1 / rules.RAIN_SLOPE)}、降雨強度 {rules.RAIN_INTENSITY:.0f}mm/h の雨水横管の許容屋根面積で選定）で短く接続しました（外周の雨水管でまとめない。郡山八山田 機械-03「側溝へ接続」）。"
                          "側溝・集水桝の位置は外構図で確認してください。"
                          + ("寒冷地のため樋に電熱ヒーターを設けてください。" if cold else ""))
        return
    if outfall is None:
        # 浄化槽の位置は雨水の放流先にしない（雨水を浄化槽に入れない）
        # TRIAL（main_note）は側溝・調整池へ流すので、放流先が分からなくても公共汚水桝へはつながない
        outfall = site.get("rain") or (None if septic or main_note else site.get("sewer"))
    pos_all = [(rg.proj(p), w) for p in downspouts]
    # 放流先が複数（例: 伊達保原 機械-03 の西・東の開発桝と北の集水桝）なら、竪樋を外周に沿って近い放流先へ分ける
    outs = [tuple(o) for o in outfall] if outfall and isinstance(outfall[0], (tuple, list)) else ([tuple(outfall)] if outfall else [None])
    if len(outs) > 1:
        so = [rg.proj(o) for o in outs]
        yards = getattr(plan, "low_yards", None) or []
        grp = {i: [] for i in range(len(outs))}
        for p, q in zip(downspouts, pos_all):
            grp[min(range(len(outs)), key=lambda i: rain_way(rg, q[0], so[i], yards)[1])].append((p, q))
        groups = [(outs[i], v) for i, v in grp.items() if v]
    else:
        groups = [(outs[0], list(zip(downspouts, pos_all)))]
    for outfall, gp in groups:
        dsp = [p for p, _ in gp]
        pos = [q for _, q in gp]
        if outfall:
            sD = rg.proj(outfall)
        else:
            sD = min((s for s, _ in pos), key=lambda c: sum(rg.fwd(s, c)[1] for s, _ in pos))
        segs, pits = [], []
        dirs = [(s, ws, *rain_way(rg, s, sD, getattr(plan, "low_yards", None) or [])) for s, ws in pos]
        brk = sorted({s for s, _ in pos} | {sD} | set(rg.verts))
        brk = brk + [brk[0] + rg.L]
        for a_, b_ in zip(brk[:-1], brk[1:]):
            if b_ - a_ < 1:
                continue
            mid = (a_ + b_) / 2 % rg.L
            area = sum(ws for s, ws, fwd, _ in dirs if rg.on_arc(mid, s, sD, fwd))
            if area <= 0:
                continue
            size = max(100, rain_size(area))
            pts = rg.arc_pts(a_ % rg.L, b_ % rg.L, True)
            segs += [(p, q, f"RD {size}A 1/{round(1 / getattr(rules, 'RAIN_SLOPE', 0.01))}") for p, q in zip(pts[:-1], pts[1:])]
        for p, (s_, _) in zip(dsp, pos):
            q = rg.pt(s_)
            segs.append((p, q, f"RD {stub}A"))
            pits.append(q)
            R.sources.setdefault((round(p[0]), round(p[1])), []).append("竪樋")
        for q in pits:
            R.sources.setdefault((round(q[0]), round(q[1])), []).append("雨水桝")
        pD = rg.pt(sD)
        R.sources.setdefault((round(pD[0]), round(pD[1])), []).append("最終雨水桝")
        if outfall:
            segs.append((pD, tuple(outfall), f"RD {max(100, rain_size(sum(ws for _, ws in pos)))}A 1/{round(1 / rules.RAIN_SLOPE)}"))
            R.sources.setdefault(tuple(round(v) for v in outfall), []).append(
                "雨水放流先（配置図）" if site.get("rain") or len(groups) > 1 else "雨水放流先（公設桝・側溝は配置図で確認）")
        R.routes.setdefault("RD", []).append(Route("RD", pD, [], segs))
    if len(groups) > 1:
        R.warnings.append(f"雨水は放流先 {len(groups)} か所へ系統を分けました（竪樋を外周に沿って近い放流先へ）。")
    R.warnings.append(f"雨水は{how}（{len(downspouts)} 本、1本あたり屋根 {w:.0f}m²）から外周の雨水管（外壁から"
                      f"{_off(plan, "rain_offset", rules.RAIN_OFFSET):.1f}m{'。敷地境界が近い側は、桝が敷地に収まるように外壁へ寄せた' if tight else ''}）・雨水桝で放流先へ流しました。管径は SHASE-S206 の雨水横管"
                      f"（勾配1/{round(1 / getattr(rules, 'RAIN_SLOPE', 0.01))}、降雨強度 {rules.RAIN_INTENSITY:.0f}mm/h）の許容屋根面積で選定。汚水とは分流"
                      "（放流先・降雨強度は所管の下水道・道路管理者で確認）。" + main_note
                      + ("" if outs[0] or not main_note else "放流先（側溝・調整池・地下貯留）の位置が分からないので、最終の桝までを描きました。外構図・開発図で確かめ、site_points の rain に入れてください。"))


def water_entry(R, plan, meter_xy, entry_xy, cold=False, frost_depth=0.0, label="量水器（配置図）", via=(), depth=0.0, size=0):
    """給水引込み: 量水器から建物外周を地中で回し、器具群に近い引込み位置（entry_xy, 外壁上）まで。

    via は量水器から建物の近くまでの経路の点（建物条件 site_points.meter_via）。桝・浸透施設を避けて通すときに使う。"""
    rg = Ring(ring_of(plan, _off(plan, "sewer_offset", rules.PERIM_OFFSET) + (0.4 if not getattr(plan, "sewer_offset", 0) else 0.2)))
    head = [tuple(meter_xy)] + [tuple(p) for p in via]
    sm, se = rg.proj(head[-1]), rg.proj(entry_xy)
    fwd, d = rg.fwd(sm, se)
    pts = head + rg.arc_pts(sm, se, fwd) + [tuple(entry_xy)]
    lab = f"CW {size or rules.WATER_ENTRY}A 埋設" + (f" GL-{depth:g}m" if depth else f" GL-{frost_depth + 0.1:.1f}m以深" if frost_depth else "")
    segs = [(p, q, lab) for p, q in zip(pts[:-1], pts[1:]) if math.dist(p, q) > 1]
    R.routes.setdefault("CW", []).append(Route("CW", tuple(meter_xy), [], segs))
    R.sources.setdefault((round(meter_xy[0]), round(meter_xy[1])), []).append(label)
    if cold:
        R.sources.setdefault((round(entry_xy[0]) + 1, round(entry_xy[1]) + 1), []).append("地下型水抜栓（凍結防止）")
    # 量水器・受水槽から外周の環までと、環から引込み位置までの区間も足す（ドリームホープ館: 受水槽が外壁から12m離れているのに「約0m」と出ていた）
    legs = sum(math.dist(p, q) for p, q in zip(pts[:len(head)], pts[1:len(head) + 1])) + (math.dist(pts[-2], pts[-1]) if len(pts) > 2 else 0.0)
    return (d + legs) / 1000
