"""テスト用の事務所ビル基準階平面図（DXF）を生成する。24m × 15m、壁は複線。"""
import sys
import ezdxf

T_EXT, T_INT = 150, 100
DOOR = 900


def wall(msp, x1, y1, x2, y2, t, gaps=()):
    """中心線 (x1,y1)-(x2,y2) の複線壁。gaps=[(中心からの距離, 幅)] で開口。"""
    horiz = y1 == y2
    L = abs(x2 - x1) if horiz else abs(y2 - y1)
    cuts = sorted((g - w / 2, g + w / 2) for g, w in gaps)
    pieces, s = [], 0
    for a, b in cuts:
        pieces.append((s, a))
        s = b
    pieces.append((s, L))
    for a, b in pieces:
        for off in (-t / 2, t / 2):
            if horiz:
                x0 = min(x1, x2)
                msp.add_line((x0 + a, y1 + off), (x0 + b, y1 + off), dxfattribs={"layer": "A-壁"})
            else:
                y0 = min(y1, y2)
                msp.add_line((x1 + off, y0 + a), (x1 + off, y0 + b), dxfattribs={"layer": "A-壁"})
        # 開口端の小口
        for e in (a, b):
            if 0 < e < L:
                if horiz:
                    x0 = min(x1, x2)
                    msp.add_line((x0 + e, y1 - t / 2), (x0 + e, y1 + t / 2), dxfattribs={"layer": "A-壁"})
                else:
                    y0 = min(y1, y2)
                    msp.add_line((x1 - t / 2, y0 + e), (x1 + t / 2, y0 + e), dxfattribs={"layer": "A-壁"})
    for g, w in gaps:  # 扉（開き勝手の円弧）
        if horiz:
            cx = min(x1, x2) + g - w / 2
            msp.add_arc((cx, y1), w, 0, 90, dxfattribs={"layer": "A-建具"})
        else:
            cy = min(y1, y2) + g - w / 2
            msp.add_arc((x1, cy), w, 0, 90, dxfattribs={"layer": "A-建具"})


def main(out):
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("A-壁", color=7)
    doc.layers.add("A-建具", color=3)
    doc.layers.add("A-室名", color=2)
    doc.layers.add("A-衛生器具", color=5)
    msp = doc.modelspace()
    # 器具ブロック
    for name, w, h in [("大便器FV", 400, 650), ("小便器", 350, 350), ("洗面器", 500, 450), ("SK", 500, 450), ("流し", 900, 600)]:
        b = doc.blocks.new(name)
        b.add_lwpolyline([(-w / 2, 0), (w / 2, 0), (w / 2, h), (-w / 2, h)], close=True)
    W, H = 24000, 15000
    # 外壁
    wall(msp, 0, 0, W, 0, T_EXT)
    wall(msp, 0, H, W, H, T_EXT)
    wall(msp, 0, 0, 0, H, T_EXT)
    wall(msp, W, 0, W, H, T_EXT)
    # 廊下両側（扉開口つき）
    south_rooms = [0, 4000, 7000, 8200, 11000, 14000, 18000, 19200, W]
    south_doors = [(2000, DOOR), (5500, DOOR), (9600, DOOR), (12500, DOOR), (16000, 1500), (21600, DOOR)]
    wall(msp, 0, 7000, W, 7000, T_INT, south_doors)
    wall(msp, 0, 9000, W, 9000, T_INT, [(8000, 1600), (20000, DOOR)])
    for x in south_rooms[1:-1]:
        wall(msp, x, 0, x, 7000, T_INT)
    wall(msp, 16000, 9000, 16000, H, T_INT)
    # 室名
    names = [(2000, 3500, "男子便所"), (5500, 3500, "女子便所"), (7600, 5000, "PS"), (9600, 3500, "給湯室"),
             (12500, 3500, "倉庫"), (16000, 3500, "階段"), (18600, 5000, "EPS"), (21600, 3500, "応接室"),
             (12000, 8000, "廊下"), (8000, 12000, "事務室"), (20000, 12000, "会議室")]
    for x, y, n in names:
        msp.add_text(n, dxfattribs={"layer": "A-室名", "height": 300}).set_placement((x, y))
    ins = lambda n, x, y, r=0: msp.add_blockref(n, (x, y), dxfattribs={"layer": "A-衛生器具", "rotation": r})
    for x in (600, 1400):
        ins("大便器FV", x, 6000, 180)
    for y in (1200, 2000, 2800):
        ins("小便器", 3800, y, 90)
    for x in (800, 1600):
        ins("洗面器", x, 300)
    ins("SK", 3200, 6200, 180)
    for x in (4600, 5400, 6200):
        ins("大便器FV", x, 6000, 180)
    for x in (4800, 5800):
        ins("洗面器", x, 300)
    ins("流し", 9600, 300)
    # 防火区画（面積区画）と梁（破線）
    doc.layers.add("A-防火区画", color=1)
    doc.layers.add("S-梁", color=8, linetype="DASHED")
    msp.add_lwpolyline([(12000, 9000), (12000, H)], dxfattribs={"layer": "A-防火区画"})
    for x in (8000, 16000):
        msp.add_line((x, 0), (x, H), dxfattribs={"layer": "S-梁"})
    msp.add_line((0, 8000), (W, 8000), dxfattribs={"layer": "S-梁"})
    doc.saveas(out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "sample_office.dxf")
