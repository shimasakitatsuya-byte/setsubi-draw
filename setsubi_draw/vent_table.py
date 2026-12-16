"""換気設備機器表（機械設備図）の読取り: 機器番号（FE/FEK/FS-n）ごとの設置室・風量・台数。

表は左右2段組みのことが多い。機器番号と同じ行・同じ段にある室名、すぐ下の行の「×○○m3/h」を拾う。
室ごとの排気量（FE・FEK）と給気量（FS）にまとめ、自動作図の換気量の計算値より優先する。
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from .finish_table import norm

ROOM_RE = r"(室|トイレ|便所|便房|庫|通路|天井内|場|倉庫|廊下)"


@dataclass
class VentTable:
    items: list = field(default_factory=list)     # (id, 室名, 風量m3/h, 台数)
    notes: list = field(default_factory=list)

    def by_room(self):
        out = defaultdict(lambda: {"ea": 0.0, "sa": 0.0, "ids": []})
        for i, room, q, n in self.items:
            k = "sa" if i.startswith("FS") else "ea"
            out[room][k] += q * n
            out[room]["ids"].append(f"{i}({q:.0f}m3/h×{n})" if n > 1 else f"{i}({q:.0f}m3/h)")
        return dict(out)

    def lookup(self, name: str):
        k = norm(name)
        rooms = self.by_room()
        for rn, v in rooms.items():
            a = norm(rn)
            b = a.replace("男子", "男").replace("女子", "女").replace("便所", "便房")
            if k in (a, b) or (len(k) >= 2 and (a.endswith(k) or k.endswith(a))):
                return v
            # 「客用男子トイレ」と「客用トイレ(男)」
            g = re.search(r"(男|女)", b)
            if g and re.sub(r"男子?|女子?", "", b) == re.sub(r"男|女", "", k) and g.group(1) in k:
                return v
        return None


def read(path: str) -> VentTable:
    from . import jww_reader as jr
    doc = jr.read(path)
    T = [(e.data[0], e.data[1], e.text.strip()) for e in jr.entities_mm(doc) if e.kind == "text" and e.text.strip()]
    tab = VentTable()
    ids = [(x, y, s) for x, y, s in T if re.fullmatch(r"F(E|EK|S|SK)-\d+", s)]
    if not ids:
        tab.notes.append("換気機器表: 機器番号（FE-1 等）が見つかりません")
        return tab
    xs = []
    for x in sorted(x for x, _, _ in ids):        # 段の左端（機器番号の列）を 3m の幅でまとめる
        if not xs or x - xs[-1] > 3000:
            xs.append(x)
    for x, y, s in ids:
        # 同じ段: 機器番号の x から次の段の機器番号の x まで
        nxt = min((c for c in xs if c > x + 3000), default=1e12)
        same = [(tx, ty, t) for tx, ty, t in T if x - 500 <= tx < nxt - 500]
        rooms = [(tx, t) for tx, ty, t in same if abs(ty - y) < 150 and re.search(ROOM_RE, t)
                 and not re.search(r"型\s*式|名\s*称|付\s*属", t) and tx > x + 2000]
        if not rooms:
            continue
        rx, room = max(rooms)                       # 行のいちばん右の室名
        cap = [t for tx, ty, t in same if -1000 < ty - y < -300 and re.search(r"m3\s*[／/]\s*h", t)]
        m = re.search(r"([\d,]+)\s*m3", cap[0]) if cap else None
        if not m:
            continue
        q = float(m.group(1).replace(",", ""))
        nums = [(tx, t) for tx, ty, t in same if abs(ty - y) < 150 and re.fullmatch(r"\d{1,2}", t) and rx - 2000 < tx < rx]
        n = int(max(nums)[1]) if nums else 1
        tab.items.append((s, room, q, n))
    return tab
