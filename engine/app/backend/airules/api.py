"""Worker 呼叫的入口：call(op, args_json) → JSON 字串 {"ok": true, "data": ...} 或 {"ok": false, "detail": ...}。

檔案由 Worker 先寫到虛擬檔案系統，再以路徑傳入（避免在 JavaScript 與 Python 之間轉換大量位元組）。
"""
import json
from pathlib import Path

from . import data, run


def _files(items):
    return [(x["name"], Path(x["path"]).read_bytes()) for x in items]


OPS = {
    "load": lambda a: data.load_reports(_files(a["files"])),
    "schema": lambda a: data.schema_text(),
    "batches": lambda a: data.plan_batches(int(a["max_chars"])),
    "batch": lambda a: data.batch_text(a["table"], int(a["start"]), int(a["end"])),
    "docs": lambda a: data.docs_text(_files(a["files"])),
    "detect": lambda a: data.detect(_files(a["files"])),
    "run": lambda a: run.run_rule(a["code"], a.get("chart") or ""),
}


def call(op, args_json):
    try:
        if op not in OPS:
            raise ValueError(f"不支援的操作 {op}")
        out = OPS[op](json.loads(args_json or "null") or {})
        return json.dumps({"ok": True, "data": out}, ensure_ascii=False, default=str)
    except Exception as e:  # noqa: BLE001
        print("規則引擎錯誤：", repr(e))
        return json.dumps({"ok": False, "detail": str(e)}, ensure_ascii=False)
