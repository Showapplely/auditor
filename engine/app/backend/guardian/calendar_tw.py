"""營業日判斷（2026-11-19）：行政院人事行政總處「政府行政機關辦公日曆表」＋公司另訂的休假日、上班日。

日曆檔 tw_calendar.json 由 scripts/update_holidays.py 從政府資料開放平臺下載；涵蓋年度以外的日期只看週六、週日。
公司另訂：稽核設定「另訂休假日」「另訂上班日」，格式 YYYY-MM-DD（該日）或 MM-DD（每年該日，例如勞動節 05-01）。
R23（非營業日交易）、R06c（月底營業日）與測試資料產生器（scripts/gen_testdata.py）共用這裡的判斷。
"""
import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path

_FILE = Path(__file__).with_name("tw_calendar.json")


@lru_cache(maxsize=1)
def calendar():
    try:
        return json.loads(_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"年度": {}}


def coverage():
    """日曆涵蓋的年度（整數，已排序）與來源說明。"""
    c = calendar()
    return sorted(int(y) for y in c.get("年度", {})), c.get("來源", "")


def _key(d):
    return d.date() if isinstance(d, datetime) else d


@lru_cache(maxsize=None)
def _rules(extra_off=(), extra_on=()):
    return frozenset(extra_off), frozenset(extra_on)


def day_type(d, extra_off=(), extra_on=()):
    """回傳 (是否營業日, 原因)。原因例如「星期六」「春節」「公司另訂休假日」「補行上班」。"""
    d = _key(d)
    off, on = _rules(tuple(extra_off or ()), tuple(extra_on or ()))
    iso, md = d.isoformat(), d.strftime("%m-%d")
    if iso in on or md in on:
        return True, "公司另訂上班日"
    if iso in off or md in off:
        return False, "公司另訂休假日"
    y = calendar().get("年度", {}).get(str(d.year))
    if y:
        if iso in y["放假"]:
            return False, y["放假"][iso]
        if iso in y["補班"]:
            return True, y["補班"][iso]
    if d.weekday() >= 5:
        return False, "星期" + "六日"[d.weekday() - 5]
    return True, ""


def is_workday(d, extra_off=(), extra_on=()):
    return day_type(d, extra_off, extra_on)[0]


def in_coverage(d):
    return str(_key(d).year) in calendar().get("年度", {})


def valid_day_spec(s):
    """另訂日期格式：YYYY-MM-DD 或 MM-DD。"""
    s = str(s).strip()
    if len(s) not in (5, 10):
        return False
    try:
        datetime.strptime(s if len(s) == 10 else "2000-" + s, "%Y-%m-%d")  # 2000 年為閏年，02-29 可用
        return True
    except ValueError:
        return False
