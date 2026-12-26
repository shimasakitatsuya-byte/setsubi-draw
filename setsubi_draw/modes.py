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


# 新しい3店（おいらせ・花巻 3,200×5、苫小牧錦岡 3,550×5）は、売場が 3,633〜4,245m2 と違っても給気口は5か所で、1か所の風量の方を変えている
SHOP_INLET_N = 5
SHOP_INLET_MAX = 3550.0
# 落としどころ版の売場の有圧換気扇: 寒冷地（おいらせ・花巻・苫小牧錦岡）と小型店（今宿）は2台。意匠図の印はおいらせ・苫小牧錦岡とも6か所だった
#   温暖地の大きい店は減らない（富田林: 意匠図5台→設備図6台、名古屋秋葉 6台）ので、2台にまとめない
SHOP_FANS = 2
SHOP_FAN_MAX = 3700.0         # 苫小牧錦岡 機械-12 FE-1 3,700×2
# 落としどころ版の流水検知装置1個の警戒区域の上限 [m2]。苫小牧錦岡は店舗(1)＋倉庫・通路の約4,000m2 を1個で受ける（機械-07 系統図）
#   3,000m2 は消防法施行規則14条にはなく、各消防本部の審査基準なので、所轄の了解が要る
#   ただし、ほかの7店（下関長府 4,013m2・関片倉・桂川土居・天理嘉幡・日向日知屋・富田林 2個、須恵旅石 6,340m2 3個）は「面積÷3,000」の切上げの数なので、
#   3,000m2 で分けるとその数より多くなる店だけ、上限を少しずつゆるめる（sp_zone_limits）。富田林は 1,709＋1,437＝3,146m2 を1個で受ける
SP_ZONE_MAX = 4100
SP_ZONE_STEP = 100
# 落としどころ版の水源の同時開放個数: 有効散水半径 2.8m のヘッドでも、機器表は 2.6m と同じ12個・19.2m3・1,080L/分（宮田・おいらせ・富田林）。
#   施行規則13条の6 の2.8m の値は11個なので、12個は法より多い側
SP_HEADS_MIN = 12


# 温暖地の大きい店の売場の換気（落としどころ版）。富田林・天理嘉幡の2店とも、次の式で機器表と10m3/h単位まで合う
#   排気扇1台 = 1人20m3/h の量 ÷ 6台、給気口1か所 = 売場側の排気（FE-1〜4: 排気扇＋客用トイレ・便房）÷ 5か所
#   倉庫の給気口1か所 = 残りの排気（FE-5〜17・FEK）÷ 4か所。売場がもっと広い上熊本（5,993m2・給気口8か所）には当てない
#   下関長府（売場2,912m2 1,950×6・2,540×5）、桂川土居（4,085m2 2,730×6・3,480×5）、日向日知屋（2,850×6・3,690×5）も同じ式。
#   例外: 関片倉（酒の重点店）は売場の排気扇も給気口もなく、須恵旅石（4,923m2）は設計の途中まで 3,150×6・3,980×5 で、竣工はデシカント空調にして1台・1か所
WARM_FANS = 6
WARM_AREA_MIN = 2400.0        # 答えで確かめた最小は敷戸の 2,448m2（延べ3,422m2）: 排気扇 1,640×6・給気口 2,180×5。その次は下関長府の 2,912m2
WARM_AREA_MAX = 5000.0        # 答えで確かめた最大は須恵旅石の 4,923m2（途中の版）
STORE_INLET_N = 4


def warm_shop_air(area_m2):
    """温暖地の大きい店の、売場の有圧換気扇1台の風量 [m3/h]。範囲の外は None。"""
    import math
    if not WARM_AREA_MIN <= area_m2 <= WARM_AREA_MAX:
        return None
    return shop_fan_m3h(area_m2)


def shop_fan_m3h(area_m2, wc_m3h=0.0, n=WARM_FANS):
    """1人毎時20m3 の量（と、足す店では客用トイレ・便房の排気 wc_m3h）を n 台で割った、売場の有圧換気扇1台の風量 [m3/h]。"""
    import math
    return math.ceil((SHOP_OA_PER_PERSON * area_m2 / SHOP_PEOPLE_M2 + wc_m3h) / n / 10) * 10


def sp_zone_limits(area_m2, law_limit):
    """落としどころ版で試す、流水検知装置1個の警戒区域の上限 [m2] の並びと、目標の個数。"""
    import math
    return [law_limit] + list(range(int(law_limit) + SP_ZONE_STEP, SP_ZONE_MAX + 1, SP_ZONE_STEP)), math.ceil(area_m2 / law_limit)


def merge_shop_fans(cond_cold, small):
    """落としどころ版で、売場の有圧換気扇を2台にまとめる店か。"""
    return bool(cond_cold or small)


def sp_heads(cond):
    """水源・ポンプの計算に使うヘッドの個数。落としどころ版の TRIAL の高感度型は12個より少なくしない。"""
    from . import owner_std, rules
    hs = bool(getattr(cond, "hs_sprinkler", False))
    n = rules.sp_simultaneous(cond.fire_use, (getattr(cond, "sp_radius", 0) or rules.SP_HS_RADIUS) if hs else 0, cond.floors_above)
    if hs and getattr(cond, "drawing_mode", "") == PRACTICE and owner_std.is_trial(cond) and str(cond.fire_use).startswith("4"):
        return max(n, SP_HEADS_MIN)
    return n


def shop_inlets(area_m2, unit):
    """落としどころ版の売場の給気口の (数, 1か所の風量)。1人20m3/h の量を、給気口1か所の風量で割って切り上げる。
    5か所を少し超えるだけなら、数は増やさず1か所の風量を上げる。上熊本8・おいらせ5・花巻5・今宿3・苫小牧錦岡5・秋葉6 か所の答えと同じになる。"""
    import math
    q = SHOP_OA_PER_PERSON * area_m2 / SHOP_PEOPLE_M2
    n = max(1, math.ceil(q / unit))
    if n == SHOP_INLET_N + 1 and unit >= 3000 and q <= SHOP_INLET_N * SHOP_INLET_MAX:
        return SHOP_INLET_N, SHOP_INLET_MAX
    return n, unit


def keep_shop_fans(units, plan, n=SHOP_FANS):
    """落としどころ版: 意匠図の売場の有圧換気扇の印が3か所以上あるとき、残す n 台（ふつう2台）を選ぶ。
    印の最も多い外壁で、正面（風除室）から最も遠い端の並びの2台（苫小牧錦岡 機械-13）。units は {"x", "y"} を持つ辞書。"""
    from shapely.geometry import LineString, Point
    if len(units) <= n:
        return list(units)
    cs = list(plan.outline.simplify(300).exterior.coords)
    walls = [LineString([a, b]) for a, b in zip(cs[:-1], cs[1:]) if a != b]
    by = {}
    for u in units:
        p = Point(u["x"], u["y"])
        by.setdefault(min(range(len(walls)), key=lambda i: walls[i].distance(p)), []).append(u)
    g = max(by.values(), key=len)
    front = [r.poly for r in plan.rooms if "風除" in (r.name or "") or "ポーチ" in (r.name or "")]
    far = lambda u: min([f.distance(Point(u["x"], u["y"])) for f in front] or [0.0])
    return sorted(g if len(g) >= n else units, key=far, reverse=True)[:n]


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
