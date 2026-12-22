"""衛生器具表（機械設備図の「器具表」）の読取り。

表の形: 上段に室名の列見出し（客用トイレ 男・従業員トイレ 女・精肉作業室 …）、左端に器具名の行、
交点に台数。台数の文字は行の基準線から少し上下にずれて書かれることが多いので、最も近い器具名の行に割り当てる。
室名ごとの器具の種類と台数を返し、自動作図では「室の大きさからの推定」より優先する。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .finish_table import norm

# 器具名 → 自動作図の器具種別（rules.FIXTURES）。上から順に照合
KIND_RULES = [
    (r"大便器", "wc_tank"),
    (r"小便器(?!用)", "urinal"),
    (r"洗面器", "lav"),
    (r"手洗器", "hand"),
    (r"掃除流し|掃除用流し|SK", "mop"),
    (r"自在水栓|混合水栓|レバー式", "kitchen"),   # 作業室の流し（流し本体は建築・厨房工事、水栓と排水は本工事）
]
SKIP = r"手摺|ベビー|ドライヤー|化粧鏡|散水栓|カップリング|オストメイト|紙巻"


@dataclass
class FixtureTable:
    rooms: dict = field(default_factory=dict)        # 室名（表の表記）→ Counter(kind)
    notes: list = field(default_factory=list)

    def lookup(self, name: str):
        k = norm(name)
        if not k:
            return None
        for rn, c in self.rooms.items():
            if norm(rn) == k:
                return c
        for rn, c in self.rooms.items():          # 「客用トイレ男」と「客用トイレ(男)」
            if norm(rn).replace("用", "") == k.replace("用", ""):
                return c
        for rn, c in self.rooms.items():          # 「便房」と「福祉型便房」（片方がもう片方の末尾）
            a, b = norm(rn), k
            if len(min(a, b, key=len)) >= 2 and (a.endswith(b) or b.endswith(a)):
                return c
        return None


def _kind(name: str):
    if re.search(SKIP, name):
        return None
    for pat, k in KIND_RULES:
        if re.search(pat, name):
            return k
    return None


def read(path: str) -> FixtureTable:
    from . import jww_reader as jr
    doc = jr.read(path)
    T = [(e.data[0], e.data[1], e.text.strip()) for e in jr.entities_mm(doc) if e.kind == "text" and e.text.strip()]
    tab = FixtureTable()
    # 見出し「器具表」の下にある表だけを見る
    head = [t for t in T if re.sub(r"\s", "", t[2]) == "器具表"]
    if not head:
        tab.notes.append("「器具表」の見出しが見つかりません")
        return tab
    hy = head[0][1]
    below = [t for t in T if t[1] < hy]
    # 室名の列見出し: 同じ高さに3つ以上並ぶ、漢字を含む文字（器具名の列より右）
    rows = defaultdict(list)
    for x, y, s in below:
        rows[round(y / 100)].append((x, y, s))
    hdr = None
    for k in sorted(rows, reverse=True):
        names = [r for r in rows[k] if re.search(r"(トイレ|便房|室|庫|屋外)", r[2])]
        if len(names) >= 3:
            hdr = names
            break
    if not hdr:
        # 列見出しが段違いに書かれた表（GR大野城: 客用トイレ女・惣菜作業室・フードコート…が高さ 2,920〜3,490 にばらつく）:
        # 最も上の室名から 800mm 以内の室名をまとめて列見出しとする。「（店舗作業室）」のような括弧書きの補足は除く
        cand = [t for t in below if re.search(r"(トイレ|便房|室|庫|屋外|外部|コート)", t[2])
                and not re.match(r"[（(]", t[2].strip()) and not re.search(r"器具|名称|表", t[2])]
        if cand:
            top = max(t[1] for t in cand)
            band = [t for t in cand if t[1] >= top - 800]
            if len(band) >= 3:
                hdr = band
    if not hdr:
        tab.notes.append("室名の列見出しが見つかりません")
        return tab
    cols = sorted((x, re.sub(r"\s+", "", s)) for x, y, s in hdr)
    col_y = min(t[1] for t in hdr)
    xmin = min(x for x, _ in cols)
    pitch = min((b[0] - a[0] for a, b in zip(cols, cols[1:])), default=800)
    # 器具名の行: 表の左端の列（最も左の x 付近）の文字
    # 器具名の列: 器具らしい名前（便器・洗面器・水栓・流し…）が最も多く並ぶ x
    fx = [round(x, -2) for x, y, s in below if y < col_y and x < xmin and re.search(r"便器|洗面器|手洗|水栓|流し", s)]
    if not fx:
        tab.notes.append("器具名の列が見つかりません")
        return tab
    left = Counter(fx).most_common(1)[0][0]
    items = [(y, s) for x, y, s in below if y < col_y and abs(x - left) < 300]
    cnt = defaultdict(Counter)
    raw = defaultdict(Counter)
    for x, y, s in below:
        if y >= col_y or not re.fullmatch(r"\d{1,2}", s):
            continue
        if x < xmin - pitch / 2 or x > cols[-1][0] + pitch / 2:
            continue                                   # 合計列など
        col = min(cols, key=lambda c: abs(c[0] - x))
        if abs(col[0] - x) > pitch / 2:
            continue
        it = min(items, key=lambda r: abs(r[0] - y), default=None)
        if it is None or abs(it[0] - y) > 450:
            continue
        k = _kind(it[1])
        room = col[1]
        m = re.search(r"（(客用|従業員)(男子|女子)）", it[1])
        if m and not (m.group(1) in room and m.group(2)[0] in room):
            alt = next((c[1] for c in cols if m.group(1) in c[1] and m.group(2)[0] in c[1]), None)
            if alt:
                # 器具名の行が「従業員男子」なのに客用の列に台数がある、のような食い違いは器具名の方に合わせる
                tab.notes.append(f"器具表: 「{it[1]}」の台数 {s} が「{room}」の列に書かれていたため、"
                                 f"器具名に合わせて「{alt}」として扱いました（列の確認が必要）")
                room = alt
        raw[room][(it[1], round(it[0]))] += int(s)
        if k:
            cnt[room][k] += int(s)
    for room, c in cnt.items():
        if c.get("kitchen"):
            # 1つの流しに複数の水栓（給水・混合）が付くので、流しの数は水栓の行の最大値とする
            per = [n for (name, _), n in raw[room].items() if _kind(name) == "kitchen"]
            c["kitchen"] = max(per)
        tab.rooms[room] = c
    return tab


def place(room, counts):
    """台数どおりの器具を室の壁沿いに並べる（位置は推定）。"""
    from .model import FixtureInsert
    g = room.poly.buffer(-300)
    if g.geom_type == "MultiPolygon":
        g = max(g.geoms, key=lambda x: x.area)
    if g.is_empty or g.geom_type != "Polygon":
        g = room.poly
        if g.geom_type == "MultiPolygon":
            g = max(g.geoms, key=lambda x: x.area)
    ring = g.exterior
    kinds = [k for k in ("wc_tank", "urinal", "lav", "hand", "kitchen", "mop") for _ in range(counts.get(k, 0))]
    out = []
    for i, k in enumerate(kinds):
        p = ring.interpolate((i + 0.5) / max(1, len(kinds)) * 0.5, normalized=True)
        out.append(FixtureInsert(k, p.x, p.y, "器具表"))
    return out
