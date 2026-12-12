"""瀏覽器版（Pyodide）的入口：frontend/js/engine.js 呼叫這裡的函式，邏輯與伺服器版共用 api_core。

所有回傳值都是 JSON 字串 {"ok": true, "data": ...} 或 {"ok": false, "status": 狀態碼, "detail": 說明}，
避免在 JavaScript 與 Python 之間轉換複雜物件。
"""
import base64
import json

import api_core as core


def _json(fn):
    try:
        data = fn()
        return json.dumps({"ok": True, "data": data}, ensure_ascii=False,
                          default=lambda o: o.item() if hasattr(o, "item") else str(o))
    except core.ApiError as e:
        return json.dumps({"ok": False, "status": e.status, "detail": e.detail}, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001  未預期錯誤：只顯示中文說明，不把程式路徑與追蹤訊息顯示在畫面（2026-11-25）
        print("分析引擎錯誤：", repr(e))  # 留在瀏覽器主控台供除錯
        return json.dumps({"ok": False, "status": 500,
                           "detail": "分析時發生錯誤，可能是上傳的報表缺少必要欄位或格式不符；請檢查資料後重試。"},
                          ensure_ascii=False)


def call(method, path, query_json="{}", body_json="null"):
    return _json(lambda: core.dispatch(method, path, json.loads(query_json), json.loads(body_json)))


def upload(sid, kind, names, blobs):
    """names：檔名清單；blobs：對應的 bytes（由 JavaScript 的 Uint8Array 轉入）。kind：reports 或 regulations。"""
    names = names.to_py() if hasattr(names, "to_py") else names
    # 由 JavaScript 傳入時是 JsProxy（Uint8Array），需先轉成 Python 的 memoryview
    files = [(n, bytes(b.to_py() if hasattr(b, "to_py") else b)) for n, b in zip(names, blobs)]
    fn = core.upload_reports if kind == "reports" else core.upload_regulations
    return _json(lambda: fn(sid, files))


def report_docx(sid, owners_json="{}", items="", mask=False):
    # mask：受查單位下載時遮蔽人名，與伺服器版 main.report_docx 相同（2026-12-06 第三輪）
    def f():
        names = core.employee_names(sid) if mask else ()
        name, data = core.report_docx(sid, json.loads(owners_json or "{}"), items or None,
                                      (lambda r: core.mask_people(r, names)) if mask else None)
        return {"檔名": name, "base64": base64.b64encode(data).decode("ascii")}
    return _json(f)


def ai_report_docx(payload_json):
    """雲端版 AI 量身規則的 Word 報告（內容由瀏覽器整理好；見 airules/report.py）。"""
    def f():
        from airules.report import to_docx
        d = json.loads(payload_json)
        data = to_docx(d)
        return {"檔名": d.get("檔名") or "內部控制稽核報告.docx", "base64": base64.b64encode(data).decode("ascii")}
    return _json(f)
