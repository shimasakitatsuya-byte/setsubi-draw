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


def _uniq(T):
    c = Counter(t for t, _ in T)
    return {t: xy for t, xy in T if c[t] == 1}


def read(path: str, plan_texts) -> dict:
    """戻り値: {"sewer": (x, y) or None, "meter": (x, y) or None, "main": (x, y) or None, "note": str}
    座標は平面図の座標系（mm）。plan_texts は [(文字, (x, y))]。"""
    from . import jww_reader as jr
    doc = jr.read(path)
    T = [(e.text.strip(), (e.data[0], e.data[1])) for e in jr.entities_mm(doc) if e.kind == "text" and e.text.strip()]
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
    if off is None:
        out["note"] = "配置図を平面図に重ねられませんでした（共通の文字が足りない）"
        return out
    mv = lambda xy: (xy[0] - off[0], xy[1] - off[1])
    out["roads"] = [mv(xy) for t, xy in T if "道路境界" in t]
    for t, xy in T:
        if out["sewer"] is None and re.search(r"公設汚水桝|公共汚水桝|汚水公設桝", t):
            out["sewer"] = mv(xy)
        elif out["meter"] is None and re.search(r"量水器|メーター", t):
            out["meter"] = mv(xy)
        elif out["main"] is None and re.search(r"給水本管|水道本管", t):
            out["main"] = mv(xy)
        elif out["rain"] is None and re.search(r"公設雨水桝|公共雨水桝", t):
            out["rain"] = mv(xy)
    out["note"] = (f"配置図を平面図に重ねました（共通の文字 {n} 個で位置合わせ）: "
                   + "・".join(k for k, v in (("公設汚水桝", out["sewer"]), ("量水器", out["meter"]), ("公設雨水桝", out["rain"])) if v)
                   + (f"、道路境界線 {len(out['roads'])} 箇所" if out.get("roads") else "")
                   + (f"、公設汚水桝の管底 {out['sewer_depth']:.2f}m（桝リスト）" if out["sewer_depth"] else ""))
    return out
