"""厨房図など部分図を、建物平面図の該当位置へ自動で位置合わせする。

両方の線を 100mm 格子の画像にして、0/90/180/270° の回転それぞれで
相互相関（FFT）を取り、最も線が重なる位置と向きを採用する。
探索範囲は、建物平面図上の室名（例: 「惣菜作業室」）の周囲に限定できる。
"""
from __future__ import annotations
import math

import numpy as np

CELL = 100.0   # mm


def _raster(lines, x0, y0, nx, ny, width=1):
    img = np.zeros((nx, ny), dtype=np.float32)
    for (ax, ay), (bx, by) in lines:
        n = int(max(abs(bx - ax), abs(by - ay)) / CELL) + 1
        for t in np.linspace(0, 1, n + 1):
            i = int((ax + (bx - ax) * t - x0) / CELL)
            j = int((ay + (by - ay) * t - y0) / CELL)
            if 0 <= i < nx and 0 <= j < ny:
                img[max(0, i - width + 1):i + width, max(0, j - width + 1):j + width] = 1
    return img


def _rot(p, k):
    x, y = p
    return [(x, y), (-y, x), (-x, -y), (y, -x)][k]


def align(part_lines, plan_lines, search_center=None, search_radius=25000.0, points=None, zone=None):
    """part_lines（部分図の線, mm）を plan_lines（建物平面図の線, mm）に合わせる変換を返す。

    戻り値: (k, dx, dy, score) … 点 p は rot90^k(p) + (dx, dy) に写る
    """
    if search_center:
        cx, cy = search_center
        plan_lines = [l for l in plan_lines if
                      min(math.dist(l[0], (cx, cy)), math.dist(l[1], (cx, cy))) < search_radius]
    if not plan_lines or not part_lines:
        return None
    px = [p[0] for l in plan_lines for p in l]
    py = [p[1] for l in plan_lines for p in l]
    X0, Y0 = min(px) - 2000, min(py) - 2000
    NX = int((max(px) - X0) / CELL) + 40
    NY = int((max(py) - Y0) / CELL) + 40
    P = _raster(plan_lines, X0, Y0, NX, NY, width=2)
    FP = np.fft.rfft2(P, s=(NX * 2, NY * 2))
    best = None
    for k in range(4):
        rl = [(_rot(a, k), _rot(b, k)) for a, b in part_lines]
        qx = [p[0] for l in rl for p in l]
        qy = [p[1] for l in rl for p in l]
        x0, y0 = min(qx), min(qy)
        nx = int((max(qx) - x0) / CELL) + 2
        ny = int((max(qy) - y0) / CELL) + 2
        if nx >= NX or ny >= NY:
            continue
        Q = _raster(rl, x0, y0, nx, ny, width=1)
        FQ = np.fft.rfft2(Q[::-1, ::-1], s=(NX * 2, NY * 2))
        C = np.fft.irfft2(FP * FQ, s=(NX * 2, NY * 2))
        C = C[nx - 1:NX, ny - 1:NY]          # 部分図が平面図内に収まる位置
        if C.size == 0:
            continue
        if points and zone is not None:
            # 線の一致の上位の候補から、接続点が対象の室（zone）に最も多く入る位置を選ぶ
            # （ドリームホープ館 産直作業室: 線の一致だけでは冷蔵庫の壁に合って 2〜6m ずれた）
            from shapely.geometry import Point as _P
            flat = np.argsort(C, axis=None)[::-1][:400]
            cmax = float(C.max())
            cand = None
            for f in flat:
                i, j = np.unravel_index(f, C.shape)
                if C[i, j] < 0.6 * cmax:
                    break
                dx = X0 + i * CELL - x0
                dy = Y0 + j * CELL - y0
                inn = sum(1 for p in points if zone.contains(_P(*(lambda q: (q[0] + dx, q[1] + dy))(_rot(p, k)))))
                sc = float(C[i, j]) / max(1.0, Q.sum())
                key = (inn, sc)
                if cand is None or key > cand[0]:
                    cand = (key, (k, dx, dy, sc))
            if cand and (best is None or cand[0] > best[4]):
                best = cand[1] + (cand[0],)
            continue
        i, j = np.unravel_index(np.argmax(C), C.shape)
        score = float(C[i, j]) / max(1.0, Q.sum())
        if best is None or score > best[3]:
            dx = X0 + i * CELL - x0
            dy = Y0 + j * CELL - y0
            best = (k, dx, dy, score)
    if best is not None and len(best) == 5:
        best = best[:4]
    return best


def apply(p, tf):
    k, dx, dy, _ = tf
    x, y = _rot(p, k)
    return (x + dx, y + dy)
