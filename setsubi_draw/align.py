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


def align(part_lines, plan_lines, search_center=None, search_radius=25000.0):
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
        i, j = np.unravel_index(np.argmax(C), C.shape)
        score = float(C[i, j]) / max(1.0, Q.sum())
        if best is None or score > best[3]:
            dx = X0 + i * CELL - x0
            dy = Y0 + j * CELL - y0
            best = (k, dx, dy, score)
    return best


def apply(p, tf):
    k, dx, dy, _ = tf
    x, y = _rot(p, k)
    return (x + dx, y + dy)
