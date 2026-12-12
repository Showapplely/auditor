"""系統版本與規則集指紋：報告與稽核軌跡記錄所用，修改分析邏輯時請更新 VERSION。

規則集指紋（2026-11-19）＝SHA-256（各規則的代碼、名稱、風險等級、內控條次、資料表＋稽核設定預設值＋辦公日曆年度與取得日期），
規則或預設門檻有任何改變，指紋就不同；與資料指紋、本次設定一起，可追溯報告是用哪一套規則產生的。
"""
import hashlib
import json
from functools import lru_cache

VERSION = "2026.11.26.5"


@lru_cache(maxsize=1)
def ruleset():
    """回傳 {規則數, 範圍, 指紋}。"""
    from guardian.calendar_tw import calendar
    from guardian.meta import RULES
    from settings import DEFAULTS
    rules = {c: [m["name"], m["level"], m["clause"], m.get("tables", []), m.get("any_of", [])] for c, m in sorted(RULES.items())}
    cal = calendar()
    body = {"規則": rules, "預設設定": DEFAULTS,
            "辦公日曆": {"年度": sorted(cal.get("年度", {})), "取得日期": cal.get("取得日期", "")}}
    sha = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    codes = sorted(RULES)
    return {"規則數": len(codes), "範圍": f"{codes[0]}～{codes[-1]}", "指紋": sha[:16]}


def ruleset_text():
    r = ruleset()
    return f"{r['規則數']} 條規則（{r['範圍']}），規則集指紋 {r['指紋']}"
