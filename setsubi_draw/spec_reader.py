"""設計図書（特記仕様書など）から、建物概要と設備工事の有無を自動で読み取る。

- PDFに文字情報があればそれを使い、文字が線で描かれている（アウトライン化）場合は
  OCR（Tesseract 日本語）で読む。
- 「●印をつけたものを適用する」形式のチェック欄を判定する。
  OCRでは ● が ⑯ @ ⑲ ⑩ 《 などに化けるため、それらを ● とみなす。
"""
from __future__ import annotations
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

MARK = "●◉⑯⑱⑲⑩@＠《"
# 設備キー → 特記仕様書の表記（OCRの誤読も含める）
ITEMS = {
    "SP": ["スプリンクラー", "スブリンクラー", "スプリンクラ"],
    "FH": ["屋内消火栓"],
    "SE": ["排煙設備工事", "排煙設備"],
    "HW": ["給湯設備工事", "給間設備工事", "給湯設傭工事"],
    "VENT": ["換気設備工事"],
    "AC": ["空調ダクト設備工事", "空調機器設備工事", "生調機器設備工事"],
    "CW": ["給水設備工事"],
    "D": ["排水通気設備工事", "朱水通気設備工事", "排水設備工事"],
    "EXT": ["消火器"],
}


@dataclass
class SpecFindings:
    flags: dict = field(default_factory=dict)        # {"SP": True, "SE": False, ...}
    info: dict = field(default_factory=dict)         # 延床面積・階数・構造・用途
    evidence: dict = field(default_factory=dict)     # key -> 読み取った行
    pages: list = field(default_factory=list)        # 読んだページ番号
    ocr_used: bool = False


def _page_text(page, dpi=300) -> tuple[str, bool]:
    t = page.get_text()
    if len(t.strip()) > 300:
        return t, False
    if not shutil.which("tesseract"):
        return t, False
    with tempfile.TemporaryDirectory() as d:
        png = f"{d}/p.png"
        page.get_pixmap(dpi=dpi).save(png)
        out = subprocess.run(["tesseract", png, "-", "-l", "jpn", "--psm", "3"],
                             capture_output=True, text=True, timeout=300).stdout
    return out, True


def _flag(line: str, kw: str) -> bool | None:
    i = line.find(kw)
    if i < 0:
        return None
    before = line[max(0, i - 4):i].replace(" ", "").replace("　", "")
    return any(m in before for m in MARK)


def parse_text(text: str, f: SpecFindings):
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        for key, kws in ITEMS.items():
            for kw in kws:
                v = _flag(s, kw)
                if v is None:
                    continue
                # 「●印をつけたものを適用する」の見出し行などは無視
                if "印をつけた" in s:
                    continue
                if key not in f.flags or v:      # 一度でも●があれば採用
                    f.flags[key] = v
                    f.evidence[key] = s
        m = re.search(r"延[床訂べ]?面積\D{0,6}([\d,]+\.?\d*)", s)
        if m and "area" not in f.info:
            try:
                f.info["area"] = float(m.group(1).replace(",", ""))
            except ValueError:
                pass
        if "平屋" in s and "floors" not in f.info:
            f.info["floors"] = 1
        m = re.search(r"地上\s*(\d+)\s*階", s)
        if m:
            f.info["floors"] = int(m.group(1))
        if "耐火" in s and ("法定構造" in s or "構造" in s):
            if _flag(s, "耐火"):
                f.info["structure"] = "fireproof"
            elif _flag(s, "準耐火"):
                f.info["structure"] = "quasi"
        if "内装制限" in s or "内半制限" in s:
            m = re.search(r"制限\s*([" + MARK + r"])?\s*有", s)
            f.info["interior_finish"] = bool(m and m.group(1))
        if "物品販売" in s or "物販" in s:
            f.info.setdefault("fire_use", "4")
        elif "事務所" in s and "用途" in s:
            f.info.setdefault("fire_use", "15")


def read_spec(pdf_path: str, pages: list | None = None, max_pages: int = 3) -> SpecFindings:
    """特記仕様書を読む。pages 未指定なら先頭から max_pages 枚。"""
    import pymupdf
    doc = pymupdf.open(pdf_path)
    f = SpecFindings()
    for i in pages or range(min(max_pages, doc.page_count)):
        text, ocr = _page_text(doc[i])
        f.ocr_used |= ocr
        f.pages.append(i + 1)
        parse_text(text, f)
    return f


def apply_to_conditions(f: SpecFindings, cond, overwrite_info: bool = True):
    """読み取った内容を建物条件に反映する（判定の上書きは basis 付き）。"""
    for key in ("SP", "FH", "SE", "HW"):
        if key in f.flags and key not in cond.force:
            cond.force[key] = f.flags[key]
            cond.force_basis[key] = f"特記仕様書: 「{f.evidence.get(key, '')[:40]}」"
    if overwrite_info:
        if f.info.get("area") and not cond.total_area:
            cond.total_area = f.info["area"]
        if f.info.get("floors"):
            cond.floors_above = f.info["floors"]
        if f.info.get("structure"):
            cond.structure = f.info["structure"]
        if "interior_finish" in f.info:
            cond.interior_finish = f.info["interior_finish"]
        if f.info.get("fire_use"):
            cond.fire_use = f.info["fire_use"]
    return cond
