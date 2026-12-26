"""格子A*（Dijkstra）による配管・ダクトの自動ルーティング。

- 建物外は通行不可（ダクトの外壁貫通先・屋外機の位置のみ許可）
- 壁は貫通可能だがコスト大（防火区画貫通は別途処理が必要）
- 廊下を優先、曲がりにペナルティを付けて直交・まとまった配管にする
- 各末端を既存の樹（幹線）に順次接続するスタイナー木近似
"""
from __future__ import annotations
import heapq
import math

import numpy as np
from shapely import contains_xy
from shapely.ops import unary_union

from . import rules
from .model import Plan

DIRS = [(1, 0), (0, 1), (-1, 0), (0, -1)]
OUTSIDE, WALL = -1.0, -2.0


class Grid:
    def __init__(self, plan: Plan, res: float = 200.0, wall_half: float = 60.0):
        self.res = res
        minx, miny, maxx, maxy = plan.outline.bounds
        self.x0, self.y0 = minx - 3 * res, miny - 3 * res
        self.nx = int((maxx - self.x0) / res) + 4
        self.ny = int((maxy - self.y0) / res) + 4
        xs = self.x0 + (np.arange(self.nx) + .5) * res
        ys = self.y0 + (np.arange(self.ny) + .5) * res
        X, Y = np.meshgrid(xs, ys, indexing="ij")
        cost = np.full((self.nx, self.ny), OUTSIDE)
        inside = contains_xy(plan.outline, X, Y)
        cost[inside] = WALL
        use_cost = {"corridor": 1.0, "stair": 30.0, "eps": 50.0, "ps": 1.0, "ds": 1.0}
        self.room_of = np.full((self.nx, self.ny), -1, dtype=int)
        for r in plan.rooms:
            m = contains_xy(r.poly, X, Y)
            cost[m] = use_cost.get(r.use, 1.6)
            self.room_of[m] = r.id
        self.cost = self._cost_all = cost
        self._cost_yard = np.where(np.isin(self.room_of, [r.id for r in plan.rooms if r.use == "outdoor"]), OUTSIDE, cost)
        self.occ = np.zeros_like(cost)   # 他系統が使用済みのセル（干渉回避用の追加コスト）
        # 梁・防火区画の通過セル（横断を減らすためのペナルティ）
        self.beam = self._line_mask(plan.beam_lines, X, Y)
        self.fire = self._line_mask(plan.fire_lines, X, Y)
        self.beam_pen = 0.0
        self.fire_pen = 0.0
        # 冷凍庫・冷蔵庫（プレファブ）の下: 床下埋設の排水は凍上・点検不能のため避ける
        self.cold = np.zeros((self.nx, self.ny), dtype=bool)
        for r in plan.rooms:
            if r.use == "cold":
                self.cold |= self.room_of == r.id
        self.cold_pen = 0.0
        # 柱の基礎・杭頭（床下埋設の排水だけが避ける）
        self.cap = np.zeros((self.nx, self.ny), dtype=bool)
        for x, y, r in getattr(plan, "pile_caps", None) or []:
            self.cap |= np.hypot(X - x, Y - y) < r + rules.CAP_GAP
        self.cap_pen = 0.0

    def _line_mask(self, lines, X, Y):
        m = np.zeros((self.nx, self.ny), dtype=bool)
        if lines:
            from shapely.ops import unary_union as uu
            g = uu([l.buffer(self.res * 0.5) for l in lines])
            m = contains_xy(g, X, Y)
        return m

    def set_penalty(self, beam=0.0, fire=0.0):
        self.beam_pen, self.fire_pen = beam, fire

    def open_yard(self, on):
        """on なら、荷捌き・トラックヤードなど外に開いた所を屋外のセルとして扱う。"""
        self.cost = self._cost_yard if on else self._cost_all

    def occupy(self, cells, w=0.6):
        for c in cells:
            self.occ[c] += w

    def cell(self, x, y):
        i = min(max(int((x - self.x0) / self.res), 0), self.nx - 1)
        j = min(max(int((y - self.y0) / self.res), 0), self.ny - 1)
        return i, j

    def xy(self, c):
        return (self.x0 + (c[0] + .5) * self.res, self.y0 + (c[1] + .5) * self.res)

    def outside_cells_near(self, c, maxr=400):
        """c から最も近い建物外セル（外壁貫通位置）の集合。建物に接するセルだけを選ぶ
        （外壁から離れたセルは四方が屋外で、そこからは建物の中へ入れない）"""
        o = np.pad(self.cost == OUTSIDE, 1, constant_values=True)
        touch = ~(o[:-2, 1:-1] & o[2:, 1:-1] & o[1:-1, :-2] & o[1:-1, 2:])
        out = np.argwhere(o[1:-1, 1:-1] & touch)
        d = np.abs(out[:, 0] - c[0]) + np.abs(out[:, 1] - c[1])
        return {tuple(p) for p in out[d <= d.min() + 0]}

    def step_cost(self, c, allow_outside):
        v = self.cost[c]
        if v == OUTSIDE:
            return 1.0 if allow_outside else None
        extra = self.occ[c] + (self.beam_pen if self.beam[c] else 0) + (self.fire_pen if self.fire[c] else 0) \
            + (self.cold_pen if self.cold[c] else 0) + (self.cap_pen if self.cap[c] else 0)
        if v == WALL:
            return 25.0 + extra      # 壁貫通
        return v + extra


def shortest(grid: Grid, start, targets: set, turn_pen=4.0, allow_outside_targets=True):
    """start から targets のいずれかへの最短経路（セル列）。"""
    if start in targets:
        return [start]
    pq = [(0.0, start, -1)]
    best = {(start, -1): 0.0}
    prev = {}
    while pq:
        g, c, d = heapq.heappop(pq)
        if c in targets:
            path = [c]
            key = (c, d)
            while key in prev:
                key = prev[key]
                path.append(key[0])
            return path[::-1]
        if g > best.get((c, d), math.inf):
            continue
        for k, (dx, dy) in enumerate(DIRS):
            n = (c[0] + dx, c[1] + dy)
            if not (0 <= n[0] < grid.nx and 0 <= n[1] < grid.ny):
                continue
            sc = grid.step_cost(n, allow_outside=(n in targets and allow_outside_targets))
            if sc is None:
                continue
            ng = g + sc + (turn_pen if d not in (-1, k) else 0)
            if ng < best.get((n, k), math.inf):
                best[(n, k)] = ng
                prev[(n, k)] = (c, d)
                heapq.heappush(pq, (ng, n, k))
    return None


def build_tree(grid: Grid, root_cells: set, terminals, order_from=None):
    """root_cells（幹線の起点＝PS や外壁）から末端を順に接続して樹を作る。

    戻り値: parent(dict cell->cell), term_cells(list), failed(list)
    """
    parent = {}
    tree = set(root_cells)
    ref = order_from or next(iter(root_cells))
    term_cells, failed = [], []
    order = sorted(range(len(terminals)),
                   key=lambda i: abs(grid.cell(terminals[i].x, terminals[i].y)[0] - ref[0]) +
                   abs(grid.cell(terminals[i].x, terminals[i].y)[1] - ref[1]))
    cells = [None] * len(terminals)
    for i in order:
        t = terminals[i]
        c = grid.cell(t.x, t.y)
        cells[i] = c
        path = shortest(grid, c, tree)
        if path is None:
            failed.append(t)
            continue
        # path: 末端 → 樹
        for a, b in zip(path, path[1:]):
            if a not in tree:
                parent[a] = b
        tree.update(path)
    return parent, cells, failed


def accumulate(parent: dict, cells, terminals, agg="sum"):
    """各セル（区間）の下流負荷を集計する。"""
    load = {}
    for c, t in zip(cells, terminals):
        if c is None:
            continue
        seen = set()
        x = c
        while x is not None and x not in seen:
            seen.add(x)
            if agg == "max":
                load[x] = max(load.get(x, 0), t.load)
            else:
                load[x] = load.get(x, 0) + t.load
            x = parent.get(x)
    return load


def segments(grid: Grid, parent: dict, label_of):
    """parent 木を、同一サイズ・同一方向で連続する直線区間に統合する。"""
    segs = []
    for a, b in parent.items():
        segs.append((a, b, label_of(a)))
    # 簡易統合: 同じラベル・同じ方向で端点が連続するものをつなげる
    by_start = {}
    for s in segs:
        by_start.setdefault(s[0], []).append(s)
    nchild = {}
    for v in parent.values():
        nchild[v] = nchild.get(v, 0) + 1
    merged, used = [], set()
    for s in segs:
        if id(s) in used:
            continue
        a, b, lab = s
        used.add(id(s))
        d = (b[0] - a[0], b[1] - a[1])
        while True:
            nxt = [t for t in by_start.get(b, []) if id(t) not in used and t[2] == lab and
                   (t[1][0] - t[0][0], t[1][1] - t[0][1]) == d]
            # 分岐点では止める
            if len(nxt) != 1 or nchild.get(b, 0) > 1:
                break
            used.add(id(nxt[0]))
            b = nxt[0][1]
        merged.append((grid.xy(a), grid.xy(b), lab))
    return merged


def path_lengths(grid: Grid, parent: dict, cells):
    """各末端から起点までの配管長 [mm]"""
    out = []
    for c in cells:
        n, x, seen = 0, c, set()
        while x in parent and x not in seen:
            seen.add(x)
            x = parent[x]
            n += 1
        out.append(n * grid.res)
    return out
