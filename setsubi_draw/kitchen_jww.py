"""厨房メーカーの給水・給湯・排水設備図（JWW）から接続点を読み取る。

PDF 版（kitchen_reader）と同じ考え方: 「給水 15A FL+100H 床立 …」の注記の下線の端から
引出線をたどり、もう一方の端を接続点とする。JWW は文字がそのまま読めるので OCR は不要。
座標は PDF 版に合わせて「用紙上の pt・y 下向き」で返す（engine._add_kitchen がそのまま使える）。
"""
from __future__ import annotations
import math
from . import jww_reader as jr
from .kitchen_reader import Connection, KitchenSheet, _kind, _size

PT = 72.0 / 25.4      # 用紙 mm → pt


def room_centers(path: str, labels):
    """1つの JWW に複数室の給排水図が別々に描かれているとき（ドリームホープ館 機械-25〜28: 惣菜・寿司・鮮魚が1図、
    産直が別の図）、室名ごとに「まわり 200mm（用紙）以内に接続注記が最も多い室名の文字」の位置を返す。{室名: (x, y) 用紙mm}"""
    doc = jr.read(path)
    ents = list(jr.explode(doc))
    conns = [e for e in ents if e.kind == "text" and _kind(e.text.strip()) and _size(e.text.strip())]
    out = {}
    for lab in labels:
        best = None
        for e in ents:
            if e.kind == "text" and lab in e.text:
                n = sum(1 for c in conns if abs(c.data[0] - e.data[0]) < 200 and abs(c.data[1] - e.data[1]) < 200)
                if n and (best is None or n > best[0]):
                    best = (n, (e.data[0], e.data[1]))
        if best:
            out[lab] = best[1]
    return out


def read(path: str, near=None):
    """戻り値: (KitchenSheet, 線分リスト[pt, y下向き], 給排水図の範囲[pt])"""
    doc = jr.read(path)
    ents = list(jr.explode(doc))
    conns = [e for e in ents if e.kind == "text" and _kind(e.text.strip()) and _size(e.text.strip())]
    groups = [getattr(e, "topgroup", e.group) for e in conns]
    g = max(set(groups), key=groups.count) if groups else 0
    scale = doc.scales[g] if 0 <= g < len(doc.scales) and doc.scales[g] > 0 else 50.0
    ks = KitchenSheet(path, 0, scale)
    if not conns:
        return ks, [], None
    # 同じ JWW に別縮尺の詳細図の注記が混じることがある → 注記の中央値から 200mm（用紙）以内だけを使う
    if near:
        # 指定の室名の近くの注記の中央値を中心にする（同じ JWW の別の室の給排水図を混ぜない）
        cc = [c for c in conns if abs(c.data[0] - near[0]) < 200 and abs(c.data[1] - near[1]) < 200] or conns
    else:
        cc = conns
    mx = sorted(c.data[0] for c in cc)[len(cc) // 2]
    my = sorted(c.data[1] for c in cc)[len(cc) // 2]
    lim = 150 if near else 200
    conns = [c for c in conns if abs(c.data[0] - mx) < lim and abs(c.data[1] - my) < lim]
    # 給排水図の範囲: 接続注記の外接矩形を広げたもの（同じ JWW の平面図・電気設備図は含めない）
    xs = [c.data[0] for c in conns] + [c.data[2] for c in conns]
    ys = [c.data[1] for c in conns]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    box = (min(xs) - 0.25 * w - 20, min(ys) - 0.25 * h - 20, max(xs) + 0.25 * w + 20, max(ys) + 0.25 * h + 20)
    tit = [e for e in ents if e.kind == "text" and "給水・給湯・排水設備図" in e.text]

    def inside(x, y):
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]

    lines = []
    for e in ents:
        if e.kind == "line":
            x1, y1, x2, y2 = e.data[:4]
            if inside(x1, y1) and inside(x2, y2) and math.dist((x1, y1), (x2, y2)) > 0.05:
                lines.append(((x1, y1), (x2, y2), (getattr(e, "topgroup", e.group), e.layer)))
    # 端点の索引（0.5mm 格子）
    idx = {}
    for i, (a, b, _) in enumerate(lines):
        for p in (a, b):
            idx.setdefault((round(p[0] * 2), round(p[1] * 2)), []).append(i)

    def touching(p, tol=0.35):
        out = set()
        kx, ky = round(p[0] * 2), round(p[1] * 2)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in idx.get((kx + dx, ky + dy), []):
                    a, b, _ = lines[i]
                    if math.dist(a, p) < tol or math.dist(b, p) < tol:
                        out.add(i)
        return out

    def leader(e):
        """注記の基線（下線）に触れる線から、同じレイヤの線を順にたどり、注記から最も遠い端を返す。"""
        x0, y0, x1, y1, sx, sy, ang = e.data
        L, R = min(x0, x1), max(x0, x1)
        tl = max(1.5, len(e.text) * min(abs(sx), 5) * 1.1)     # 文字列の長さの目安（x1 が短いことがある）
        R2 = max(R, L + tl)
        start = [i for i, (a, b, _) in enumerate(lines)
                 if all(abs(p[1] - y0) < 1.2 for p in (a, b)) and min(a[0], b[0]) < R2 + 3 and max(a[0], b[0]) > L - 3]
        if not start:
            return None
        best, bd = None, 0.0
        for s0 in start:
            lay = lines[s0][2]
            seen, stack = {s0}, [(p, 0) for p in lines[s0][:2]]
            while stack:
                p, dep = stack.pop()
                d = min(math.dist(p, (min(max(p[0], L), R2), y0)), 1e9)
                if d > bd:
                    best, bd = p, d
                if dep > 14 or len(seen) > 80:
                    continue
                for j in touching(p):
                    if j in seen or lines[j][2] != lay:
                        continue
                    seen.add(j)
                    a, b, _ = lines[j]
                    stack.append((b if math.dist(a, p) < math.dist(b, p) else a, dep + 1))
        return best if bd > 2.0 else None

    segs = [((a[0] * PT, -a[1] * PT), (b[0] * PT, -b[1] * PT)) for a, b, _ in lines]
    for e in conns:
        s = e.text.strip()
        x0, y0, x1, y1, sx, sy, ang = e.data
        if abs(ang) > 1 and abs(abs(ang) - 360) > 1:
            continue                          # 縦書き・斜めの注記は対象外
        q = leader(e)
        pt = (q[0] * PT, -q[1] * PT) if q else None
        kind, size = _kind(s), _size(s)
        if pt and any(c.kind == kind and math.dist((c.x, c.y), pt) < 3 for c in ks.connections):
            continue
        X0, X1 = min(x0, x1) * PT, max(x0, x1) * PT
        ks.connections.append(Connection(kind, size, *(pt or ((X0 + X1) / 2, -y0 * PT)), s[:60],
                                         indirect=("間接" in s or "(HT)" in s or "（HT）" in s),
                                         found_leader=pt is not None))
    ks.title = tit[0].text if tit else ""
    # 給排水図の中の文字（室名で、どの接続点がどの室のものかを分けるのに使う）
    ks.texts = [(e.text.strip(), (e.data[0] + e.data[2]) / 2 * PT, -e.data[1] * PT) for e in ents
                if e.kind == "text" and e.text.strip() and inside(e.data[0], e.data[1])]
    return ks, segs, tuple(v * PT for v in box)
