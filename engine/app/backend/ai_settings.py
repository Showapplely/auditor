"""AI 模型 API 設定（2026-11-26）：只保存設定，系統目前不會連線到任何 AI 模型、也不傳送資料。

金鑰以留存檔的同一把金鑰加密（workpapers._seal，Windows 以 DPAPI 綁定目前的 Windows 帳號），
存在資料夾的 ai-settings.json；讀取時只回傳是否已設定與末 4 碼，不回傳金鑰本身。
各職位都可檢視；修改限具全部權限的帳號（main.py 的 FULL_ONLY），每次修改記入稽核軌跡（不含金鑰）。
"""
import base64
import json
import threading
from datetime import datetime

import auth
import workpapers
from api_core import ApiError

PROVIDERS = {"openai": "OpenAI（GPT）", "anthropic": "Anthropic（Claude）", "google": "Google（Gemini）",
             "custom": "地端／相容 OpenAI 格式"}
_lock = threading.Lock()


def _path():
    return auth.data_dir() / "ai-settings.json"


def _read():
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"預設": "", "廠商": {}}


def _tail(key):
    return key[-4:] if len(key) >= 8 else "****"


def view():
    d = _read()
    out = {}
    for p in PROVIDERS:
        x = d["廠商"].get(p, {})
        out[p] = {"已設定": bool(x.get("金鑰")), "末四碼": x.get("末四碼", ""), "模型": x.get("模型", ""),
                  "網址": x.get("網址", ""), "更新者": x.get("更新者", ""), "更新時間": x.get("更新時間", "")}
    return {"預設": d.get("預設", ""), "廠商": out, "名稱": PROVIDERS}


def update(user, body):
    p = str(body.get("廠商") or "")
    if p not in PROVIDERS:
        raise ApiError(400, "不支援的廠商")
    key = str(body.get("金鑰") or "").strip()
    model = str(body.get("模型") or "").strip()[:100]
    url = str(body.get("網址") or "").strip()[:300]
    if url and not url.lower().startswith(("http://", "https://")):
        raise ApiError(400, "網址須以 http:// 或 https:// 開頭")
    if len(key) > 500 or any(c.isspace() for c in key):
        raise ApiError(400, "金鑰格式不正確（不可含空白）")
    with _lock:
        d = _read()
        x = d["廠商"].setdefault(p, {})
        if body.get("清除"):
            d["廠商"].pop(p, None)
            if d.get("預設") == p:
                d["預設"] = ""
            act = f"{PROVIDERS[p]}：清除金鑰與設定"
        else:
            if key:
                x["金鑰"] = base64.b64encode(workpapers._seal(key.encode("utf-8"))).decode("ascii")
                x["末四碼"] = _tail(key)
            x["模型"], x["網址"] = model, url
            x["更新者"], x["更新時間"] = user["id"], datetime.now().isoformat(timespec="seconds")
            if body.get("設為預設"):
                d["預設"] = p
            elif d.get("預設") == p:  # 取消勾選＝不再是預設
                d["預設"] = ""
            act = f"{PROVIDERS[p]}：{'更新金鑰（末 4 碼 ' + _tail(key) + '）、' if key else ''}模型「{model or '—'}」" \
                  f"{'、網址 ' + url if url else ''}{'、設為預設' if body.get('設為預設') else ''}"
        _path().write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    auth.audit(user, "修改 AI 模型設定", act)
    return view()
