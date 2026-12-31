"""内部仕上表から室ごとの天井高を読み取る。

表の見出し「室名」「天井高」（任意で「階」「備考」）の列位置を探し、同じ行（y座標がそろう文字）を
室名と天井高の組として読む。「１階」「２階」などの階の見出しがあれば、その下の行をその階の室とする。
天井高は m 単位（例: 3.00）または mm 単位（例: 2700）。「直天」「なし」は天井なし（スラブ現し）。

対応形式: JWW・DXF（文字の座標）、PDF（文字情報のあるPDF）。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field


@dataclass
class FinishRow:
    floor: int | None          # 階（不明は None）
    name: str                  # 室名（表記のまま）
    ceiling_h: float | None    # 天井高 [m]（直天は None）
    direct: bool = False       # 直天（天井なし）
    note: str = ""             # 備考


@dataclass
class FinishTable:
    rows: list = field(default_factory=list)

    def lookup(self, name: str, floor: int | None = None) -> FinishRow | None:
        """室名（図面の表記）に対応する行。階が分かれば同じ階を優先する。"""
        k = norm(name)
        if not k:
            return None
        cands = [r for r in self.rows if k in _keys(r.name)]
        if not cands:
            # 「常温原料庫」と「常温原料室」のように末尾の 室/庫 だけが違う表記
            stem = lambda s: re.sub(r"[室庫場]$", "", s)
            cands = [r for r in self.rows if any(stem(x) == stem(k) and len(stem(k)) >= 3 for x in _keys(r.name))]
        if not cands:
            # 「生ごみ庫」と「生ゴミ庫」、「常温室」と「常温庫」、「ポンプ室」と「消火ポンプ庫」、「掃除用具庫」と「清掃用具庫」（月寒）
            same = lambda s: re.sub(r"[室庫場]$", "", s.replace("ゴミ", "ごみ")).replace("清掃", "掃除").replace("消火ポンプ", "ポンプ")
            cands = [r for r in self.rows if any(same(x) == same(k) and len(same(k)) >= 2 for x in _keys(r.name))]
        if not cands:
            return None
        same = [r for r in cands if floor is None or r.floor in (None, floor)]
        return (same or cands)[0]


def norm(t: str) -> str:
    """表記ゆれをそろえる（全角→半角、空白・記号の除去、括弧の統一）。"""
    t = unicodedata.normalize("NFKC", t or "")
    t = re.sub(r"[\s・･()\[\]]", "", t)
    return t.replace("〜", "~").replace("～", "~")


def _keys(name: str) -> set:
    """「ゴミ置場1~3」→ ゴミ置場1・2・3 のように範囲表記を展開した照合キー。"""
    k = norm(name)
    # 「店舗（１）・（２）」→ 店舗1・店舗2・店舗（番号違いの同じ室をまとめた行）
    m = re.fullmatch(r"(\D+?)((?:\d+)+)", k) if re.search(r"\(\s*\d+\s*\)\s*[・･]", unicodedata.normalize("NFKC", name)) else None
    if m:
        digs = re.findall(r"\d+", unicodedata.normalize("NFKC", name))
        return {m.group(1)} | {m.group(1) + d for d in digs} | {k}
    m = re.match(r"(.*?)(\d+)~(\d+)$", k)
    if m and int(m.group(3)) - int(m.group(2)) < 20:
        return {f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)} | {k}
    return {k}


def _floor_of(t: str):
    m = re.fullmatch(r"(B|地下)?(\d+)(階|F)", norm(t).upper())
    if not m:
        return None
    n = int(m.group(2))
    return -n if m.group(1) else n


def _height(t: str):
    """天井高の文字 → (m, 直天か)。読めなければ None。"""
    k = norm(t).upper().replace("CH", "").replace("=", "").replace(",", "")
    if k in ("直天", "直天井", "なし", "無", "-", "スラブ現し", "現し"):
        return (None, True)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(M|MM)?", k)
    if not m:
        return None
    v = float(m.group(1))
    if v > 100:            # mm 表記
        v /= 1000
    return (v, False) if 1.5 <= v <= 20 else None


STRAY = 5.0        # 文字の集まりの幅の何倍まで離れた文字を、表の続きと見るか


def _drop_stray(T):
    """図の枠から遠く離れた所に残った文字（消し忘れの部品など）を除く。1つでもあると図の幅が何倍にも見え、縮尺のかかった図と取り違える（玉津・伊勢・新唐津・札幌屯田）。"""
    def span(v):
        v = sorted(v)
        lo, hi = v[len(v) // 10], v[-1 - len(v) // 10]
        return lo - STRAY * (hi - lo), hi + STRAY * (hi - lo)

    (x0, x1), (y0, y1) = span([t[0] for t in T]), span([t[1] for t in T])
    return [t for t in T if x0 <= t[0] <= x1 and y0 <= t[1] <= y1]


def parse_texts(texts) -> FinishTable:
    """texts: [(x, y, 文字)]（y は上向き）。見出しごとに表ブロックを読む。"""
    T = [(x, y, s) for x, y, s in texts if s and s.strip()]
    T = _drop_stray(T) if len(T) >= 10 else T
    scaled = False
    if T:                                               # 縮尺のかかった図（月寒 A-10: 幅 76m 相当）は、紙の大きさ（A3 の幅）に直してから読む
        w = max(x for x, _, _ in T) - min(x for x, _, _ in T)
        if w > 3000:
            scaled = True
            T = [(x * 400 / w, y * 400 / w, s) for x, y, s in T]
    heads_n = [(x, y) for x, y, s in T if norm(s).rstrip(".").startswith("室名")]
    heads_h = [(x, y) for x, y, s in T if norm(s) in ("天井高", "CH")]
    tab = FinishTable()
    seen = set()
    for hx, hy in heads_h:
        same_row = [(nx, ny) for nx, ny in heads_n if abs(ny - hy) < 3 and nx < hx]
        if not same_row:
            continue
        nx, ny = max(same_row)                          # 天井高の左側で最も近い「室名」
        w = hx - nx                                     # 室名列と天井高列の間隔（列幅の目安）
        below = [(x, y, t) for x, y, t in T if y < ny - 1]
        # 列 = 文字の左端 x がそろう集まり。見出しに最も近い集まりをその列とする
        xs = sorted(round(x) for x, _, _ in below)
        cl = []
        for x in xs:
            if cl and x - cl[-1][-1] <= 3:
                cl[-1].append(x)
            else:
                cl.append([x])
        cls = [(sum(c) / len(c), len(c)) for c in cl if len(c) >= 3]
        cxs = [c for c, _ in cls]
        if not cxs:
            continue
        # 室名列: 見出しは中央寄せ・室名は左寄せのことがあるので、見出し付近（列幅程度）の最も数の多い集まり
        near_n = [(n, -abs(c - nx), c) for c, n in cls if abs(c - nx) <= 0.05 * w + 15]
        if scaled:                                      # 見出しの右は隣の列（床の仕上）が入りやすいので、見出しより左の集まりを先に見る（月寒 A-10）
            near_n = [t for t in near_n if t[2] <= nx + 5] or near_n
        cn = max(near_n)[2] if near_n else min(cxs, key=lambda c: abs(c - nx))
        col_n = sorted([(y, x, t) for x, y, t in below if abs(x - cn) <= 4], reverse=True)
        # 天井高列: 「平均 5.43」のように数値の位置が行ごとにずれるので、見出し付近の数値をすべて拾う
        col_h = [(x, y, t) for x, y, t in below if abs(x - hx) <= 14]
        hb = [x for x, y, t in T if norm(t) == "備考" and abs(y - hy) < 3 and x > hx]
        cbs = [sum(c) / len(c) for c in cl if len(c) >= 2]
        cb = min(cbs, key=lambda c: abs(c - min(hb))) if hb and cbs else None
        heads_f = [(x, y, _floor_of(s)) for x, y, s in T if _floor_of(s) is not None and x < nx + 0.15 * w and y <= hy + 1]
        gaps = sorted(a[0] - b[0] for a, b in zip(col_n, col_n[1:]) if a[0] - b[0] > 0.5)
        row_h = gaps[len(gaps) // 2] if gaps else 8.0
        for y, x, s in col_n:
            if _floor_of(s) is not None or _height(s) is not None:
                continue
            hv = [(abs(yy - y), ss) for xx, yy, ss in col_h if abs(yy - y) < 0.4 * row_h and _height(ss) is not None]
            if not hv:
                continue
            h, direct = _height(min(hv)[1])
            # 「平均 5.43」: 天井を張らず屋根・梁が現しの室の平均高さ（平均天井高算定）→ 天井なしとして扱う
            if any(norm(ss) == "平均" for xx, yy, ss in col_h if abs(yy - y) < 0.6 * row_h):
                direct = True
            # 直上の階見出し（同じ行を含む）
            floor = min(((fy, f) for fx, fy, f in heads_f if fy >= y - 0.4 * row_h), default=(None, None))[1]
            notes = [ss for xx, yy, ss in below if cb is not None and abs(xx - cb) <= 4 and abs(yy - y) < 0.4 * row_h]
            key = (floor, norm(s))
            if key in seen:
                continue
            seen.add(key)
            tab.rows.append(FinishRow(floor, s.strip(), h, direct, " ".join(n.strip() for n in notes)))
    return tab


def read(path: str, page: int | None = None) -> FinishTable:
    p = path.lower()
    if p.endswith((".jww", ".jwc")):
        from . import jww_reader as jr
        texts = [(e.data[0], e.data[1], e.text) for e in jr.entities_mm(jr.read(path)) if e.kind == "text"]
    elif p.endswith(".dxf"):
        import ezdxf
        msp = ezdxf.readfile(path).modelspace()
        texts = [(e.dxf.insert.x, e.dxf.insert.y, e.dxf.text) for e in msp.query("TEXT")]
        texts += [(e.dxf.insert.x, e.dxf.insert.y, e.plain_text()) for e in msp.query("MTEXT")]
    elif p.endswith(".pdf"):
        import fitz
        doc = fitz.open(path)
        texts = []
        for i, pg in enumerate(doc):
            if page is not None and i != page:
                continue
            H = pg.rect.height
            for x0, y0, x1, y1, s, *_ in pg.get_text("words"):
                texts.append((x0, H - (y0 + y1) / 2, s))
    else:
        raise ValueError("内部仕上表は JWW・DXF・PDF に対応しています")
    return parse_texts(texts)


def apply(plan, tab: FinishTable, floor: int | None) -> list:
    """室に天井高を設定し、照合結果の注記を返す。"""
    hit, miss = 0, []
    for r in plan.rooms:
        if not r.name:
            continue
        row = tab.lookup(r.name, floor)
        if not row:
            if r.use not in ("unknown",):
                miss.append(r.name)
            continue
        hit += 1
        r.ceiling_h = row.ceiling_h
        r.direct_ceiling = row.direct
        if row.note:
            r.finish_note = row.note
    notes = [f"内部仕上表: {hit}室の天井高を反映"]
    if miss:
        notes.append("内部仕上表に見つからない室（天井高は建物条件の値）: " + "・".join(sorted(set(miss))[:15]))
    return notes
