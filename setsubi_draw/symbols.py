"""作図記号（CADシンボル）。

記号の形・大きさは、設計図の凡例と平面図の描き方に合わせる（2026-12-18 ユーザー指示「CADシンボルは図面例を踏襲」）。
手本: 宮若宮田店の機械設備図（河村佐藤デザイン）
  - 機械-01 特記仕様書の凡例（配管の線種、汚水桝・雨水桝、消火器、VD、ベントキャップ）
  - 機械-08 消火設備の凡例（SPヘッド 下向72℃・下向96℃・上向、補助散水栓、仕切弁・逆止弁）
  - 機械-09 SP平面図、機械-04 衛生平面図、機械-11・12 空調平面図、機械-14 換気平面図
大きさは実寸 [mm]（1/200 で印刷したときに凡例と同じ大きさ。例: SPヘッド r=170 → 図上 0.85mm）。

各関数は図形の部品のリストを返す。部品は
  ("line", (x0, y0), (x1, y1))
  ("circle", (x, y), r)
  ("fill", [(x, y), ...])              塗りつぶし（ハッチ）
  ("text", (x, y), 文字, 高さ, 位置)     位置は "c"（中央）/ "l"（左下）
で、output.py が DXF と PNG の両方に同じ形で描く。
"""
from __future__ import annotations

import math

# ---- 配管・ダクトの線（機械-01 凡例）: 色は JWW の線色を DXF の色番号に置き換えた
#   JWW 線色1 水色→4、2 黒→7、3 緑→3、4 黄→2、5 ピンク→6、6 青→5
LINE_STYLE = {
    #  系統: (DXF色, DXF線種, PNG色, PNGの線, 線の中に書く記号)
    "CW": (4, "DASHDOT", "#00a0c8", (0, (10, 3, 2, 3)), ""),       # 給水: 水色の一点鎖線
    "HW": (1, "DASHDOT2", "#d62728", (0, (10, 3, 2, 3, 2, 3)), ""),  # 給湯: 赤の二点鎖線（JIS）
    "D":  (7, "CONTINUOUS", "#222222", "-", ""),                     # 排水: 黒の実線
    "V":  (3, "DOT", "#2ca02c", (0, (1, 2)), ""),                    # 通気: 緑の点線
    "RD": (7, "CONTINUOUS", "#444444", "-", "RD"),                   # 雨水: 黒の実線＋RD
    "SP": (3, "CONTINUOUS", "#2a9d2a", "-", "SP"),                   # スプリンクラー: 緑＋SP
    "FH": (1, "CONTINUOUS", "#b30000", "-", "H"),
    "R":  (3, "CONTINUOUS", "#3c8d3c", "-", "R"),                    # 冷媒: 緑＋R
    "DR": (2, "CONTINUOUS", "#c8a000", "-", "D"),                    # ドレン: 黄＋D
    "EA": (6, "CONTINUOUS", "#d6409f", "-", "EA"),                   # 排気ダクト: ピンク
    "OA": (5, "CONTINUOUS", "#1f4fcf", "-", "OA"),                   # 外気ダクト: 青
    "SE": (5, "CONTINUOUS", "#8c564b", "-", "SE"),
    "SA": (4, "CONTINUOUS", "#0097a7", "-", "SA"),                   # 給気ダクト（図面の記載を写すだけ。デシカント空調など）
    "RA": (30, "CONTINUOUS", "#e08a00", "-", "RA"),                  # 還気ダクト（同上）
}

R_HEAD = 170          # SPヘッド（機械-08 凡例 r=171、機械-09 平面 r=160）
R_HEAD_UP = 250       # 上向ヘッドの外側の円（凡例 r=246、平面 r=274）


def _circle_fill(x, y, r, n=24):
    return [(x + r * math.cos(2 * math.pi * k / n), y + r * math.sin(2 * math.pi * k / n)) for k in range(n)]


def sp_head(x, y, kind="down"):
    """SPヘッド（機械-08 凡例）。down=下向72℃（円）、hot=下向96℃（塗りつぶし円）、up=上向（二重円）。"""
    if kind == "up":
        return [("circle", (x, y), R_HEAD), ("circle", (x, y), R_HEAD_UP)]
    if kind == "hot":
        return [("circle", (x, y), R_HEAD), ("fill", _circle_fill(x, y, R_HEAD))]
    return [("circle", (x, y), R_HEAD)]


def aux_hydrant(x, y):
    """補助散水栓（機械-08 凡例: 箱の対角の下半分を塗る。幅530×高さ300）。"""
    w, h = 265, 150
    return [("line", (x - w, y - h), (x + w, y - h)), ("line", (x + w, y - h), (x + w, y + h)),
            ("line", (x + w, y + h), (x - w, y + h)), ("line", (x - w, y + h), (x - w, y - h)),
            ("fill", [(x - w, y - h), (x + w, y - h), (x + w, y + h)]),
            ("text", (x + w + 80, y - h), "補助散水栓", 120, "l")]


def extinguisher(x, y, kind="ABC"):
    """消火器（機械-01 凡例: 円 r=561 に「消」）。強化液は「強」。"""
    return [("circle", (x, y), 450), ("text", (x, y), "強" if kind == "強化液" else "消", 420, "c")]


def sewage_pit(x, y, small=True):
    """汚水桝（機械-01 凡例）。小口径塩ビ桝=二重円（r350/r220）、コンクリート桝=四角に内接円。"""
    if small:
        return [("circle", (x, y), 350), ("circle", (x, y), 220)]
    a = 522
    return _box(x, y, a, a) + [("circle", (x, y), a)]


def rain_pit(x, y, small=True):
    """雨水桝（機械-01 凡例）。小口径塩ビ桝=円にX、コンクリート桝=四角にX。"""
    if small:
        d = 246
        return [("circle", (x, y), 350), ("line", (x - d, y - d), (x + d, y + d)), ("line", (x - d, y + d), (x + d, y - d))]
    a = 522
    return _box(x, y, a, a) + [("line", (x - a, y - a), (x + a, y + a)), ("line", (x - a, y + a), (x + a, y - a))]


def trap_pit(x, y):
    """トラップ桝（機械-04: 円に T）。"""
    return [("circle", (x, y), 350), ("text", (x, y), "T", 260, "c")]


def downspout(x, y):
    """竪樋（建築工事）の位置: 小円に RD。"""
    return [("circle", (x, y), 120), ("text", (x + 160, y + 160), "RD", 140, "l")]


def ceiling_fan(x, y, m3h=None):
    """天井換気扇（機械-14: 四角にX、横に風量）。"""
    a = 350
    out = _box(x, y, a, a) + [("line", (x - a, y - a), (x + a, y + a)), ("line", (x - a, y + a), (x + a, y - a))]
    if m3h:
        out.append(("text", (x + a + 80, y - a), f"{m3h:.0f}", 140, "l"))
    return out


def supply_fan(x, y, m3h=None):
    """給気ファン・給気口: 四角に円（機械-14 の有圧扇・給気の形に近い）。"""
    a = 350
    out = _box(x, y, a, a) + [("circle", (x, y), 250)]
    if m3h:
        out.append(("text", (x + a + 80, y - a), f"{m3h:.0f}", 140, "l"))
    return out


def vent_cap(x, y, ang=0.0):
    """ベントキャップ（機械-01 凡例: 管端の縦線と半円）。ang は管の向き [rad]（外向き）。"""
    c, s = math.cos(ang), math.sin(ang)
    px, py = -s * 350, c * 350
    return [("line", (x + px, y + py), (x - px, y - py)), ("circle", (x + c * 350, y + s * 350), 350)]


def indoor_unit(x, y, kw, kind=""):
    """天井カセット4方向（機械-11・12: 四角の中に角を落とした四角、能力を kW×10 の数字で）。"""
    a, b, ch = 475, 400, 110
    oct_ = [(x - b + ch, y - b), (x + b - ch, y - b), (x + b, y - b + ch), (x + b, y + b - ch),
            (x + b - ch, y + b), (x - b + ch, y + b), (x - b, y + b - ch), (x - b, y - b + ch)]
    out = _box(x, y, a, a) + [("line", p, q) for p, q in zip(oct_, oct_[1:] + oct_[:1])]
    out.append(("text", (x - b + 60, y - b + 60), f"{round(kw * 10):d}", 160, "l"))
    if kind:            # 天井カセットでない室内機（壁掛・スポット）は形の名前を下に書く
        out.append(("text", (x - a, y - a - 220), kind, 160, "l"))
    return out


def outdoor_unit(x, y, kw=None, tag="PAC"):
    """空冷パッケージの屋外機（機械-11・12: 長方形 950×800 に能力、横に機器番号）。"""
    out = _box(x, y, 475, 400)
    if kw:
        out.append(("text", (x - 400, y - 340), f"{round(kw * 10):d}", 160, "l"))
    out += equipment_tag(x - 1300, y, tag, "")
    return out


def equipment_tag(x, y, name, no):
    """機器番号の札（機械-11〜14: 横線の上に記号、下に番号）。"""
    return [("line", (x - 450, y), (x + 450, y)), ("text", (x, y + 200), name, 150, "c"),
            ("text", (x, y - 200), str(no), 150, "c")] if no != "" else \
           [("line", (x - 450, y), (x + 450, y)), ("text", (x, y + 200), name, 150, "c")]


def grease_trap(x, y):
    """グリース阻集器（機械-04: 長方形を2つの X で表す）。"""
    out = []
    for dx in (-300, 300):
        out += _box(x + dx, y, 300, 450) + [("line", (x + dx - 300, y - 450), (x + dx + 300, y + 450)),
                                               ("line", (x + dx - 300, y + 450), (x + dx + 300, y - 450))]
    out.append(("text", (x + 700, y + 300), "GT", 160, "l"))
    return out


def pump_pit(x, y, name="PD"):
    """排水ピット・中継槽（四角に円＝水中ポンプ）。"""
    return _box(x, y, 500, 500) + [("circle", (x, y), 300), ("text", (x + 600, y + 300), name, 160, "l")]


def riser(x, y):
    """立管: 円に中心の点（小さい塗り）。"""
    return [("circle", (x, y), 200), ("fill", _circle_fill(x, y, 60, 12))]


def gate_valve(x, y):
    """仕切弁（機械-08 凡例: 蝶ネクタイ形 750×520）。"""
    a, h = 375, 260
    return [("line", (x - a, y - h), (x - a, y + h)), ("line", (x - a, y + h), (x + a, y - h)),
            ("line", (x + a, y - h), (x + a, y + h)), ("line", (x + a, y + h), (x - a, y - h))]


def meter(x, y):
    """量水器: 四角に M と前後の仕切弁。"""
    return _box(x, y, 300, 220) + [("text", (x, y), "M", 220, "c")] + gate_valve(x - 900, y) + gate_valve(x + 900, y)


def _box(x, y, a, b):
    return [("line", (x - a, y - b), (x + a, y - b)), ("line", (x + a, y - b), (x + a, y + b)),
            ("line", (x + a, y + b), (x - a, y + b)), ("line", (x - a, y + b), (x - a, y - b))]


def for_source(x, y, labels):
    """起点・機器の文字（R.sources の名前）から記号を選ぶ。合わなければ None（従来の円と文字）。"""
    t = " ".join(labels)
    if "消火器" in t:
        return extinguisher(x, y, "強化液" if "強化液" in t else "ABC")
    if "屋外機" in t:
        return outdoor_unit(x, y)
    if "阻集器" in t or t.startswith("GT"):
        return grease_trap(x, y)
    if "PD-1" in t or "ポンプ槽" in t or "中継" in t:
        return pump_pit(x, y, "PU" if ("汚水ポンプ" in t or "中継" in t) else "PD")
    if "竪樋" in t and "桝" not in t:
        return downspout(x, y)
    if "雨水桝" in t or "最終雨水桝" in t:
        return rain_pit(x, y)
    if "トラップ" in t and "桝" in t:
        return trap_pit(x, y)
    if "桝" in t:
        return sewage_pit(x, y)
    if "量水器" in t:
        return meter(x, y)
    if t.startswith(("パス", "FE 送風機")) or "エアー搬送" in t:
        return supply_fan(x, y)
    return None


LEGEND = [
    # (名前, 系統の線 or 記号関数)
    ("給水管", "CW"), ("給湯管", "HW"), ("排水管", "D"), ("通気管", "V"), ("雨水排水管", "RD"),
    ("スプリンクラー管", "SP"), ("冷媒管（空調工事）", "R"), ("ドレン管（空調工事）", "DR"),
    ("排気ダクト", "EA"), ("外気ダクト", "OA"),
    ("スプリンクラーヘッド（下向型 72℃）", lambda x, y: sp_head(x, y, "down")),
    ("スプリンクラーヘッド（下向型 96℃）", lambda x, y: sp_head(x, y, "hot")),
    ("スプリンクラーヘッド（上向型）", lambda x, y: sp_head(x, y, "up")),
    ("補助散水栓", lambda x, y: aux_hydrant(x, y)[:-1]),
    ("消火器", lambda x, y: extinguisher(x, y)),
    ("汚水桝（小口径塩ビ桝）", lambda x, y: sewage_pit(x, y)),
    ("雨水桝（小口径塩ビ桝）", lambda x, y: rain_pit(x, y)),
    ("グリース阻集器", lambda x, y: grease_trap(x, y)[:-1]),
    ("天井換気扇", lambda x, y: ceiling_fan(x, y)),
    ("給気ファン", lambda x, y: supply_fan(x, y)),
    ("室内機（天井カセット形）", lambda x, y: indoor_unit(x, y, 5.6)),
    ("屋外機", lambda x, y: _box(x, y, 475, 400)),
    ("仕切弁", lambda x, y: gate_valve(x, y)),
]


def legend(x0, y0, systems):
    """凡例の表（左上を (x0, y0) とする）。systems の線と、記号の一覧。"""
    out = [("text", (x0, y0 + 400), "凡　例", 300, "l")]
    rows = [(n, v) for n, v in LEGEND if not isinstance(v, str) or v in systems]
    h = 1400
    out += [("line", (x0, y0), (x0 + 16000, y0))]
    for i, (name, v) in enumerate(rows):
        y = y0 - h * (i + 0.5)
        if isinstance(v, str):
            out.append(("pipe", v, (x0 + 400, y), (x0 + 4200, y)))
        else:
            out += v(x0 + 2300, y)
        out.append(("text", (x0 + 5000, y - 120), name, 220, "l"))
        out.append(("line", (x0, y - h / 2), (x0 + 16000, y - h / 2)))
    n = len(rows)
    out += [("line", (x0, y0), (x0, y0 - h * n)), ("line", (x0 + 4600, y0), (x0 + 4600, y0 - h * n)),
            ("line", (x0 + 16000, y0), (x0 + 16000, y0 - h * n))]
    return out
