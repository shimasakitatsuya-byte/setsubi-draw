"""配置図・外構図（設備の配置図）から、公設汚水桝・量水器（給水引込み）の位置を読む。

配置図は平面図と縮尺・原点が違うので、両方にある同じ文字（「キュービクル」「発電機」など一度しか
出てこない文字）の位置の差を集め、最も多く一致する平行移動量で平面図の座標に合わせる。
"""
from __future__ import annotations

import re
from collections import Counter


def _offset(site_texts, plan_texts):
    one = lambda T: {t: xy for t, xy in _uniq(T).items() if len(t) >= 3 and not re.fullmatch(r"[\d.,\s]+", t)}
    a, b = one(site_texts), one(plan_texts)
    cand = [(a[t][0] - b[t][0], a[t][1] - b[t][1]) for t in a.keys() & b.keys()]
    if not cand:
        return None, 0
    # 2m の格子で最頻の移動量を選び、その近く（±3m）の平均をとる（文字位置のずれを吸収）
    key = Counter((round(dx / 2000), round(dy / 2000)) for dx, dy in cand).most_common(1)[0][0]
    near = [(dx, dy) for dx, dy in cand if abs(dx - key[0] * 2000) <= 3000 and abs(dy - key[1] * 2000) <= 3000]
    if len(near) < 2:
        return None, len(near)
    return (sorted(d[0] for d in near)[len(near) // 2], sorted(d[1] for d in near)[len(near) // 2]), len(near)


def _similarity(site_texts, plan_texts):
    """縮尺・回転が違う配置図（利府は同縮尺、伊達保原は 1/600 で 88° 回転）: 共通の文字2つで相似変換を作り、
    他の共通文字が 3m 以内に重なる数が最も多いものを選ぶ。戻り値: (変換関数, 一致数) または (None, 0)"""
    import math
    one = lambda T: {t: xy for t, xy in _uniq(T).items() if len(t) >= 3 and not re.fullmatch(r"[\d.,\s]+", t)}
    a, b = one(site_texts), one(plan_texts)
    keys = sorted(a.keys() & b.keys())[:60]
    best, bn = None, 0
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            p1, p2, q1, q2 = a[keys[i]], a[keys[j]], b[keys[i]], b[keys[j]]
            dp = math.dist(p1, p2)
            if dp < 20000 / 3:
                continue
            s_ = math.dist(q1, q2) / dp
            if not 0.1 < s_ < 10:
                continue
            th = math.atan2(q2[1] - q1[1], q2[0] - q1[0]) - math.atan2(p2[1] - p1[1], p2[0] - p1[0])
            c, sn = math.cos(th) * s_, math.sin(th) * s_

            def f(xy, p1=p1, q1=q1, c=c, sn=sn):
                dx, dy = xy[0] - p1[0], xy[1] - p1[1]
                return (q1[0] + c * dx - sn * dy, q1[1] + sn * dx + c * dy)
            n = sum(1 for k in keys if math.dist(f(a[k]), b[k]) < 3000)
            if n > bn:
                best, bn = f, n
    return (best, bn) if bn >= 2 else (None, 0)


def _uniq(T):
    c = Counter(t for t, _ in T)
    return {t: xy for t, xy in T if c[t] == 1}


def read(path: str, plan_texts, offset=None) -> dict:
    """戻り値: {"sewer": (x, y) or None, "meter": (x, y) or None, "main": (x, y) or None, "note": str}
    座標は平面図の座標系（mm）。plan_texts は [(文字, (x, y))]。"""
    from . import jww_reader as jr
    doc = jr.read(path)
    ents = list(jr.entities_mm(doc))
    T = [(e.text.strip(), (e.data[0], e.data[1])) for e in ents if e.kind == "text" and e.text.strip()]
    off, n = _offset(T, plan_texts)
    out = {"sewer": None, "meter": None, "main": None, "rain": None, "sewer_depth": None, "note": ""}
    # 桝リストの「既設公共桝」の行: 管底深さ [mm]（利府 機械-03: 既設公共桝 1630）
    for t, (x, y) in T:
        if re.search(r"既設公共桝|公共汚水桝.*管底", t):
            row = sorted([(xx, tt) for tt, (xx, yy) in T if abs(yy - y) < 250 and xx > x and re.fullmatch(r"\d{3,4}", tt)])
            vals = [int(tt) for _, tt in row if 300 <= int(tt) <= 5000]
            if vals:
                out["sewer_depth"] = vals[0] / 1000
                break
    sim, ns = _similarity(T, plan_texts)
    if offset is not None:
        # 配置図と平面図で室名・外構の文字の位置が違い、文字で重ねられない図面（宮若宮田 A-09: 建物の斜めの外壁で合わせた）
        off, n, sim = tuple(offset), 0, None
    if sim is not None and (off is None or ns > n + 1):
        mv, n, how = sim, ns, "縮尺・回転を合わせて"
    elif off is not None:
        mv, how = (lambda xy: (xy[0] - off[0], xy[1] - off[1])), ""
    else:
        out["note"] = "配置図を平面図に重ねられませんでした（共通の文字が足りない）"
        return out
    out["roads"] = [mv(xy) for t, xy in T if "道路境界" in t]
    # 配置図に参考図（別の店の配置など）が並ぶこともあるので、同じ語が複数あれば建物に最も近い文字を採る
    import math
    ctr = (sum(xy[0] for _, xy in plan_texts) / max(1, len(plan_texts)), sum(xy[1] for _, xy in plan_texts) / max(1, len(plan_texts)))
    pick = lambda pat: min((mv(xy) for t, xy in T if re.search(pat, t) and not t.startswith("※") and len(t) <= 30),
                           key=lambda q: math.dist(q, ctr), default=None)
    # 「最終桝（公設桝）」（鳥取大杙 A-22）も公設汚水桝とみなす。「公設雨水桝」は除く
    out["sewer"] = pick(r"公設汚水桝|公共汚水桝|汚水公設桝|(最終桝|^)[（(]?公設桝")
    out["rain"] = pick(r"公設雨水桝|公共雨水桝")
    out["meter"] = pick(r"量水器")
    out["main"] = pick(r"給水本管|水道本管")
    # 屋外の受水槽・井戸（ドリームホープ館 A-11: 井戸新規掘削＋ろ過器・滅菌装置・受水槽・給水P の水質浄化システム）
    out["tank"] = pick(r"^受水槽$|受水槽基礎")
    out["well"] = pick(r"井戸")
    # 量水器の文字は引出線の先にあることが多い → 給水管（レイヤ名に KYUUSUI/給水）の端点のうち文字に最も近いもの
    wl = [(e.data[0], e.data[1], e.data[2], e.data[3]) for e in ents if e.kind == "line"
          and re.search(r"KYUUSUI|給水", doc.layer_names.get((getattr(e, "topgroup", e.group), e.layer), "") or "")]
    if out["meter"] and wl:
        lab = [xy for t, xy in T if re.search(r"量水器", t) and not t.startswith("※") and math.dist(mv(xy), out["meter"]) < 1]
        if lab:
            ends = [p_ for x1, y1, x2, y2 in wl for p_ in ((x1, y1), (x2, y2))]
            q = min(ends, key=lambda p_: math.dist(p_, lab[0]))
            if math.dist(q, lab[0]) < 40000 * (1 if not how else 1):
                out["meter"] = mv(q)
    if out["meter"] is None:          # 「メーター」は引込み部の断面図にも書かれるので「量水器」を優先
        out["meter"] = pick(r"メーター")
    if out["meter"] is None:          # 量水器の記載がなく「既存給水引込」だけの配置図（鳥取大杙）
        out["meter"] = pick(r"給水引込")
    bpts = [xy for _, xy in plan_texts]
    dist_b = lambda q: min((math.dist(q, b) for b in bpts), default=1e12)
    if out["sewer"] is None:
        # 公設桝はA工事（下水道管理者・開発側）で設備図に描かれないことが多い（2026-12-17 ユーザー）。
        # 現況図の既設汚水マンホール・桝（「汚」「汚水マンホール」）のうち建物に最も近いものを接続先と仮定する
        # （赤穂細野: 竣工図は東の市道の既設「汚」2か所に公共桝φ600 を新設して接続。旧量水器そばの「汚」ではない）
        cand = [mv(xy) for t, xy in T if re.fullmatch(r"汚|汚水|汚水マンホール|既設汚水桝|汚水桝\(既設\)", t)]
        if cand:
            out["sewer"] = min(cand, key=dist_b)
            out["sewer_assumed"] = True
            # 量水器が建物から遠い（旧施設の既設量水器）なら、同じ前面道路の本管から新設引込みと仮定して接続先の近くへ
            if out["meter"] is None or dist_b(out["meter"]) > max(40000, 2 * dist_b(out["sewer"])):
                sx, sy = out["sewer"]
                out["meter"] = (sx + 2000, sy - 3000)
                out["meter_assumed"] = True
    if out["sewer"] is None:          # 下水道処理区域外: 合併浄化槽が放流先
        sp = next((mv(xy) for t, xy in T if re.fullmatch(r"(合併)?浄化槽", t)), None)
        if sp:
            out["sewer"], out["septic"] = sp, True
    out["note"] = ((f"配置図を平面図に{how}重ねました（" + (f"共通の文字 {n} 個で位置合わせ" if n else "建物条件の site_offset で位置合わせ") + "）: ")
                   + "・".join(k for k, v in (("浄化槽" if out.get("septic") else "公設汚水桝", out["sewer"]), ("量水器", out["meter"]), ("公設雨水桝", out["rain"]), ("受水槽", out.get("tank")), ("井戸", out.get("well"))) if v)
                   + (f"、道路境界線 {len(out['roads'])} 箇所" if out.get("roads") else "")
                   + (f"、公設汚水桝の管底 {out['sewer_depth']:.2f}m（桝リスト）" if out["sewer_depth"] else "")
                   + ("。公設汚水桝の記載がないため、建物に最も近い既設の汚水マンホール・桝（「汚」）を接続先と仮定"
                      "（公設桝・取付管はA工事のことが多く、位置・深さは下水道管理者に確認）" if out.get("sewer_assumed") else "")
                   + ("。量水器は建物から遠い既設のものではなく、接続先と同じ前面道路の本管から新設引込みと仮定" if out.get("meter_assumed") else ""))
    return out
