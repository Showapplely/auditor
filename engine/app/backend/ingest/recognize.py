"""依欄位名稱辨識上傳的檔案是哪一種鼎新報表或標準表。

相似度採欄位集合的 F1：同時考量「目錄欄位被檔案涵蓋的比例」與「檔案欄位落在目錄中的比例」，
所以只含部分欄位的標準表，不會被誤認為欄位完整的鼎新建立作業，反之亦然。
檔名與目錄名稱相同時加 0.05，用來區分欄位完全相同的報表（例如廠商進貨異常表與廠商別商品交貨排程表）。
"""
import json
from pathlib import Path

from guardian.meta import REQUIRED

CATALOG = json.loads((Path(__file__).with_name("catalog.json")).read_text(encoding="utf-8"))
MIN_SCORE = 0.6


def _score(cols, sig):
    inter = len(cols & sig)
    return 2 * inter / (len(cols) + len(sig)) if inter else 0.0


def recognize(columns, filename=""):
    cols = set(columns)
    stem = Path(filename).stem
    ranked = []
    for e in CATALOG:
        if e["名稱"] == "異常標註答案":
            continue
        s = _score(cols, set(e["欄位"])) + (0.05 if stem and e["名稱"] == stem else 0)
        ranked.append((s, e))
    ranked.sort(key=lambda x: -x[0])
    best_s, best = ranked[0]
    usable = sorted(t for t, req in REQUIRED.items() if set(req) <= cols)
    partial = {t: sorted(set(req) - cols) for t, req in REQUIRED.items()
               if t not in usable and len(set(req) & cols) >= max(3, len(req) * 0.6)}
    return {
        "報表": best["名稱"] if best_s >= MIN_SCORE else None,
        "來源": best["來源"] if best_s >= MIN_SCORE else None,
        "模組": best["模組"] if best_s >= MIN_SCORE else None,
        "相似度": round(min(best_s, 1.0), 3),
        "候選": [{"報表": e["名稱"], "相似度": round(min(s, 1.0), 3)} for s, e in ranked[:3]],
        "可作為": usable,
        "部分符合": partial,
    }
