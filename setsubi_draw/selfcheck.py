"""作図のたびに自動で行う点検。

人の図面にもソフトの図にも間違いはあるので、思い出して確かめるのではなく、毎回同じ項目を数字で比べて表にする
（上熊本 2026-12-22 ユーザー指示「間違いが少なくなるよう学習をお願いします」）。
結果は R.checks に (分類, 項目, 結果, 判定) で入れる。判定は ○（問題なし）/ 要確認 / ×（合わない）。
ここで ○ でも、点検していない項目が正しいという意味ではない。
"""
from __future__ import annotations

import math
import re

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from . import rules

OK, ASK, NG = "○", "要確認", "×"


def _air_balance(R):
    """建物に入る外気と出る空気 [m3/h]。パス・エアー搬送は室内の移動なので数えない。"""
    oa = sum(t.load for rt in R.routes.get("OA", []) for t in rt.terminals)
    ea = sum(d.exhaust_m3h for d in R.designs)
    hot = 0.0          # 作業室の天井内の有圧換気扇（暑いときだけ動く）
    for names in R.sources.values():
        for n in names:
            if n.startswith("EA 作業室天井内"):
                hot += float(n.split("有圧換気扇 ")[1].split("m3/h")[0])
    return oa, ea, hot


def _intake_exhaust(R):
    """外気の取入口と、排気口・通気口・屋外機の最小距離 [m]。"""
    oa = [rt.source for rt in R.routes.get("OA", [])]
    out = [rt.source for rt in R.routes.get("EA", []) if rt.source]
    out += [k for k, v in R.sources.items() if any(n.startswith("EA ") or "通気口" in n for n in v)]
    unit = [k for k, v in R.sources.items() if "屋外機" in v]
    near = lambda A, B: min(((math.dist(a, b) / 1000, a, b) for a in A for b in B), default=None)
    return near(oa, out), near(oa, unit)


CASE_FL = 0.15        # 1階の床の高さ [m]（設計GLから。TRIAL の新築の標準）
CASE_PIPE = 0.114     # 横主管 100A の外径 [m]


def _case_run(rt):
    """冷ケースの横主管1系統の、外壁の出口（rt.source）から最も遠い点までの管の長さ [mm]。"""
    k = lambda p: (round(p[0]), round(p[1]))
    adj = {}
    for a, b, _ in rt.segments:
        adj.setdefault(k(a), []).append((k(b), math.dist(a, b)))
        adj.setdefault(k(b), []).append((k(a), math.dist(a, b)))
    dist, todo = {k(rt.source): 0.0}, [k(rt.source)]
    while todo:
        p = todo.pop()
        for q, d in adj.get(p, []):
            if dist[p] + d < dist.get(q, 1e12):
                dist[q] = dist[p] + d
                todo.append(q)
    return max(dist.values())


def case_under_beam(R, cond):
    """冷ケースの床下の横主管のうち、基礎梁の孔では落差が足りず、梁の下を通すもの。[(出口, 延長 m, 管底 m)]
    管底は、いちばん遠い点を床スラブのすぐ下から始めて 1/100 で下げた深さ（設計GLから）。"""
    return case_deep(R, cond) if getattr(cond, "beam_sleeves", None) else []


def case_deep(R, cond):
    """冷ケースの床下の横主管のうち、起点の深さ（孔・標準の 0.45m）では外壁で落差が足りないもの。[(出口, 延長 m, 外壁での管底 m)]"""
    out = []
    hole = cond.drain_start_depth or 0.45
    rise = case_rise(cond)
    soft = getattr(R, "case_gentle", None) or {}
    for rt in R.routes.get("D", []):
        if rt.source not in soft and any("冷ケース" in lab for *_, lab in rt.segments):
            m = _case_run(rt) / 1000
            if m / 100 > rise + 0.005:
                out.append((rt.source, m, hole + m / 100 - rise))
    return out


def case_rise(cond):
    """孔の管底から床スラブの下まで、冷ケースの横主管が使える高さ [m]。"""
    return (cond.drain_start_depth or 0.45) + (getattr(cond, "fl_height", 0) or CASE_FL) - cond.slab_t - CASE_PIPE


def cap_hits(routes, caps):
    """排水管（芯の線）が円の中を通る柱の基礎・杭頭 [(x, y)]。"""
    from shapely.geometry import LineString, Point
    segs = [LineString([a, b]) for rt in routes for a, b, _ in rt.segments if math.dist(a, b) > 1]
    return [(x, y) for x, y, r in caps if any(s.distance(Point(x, y)) < r for s in segs)]


def _low_yard_sewers(R, yards):
    """設計GLより低い荷受場の床下を通る、屋外の汚水管の深さ。[(名前, いちばん浅い管底 m, 必要な管底 m, その点から最終桝までの延長 m)]"""
    prof = getattr(R, "sewer_profile", None)
    if not prof or not yards:
        return []
    start, S = prof
    segs = [s for rt in R.routes.get("D", []) if any(n.startswith("最終桝") for n in R.sources.get((round(rt.source[0]), round(rt.source[1])), []))
            for s in rt.segments if "圧送" not in s[2] and "接続" not in s[2]]
    if not segs:
        return []
    key = lambda p: (round(p[0]), round(p[1]))
    root = next(key(rt.source) for rt in R.routes["D"] if any(n.startswith("最終桝") for n in R.sources.get(key(rt.source), [])))
    adj = {}
    for a, b, lab in segs:
        adj.setdefault(key(a), []).append((key(b), lab))
        adj.setdefault(key(b), []).append((key(a), lab))
    # 最終桝から上流へたどり、下流側の点・上流側の点・最終桝までの延長を並べる
    order, seen, todo = [], {root}, [(root, 0.0)]
    while todo:
        p, d = todo.pop()
        for q, lab in adj.get(p, []):
            if q not in seen:
                seen.add(q)
                L = math.dist(p, q)
                order.append((p, q, d, L, lab))
                todo.append((q, d + L))
    drop = {key(p): (v - start) / S * 1000 for p, v in getattr(R, "sewer_drops", None) or []}      # 落差桝で落とした深さ（起点からの延長に直す）
    # 冷ケースの梁下通しなど、起点より深い出口（敷戸の法令順守版: 数えないと、足りている深さを浅いと判定した）
    for p, v in getattr(R, "sewer_deep", None) or []:
        k = min(seen, key=lambda q: math.dist(p, q))
        if math.dist(p, k) < 1500:
            drop[k] = max(drop.get(k, 0.0), (v - start) / S * 1000)
    up = {}                                # 点 → そこより上流のいちばん長い管の延長 [mm]
    for p, q, d, L, lab in reversed(order):
        up[p] = max(up.get(p, 0.0), max(up.get(q, 0.0), drop.get(q, 0.0)) + L)
    # 最終桝から放流先までの接続管（上流から順につながる）
    conn, eq = [], up.get(root, 0.0)
    for rt in R.routes["D"]:
        for a, b, lab in rt.segments:
            if "接続" in lab and "圧送" not in lab:
                conn.append((a, b, eq, lab))
                for p, v in getattr(R, "sewer_drops", None) or []:
                    if LineString([a, b]).distance(Point(p)) < 1:
                        eq = max(eq, (v - start) / S * 1000 - math.dist(a, p))
                        conn[-1] = (a, b, eq, lab)
                eq += math.dist(a, b)
    out = []
    for y in yards:
        area = box(*y["box"])
        hit = []
        for a, b, e, lab in conn:
            x = LineString([a, b]).intersection(area)
            if not x.is_empty and x.length >= 100:
                s = min(math.dist(a, c) for c in x.coords)
                hit.append((start + S * (e + s) / 1000, -y["gl"] + rules.YARD_COVER + int(re.search(r"(\d+)A", lab).group(1)) / 1000, 0.0))
        for p, q, d, L, lab in order:
            x = LineString([q, p]).intersection(area)
            if x.is_empty or x.length < 100:
                continue
            s = min(math.dist(q, c) for c in x.coords)       # 上流側の端から、荷受場に入る点まで（ここがいちばん浅い）
            size = int(re.search(r"(\d+)A", lab).group(1)) / 1000
            hit.append((start + S * (max(up.get(q, 0.0), drop.get(q, 0.0)) + s) / 1000, -y["gl"] + rules.YARD_COVER + size, (d + L - s) / 1000))
        if hit:
            v, need, rest = min(hit, key=lambda h: h[0] - h[1])
            out.append((y.get("name", "荷受場"), v, need, rest))
    return out


def run(R, cond):
    C = []
    add = lambda *a: C.append(a)
    plan, designs = R.plan, R.designs
    # ---- 図面どうし
    for nm, a0 in (getattr(cond, "area_check", None) or {}).items():
        a = sum(r.area_m2 for r in plan.rooms if r.name == nm)
        e = abs(a - a0) / a0 if a0 else 1
        add("図面の食い違い", f"{nm} の面積", f"図の範囲 {a:,.1f}m² / 面積表 {a0:,.1f}m²（差 {e:.1%}）", OK if e <= 0.03 else NG)
    for nm, n, n0, src in getattr(cond, "count_check", None) or []:
        add("図面の食い違い", nm, f"この図 {n} / {src} {n0}", OK if n == n0 else NG)
    from . import owner_std
    # 平面図の円は設計の意図にすぎず、法の上限は機器表のヘッドの有効散水半径で決まる（上熊本: 機器表 2.6・平面図の円 2.8）
    pr = getattr(cond, "sp_plan_radius", 0)
    if R.routes.get("SP") and pr:
        lim = rules.sp_distance(cond.structure, cond.hs_sprinkler, cond.sp_radius)
        add("法規", "スプリンクラーの平面図の円の半径（施行規則13条の2第3項）", f"設計図の円 {pr:g}m / 機器表のヘッドで許される水平距離 {lim:g}m",
            OK if pr <= lim + 1e-6 else NG)
    # ---- 空気
    if R.routes.get("OA") or R.routes.get("EA"):
        oa, ea, hot = _air_balance(R)
        mx = getattr(R, "shop_oa_max", 0)
        if mx:
            # 売場の給気口は送風機のない開口なので、出る量に合わせて入る。口の大きさは天井内の換気扇が動く時の最大で決め、ここは止まっている時で比べる
            oa, hot = oa - (mx - R.shop_oa_m3h) - getattr(R, "store_inlet_hot", 0), 0      # 倉庫の給気口の、天井内の換気扇の分も同じ
        dn = getattr(R, "desiccant_need", 0)          # デシカント空調から入る分。風量は図面にないので、釣り合いに要る量として書く
        oa += dn
        gap = oa - ea
        txt = f"入る {oa:,.0f} − 出る {ea:,.0f} ＝ {gap:+,.0f} m³/h"
        if mx:
            txt += f"（作業室の天井内の換気扇が動く時も、給気口は最大 {mx:,.0f} m³/h まで入る大きさ）"
        if dn:
            txt += f"。入る量のうち {dn:,.0f} m³/h は、デシカント空調から入ると見込んだ量（機器表で確かめる）"
        if hot:
            txt += f"。作業室の天井内の換気扇（{hot:,.0f}）が動くと {gap - hot:+,.0f} m³/h"
        add("自然法則", "給気と排気の釣り合い", txt, OK if abs(gap) <= 0.1 * max(oa, ea) and abs(gap - hot) <= 0.1 * max(oa, ea) else NG)
        if dn:
            C[-1] = (*C[-1][:3], ASK if C[-1][3] == OK else NG)
        shops = [d for d in designs if d.room.use == "shop"]
        need = sum(d.vent_req_m3h for d in shops)
        if need:
            q = getattr(R, "shop_oa_m3h", 0) or 0
            add("法規", "売場の外気（1人毎時30m³の指標）", f"図 {q:,.0f} / 必要 {need:,.0f} m³/h", OK if q >= need - 1 else NG)
        a, b = _intake_exhaust(R)
        if a:
            add("自然法則", "外気取入口と排気口・通気口の距離", f"最小 {a[0]:.1f}m（({a[1][0]:.0f}, {a[1][1]:.0f}) と ({a[2][0]:.0f}, {a[2][1]:.0f})）",
                OK if a[0] >= rules.AIR_INTAKE_CLEAR / 1000 - 0.05 else NG)
        if b:
            add("自然法則", "外気取入口と空調の屋外機の距離", f"最小 {b[0]:.1f}m", OK if b[0] >= rules.OUTDOOR_UNIT_CLEAR / 1000 - 0.05 else NG)
        if shops and getattr(R, "shop_oa_m3h", 0):
            kw = R.shop_oa_m3h / 3600 * 1.2 * rules.OA_ENTHALPY_DIFF
            cap = sum(u[2] for d in shops for u in d.indoor_units)
            load = sum(d.cooling_kw for d in shops)
            if cap:
                add("理論", "売場の冷房能力と外気の負荷", f"能力 {cap:,.0f}kW / 面積からの概算 {load:,.0f}kW ＋ 外気 約{kw:,.0f}kW（全量を夏の最も暑い時に入れた場合、目安）",
                    OK if cap >= load + kw else ASK)
    # ---- スプリンクラー
    sp = [t for rt in R.routes.get("SP", []) for t in rt.terminals]
    heads = {}
    for t in sp:
        if t.label == "SPヘッド":
            heads.setdefault(t.room_id, []).append(t)
    if heads:
        cover = unary_union([Point(t.x, t.y).buffer(t.radius, 32) for h in heads.values() for t in h])
        bad = []
        for r in plan.rooms:
            if r.id in heads:
                a = r.poly.difference(cover).area / 1e6
                if a >= 0.3:
                    bad.append(f"{r.name} {a:.1f}m²")
        add("法規", "ヘッドの散水が届かない所（0.3m²以上）", "・".join(bad) or "なし", ASK if bad else OK)
        aux = [t for t in sp if t.label == "補助散水栓"]
        if aux:
            c2 = unary_union([Point(t.x, t.y).buffer(t.radius, 32) for t in aux])
            bad = [r.name for r in plan.rooms if r.id not in heads and r.use not in rules.SP_AUX_NOT_NEEDED
                   and r.poly.difference(c2).difference(cover).area > 3e5]
            add("法規", "ヘッドのない室に補助散水栓が届くか（水平距離15m）", "届かない室: " + "・".join(map(str, bad)) if bad else "全部届く", NG if bad else OK)
    # ---- 過去の店の答えの数との比べ（同じ仕様のTRIALの店だけ）。外れても間違いとは限らないので「要確認」
    A0 = cond.total_area or 0
    if owner_std.is_trial(cond) and cond.floors_above == 1 and A0 >= 3000 and not getattr(cond, "renovation", False):
        have = {"消火器": len(getattr(R, "extinguishers", None) or []),
                "補助散水栓": sum(t.label == "補助散水栓" for t in sp),
                "汚水桝": sum(any("屋外桝" in n for n in v) for v in R.sources.values())}
        for nm, ns, areas in owner_std.PAST_COUNTS:
            if not have[nm]:
                continue
            per = [a / n for a, n in zip(areas, ns)]
            lo, hi = math.floor(A0 / max(per)), math.ceil(A0 / min(per))
            add("過去の店", f"{nm}の数", f"この図 {have[nm]} / 過去の店の割合なら {lo}〜{hi}", OK if lo <= have[nm] <= hi else ASK)
    # ---- 防火区画を通るダクト・管
    if plan.fire_lines:
        k = {}
        for p in R.penetrations:
            k[p.system] = k.get(p.system, 0) + 1
        add("法規", "防火区画の貫通", "・".join(f"{rules.SYSTEMS[s][0]} {n}" for s, n in k.items()) + " か所（全部に処理・FDの印）" if k else "なし", OK)
    # ---- 床のピットと床下の排水管
    for pit in getattr(cond, "floor_pits", None) or []:
        need = pit["depth"] + cond.slab_t + CASE_PIPE - (getattr(cond, "fl_height", 0) or CASE_FL)      # ピットの底のスラブの下を通る管の管底 [設計GLから]
        n, worst = 0, 0.0
        for rt in R.routes.get("D", []):
            for a, b, _ in rt.segments:
                for ln in pit["lines"]:
                    p = LineString([a, b]).intersection(LineString(ln))
                    if p.is_empty or not plan.outline.contains(p.centroid):
                        continue
                    c = p.centroid
                    n += 1
                    worst = max(worst, need + (abs(c.x - rt.source[0]) + abs(c.y - rt.source[1])) / 1000 / 100)
        if n:
            start = cond.drain_start_depth or 0.45
            add("自然法則", f"床下の排水管が{pit['name']}（FL-{pit['depth'] * 1000:.0f}）の下を通れるか",
                f"交差 {n} か所。ピットの下で管底 GL-{need:.2f}m 以深、1/100 で外壁では GL-{worst:.2f}m（起点の深さ GL-{start:.2f}m）", OK if worst <= start + 0.005 else ASK)
    # ---- 汚水と雨水の交差（平面の交点。高さは管底で確かめる）
    D = [LineString([a, b]) for rt in R.routes.get("D", []) for a, b, lab in rt.segments]
    RD = [LineString([a, b]) for rt in R.routes.get("RD", []) for a, b, lab in rt.segments]
    if D and RD:
        x = [p for d in D for r in RD for p in [d.intersection(r)] if not p.is_empty]
        c = {(round(p.centroid.x / 1000), round(p.centroid.y / 1000)) for p in x}
        add("自然法則", "汚水管と雨水管の平面での交差", f"{len(c)} か所。重力で流す管どうしなので管底の高さで上下を決める", ASK if c else OK)
    # ---- 冷ケースの床下の横主管: 1/100 で上っていくと、遠い冷ケースでは床スラブに当たる（須恵旅石は北の売場から西の孔まで約70m）
    if getattr(cond, "beam_sleeves", None):
        rise = case_rise(cond)
        cu = getattr(R, "case_under", None) or []
        far = sorted((round(_case_run(rt) / 1000) for rt in R.routes.get("D", []) if any("冷ケース" in l for _, _, l in rt.segments)), reverse=True)
        soft = getattr(R, "case_gentle", None) or {}
        over = [] if soft else [m for m in far if m / 100 > rise + 0.005]
        if far:
            add("自然法則", "冷ケースの床下の横主管が、床スラブの下に収まるか",
                f"孔の管底から床スラブの下まで使える高さ 約{rise:.2f}m（1階の床を設計GL+{getattr(cond, "fl_height", 0) or CASE_FL}m と見て）。1/100 で入る長さは約{rise * 100:.0f}mまで。"
                + (f"超える系統: 孔まで {'・'.join(f'{m}m' for m in over)}。" if over else f"最も長い系統 {far[0]}m")
                + (f"。{len(soft)} 系統は 1/{1 / min(soft.values()):.0f} に緩めて収めた。1/100 より緩いことを下水道の担当に確かめる" if soft else "")
                + ("この系統は孔を使わず梁の下を通した（管底 " + "・".join(f"GL-{d:.2f}m" for _, d, _ in cu) + "）。"
                   + (f"梁の下端から決まる深さ GL-{max(v for *_, v in cu):.2f}m 以深にしてある" if cond.drain_under_beam else "基礎梁の下端の深さを構造図で確かめ、これより浅ければ管を下げる") if cu else ""),
                ASK if soft else OK if not over or cu and cond.drain_under_beam else ASK)
    # ---- 柱の基礎・杭頭（構造図）に当たる床下の排水管
    caps = getattr(cond, "pile_caps", None) or []
    if caps:
        hit = cap_hits(R.routes.get("D", []), caps)
        add("自然法則", "床下の排水管が柱の基礎・杭頭に当たる所",
            "なし" if not hit else f"{len(hit)} か所（" + "・".join(f"({x:.0f}, {y:.0f})" for x, y in hit[:6]) + "）。管の道か、系統の分け方を変える", ASK if hit else OK)
    # ---- 設計GLより低い荷受場の床下を通る汚水管（下関長府: 荷受場 GL-0.85m に対し、管底が約 GL-1.0m で床のすぐ下になった）
    for nm, v, need, rest in _low_yard_sewers(R, getattr(cond, "low_yards", None)):
        ok = v >= need - 0.005
        add("自然法則", f"{nm}の床下を通る汚水管の深さ", f"管底 GL-{v:.2f}m / 必要 GL-{need:.2f}m 以下（床から管の上端まで {rules.YARD_COVER:g}m とする場合）"
            + ("" if ok else f"。この枝を下げると、最終桝の管底は GL-{need + R.sewer_profile[1] * rest:.2f}m 以下になる。下げる前に、管の真上の床が本当に低いか平面図の FL の文字で確かめる"), OK if ok else NG)
    # ---- 公共桝の深さが資料にない店: 自然流下で届くかはまだ分からない
    if owner_std.is_trial(cond) and getattr(R, "sewer_arrival", None):
        add("自然法則", "汚水が公共桝へ自然流下で届くか", f"公共桝の深さが資料にない。この図の管は GL-{R.sewer_arrival:.2f}m で着くので、公共桝がこれより浅いと中継ポンプ槽が要る（{owner_std.SEWER_RELAY}）。"
            "下水道課・下水道台帳で管底を確かめ、建物条件 sewer_depth に入れる", ASK)
    # ---- 図面の桝リストの管底（建物条件 sewer_pits の inv）から出した勾配
    pi = {p["no"]: p for p in getattr(cond, "sewer_pits", None) or []}
    bad, n_seg = [], 0
    for no, p in pi.items():
        t = pi.get(p["to"])
        a, b = p.get("inv"), t.get("inv") if t else (-cond.sewer_depth if cond.sewer_depth else None)
        q = t["xy"] if t else (cond.site_points or {}).get("sewer")
        if a is None or b is None or not q:
            continue
        n_seg += 1
        L_, d_ = math.dist(p["xy"], q[:2]), (a - b) * 1000
        if d_ < L_ / 100 - 5:                    # 桝リストは 10mm 単位なので 5mm の丸めは見逃す
            bad.append(f"桝{no}→{p['to']} " + (f"逆勾配（{-d_:.0f}mm 上がる）" if d_ < 0 else f"約1/{L_ / d_:.0f}" if d_ > 0 else "勾配なし"))
    pt = getattr(R, "pit_table", None)
    if n_seg and pt and getattr(cond, "drawing_mode", "") == "law":
        last = max((v + math.dist(pi[n]["xy"], cond.site_points["sewer"][:2]) / 1e5 for n, t, _, v in pt if t == "sewer"), default=0)
        fit = not cond.sewer_depth or last <= cond.sewer_depth + 0.005
        add("自然法則", "汚水管の勾配（1/100以上。下水道法施行令8条5号）", f"図面の桝リストで足りない {len(bad)} 区間は、管底を計算し直して全区間を1/100以上で描いた。"
            f"公共桝に着く深さ GL-{last:.2f}m" + (f" / 公共桝の管底 GL-{cond.sewer_depth:.2f}m" if cond.sewer_depth else ""), OK if fit else NG)
    elif n_seg:
        add("自然法則", "図面の桝リストの管底の勾配（1/100以上。下水道法施行令8条5号）", f"{n_seg} 区間のうち足りない所: " + ("・".join(bad) or "なし"), NG if bad else OK)
    # ---- 梁下通し: 図面の桝の管底が、建物の出口の管底より浅いと水が流れない
    ub = getattr(R, "under_beam", None)
    if ub:
        lim = f"管の上端 GL-{ub['bottom'] + ub['gap']:.2f}m 以深"
        if pi and pt:
            v = {n: x for n, _, _, x in pt}
            bad = sorted({no for d, _, a in ub["need"] for no in [min(pi, key=lambda n: math.dist(pi[n]["xy"], a))] if v[no] < d - 0.005})
            add("自然法則", "排水が基礎梁の下を通って桝へ流れるか", f"{lim}。桝の管底が浅くて届かない: " + ("・".join(f"桝{n}" for n in bad) or "なし"), NG if bad else OK)
        else:
            add("自然法則", "排水が基礎梁の下を通って桝へ流れるか", f"{lim}。" + ("範囲の中の出口だけを、この深さで外へ出した" if ub.get("part") else "屋外の管の起点をこの深さに合わせた"), OK)
    # ---- 給水の埋設管と汚水管の交差: 給水が汚水より下だと、汚水が漏れたときに給水が汚れるおそれがある（図面の桝の管底が分かる店だけ）
    dep = {n: v for n, _, _, v in getattr(R, "pit_table", None) or []}
    pits = {p["no"]: p for p in getattr(cond, "sewer_pits", None) or []}
    wd = getattr(cond, "water_depth", 0) or getattr(cond, "frost_depth", 0)
    if dep and wd:
        CWb = [LineString([a, b]) for rt in R.routes.get("CW", []) for a, b, lab in rt.segments if "埋設" in lab and math.dist(a, b) > 1]
        low, at = [], set()
        for no, p in pits.items():
            if no not in dep or p["to"] not in dep:
                continue
            a, b = p["xy"], pits[p["to"]]["xy"]
            ln = LineString([a, b])
            for w in CWb:
                x = w.intersection(ln)
                if x.is_empty:
                    continue
                x = x.centroid
                if (round(x.x, -2), round(x.y, -2)) in at:
                    continue
                at.add((round(x.x, -2), round(x.y, -2)))
                inv = dep[no] + (dep[p["to"]] - dep[no]) * math.dist(a, (x.x, x.y)) / max(ln.length, 1)
                if wd > inv - 0.15:             # 汚水管の上端（100A で管底の約0.11m上）より給水が上にない
                    low.append(f"桝{no}と{p['to']}の間（汚水の管底 GL-{inv:.2f}m）")
        if at:
            add("自然法則", "給水の埋設管と汚水管の交差", f"{len(at)} か所。給水 GL-{wd:g}m が汚水より上にない所: " + ("・".join(low) + "。交差する所は、給水を汚水の上に通して保温するか、さや管に入れる" if low else "なし"),
                ASK if low else OK)
    # ---- 敷地境界: 屋外の桝・屋外機が敷地の外に出ていないか（配置図がなくても、屋根伏図などの境界線で分かる。今宿 A-11）
    sb = getattr(cond, "site_boundary", None) or []
    if len(sb) >= 3:
        from shapely.geometry import Polygon
        site = Polygon(sb)
        out = [(n, p) for p, v in R.sources.items() for n in v if any(w in n for w in ("桝", "屋外機")) and "公設" not in n and not site.contains(Point(p))]
        near = [(site.exterior.distance(Point(p)) / 1000, p) for p, v in R.sources.items() for n in v if "桝" in n and "公設" not in n and site.contains(Point(p)) and not plan.outline.contains(Point(p))]
        add("論理", "敷地境界からはみ出す桝・屋外機", "・".join(f"{n}({p[0]:.0f}, {p[1]:.0f})" for n, p in out[:5]) or
            "なし" + (f"（桝の中心から境界まで最小 {min(near)[0]:.2f}m、({min(near)[1][0]:.0f}, {min(near)[1][1]:.0f})）" if near else ""), NG if out else OK)
    # ---- 冷媒管の長さ
    L = [(sum(math.dist(a, b) for a, b, _ in rt.segments) / 1000, rt) for rt in R.routes.get("R", [])]
    if L:
        m = max(L, key=lambda q: q[0])[0]
        add("理論", "冷媒管の最長（分岐を含む平面の長さ）", f"{m:.0f}m", OK if m <= rules.REFRIGERANT_LEN_CHECK else ASK)
    # ---- 論理: 室と機器の対応
    miss = [d.room.name for d in designs if d.room.use in rules.HABITABLE and not d.indoor_units and d.cooling_kw
            and not (owner_std.is_trial(cond) and owner_std.no_ac(d.room.name))]
    if miss and R.routes.get("R"):
        add("論理", "人がいる室で空調機のない室", "・".join(map(str, miss)), ASK)
    miss = [r.name for r in plan.rooms if r.use == "toilet" and not any(f.kind in ("wc_tank", "wc_fv") for f in r.fixtures)]
    if miss:
        add("論理", "便器のない便所", "・".join(map(str, miss)), ASK)
    near_plan = plan.outline.buffer(3000)          # 1枚に新旧の平面図が並ぶ図（天理嘉幡 A-10）では、作図に使わない方の文字を数えない
    ice = [t for t in plan.texts if "製氷機" in t.text and near_plan.contains(Point(t.x, t.y)) and not any(f.kind == "ice" and math.dist((t.x, t.y), (f.x, f.y)) < 4000 for r in plan.rooms for f in r.fixtures)]
    if not ice and owner_std.is_trial(cond) and (cond.total_area or 0) >= 3000 and not any("製氷機" in t.text for t in plan.texts) \
            and not any(f.kind == "ice" for r in plan.rooms for f in r.fixtures):
        add("論理", "製氷機の位置", "平面図に「製氷機」の文字がない。桜井粟殿・御所は平面図に文字がなくても、設備図では正面の外壁の外に製氷機の給水とトラップ付き桝があった。置く場所を施主に確かめる", ASK)
    if ice:                                       # 売場の製氷機は給水15Aと、屋外の桝までの排水が要る（苫小牧錦岡 機械-04 の桝1。A-10 の文字を見落とした）
        add("論理", "図面に「製氷機」の文字があるのに、給水と排水を描いていない所", f"{len(ice)} か所（" + "・".join(f"{t.x:.0f}, {t.y:.0f}" for t in ice[:4]) + "）", ASK)
    noname = sum(1 for r in plan.rooms if not r.name)
    add("論理", "室名の読めない室", f"{noname} 室" if noname else "なし", ASK if noname else OK)
    R.checks = C
    return C


def table(R):
    C = getattr(R, "checks", None)
    if not C:
        return []
    return ["### 11. 自動の点検", "",
            "作図のたびに同じ項目を数字で比べた結果です。ここにない項目は点検していません。", "",
            "| 分類 | 項目 | 結果 | 判定 |", "|---|---|---|---|"] + [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in C] + [""]
