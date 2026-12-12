"""讀取 ERP 匯出的 CSV。檔名（不含副檔名）即資料表名稱，例如「採購單.csv」。"""
import io
from pathlib import Path

import pandas as pd

from .meta import REQUIRED

ANSWER = "異常標註答案"


def _read(src):
    for enc in ("utf-8-sig", "cp950"):
        try:
            if isinstance(src, (bytes, bytearray)):
                return pd.read_csv(io.BytesIO(src), dtype=str, keep_default_na=False, encoding=enc)
            return pd.read_csv(src, dtype=str, keep_default_na=False, encoding=enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("無法辨識檔案編碼（支援 UTF-8 與 Big5）")


def load_files(files):
    """files: {檔名: bytes 或路徑}。回傳 ({表名: DataFrame}, 答案 DataFrame 或 None, 訊息清單)。"""
    tables, answer, msgs = {}, None, []
    for name, src in files.items():
        stem = Path(name).stem
        df = _read(src)
        df.columns = [c.strip() for c in df.columns]
        if stem == ANSWER:
            answer = df
        elif stem in REQUIRED:
            missing = [c for c in REQUIRED[stem] if c not in df.columns]
            if missing:
                msgs.append(f"「{stem}」缺少欄位：{'、'.join(missing)}，相關規則將略過")
            else:
                tables[stem] = df
        elif stem not in ("摘要",):
            msgs.append(f"「{name}」不是可辨識的資料表名稱，已忽略")
    return tables, answer, msgs


def load_folder(folder):
    folder = Path(folder)
    return load_files({p.name: p for p in sorted(folder.glob("*.csv"))})
