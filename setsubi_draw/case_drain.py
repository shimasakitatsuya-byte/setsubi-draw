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


def _l(a, b):
    """床下の管は通り芯に沿わせる（直角に折る）。"""
    if abs(a[0] - b[0]) < 1 or abs(a[1] - b[1]) < 1:
        return [(a, b)]
    m = (b[0], a[1])
    return [(a, m), (m, b)]


def route(R, plan, pts, sleeves=None, riser_fl=None, main_min=None, proposed=False):
    """排水点を近いものどうし床下横主管にまとめ、最寄りの外壁から屋外へ出す。戻り値 [(外壁の出口, 負荷)]。
    sleeves（構造図の基礎梁貫通孔）があれば、外壁の出口はその孔に限る（ドリームホープ館: 冷ケースの横主管は
    1通り・B通りの孔から屋外の桝へ。孔の外の桝はトラップ付き）。"""
    ext = plan.outline.exterior
    outs = []
    vp = main_min or rules.CASE_DRAIN_MIN      # main_min: 主管の最小（TRIAL 100A。立上りは施主標準の印があるので重ねて描かない）
    slv = [tuple(p) for p in (sleeves or [])]
    for g in _cluster(pts, rules.CASE_CLUSTER * 1000):
        # 外壁に最も近い点から出す。放流先（公設桝）が分かっていれば、床下の横主管＋外周の屋外管の合計が短くなる外壁から出す
        # （鳥取大杙 機械-04: 売場の冷ケース横主管は床下でバックヤードを横切り、公設桝のある西側の外壁へ出ている）
        far = min(g, key=lambda p: ext.distance(Point(p)))
        q = ext.interpolate(ext.project(Point(far)))
        wall = (q.x, q.y)
        sew = (getattr(plan, "site", None) or {}).get("sewer")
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
                    c = abs(p[0] - w_[0]) + abs(p[1] - w_[1]) + ring_d(w_)
                    if best is None or c < best[0]:
                        best = (c, p, w_)
            far, wall = best[1], best[2]
        if slv:
            far, wall = min(((p, w_) for p in g for w_ in slv), key=lambda pw: abs(pw[0][0] - pw[1][0]) + abs(pw[0][1] - pw[1][1]))
            q = ext.interpolate(ext.project(Point(wall)))
            wall = (q.x, q.y)
        # 外壁に近い順に、すでにつながった点の最寄りへ枝をつなぐ（最小全域木）
        done, segs = [far], []
        rest = [p for p in g if p is not far]
        load = {tuple(far): rules.CASE_DRAIN_DFU}
        while rest:
            p, c = min(((p, c) for p in rest for c in done), key=lambda pc: math.dist(*pc))
            sz, sl = sizing.drain_size(rules.CASE_DRAIN_DFU, vp if len(g) > 1 else rules.CASE_DRAIN_MIN)
            segs += [(a, b, f"D 冷ケース {sz}A {sl} 床下") for a, b in _l(p, c)]
            done.append(p); rest.remove(p)
        tot = rules.CASE_DRAIN_DFU * len(g)
        sz, sl = sizing.drain_size(tot, vp)
        segs += [(a, b, f"D 冷ケース {sz}A {sl} 床下") for a, b in _l(far, wall)]
        R.routes.setdefault("D", []).append(Route("D", wall, [], segs))
        lab = f"冷ケース排水立上り VP65A FL+{riser_fl}（ピット内）" if riser_fl else "冷ケース排水（ピット内）"
        for p in g if not main_min else []:
            R.sources.setdefault((round(p[0]), round(p[1])), []).append(lab)
        if slv or main_min:        # 屋外の桝はトラップ付き（日向日知屋 機械-04 の桝17・18・30）
            R.sources.setdefault((round(wall[0]), round(wall[1])), []).append("トラップ付き桝（冷ケース排水・臭気止め）")
        outs.append((wall, tot))
    R.warnings.append(f"冷ケースの排水 {len(pts)} 箇所（ピット内 VP{rules.CASE_DRAIN_MIN}A）を近いものどうし"
                      f"床下の横主管 {len(outs)} 系統にまとめ、放流先までの合計が短くなる外壁から屋外の排水管へ出しました"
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
