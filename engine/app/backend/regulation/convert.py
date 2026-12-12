"""把上傳的法規（Markdown、純文字、Word、PDF）轉成 Markdown 風格的文字，交給 parse_rule 解析。

Word：標題樣式轉成 # / ##，表格轉成 | 分隔的列，因此依範本格式撰寫的 Word 也能解析出控制重點表格。
PDF：只取文字層；掃描影像檔沒有文字層，無法分析。
"""
import io
import re
import unicodedata
from pathlib import Path


RADICALS = re.compile(r"[⺀-⿟]")


def to_text(data: bytes, filename: str) -> str:
    # PDF 常以康熙部首字（如「⼆」U+2F06）呈現一般漢字，只對部首區段做 NFKC 轉回標準字元；
    # 不對全文做 NFKC，以免全形標點（，：（））被轉成半形
    return RADICALS.sub(lambda m: unicodedata.normalize("NFKC", m.group()), _raw_text(data, filename))


def _raw_text(data: bytes, filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in (".md", ".txt"):
        for enc in ("utf-8-sig", "cp950", "big5hkscs"):  # 舊版記事本存成 Big5（2026-12-07）
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8-sig", errors="replace")
    if ext == ".docx":
        from docx import Document
        doc = Document(io.BytesIO(data))
        lines = []
        body = doc.element.body
        tables = {t._element: t for t in doc.tables}
        paras = {p._element: p for p in doc.paragraphs}
        for el in body.iterchildren():
            if el in paras:
                p = paras[el]
                style = (p.style.name or "").lower()
                prefix = "# " if style in ("title", "heading 1") else "## " if style.startswith("heading") else ""
                lines.append(prefix + p.text)
            elif el in tables:
                for i, row in enumerate(tables[el].rows):
                    lines.append("| " + " | ".join(c.text.strip() for c in row.cells) + " |")
                    if i == 0:
                        lines.append("|" + "---|" * len(row.cells))
        return "\n".join(lines)
    if ext == ".pdf":
        from pypdf import PdfReader
        text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)
        if not text.strip():
            raise ValueError("PDF 沒有文字層（可能是掃描影像），無法分析")
        return text
    raise ValueError(f"不支援的法規格式：{ext}（支援 .md、.txt、.docx、.pdf）")
