"""図面の種類（建物条件 drawing_mode）。

2026-12-23 のユーザー方針: 竣工図は完全な正解ではなく「落としどころに収まった」記録なので、二種類の図を描き分ける。
- law（法令順守版）: 図面の指定が条文・指標に足りなければ、足して描く
- practice（落としどころ版）: TRIAL の過去の工事が収まった所に合わせ、図面の食い違いや法に足りない所も、隠さず印と一覧で残す

落としどころ版は記録と練習のための図で、法に足りない所を新しく考え出すことはしない。印が付くのは、もとの図面にあった所だけ。
"""
from __future__ import annotations

LAW, PRACTICE = "law", "practice"
NAMES = {LAW: "法令順守版", PRACTICE: "落としどころ版"}
CAUTION = "記録・練習用。申請・施工には使わない"

# 過去の店の設備図で、3店以上に共通した収まり方（売場の給気口の数は5店とも下の式で合う）
SHOP_PEOPLE_M2 = 5.0          # 売場の1人あたりの面積 [m2]
SHOP_OA_PER_PERSON = 20.0     # 建築基準法施行令20条の2 の下限 [m3/h・人]。天井内の換気扇の分も含めて数えている


def check(cond):
    m = getattr(cond, "drawing_mode", "") or ""
    if m and m not in NAMES:
        raise ValueError(f"drawing_mode は law か practice です: {m}")
    return m


def title(cond, text):
    """図の表題に種類を書き足す。"""
    m = check(cond)
    return text if not m else f"{text}{note(m)}"


def note(m):
    return f"【{NAMES[m]}{'・' + CAUTION if m == PRACTICE else ''}】"


def shop_inlets(area_m2, unit):
    """落としどころ版の売場の給気口の数。1人20m3/h の量を、給気口1か所の風量で割って切り上げる。
    秋葉6・上熊本8・おいらせ5・花巻5・今宿3 か所の答えと同じになる。"""
    import math
    return max(1, math.ceil(SHOP_OA_PER_PERSON * area_m2 / SHOP_PEOPLE_M2 / unit))


def pit_slope(pits, no, L_mm, sewer_depth):
    """桝リストの管底から出した、桝 no の下流側の勾配。(1/n の n, 上がる高さ mm)。勾配なしは (None, 0)、分からなければ None。"""
    p = pits[no]
    t = pits.get(p["to"])
    a = p.get("inv")
    b = t.get("inv") if t else (-sewer_depth if sewer_depth else None)
    if a is None or b is None:
        return None
    d = (a - b) * 1000
    return (L_mm / d, 0) if d > 0.5 else (None, round(-d))


def table(R, cond):
    """計算書の「13. 図面の種類」。"""
    m = check(cond)
    if not m:
        return []
    L = ["### 13. 図面の種類", "", f"この図は**{NAMES[m]}**です。", ""]
    if m == LAW:
        L += ["図面の指定が条文か指標に足りない所は、足して描きました。直した所は「10. 確認事項・警告」と「11. 自動の点検」にあります。",
              "法に合うことの最終の確認は、設計者と、確認申請先・所轄消防・上下水道局で行います。", ""]
    else:
        L += [f"TRIAL の過去の工事が収まった所に合わせた図です。**{CAUTION}**。",
              "条文や指標に足りない所、図面どうしが合わない所は、もとの図面のまま残して下に並べました（汚水の勾配と外気の取入口は、図にも▲の印）。", "",
              "| もとの図面のまま残した所 | 結果 |", "|---|---|"]
        rows = [(b, c) for a, b, c, d in getattr(R, "checks", None) or [] if d == "×"]
        L += [f"| {b} | {c} |" for b, c in rows] or ["| なし | |"]
        L += [""]
    if getattr(R, "pit_table", None):
        L += ["| 汚水桝 | 次の桝 | 管底 [m]（設計GLから下） |", "|---|---|---|"] + [
            f"| {n} | {'公共桝' if t == 'sewer' else t} | {d:.2f} |" for n, t, _, d in R.pit_table] + [""]
    return L
