"""Jw_cad（.jww）ファイルの読込み。

JWW は MFC の CArchive でシリアライズされたバイナリ（リトルエンディアン、文字列は Shift-JIS）。
  "JwwData." / バージョン(DWORD) / メモ(CString) / 用紙 / 書込みレイヤグループ /
  16レイヤグループ×(状態, 書込みレイヤ, 縮尺, プロテクト, 16レイヤ×(状態, プロテクト)) /
  …各種設定… / 図形リスト / ブロック定義リスト
図形は CDataSen(線) CDataEnko(円・円弧) CDataTen(点) CDataMoji(文字) CDataSolid(ソリッド)
CDataBlock(ブロック挿入) CDataSunpou(寸法) と、ブロック定義 CDataList。
座標は実寸 [mm]（図面の縮尺によらない）。
"""
from __future__ import annotations
import re
import math
import struct
from dataclasses import dataclass, field


@dataclass
class JEnt:
    kind: str                 # 種類                 # line / arc / text / solid / point / block
    layer: int = 0            # レイヤ番号 0-15
    group: int = 0            # レイヤグループ番号 0-15
    color: int = 0            # 線色
    style: int = 0            # 線種
    data: tuple = ()
    text: str = ""


@dataclass
class JwwDoc:
    version: int
    memo: str = ""
    scales: list = field(default_factory=list)            # レイヤグループごとの縮尺の分母
    layer_names: dict = field(default_factory=dict)       # (group, layer) -> 名前
    group_names: dict = field(default_factory=dict)       # group -> 名前
    entities: list = field(default_factory=list)
    blocks: dict = field(default_factory=dict)            # 番号 -> (名前, [JEnt])


class _R:
    def __init__(self, b: bytes, pos: int = 0):
        self.b, self.p = b, pos

    def u8(self):
        v = self.b[self.p]; self.p += 1; return v

    def u16(self):
        v = struct.unpack_from("<H", self.b, self.p)[0]; self.p += 2; return v

    def u32(self):
        v = struct.unpack_from("<I", self.b, self.p)[0]; self.p += 4; return v

    def f64(self):
        v = struct.unpack_from("<d", self.b, self.p)[0]; self.p += 8; return v

    def cstr(self) -> str:
        unicode = False
        n = self.u8()
        if n == 0xFF:
            n = self.u16()
            if n == 0xFFFE:          # MFC の Unicode 文字列（FF FE FF + 文字数）: Jw_cad 8.x の拡張フォント名など
                unicode = True
                n = self.u8()
                if n == 0xFF:
                    n = self.u16()
                    if n == 0xFFFF:
                        n = self.u32()
            elif n == 0xFFFF:
                n = self.u32()
        if unicode:
            s = self.b[self.p:self.p + 2 * n]; self.p += 2 * n
            return s.decode("utf-16-le", errors="replace")
        s = self.b[self.p:self.p + n]; self.p += n
        return s.decode("cp932", errors="replace")

    def count(self) -> int:
        n = self.u16()
        return self.u32() if n == 0xFFFF else n


class _Archive:
    """CArchive のオブジェクト表（クラス・オブジェクトとも通し番号）"""

    def __init__(self, r: _R, version: int):
        self.r, self.v = r, version
        self.classes = {}
        self.objs = {}
        self.n = 1

    def _base(self):
        r = self.r
        grp = r.u32()           # 曲線属性など
        style = r.u8()
        color = r.u16()
        if self.v >= 351:
            r.u16()             # 線幅
        layer = r.u16()
        lgroup = r.u16()
        r.u16()                 # フラグ
        return dict(layer=layer, group=lgroup, color=color, style=style)

    def _line(self):
        b = self._base(); r = self.r
        return JEnt("line", data=(r.f64(), r.f64(), r.f64(), r.f64()), **b)

    def _arc(self):
        b = self._base(); r = self.r
        cx, cy, rad, a0, da, tilt, flat = (r.f64() for _ in range(7))
        full = r.u32()
        return JEnt("arc", data=(cx, cy, rad, a0, da, tilt, flat, full), **b)

    def _point(self):
        b = self._base(); r = self.r
        x, y = r.f64(), r.f64()
        r.u32()
        if b["style"] == 100:
            r.u32(); r.f64(); r.f64()
        return JEnt("point", data=(x, y), **b)

    def _text(self):
        b = self._base(); r = self.r
        x0, y0, x1, y1 = (r.f64() for _ in range(4))
        r.u32()
        sx, sy, sp, ang = (r.f64() for _ in range(4))
        r.cstr()                # フォント名
        s = r.cstr()
        return JEnt("text", data=(x0, y0, x1, y1, sx, sy, ang), text=s, **b)

    def _solid(self):
        b = self._base(); r = self.r
        pts = tuple(r.f64() for _ in range(8))
        if b["color"] == 10:
            r.u32()
        return JEnt("solid", data=pts, **b)

    def _block(self):
        b = self._base(); r = self.r
        x, y, sx, sy, rot = (r.f64() for _ in range(5))
        num = r.u32()
        return JEnt("block", data=(x, y, sx, sy, rot, num), **b)

    def _dim(self):
        self._base()
        ln = self._line()
        tx = self._text()
        if self.v >= 420:
            self.r.u16()
            self._line(); self._line()
            for _ in range(4):
                self._point()
        ln.kind = "dimline"
        tx.kind = "dimtext"
        return [ln, tx]

    def _blockdef(self):
        b = self._base(); r = self.r
        num = r.u32()
        r.u32()                 # 参照フラグ
        t = r.u32()             # 作成日時（CTime）
        if t == 0x8000000A:     # 64bit CTime の印（新しい MFC で保存した JWW）→ 続く 8 バイトが日時
            r.u32(); r.u32()    # （草津矢橋の厨房図: これを読まずブロック定義が全て読めていなかった）
        name = r.cstr()
        ents = self.read_list()
        return ("blockdef", num, name, ents, b)

    READERS = {"CDataSen": "_line", "CDataEnko": "_arc", "CDataTen": "_point", "CDataMoji": "_text",
               "CDataSolid": "_solid", "CDataBlock": "_block", "CDataSunpou": "_dim", "CDataList": "_blockdef"}

    def read_object(self):
        r = self.r
        tag = r.u16()
        if tag == 0x7FFF:       # 大きいオブジェクト番号
            tag = r.u32()
            big = True
        else:
            big = False
        if tag == 0xFFFF:
            r.u16()             # スキーマ
            n = r.u16()
            name = r.b[r.p:r.p + n].decode("ascii"); r.p += n
            self.classes[self.n] = name
            self.n += 1
        elif tag == 0 or (not big and tag == 0x8000):
            return None
        else:
            is_class = bool(tag & (0x80000000 if big else 0x8000))
            idx = tag & (0x7FFFFFFF if big else 0x7FFF)
            if not is_class:
                # 既に読んだオブジェクトへの参照（MFC CArchive）: 同じ図形をもう一度返す
                if idx in self.objs:
                    return self.objs[idx]
                raise ValueError(f"未知のオブジェクト参照 {idx} @ {r.p}")
            name = self.classes.get(idx)
            if name is None:
                raise ValueError(f"未知のクラス参照 {idx} @ {r.p}")
        fn = self.READERS.get(name)
        if fn is None:
            raise ValueError(f"未対応の図形クラス {name}")
        # MFC CArchive は内容を読む前にオブジェクト番号を割り当てる（ブロック定義の中の図形はその後の番号）
        my = self.n
        self.n += 1
        obj = getattr(self, fn)()
        self.objs[my] = obj
        return obj

    def read_list(self):
        out = []
        for _ in range(self.r.count()):
            o = self.read_object()
            if o is not None:
                out.append(o)
        return out


def _find_list_start(b: bytes, version: int) -> int:
    """最初の図形クラス定義（0xFFFF, スキーマ, 名前長, "CData…"）を探し、その直前の件数位置を返す。"""
    pat = b"\xff\xff" + struct.pack("<H", version & 0xFFFF)
    i = 100
    while True:
        i = b.find(pat, i)
        if i < 0:
            return -1
        n = struct.unpack_from("<H", b, i + 4)[0]
        if 8 <= n <= 20 and b[i + 6:i + 11] == b"CData":
            # 件数は WORD（65535以上は 0xFFFF + DWORD）
            if i >= 6 and b[i - 6:i - 4] == b"\xff\xff":
                return i - 6
            return i - 2
        i += 2


def _name_ok(t: str) -> bool:
    """レイヤ名として妥当か（制御文字・半角カナ・@ などバイナリ由来の文字を含まない）"""
    return not any(ord(ch) < 0x20 or ch in "@\x7f\ufffd" or 0xFF61 <= ord(ch) <= 0xFF9F for ch in t)


def _find_layer_names(b: bytes, end: int, doc: JwwDoc):
    """レイヤ名（16×16）とレイヤグループ名（16）を、図形リストより前の CString の並びから探す。"""
    # 名前は (グループ g のレイヤ 0..15 の名前) ×16, グループ名×16 の順に CString が連続する。
    # 連続する 272 個の CString として解釈でき、Shift-JIS として妥当な位置を探索する。
    best = None
    for start in range(200, min(end, len(b)) - 272):
        r = _R(b, start)
        try:
            names = []
            for _ in range(272):
                n = r.b[r.p]
                if n > 60:
                    raise ValueError
                names.append(r.cstr())
            if r.p > end:
                raise ValueError
        except Exception:
            continue
        if sum(1 for s in names if s) >= 2 and all(_name_ok(s) for s in names):
            best = names
            break
    if best:
        for g in range(16):
            for l in range(16):
                doc.layer_names[(g, l)] = best[g * 16 + l]
            doc.group_names[g] = best[256 + g]


def _read_jwc(b: bytes) -> JwwDoc:
    """旧形式（DOS版 Jw_cad の .jwc）を読む。嬉野店の意匠図（A-09・A-10・A-12・A-27〜30）を調べて決めた並び。

    200バイト目から文字で「線,円,文字,点」の数。1731 から文字種1〜10の幅と高さ [0.1mm]、1797 から縮尺×16、
    2421 から線(22バイト)・円(32)・文字(24)・文字列・点(12)、最後に レイヤ名 256×8 バイト・グループ名 16×16 バイト。
    座標は単精度で、用紙の幅を文字の部の31番目の数（7枚とも 518）とした単位。A1（幅841mm）の 7枚で柱の間隔が図の寸法と合った。
    文字の幅と高さはそのまま mm。ほかの大きさの用紙はまだ確かめていない。レイヤの番号は 1 バイト（上位4ビットがグループ）。ソリッドとブロックはない。
    """
    head = b[200:300].split(b"\0")[0].strip().split(b",")
    n_line, n_arc, n_text, n_point = (int(v) for v in head[:4])
    k = 841 / float(head[30])      # 用紙上の mm への倍率
    doc = JwwDoc(version=0, scales=[float(v) for v in struct.unpack_from("<16f", b, 1797)])
    sizes = struct.unpack_from("<22H", b, 1731)

    def base(lay, color, style=1):
        return dict(group=lay >> 4, layer=lay & 15, color=color, style=style)

    p = 2421
    for i in range(n_line):
        *xy, style, color, lay = struct.unpack_from("<4f3B", b, p + 22 * i)
        doc.entities.append(JEnt("line", data=tuple(v * k for v in xy), **base(lay, color, style)))
    p += 22 * n_line
    for i in range(n_arc):      # 角度は 1/100000 度。始点と終点が同じなら円
        cx, cy, rad, flat, a0, a1, tilt, style, color, lay = struct.unpack_from("<3fH3i3B", b, p + 32 * i)
        full = int(a0 == a1)
        s, t = (math.radians(a / 1e5) for a in (a0, a1))
        da = 2 * math.pi if full else (t - s) % (2 * math.pi)
        doc.entities.append(JEnt("arc", data=(cx * k, cy * k, rad * k, s, da, math.radians(tilt / 1e5), flat / 1e4, full),
                                 **base(lay, color, style)))
    p += 32 * n_arc
    pool = p + 24 * n_text
    end = pool
    for i in range(n_text):
        x0, y0, x1, y1, off, kind, lay = struct.unpack_from("<4fI2B", b, p + 24 * i)
        z = b.index(b"\0", pool + off)
        end = max(end, z + 1)
        w, h = (sizes[kind] / 10, sizes[11 + kind] / 10) if kind <= 10 else (0.0, 0.0)
        ang = math.degrees(math.atan2(y1 - y0, x1 - x0))
        doc.entities.append(JEnt("text", data=(x0 * k, y0 * k, x1 * k, y1 * k, w, h, ang),
                                 text=b[pool + off:z].decode("cp932", errors="replace"), **base(lay, 0)))
    for i in range(n_point):
        x, y, lay, color = struct.unpack_from("<2f2B", b, end + 12 * i)
        doc.entities.append(JEnt("point", data=(x * k, y * k), **base(lay, color)))
    end += 12 * n_point
    if len(b) - end != 256 * 8 + 16 * 16:
        raise ValueError("JWCファイルの並びが想定と違います（Jw_cad で .jww に保存し直してください）")

    def name(pos, size):
        return b[pos:pos + size].split(b"\0")[0].decode("cp932", errors="replace")

    for g in range(16):
        for l in range(16):
            doc.layer_names[(g, l)] = name(end + 8 * (16 * g + l), 8)
        doc.group_names[g] = name(end + 2048 + 16 * g, 16)
    return doc


def read(path: str) -> JwwDoc:
    b = open(path, "rb").read()
    if b[:9] == b"jw_cad(c)":
        return _read_jwc(b)
    if b[:8] != b"JwwData.":
        raise ValueError("JWWファイルではありません")
    r = _R(b, 8)
    doc = JwwDoc(version=r.u32())
    doc.memo = r.cstr()
    r.u32(); r.u32()
    for g in range(16):
        r.u32(); r.u32()
        doc.scales.append(r.f64())
        r.u32()
        for _ in range(16):
            r.u32(); r.u32()
    start = _find_list_start(b, doc.version)
    if start < 0:
        # 古い形式（ファイル版 4.20 でもクラスのスキーマ番号が 230 等）: "CData" の直前のスキーマ番号を使う
        i = b.find(b"CData", 100)
        while i >= 0 and start < 0:
            if b[i - 6:i - 4] == b"\xff\xff":
                start = _find_list_start(b, struct.unpack_from("<H", b, i - 4)[0])
            i = b.find(b"CData", i + 5)
    if start < 0:
        raise ValueError("図形データが見つかりません")
    _find_layer_names(b, start, doc)
    ar = _Archive(_R(b, start), doc.version)
    for o in ar.read_list():
        doc.entities.extend(o if isinstance(o, list) else [o])
    try:
        for o in ar.read_list():
            if isinstance(o, tuple) and o[0] == "blockdef":
                _, num, name, ents, _b = o
                flat = []
                for e in ents:
                    flat.extend(e if isinstance(e, list) else [e])
                doc.blocks[num] = (name, flat)
    except Exception:
        pass
    return doc


def explode(doc: JwwDoc, ents=None, tf=(0.0, 0.0, 1.0, 1.0, 0.0), depth=0):
    """ブロック挿入を展開して図形を返す（座標変換を適用）。"""
    ox, oy, sx, sy, rot = tf
    c, s = math.cos(rot), math.sin(rot)

    def T(x, y):
        x, y = x * sx, y * sy
        return (ox + x * c - y * s, oy + x * s + y * c)

    for e in (doc.entities if ents is None else ents):
        if e.kind == "block":
            if depth > 8 or e.data[5] not in doc.blocks:
                continue
            bx, by = T(e.data[0], e.data[1])
            name, sub = doc.blocks[e.data[5]]
            ntf = (bx, by, sx * e.data[2], sy * e.data[3], rot + e.data[4])
            for se in explode(doc, sub, ntf, depth + 1):
                if depth == 0:
                    se.block = name
                    se.topgroup = e.group
                yield se
            continue
        if ents is None:
            yield e
            continue
        d = e.data
        if e.kind in ("line", "dimline"):
            yield JEnt(e.kind, e.layer, e.group, e.color, e.style, (*T(d[0], d[1]), *T(d[2], d[3])))
        elif e.kind == "arc":
            cx, cy = T(d[0], d[1])
            yield JEnt("arc", e.layer, e.group, e.color, e.style,
                       (cx, cy, d[2] * abs(sx), d[3] + rot, d[4], d[5] + rot, d[6], d[7]))
        elif e.kind in ("text", "dimtext"):
            x0, y0 = T(d[0], d[1])
            x1, y1 = T(d[2], d[3])
            yield JEnt(e.kind, e.layer, e.group, e.color, e.style, (x0, y0, x1, y1, *d[4:6], d[6] + math.degrees(rot)), e.text)
        elif e.kind == "solid":
            pts = [T(d[i], d[i + 1]) for i in range(0, 8, 2)]
            yield JEnt("solid", e.layer, e.group, e.color, e.style, tuple(v for p in pts for v in p))


def entities_mm(doc: JwwDoc):
    """ブロックを展開し、座標を実寸 [mm] にした図形を返す。

    JWW の座標は用紙上の mm で、レイヤグループごとの縮尺（例: 1/200 → ×200）を掛けると実寸になる。
    """
    for e in explode(doc):
        g = getattr(e, "topgroup", e.group)
        k = doc.scales[g] if 0 <= g < len(doc.scales) and doc.scales[g] > 0 else 1.0
        d = e.data
        if e.kind in ("line", "dimline"):
            nd = tuple(v * k for v in d)
        elif e.kind == "arc":
            nd = (d[0] * k, d[1] * k, d[2] * k, *d[3:])
        elif e.kind in ("text", "dimtext"):
            nd = (d[0] * k, d[1] * k, d[2] * k, d[3] * k, d[4] * k, d[5] * k, d[6])
        elif e.kind == "solid":
            nd = tuple(v * k for v in d)
        elif e.kind == "point":
            nd = (d[0] * k, d[1] * k)
        else:
            continue
        ne = JEnt(e.kind, e.layer, e.group, e.color, e.style, nd, e.text)
        ne.block = getattr(e, "block", "")
        ne.topgroup = g
        yield ne


def to_dxf(doc: JwwDoc, out_path: str):
    """JWW → DXF ファイル"""
    from ezdxf import bbox, zoom
    d = build_dxf(doc)
    msp = d.modelspace()
    ext = bbox.extents(msp, fast=True)
    if ext.has_data:
        msp.dxf.extmin, msp.dxf.extmax = ext.extmin, ext.extmax
        zoom.extents(msp, factor=1.05)
    d.saveas(out_path)


def new_dxf():
    """DXF の新規図面。Jw_cad など日本語CADで文字化けしないよう R2000・Shift-JIS（ANSI_932）で書く。"""
    import ezdxf
    d = ezdxf.new("R2000", setup=True)
    d.encoding = "cp932"
    d.header["$DWGCODEPAGE"] = "ANSI_932"
    d.header["$INSUNITS"] = 4
    return d


def build_dxf(doc: JwwDoc, dx: float = 0.0, dy: float = 0.0, color: int | None = None, d=None):
    """JWW の全図形を ezdxf の図面に書き出す（レイヤ名は「グループ_レイヤ名」、名前がなければ番号）。

    dx, dy: 平行移動（階の位置合わせ）/ color: 全図形の色を固定（例: 8=灰色で下図扱い）
    """
    import ezdxf
    if d is None:
        d = new_dxf()
    if "JP" not in d.styles:
        d.styles.add("JP", font="msgothic.ttc")
    msp = d.modelspace()

    def lay(e):
        g, l = e.group, e.layer
        gn = doc.group_names.get(g) or ""
        ln = doc.layer_names.get((g, l)) or ""
        gn = gn if gn.strip("*") else f"{g:X}"           # 「*」だけの名前は DXF で使えないので番号に
        ln = ln if ln.strip("*") else f"{g:X}-{l:X}"
        name = re.sub(r'[<>/\\":;?*|=`]', "_", "JW_" + f"{gn}_{ln}")[:80]
        if name not in d.layers:
            d.layers.add(name)
        return name

    for e in entities_mm(doc):
        a = {"layer": lay(e)}
        if color is not None:
            a["color"] = color
        x = list(e.data)
        if e.kind in ("line", "dimline", "solid"):
            for i in range(0, len(x), 2):
                x[i] += dx
                x[i + 1] += dy
        elif e.kind in ("arc", "text", "dimtext"):
            x[0] += dx
            x[1] += dy
            if e.kind != "arc":
                x[2] += dx
                x[3] += dy
        if e.kind in ("line", "dimline"):
            msp.add_line(x[:2], x[2:4], dxfattribs=a)
        elif e.kind == "arc":
            cx, cy, rad, a0, da, tilt, flat, full = x
            if abs(flat - 1) < 1e-6:
                if full:
                    msp.add_circle((cx, cy), rad, dxfattribs=a)
                else:
                    s0 = math.degrees(a0 + tilt)
                    msp.add_arc((cx, cy), rad, s0, s0 + math.degrees(da), dxfattribs=a)
            else:
                maj = (rad * math.cos(tilt), rad * math.sin(tilt))
                s, t = (0, 2 * math.pi) if full else (a0, a0 + da)
                if abs(flat) > 1:   # DXF は短径/長径≦1。縦長の楕円は長軸を90°回して描く（上熊本 A-10）
                    maj = (-rad * flat * math.sin(tilt), rad * flat * math.cos(tilt))
                    flat, s, t = 1 / flat, s - math.pi / 2, t - math.pi / 2
                msp.add_ellipse((cx, cy), maj, flat, s, t, dxfattribs=a)
        elif e.kind in ("text", "dimtext"):
            if e.text:
                msp.add_text(e.text, dxfattribs={**a, "style": "JP", "height": max(x[5], 1),
                                                 "rotation": x[6]}).set_placement((x[0], x[1]))
        elif e.kind == "solid":
            msp.add_solid([(x[0], x[1]), (x[4], x[5]), (x[2], x[3]), (x[6], x[7])], dxfattribs=a)
    return d


def grid_labels(doc: JwwDoc) -> dict:
    """通り芯（一点鎖線の長い線）と端部の符号（1,2,3… / A,B,C…）を対応づける。

    戻り値: {"x": {"8": x座標, ...}, "y": {"A": y座標, ...}}（実寸 mm）
    """
    import re
    import unicodedata
    ents = list(entities_mm(doc))
    lines = [e.data for e in ents if e.kind == "line" and e.style in (5, 6)
             and math.dist(e.data[:2], e.data[2:4]) > 5000]
    out = {"x": {}, "y": {}}
    for t in ents:
        if t.kind != "text":
            continue
        lab = unicodedata.normalize("NFKC", t.text.strip())
        if not re.fullmatch(r"\d{1,2}|[A-Z]", lab):
            continue
        tx = (t.data[0] + t.data[2]) / 2
        ty = (t.data[1] + t.data[3]) / 2 + t.data[5] / 2
        best = None
        for x0, y0, x1, y1 in lines:
            vertical = abs(x0 - x1) < 1
            horizontal = abs(y0 - y1) < 1
            if lab.isdigit() and vertical:
                d = abs(tx - x0)
                end = min(abs(ty - y0), abs(ty - y1))
                if d < 1500 and end < 4000 and (best is None or d < best[0]):
                    best = (d, "x", x0)
            elif lab.isalpha() and horizontal:
                d = abs(ty - y0)
                end = min(abs(tx - x0), abs(tx - x1))
                if d < 1500 and end < 4000 and (best is None or d < best[0]):
                    best = (d, "y", y0)
        if best:
            out[best[1]].setdefault(lab, best[2])
    return out
