"""厨房機器メーカーの「給水・給湯・排水設備図」から、器具の接続点を自動で読み取る。

厨房図は文字がアウトライン化・斜体（CAD の手書き風フォント）であることが多いため、
ページを画像化して斜体を補正（せん断変換）してから OCR（Tesseract 日本語）で読む。

  「給水 15A FL+100H 床立 ～壁際～ …」 → 種類=給水, 口径=15A
  注記の下線の端から引出線をたどり、もう一方の端を接続点とする。
"""
from __future__ import annotations
import csv
import io
import math
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

SHEAR = -0.15          # 斜体補正（右上がりの斜体を立てる）
DPI = 500
STD_SIZES = [15, 20, 25, 32, 40, 50, 65, 75, 100]


@dataclass
class Connection:
    kind: str          # CW(給水) / HW(給湯) / D(排水)
    size: int          # 口径 [A]
    x: float           # 接続点（PDF座標 pt, 表示向き）
    y: float
    text: str          # 読み取った注記
    indirect: bool = False   # 間接排水
    found_leader: bool = True


@dataclass
class KitchenSheet:
    path: str
    page: int
    scale: float
    connections: list = field(default_factory=list)
    room_rect: tuple | None = None   # 厨房室の外形（pt）: x0, y0, x1, y1
    title: str = ""


def _kind(s: str) -> str | None:
    s = s.replace(" ", "")
    if re.match(r"^.{0,2}(給湯|訟湯|絡湯|紹湯|給光|婦湯)", s) or "湯沸" in s[:12] and "給" in s[:3]:
        return "HW"
    if re.match(r"^.{0,2}(給水|絡水|給少|絡少|給丸|給刀|紹少|給涼|給大)", s):
        return "CW"
    if re.match(r"^.{0,2}(排|不水|拝)", s):
        return "D"
    return None


def _size(s: str) -> int | None:
    m = re.search(r"([0-9OUIlS(]{1,3})\s*\(?\s*A", s[:14])
    if not m:
        return None
    raw = m.group(1).replace("O", "0").replace("U", "0").replace("I", "1").replace("l", "1").replace("(", "0").replace("S", "5")
    try:
        v = int(raw)
    except ValueError:
        return None
    if v in STD_SIZES:
        return v
    first = raw[0]
    return {"1": 15, "2": 20, "3": 32, "4": 40, "5": 50, "9": 50, "0": 50, "6": 65, "7": 20}.get(first)


def _kind_by_words(s: str) -> str | None:
    """種別の文字が読めない注記を、後半の文言（水栓・シンク・バルブ・製水機 等）から推定する。"""
    if not _size(s):
        return None
    if re.search(r"給湯|湯栓|混合", s):
        return "HW"
    if re.search(r"シンク|シック|水栓|水桁|水栓|単水|バルブ|バルプ|バルフ|製水|手洗|温水", s):
        return "CW"
    return None


def _merge_fragments(lines):
    """「給水」「給」等の短い断片と、同じ行の右隣の「15A…」を1行に結合する。"""
    out, used = [], set()
    for i, (t, x0, y0, x1, y1) in enumerate(lines):
        if i in used:
            continue
        if len(t.replace(" ", "")) <= 3 and re.search(r"給|水|湯", t) and not _size(t):
            h = y1 - y0
            best = None
            for j, (u, a0, b0, a1, b1) in enumerate(lines):
                if j == i or j in used or not _size(u) or _kind(u):
                    continue
                if abs((b0 + b1) / 2 - (y0 + y1) / 2) < max(h, b1 - b0) * 0.8 and 0 <= a0 - x1 < 6 * max(h, 1):
                    if best is None or a0 < lines[best][1]:
                        best = j
            if best is not None:
                u, a0, b0, a1, b1 = lines[best]
                used.add(best)
                tt = t.replace(" ", "")
                tt = "給湯" if "湯" in tt else "給水"
                out.append((tt + u, x0, min(y0, b0), a1, max(y1, b1)))
                continue
        out.append((t, x0, y0, x1, y1))
    return [l for k, l in enumerate(out)]


def _ocr_lines(png: str, psm: str) -> list:
    out = subprocess.run(["tesseract", png, "-", "-l", "jpn", "--psm", psm, "tsv"],
                         capture_output=True, text=True, timeout=600).stdout
    rows = [r for r in csv.DictReader(io.StringIO(out), delimiter="\t", quoting=csv.QUOTE_NONE)
            if r.get("text") and r["text"].strip()]
    lines = {}
    for r in rows:
        lines.setdefault((r["block_num"], r["par_num"], r["line_num"]), []).append(r)
    res = []
    for ws in lines.values():
        s = "".join(w["text"] for w in ws)
        x0 = min(int(w["left"]) for w in ws)
        y0 = min(int(w["top"]) for w in ws)
        x1 = max(int(w["left"]) + int(w["width"]) for w in ws)
        y1 = max(int(w["top"]) + int(w["height"]) for w in ws)
        res.append((s, x0, y0, x1, y1))
    return res


def _segments(page):
    """表示向きの座標（pt）での線分リスト"""
    import pymupdf
    M = page.rotation_matrix
    segs = []
    for d in page.get_drawings():
        for it in d["items"]:
            pairs = []
            if it[0] == "l":
                pairs = [(it[1], it[2])]
            elif it[0] == "re":
                r = it[1]
                c = [r.tl, r.tr, r.br, r.bl, r.tl]
                pairs = list(zip(c, c[1:]))
            elif it[0] == "qu":
                q = it[1]
                c = [q.ul, q.ur, q.lr, q.ll, q.ul]
                pairs = list(zip(c, c[1:]))
            for p0, p1 in pairs:
                a, b = pymupdf.Point(p0) * M, pymupdf.Point(p1) * M
                if math.dist((a.x, a.y), (b.x, b.y)) > 0.3:
                    segs.append(((a.x, a.y), (b.x, b.y)))
    return segs


def _trace(segs, start):
    cur, prev, path = start, None, 0
    for _ in range(12):
        nxt = None
        for a, b in segs:
            for p, q in ((a, b), (b, a)):
                if math.dist(p, cur) < 0.8 and math.dist(q, cur) > 1.0 and (prev is None or math.dist(q, prev) > 1.0):
                    if abs(p[1] - q[1]) < 0.3 and path == 0:
                        continue   # 下線そのもの
                    nxt = q
                    break
            if nxt:
                break
        if nxt is None:
            break
        prev, cur = cur, nxt
        path += 1
    return cur if path else None


def _follow_leader(segs, x0, y0, x1, y1, center):
    """注記（表示座標 pt の矩形）の下線の端から引出線をたどり、接続点を返す。"""
    cands = []
    for a, b in segs:
        if abs(a[1] - b[1]) > 0.3:
            continue
        y = a[1]
        if not (y1 - 7 <= y <= y1 + 7):
            continue
        lo, hi = min(a[0], b[0]), max(a[0], b[0])
        if hi < x0 or lo > x1 or hi - lo < (x1 - x0) * 0.3:
            continue
        cands.append((abs(y - y1), y, lo, hi))
    for _, y, lo, hi in sorted(cands):
        ends = sorted([(lo, y), (hi, y)], key=lambda p: abs(p[0] - center[0]))
        for e in ends:
            pt = _trace(segs, e)
            if pt and math.dist(pt, e) > 5:
                return pt
    return None


def read_sheet(path: str, page: int, scale: float = 50.0) -> KitchenSheet:
    import pymupdf
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    if not shutil.which("tesseract"):
        raise RuntimeError("OCR（tesseract-ocr, tesseract-ocr-jpn）がインストールされていません")
    doc = pymupdf.open(path)
    pg = doc[page]
    ks = KitchenSheet(path, page, scale)
    with tempfile.TemporaryDirectory() as d:
        pg.get_pixmap(dpi=DPI, colorspace=pymupdf.csGRAY).save(f"{d}/p.png")
        im = Image.open(f"{d}/p.png")
        w, h = im.size
        im.transform((w, h), Image.AFFINE, (1, SHEAR, 0, 0, 1, 0), resample=Image.BICUBIC,
                     fillcolor=255).save(f"{d}/s.png")
        lines = _merge_fragments(_ocr_lines(f"{d}/s.png", "3")) + _merge_fragments(_ocr_lines(f"{d}/s.png", "11"))
    px2pt = 72.0 / DPI
    segs = _segments(pg)
    # 図の中心（線の重心）
    xs = [p[0] for s in segs for p in s]
    ys = [p[1] for s in segs for p in s]
    center = (sum(xs) / len(xs), sum(ys) / len(ys)) if xs else (pg.rect.width / 2, pg.rect.height / 2)
    seen = []
    # 種別が読めた行を先に採用し、文言からの推定は重複しない場合のみ
    lines = sorted(lines, key=lambda l: _kind(l[0]) is None)
    for s, x0, y0, x1, y1 in lines:
        kind = _kind(s) or _kind_by_words(s)
        size = _size(s)
        if not kind or not size:
            continue
        # せん断を戻して元の座標へ（x_orig = x + SHEAR*y）
        X0 = (x0 + SHEAR * y1) * px2pt
        X1 = (x1 + SHEAR * y0) * px2pt
        Y0, Y1 = y0 * px2pt, y1 * px2pt
        if any(abs(X0 - a) < 8 and abs(Y0 - b) < 4 for a, b in seen):
            continue          # psm 3 と 11 の重複
        seen.append((X0, Y0))
        pt = _follow_leader(segs, X0, Y0, X1, Y1, center)
        if pt is None and not _kind(s):
            continue          # 文言から推定した注記は引出線が追えた場合のみ採用
        if pt and any(c.kind == kind and abs(c.x - pt[0]) < 3 and abs(c.y - pt[1]) < 3 for c in ks.connections):
            continue          # 同じ接続点（psm 3 / 11 の重複）
        c = Connection(kind, size, *(pt or ((X0 + X1) / 2, Y1)), s[:60],
                       indirect=("間接" in s or "剛接" in s or "(HT)" in s or "HI)" in s),
                       found_leader=pt is not None)
        ks.connections.append(c)
    return ks


def find_plumbing_page(path: str) -> int | None:
    """「給水・給湯・排水設備図」のページを探す。

    給水/給湯/排水の種別と口径の両方が読める注記（接続口の引出し文字）が最も多いページを選ぶ。
    平面図の特記事項や電気設備図は「給水」等の語を含んでも口径付きの注記がないため選ばれない。
    """
    import pymupdf
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    doc = pymupdf.open(path)
    best, best_n = None, 0
    for i, pg in enumerate(doc):
        with tempfile.TemporaryDirectory() as d:
            pg.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY).save(f"{d}/p.png")
            im = Image.open(f"{d}/p.png")
            w, h = im.size
            im.transform((w, h), Image.AFFINE, (1, SHEAR, 0, 0, 1, 0), fillcolor=255).save(f"{d}/s.png")
            lines = _ocr_lines(f"{d}/s.png", "11")
        n = sum(1 for t, *_ in lines if _kind(t) and _size(t))
        if n > best_n:
            best, best_n = i, n
    return best


def to_mm(ks: KitchenSheet):
    """PDF座標(pt) → 図面座標(mm, y上向き)"""
    k = 25.4 / 72.0 * ks.scale
    return [(c, c.x * k, -c.y * k) for c in ks.connections]
