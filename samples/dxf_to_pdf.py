"""テスト用: サンプルDXFを1/100のベクターPDFに変換する（PDF入力の検証用）。"""
import sys, ezdxf, pymupdf
src, out = sys.argv[1], sys.argv[2]
doc = ezdxf.readfile(src); msp = doc.modelspace()
k = 72 / 25.4 / 100  # mm → pt (1/100)
W, H = 26000 * k, 17000 * k
pdf = pymupdf.open(); pg = pdf.new_page(width=W, height=H)
tr = lambda x, y: pymupdf.Point((x + 1000) * k, H - (y + 1000) * k)
def emit(e):
    t = e.dxftype()
    if t == "LINE" and e.dxf.layer == "A-壁":
        pg.draw_line(tr(e.dxf.start.x, e.dxf.start.y), tr(e.dxf.end.x, e.dxf.end.y), width=0.5)
    elif t == "TEXT":
        p = tr(e.dxf.insert.x, e.dxf.insert.y)
        pg.insert_text(p, e.dxf.text, fontsize=8, fontname="japan")
    elif t == "INSERT":
        p = tr(e.dxf.insert.x, e.dxf.insert.y)
        pg.insert_text(p, e.dxf.name, fontsize=4, fontname="japan")
for e in msp: emit(e)
pdf.save(out)
