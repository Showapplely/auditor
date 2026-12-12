"""個資遮蔽：報告與匯出檔中的銀行帳號、電話、地址門牌只顯示部分內容（個人資料保護法的最小揭露）。

偵測邏輯使用完整資料，只有輸出時遮蔽。前端 frontend/js/ui.js 的 maskPII 使用相同規則。
- 銀行帳號（10–16 位數字，前後不接英數字或連字號，以免遮到單號）：只留後 4 碼
- 市話（0X-XXXXXXX）、手機（09XX-XXXXXX）：保留區碼與末 3 碼
- 地址：保留到路、街、段，巷、弄與門牌號碼遮蔽（2026-12-07：原本有巷弄的地址整段未遮蔽；數字含全形）
"""
import re

ACCOUNT = re.compile(r"(?<![A-Za-z0-9\-])(\d{6,12})(\d{4})(?![0-9])")
PHONE = re.compile(r"(?<![0-9])(0\d{1,3})-(\d{3,5})(\d{3})(?![0-9])")
ADDRESS = re.compile(r"([一-鿿]{1,6}[路街道段](?:[0-9０-９]+段)?)((?:[0-9０-９]+[巷弄])*)([0-9０-９]+)(號)")


def _account(m):
    s = m.group(1) + m.group(2)
    if len(s) < 10:
        return m.group(0)
    return "*" * len(m.group(1)) + m.group(2)


def mask(text):
    if not isinstance(text, str) or not text:
        return text
    text = ACCOUNT.sub(_account, text)
    text = PHONE.sub(lambda m: f"{m.group(1)}-{'*' * len(m.group(2))}{m.group(3)}", text)
    return ADDRESS.sub(lambda m: m.group(1) + re.sub(r"[0-9０-９]", "*", m.group(2)) + "*" * len(m.group(3)) + m.group(4), text)
