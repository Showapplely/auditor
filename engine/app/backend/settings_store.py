"""本機完整版的稽核設定與變更紀錄（2026-11-19 電腦稽核第四輪）。

原本設定存在各人的瀏覽器：兩位稽核人員對同一組資料可能用不同門檻，設定覆核也只在瀏覽器裡。
改為存在伺服器資料夾的 settings.json（與帳號同一處），所有帳號共用同一份：
- 只有具全部權限的帳號可以修改；每次修改由伺服器計算前後差異並記錄修改人、時間。
- 覆核須由修改人以外、具全部權限的帳號執行（伺服器檢查）。2026-12-07：一次覆核所有「不是自己修改」的未覆核變更，
  定稿須全部變更都已覆核（原本只看最後一筆：他人再改一次設定後，先前未覆核的變更就被跳過）。
網頁版（沒有伺服器）仍存在瀏覽器，見 frontend/js/prefs.js。
"""
import json
import threading
from datetime import datetime

import auth
from api_core import ApiError
from settings import DEFAULTS, merge

_lock = threading.RLock()


def _path():
    return auth.data_dir() / "settings.json"


def _load():
    p = _path()
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {"設定": d.get("設定") or {}, "紀錄": d.get("紀錄") or []}
        except (ValueError, OSError):
            pass
    return {"設定": {}, "紀錄": []}


def _save(d):
    p = _path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _show(v):
    return "—" if v is None else json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)


def get():
    with _lock:
        return _load()


def put(user, overrides):
    """以 overrides（只含與預設不同的項目）取代目前設定；格式不對者由 settings.merge 剔除並回傳警告。"""
    if not auth.is_full(user):
        raise ApiError(403, "只有具全部權限的帳號可以修改稽核設定")
    if not isinstance(overrides, dict):
        raise ApiError(400, "設定格式錯誤")
    cfg, warn = merge(overrides)
    clean = {k: v for k, v in cfg.items() if v != DEFAULTS[k]}
    with _lock:
        d = _load()
        before = d["設定"]
        diff = [{"項目": k, "原": _show(before.get(k, DEFAULTS[k])), "新": _show(clean.get(k, DEFAULTS[k]))}
                for k in sorted(set(before) | set(clean)) if before.get(k, DEFAULTS[k]) != clean.get(k, DEFAULTS[k])]
        if diff:
            d["設定"] = clean
            d["紀錄"].append({"時間": _now(), "帳號": user["id"], "姓名": user["name"], "變更": diff, "覆核": None})
            _save(d)
    if diff:
        auth.audit(user, "修改稽核設定", "；".join(f"{x['項目']}：{x['原']} → {x['新']}" for x in diff))
        _record(user, d, "修改")
        import workpapers
        workpapers.invalidate_all(user, "稽核設定已變更")  # 第十三輪：伺服器自行標示簽核失效
    return {**d, "警告": warn}


def pending(d):
    """尚未覆核的設定變更。"""
    return [x for x in d.get("紀錄") or [] if not x.get("覆核")]


def review(user):
    """覆核所有不是本人修改（也不是由修改人建立的帳號）的未覆核設定變更；本人修改的須由其他主管覆核。"""
    if not auth.is_full(user):
        raise ApiError(403, "覆核須由具全部權限的帳號執行")
    with _lock:
        d = _load()
        todo = pending(d)
        if not todo:
            raise ApiError(400, "沒有尚未覆核的設定變更")
        mine = [x for x in todo if x["帳號"] == user["id"]]
        made = [x for x in todo if x["帳號"] != user["id"] and auth.creator_of(user["id"]) == x["帳號"]]
        ok = [x for x in todo if x not in mine and x not in made]
        if not ok:
            why = "覆核人不可與修改人相同" if mine else "此帳號由設定修改人建立或提升權限，不可覆核其變更"
            auth.audit(user, "拒絕工作底稿變更", f"設定覆核：{why}")
            raise ApiError(403, f"{why}（尚未覆核的 {len(todo)} 筆都須由其他主管覆核）")
        t = _now()
        for x in ok:
            x["覆核"] = {"時間": t, "帳號": user["id"], "姓名": user["name"]}
            warn = auth.reset_warning(user["id"], x["帳號"])
            if warn:
                x["覆核"]["警示"] = warn
        _save(d)
    left = len(todo) - len(ok)
    auth.audit(user, "覆核稽核設定", "覆核 " + "、".join(f"{x['姓名']} 於 {x['時間']}" for x in ok) + " 的設定變更"
               + (f"；另有 {left} 筆須由其他主管覆核" if left else ""))
    _record(user, d, "覆核")
    return d


def _record(user, d, what):
    import workpapers
    workpapers.record(user, "settings", "", d, what, "設定異動")
