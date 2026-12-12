"""本機完整版的帳號、登入與稽核軌跡（伺服器端控管；2026-11-18 電腦稽核第二輪）。

- 帳號與職位存在伺服器的資料夾（預設 %LOCALAPPDATA%\\ai-internal-control-auditor，可用環境變數 AUDITOR_DATA 指定），
  不放在專案資料夾；密碼以 PBKDF2-SHA256（每帳號隨機鹽、150,000 次迭代）保存，與網頁版相同。
- 登入成功發給隨機 token；除 /api/meta、/api/login 之外的 API 都要帶 token（見 main.py 的中介層）。
- 同一帳號連續登入失敗 LOCK_TRIES 次鎖定 LOCK_MINUTES 分鐘；閒置超過 IDLE_MINUTES 分鐘、或登入超過 MAX_HOURS 小時 token 失效。
- 2026-11-19 第五輪：新增具全部權限的帳號（或把帳號、職位提升為全部權限）須由另一位主管核准才能登入；
  管理員替他人設定的密碼為臨時密碼，下次登入須本人修改後才能使用其他功能；
  帳號記錄「建立人」（建立或提升權限的人），誤報核准與簽核覆核不可由標記人／編製人建立的帳號執行（見 workpapers.py）。
- 2026-11-19 第六輪：帳號是過去簽核與軌跡的識別，已建立的帳號不可改名、不可刪除（改為停用），曾用過的帳號名稱不可再新增；
  替他人重設密碼另記「重設密碼」並在帳號記錄「密碼重設」（人、時間），覆核人帳號的密碼曾由被覆核人重設時，
  核准紀錄加註警示（reset_warning）；稽核軌跡定期覆核（review_log），覆核人不可為期間安全事件的當事人。
- 稽核軌跡以 JSON Lines 只附加寫入，每筆含「前一筆雜湊」與「本筆雜湊」，任何一筆被改動或刪除都驗得出來。
網頁版（靜態網站）沒有伺服器，帳號在瀏覽器內，權限只是畫面上的區分，見 frontend/js/prefs.js。
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path

from api_core import ApiError

ITER = 150_000
LOCK_TRIES, LOCK_MINUTES, IDLE_MINUTES = 5, 15, 30
MAX_HOURS = 8  # 登入最長有效時間（2026-11-19 第五輪）
ITEM_NOS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 0]
DEFAULT_ROLES = [
    {"name": "稽核主管", "items": ITEM_NOS, "full": True},
    {"name": "採購稽核", "items": [1, 2, 3, 4, 5, 6, 7]},
    {"name": "財務稽核", "items": [5, 8, 0]},
    {"name": "永續與供應商稽核", "items": [2, 9, 10]},
    # 第十二輪：資訊稽核（帳號權限等資訊一般控制）與受查單位（只能檢視本單位的異常並填寫回覆）
    # 第十三輪：資訊稽核可唯讀檢視稽核軌跡與帳號權限（查系統本身的存取控制）；受查單位不含舞弊類項目（第 2、3 項）
    {"name": "資訊稽核", "items": [13], "資訊": True},
    {"name": "受查單位（採購）", "items": [1, 4, 5, 6, 7], "受查": True},
]
# 與 frontend/js/prefs.js 的預設帳號相同（預設密碼列在使用說明）
DEFAULT_ACCOUNTS = [
    {"id": "admin", "name": "稽核主管", "role": "稽核主管", "salt": "025e8ea9d7ca9c2c29f89dbb80c5af36",
     "hash": "aa739e1eefac8e613fae425a03bd40d01ab772e0f5c6f3d781145a062813b222", "預設密碼": True},
    {"id": "reviewer", "name": "覆核主管", "role": "稽核主管", "salt": "f4e2a869dd5ca6908fed2c7959e86520",
     "hash": "5a073b1be03d7621bbdfdd09a6581b6c5ebdc76f4923a7cc7c9ce5b502bf8af1", "預設密碼": True},
    {"id": "purchase", "name": "採購稽核", "role": "採購稽核", "salt": "82be89ca651a95ec94fe6e8915ed68fd",
     "hash": "6ab9c7d9e9b308fc86aedb4fcaa2c0221288acf28293673b257a41dcee30b395", "預設密碼": True},
    {"id": "finance", "name": "財務稽核", "role": "財務稽核", "salt": "ff65e9390fe981c2bfe0d09518b70952",
     "hash": "ba29d0d48a1194607c29008c5cc92b76551b2159d9fee63aa52187a8df3fc3de", "預設密碼": True},
    {"id": "esg", "name": "永續稽核", "role": "永續與供應商稽核", "salt": "05b6e2803ad6074c10fb0700877566d8",
     "hash": "d4b92b998c8a9a849f510197e2e60cd43592466675dca8ad94f12ec99188ff09", "預設密碼": True},
    {"id": "itaudit", "name": "資訊稽核", "role": "資訊稽核", "salt": "83bcb869da6df4b442521c4d349c6876",
     "hash": "7a6ab6ac8766122630180cd1cc554ce7d33398c9525c4938de8484461f0e36df", "預設密碼": True},
    {"id": "auditee", "name": "採購部", "role": "受查單位（採購）", "salt": "b11a5b0085045a5722da1966fa627578",
     "hash": "71db1188e90f18e03f7b28eb76b6943b2a062a74842970c56b8bbb1591a45d20", "預設密碼": True},
]
LOG_FIELDS = ("時間", "帳號", "姓名", "動作", "內容", "指紋")
GENESIS = "0" * 64

_lock = threading.RLock()
TOKENS: dict[str, dict] = {}   # token → {"id": 帳號, "last": 最後活動時間}
FAILS: dict[str, dict] = {}    # 「帳號@來源位址」→ {"n": 連續失敗次數, "until": 鎖定到期時間}（第十二輪：存檔，重新啟動不清除）
_DUMMY_SALT = "00" * 16  # 帳號不存在時也計算一次雜湊，回應時間與帳號存在時相同（第十二輪）


def data_dir() -> Path:
    base = os.environ.get("AUDITOR_DATA") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ai-internal-control-auditor"
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _store_path():
    return data_dir() / "accounts.json"


def _log_path():
    return data_dir() / "audit-log.jsonl"


def _load():
    p = _store_path()
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if d.get("accounts") and all(a.get("salt") for a in d["accounts"]):
                return d
        except (ValueError, OSError):
            pass
    return {"accounts": [dict(a) for a in DEFAULT_ACCOUNTS], "roles": [dict(r) for r in DEFAULT_ROLES]}


def _save(d):
    p = _store_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def pbkdf2(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), ITER).hex()


def public(a):
    return {"id": a["id"], "name": a["name"], "role": a["role"], "預設密碼": bool(a.get("預設密碼")),
            "須改密碼": must_change(a), "密碼到期": pw_expired(a), "二階段": bool(a.get("二階段")), "待核准": bool(a.get("待核准")), "建立人": a.get("建立人", ""),
            "核准人": a.get("核准人", ""), "停用": bool(a.get("停用")), "停用人": a.get("停用人", ""),
            "停用時間": a.get("停用時間", ""), "密碼重設": a.get("密碼重設") or None}


KEEP = ("建立人", "核准人", "待核准", "須改密碼", "密碼重設", "停用", "停用人", "停用時間", "密碼歷史", "密碼時間", "二階段")
# 安全事件：稽核軌跡覆核時特別列出（與 frontend/js/prefs.js 的 SEC_ACTIONS 相同）
SEC_ACTIONS = ("登入失敗", "帳號鎖定", "拒絕存取", "拒絕工作底稿變更", "拒絕還原", "佐證檔指紋不符", "顯示完整個資",
               "重設密碼", "停用帳號", "啟用帳號", "核准帳號", "修改職位權限", "重設帳號與職位", "從備份還原",
               "未登入存取", "雙人確認")


PW_HISTORY, PW_MAX_DAYS = 5, 90  # 第十五輪：不可重複使用最近 5 次的密碼；密碼 90 天到期


def pw_expired(a):
    t = a.get("密碼時間")
    try:
        return bool(t) and (datetime.now().astimezone() - datetime.fromisoformat(t)).days >= PW_MAX_DAYS
    except ValueError:
        return False


def must_change(a):
    """臨時密碼、預設密碼或已到期：修改前只能修改密碼與登出（第十二輪：預設密碼不再只是提醒；第十五輪：90 天到期）。"""
    return bool(a.get("須改密碼") or a.get("預設密碼") or pw_expired(a))


def _reused(a, pw):
    """新密碼是否與目前或最近 PW_HISTORY 次的密碼相同。"""
    olds = [{"salt": a["salt"], "hash": a["hash"]}, *(a.get("密碼歷史") or [])]
    return any(hmac.compare_digest(o["hash"], pbkdf2(pw, o["salt"])) for o in olds if o.get("salt"))


def _set_pw(a, pw):
    """設定新密碼並保留歷史與設定時間。"""
    hist = ([{"salt": a["salt"], "hash": a["hash"]}] if a.get("salt") else []) + (a.get("密碼歷史") or [])
    a["密碼歷史"] = hist[:PW_HISTORY]
    a["salt"] = secrets.token_hex(16)
    a["hash"] = pbkdf2(pw, a["salt"])
    a["密碼時間"] = _now_iso()


# ---------- 二階段驗證（第十五輪，選用）：TOTP（RFC 6238，30 秒、6 位數），可用 Google Authenticator 等 App ----------
import base64 as _b64
import struct as _struct


def totp(secret, t=None, step=30):
    key = _b64.b32decode(secret + "=" * (-len(secret) % 8))
    c = int((t or time.time()) // step)
    h = hmac.new(key, _struct.pack(">Q", c), hashlib.sha1).digest()
    o = h[-1] & 15
    return f"{(_struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_ok(secret, code):
    code = str(code or "").strip()
    return bool(secret and code) and any(hmac.compare_digest(totp(secret, time.time() + d * 30), code) for d in (-1, 0, 1))


def otp_setup(user):
    secret = _b64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    with _lock:
        store = _load()
        a = next(x for x in store["accounts"] if x["id"] == user["id"])
        a["二階段待啟用"] = secret
        _save(store)
    return {"金鑰": secret, "uri": f"otpauth://totp/AI%E6%99%BA%E6%85%A7%E5%85%A7%E6%8E%A7%E7%A8%BD%E6%A0%B8%E5%93%A1:{user['id']}?secret={secret}&issuer=AuditApp"}


def otp_enable(user, code):
    with _lock:
        store = _load()
        a = next(x for x in store["accounts"] if x["id"] == user["id"])
        if not totp_ok(a.get("二階段待啟用"), code):
            raise ApiError(400, "驗證碼不正確，請確認 App 中的 6 位數字")
        a["二階段"], a["二階段待啟用"] = a.pop("二階段待啟用"), None
        _save(store)
    audit(user, "啟用二階段驗證", "本人啟用")
    return {"user": public(a)}


def otp_disable(user, pw, code):
    with _lock:
        store = _load()
        a = next(x for x in store["accounts"] if x["id"] == user["id"])
        if not hmac.compare_digest(a["hash"], pbkdf2(str(pw or ""), a["salt"])) or not totp_ok(a.get("二階段"), code):
            raise ApiError(400, "密碼或驗證碼不正確")
        a.pop("二階段", None)
        _save(store)
    audit(user, "停用二階段驗證", "本人停用")
    return {"user": public(a)}


def _fails_path():
    return data_dir() / "login-fails.json"


def _load_fails():
    try:
        d = json.loads(_fails_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (ValueError, OSError):
        return {}


def _save_fails():
    try:
        _fails_path().write_text(json.dumps(FAILS, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def verify_second(user, second, why):
    """雙人控制（第十二輪）：second＝(帳號, 密碼)，須為目前登入者以外、已核准且啟用中、具全部權限的帳號。
    還原備份、恢復預設帳號、替其他主管重設密碼時使用，一位主管不能單獨完成。"""
    sid, spw = (second or (None, None))
    sid = str(sid or "").strip()
    # 第十三輪：第二位主管的密碼連錯也鎖定；第十四輪：鎖定依「發起人＋第二人」，他人故意輸錯不會鎖住別人的雙人確認
    key = f"{sid}@雙人確認@{user['id']}"
    now = time.time()
    with _lock:
        if not FAILS:
            FAILS.update(_load_fails())
        f = FAILS.get(key)
        if f and f.get("until", 0) > now:
            audit(user, "拒絕存取", f"{why}：第二位主管 {sid} 的確認已暫時鎖定")
            raise ApiError(423, f"第二位主管帳號的確認因連續錯誤已暫時鎖定，請 {max(1, round((f['until'] - now) / 60))} 分鐘後再試")
        store = _load()
        a = next((x for x in store["accounts"] if x["id"] == sid), None)
        h = pbkdf2(str(spw or ""), a["salt"] if a else _DUMMY_SALT)  # 帳號不存在時也計算，回應時間相同
        ok = bool(a and sid != user["id"] and not a.get("停用") and not a.get("待核准") and role_of(store, a).get("full")
                  and hmac.compare_digest(a["hash"], h))
        if not ok:
            f = FAILS.setdefault(key, {"n": 0, "until": 0})
            f["n"] += 1
            locked = f["n"] >= LOCK_TRIES
            if locked:
                f["n"], f["until"] = 0, now + LOCK_MINUTES * 60
            _save_fails()
        elif FAILS.pop(key, None):
            _save_fails()
    if ok and must_change(a):  # 第十四輪：預設密碼人人知道、臨時密碼發起人可能知道，不能用來確認
        audit(user, "拒絕存取", f"{why}：第二位主管 {sid} 仍使用預設或臨時密碼")
        raise ApiError(403, f"第二位主管 {sid} 仍使用預設或臨時密碼，須先由本人登入修改密碼，才能擔任雙人確認")
    if not ok:
        audit(user, "拒絕存取", f"{why}：第二位主管確認失敗（{sid or '未輸入'}）")
        if locked:
            audit(user, "帳號鎖定", f"第二位主管 {sid} 的確認連續 {LOCK_TRIES} 次失敗，鎖定 {LOCK_MINUTES} 分鐘")
        raise ApiError(403, f"{why}須由另一位具全部權限的主管輸入帳號與密碼確認")
    audit(user, "雙人確認", f"{why}：由 {a['id']}（{a['name']}）確認")
    return a


def is_auditee(user):
    return bool(user["_role"].get("受查"))


def is_info(user):
    """資訊稽核（第十三輪）：可唯讀檢視稽核軌跡與帳號權限清單。"""
    return bool(user["_role"].get("資訊"))


def role_of(store, a):
    return next((r for r in store["roles"] if r["name"] == a["role"]), {"name": "未指定職位", "items": []})


# ---------- 稽核軌跡（雜湊鏈） ----------
def chain_hash(prev, entry):
    """本筆雜湊＝SHA-256（前一筆雜湊＋本筆內容的 JSON 陣列）；瀏覽器版（prefs.js）用同一算法。"""
    body = json.dumps([str(entry.get(k) or "") for k in LOG_FIELDS], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256((prev + body).encode("utf-8")).hexdigest()


def read_log():
    p = _log_path()
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            try:
                out.append(json.loads(ln))
            except ValueError:
                out.append({"動作": "（無法解析的紀錄）", "內容": ln[:200], "雜湊": "", "前雜湊": ""})
    return out


def verify_log(entries):
    """逐筆重算雜湊；回傳 {通過, 筆數, 不一致位置（第幾筆，1 起算）, 最後雜湊}。"""
    prev = entries[0].get("前雜湊", GENESIS) if entries else GENESIS
    for i, e in enumerate(entries):
        if e.get("前雜湊") != prev or chain_hash(prev, e) != e.get("雜湊"):
            return {"通過": False, "筆數": len(entries), "不一致": i + 1, "最後雜湊": entries[-1].get("雜湊", "")}
        prev = e["雜湊"]
    return {"通過": True, "筆數": len(entries), "不一致": None, "最後雜湊": prev if entries else ""}


def audit(user, action, detail="", fp=""):
    with _lock:
        entries = read_log()
        prev = entries[-1].get("雜湊", GENESIS) if entries else GENESIS
        e = {"時間": _now_iso(), "帳號": (user or {}).get("id", "—"), "姓名": (user or {}).get("name", "—"),
             "動作": action, "內容": str(detail)[:2000], "指紋": fp or ""}
        e["前雜湊"], e["雜湊"] = prev, chain_hash(prev, e)
        with _log_path().open("a", encoding="utf-8") as f:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return e


# ---------- 登入 ----------
def login(uid, pw, ip="", code=""):
    """第十二輪：失敗次數依「帳號＋來源位址」計算並存檔（他人從別的電腦打錯密碼不會鎖住你；重新啟動不會清除）；
    帳號不存在時也計算雜湊，回應時間無法用來猜帳號是否存在。"""
    uid = str(uid or "").strip()
    key = f"{uid}@{ip or '—'}"
    now = time.time()
    with _lock:
        if not FAILS:
            FAILS.update(_load_fails())
        f = FAILS.get(key)
        if f and f.get("until", 0) > now:
            mins = max(1, round((f["until"] - now) / 60))
            raise ApiError(423, f"此帳號因連續登入失敗已暫時鎖定，請 {mins} 分鐘後再試")
        store = _load()
        a = next((x for x in store["accounts"] if x["id"] == uid), None)
        h = pbkdf2(str(pw or ""), a["salt"] if a else _DUMMY_SALT)
        if not a or not hmac.compare_digest(a["hash"], h):
            f = FAILS.setdefault(key, {"n": 0, "until": 0})
            f["n"] += 1
            audit({"id": uid or "—", "name": "—"}, "登入失敗", f"帳號「{uid}」，來源 {ip or '—'}，連續第 {f['n']} 次")
            if f["n"] >= LOCK_TRIES:
                f["n"], f["until"] = 0, now + LOCK_MINUTES * 60
                _save_fails()
                audit({"id": uid or "—", "name": "—"}, "帳號鎖定", f"來源 {ip or '—'} 連續 {LOCK_TRIES} 次登入失敗，鎖定 {LOCK_MINUTES} 分鐘")
                raise ApiError(423, f"連續 {LOCK_TRIES} 次登入失敗，帳號已鎖定 {LOCK_MINUTES} 分鐘")
            _save_fails()
            raise ApiError(401, f"帳號或密碼錯誤（再錯 {LOCK_TRIES - f['n']} 次將鎖定 {LOCK_MINUTES} 分鐘）")
        if a.get("二階段"):  # 第十五輪：已啟用二階段驗證者須輸入 App 上的驗證碼；錯誤計入連續失敗
            if not str(code or "").strip():
                raise ApiError(401, "請輸入二階段驗證碼（App 上的 6 位數字）")
            if not totp_ok(a["二階段"], code):
                f = FAILS.setdefault(key, {"n": 0, "until": 0})
                f["n"] += 1
                if f["n"] >= LOCK_TRIES:
                    f["n"], f["until"] = 0, now + LOCK_MINUTES * 60
                _save_fails()
                audit(a, "登入失敗", f"帳號「{uid}」二階段驗證碼錯誤，來源 {ip or '—'}")
                raise ApiError(401, "二階段驗證碼錯誤")
        if FAILS.pop(key, None):
            _save_fails()
        if a.get("停用"):
            audit(a, "登入失敗", f"帳號「{uid}」已停用")
            raise ApiError(403, "此帳號已停用")
        if a.get("待核准"):
            audit(a, "登入失敗", f"帳號「{uid}」待另一位主管核准，尚不能登入")
            raise ApiError(403, "此帳號具全部權限，須由建立人以外的另一位主管在「帳號管理」核准後才能登入")
        token = secrets.token_urlsafe(32)
        TOKENS[token] = {"id": a["id"], "last": now, "start": now}
        audit(a, "登入", f"{a['name']}（{a['role']}）")
        return {"token": token, "user": public(a), "roles": store["roles"], "閒置分鐘": IDLE_MINUTES, "最長小時": MAX_HOURS}


def user_of(token):
    """依 token 取得帳號；閒置逾時或帳號已刪除者回傳 None。"""
    if not token:
        return None
    now = time.time()
    with _lock:
        t = TOKENS.get(token)
        if not t:
            return None
        store = _load()
        a = next((x for x in store["accounts"] if x["id"] == t["id"]), None)
        too_long = now - t.get("start", now) > MAX_HOURS * 3600
        if not a or a.get("待核准") or a.get("停用") or now - t["last"] > IDLE_MINUTES * 60 or too_long:
            TOKENS.pop(token, None)
            if a:
                audit(a, "登入逾時登出" if too_long else "閒置逾時登出",
                      f"登入超過 {MAX_HOURS} 小時，須重新登入" if too_long else f"閒置超過 {IDLE_MINUTES} 分鐘")
            return None
        t["last"] = now
        return {**a, "須改密碼": must_change(a), "_role": role_of(store, a)}


def logout(token, user):
    with _lock:
        TOKENS.pop(token, None)
    audit(user, "登出")


def me(user):
    return {"user": public(user), "roles": _load()["roles"], "閒置分鐘": IDLE_MINUTES, "最長小時": MAX_HOURS}


def is_full(user):
    return bool(user["_role"].get("full"))


def can_item(user, no):
    r = user["_role"]
    return bool(r.get("full")) or int(no) in r.get("items", [])


# 密碼政策（2026-11-19 第三輪）：至少 8 碼、含英文字母與數字、不可包含帳號、不可為常見弱密碼；本人修改不可與目前密碼相同
WEAK = {"password", "passw0rd", "password1", "12345678", "123456789", "1234567890", "qwerty123", "abc12345", "admin123",
        "a1234567", "1qaz2wsx", "p@ssw0rd", "iloveyou1", "aa123456"}


def password_problem(pw, uid=""):
    pw = str(pw or "")
    if len(pw) < 8:
        return "密碼至少 8 個字元"
    if not any(c.isascii() and c.isalpha() for c in pw) or not any(c.isdigit() for c in pw):
        return "密碼需同時包含英文字母與數字"
    if uid and str(uid).lower() in pw.lower():
        return "密碼不可包含帳號名稱"
    if pw.lower() in WEAK:
        return "這是常見的弱密碼，請改用其他密碼"
    return None


def change_password(user, old, new):
    with _lock:
        store = _load()
        a = next(x for x in store["accounts"] if x["id"] == user["id"])
        if not hmac.compare_digest(a["hash"], pbkdf2(str(old or ""), a["salt"])):
            raise ApiError(400, "目前密碼不正確")
        new = str(new or "")
        bad = password_problem(new, a["id"])
        if bad:
            raise ApiError(400, "新" + bad)
        if hmac.compare_digest(a["hash"], pbkdf2(new, a["salt"])):
            raise ApiError(400, "新密碼不可與目前密碼相同")
        if _reused(a, new):
            raise ApiError(400, f"新密碼不可與最近 {PW_HISTORY} 次用過的密碼相同")
        _set_pw(a, new)
        a["預設密碼"], a["須改密碼"] = False, False
        _save(store)
    audit(user, "修改密碼", "本人修改密碼")
    return {"user": public(a)}


def list_accounts():
    return [public(a) for a in _load()["accounts"]]


def set_accounts(user, items, second=None):
    """items：[{id, name, role, orig?, pw?, 停用?}]；pw 有值者設定新密碼（明文經 HTTPS／本機傳送，伺服器只存雜湊）。

    第六輪：已建立的帳號（orig）不可改名、不可從清單移除（改送 停用＝true）；新帳號不可使用曾用過的帳號名稱。"""
    events, reset_ids = [], set()
    with _lock:
        store = _load()
        old = {a["id"]: a for a in store["accounts"]}
        full_roles = {r["name"] for r in store["roles"] if r.get("full")}
        # 替其他具全部權限的帳號重設密碼：須另一位主管確認（第十二輪：原本一位主管可重設另一位的密碼後冒用其覆核）
        boss = [x.get("orig") or x.get("id") for x in items or [] if x.get("pw") and (x.get("orig") or x.get("id")) != user["id"]
                and x.get("orig") and old.get(x["orig"], {}).get("role") in full_roles]
        if boss:
            verify_second(user, second, f"重設主管帳號 {'、'.join(boss)} 的密碼")
        used = set(old) | set(store.get("曾用帳號") or [])
        roles = {r["name"]: r for r in store["roles"]}
        out, seen, origs = [], set(), set()
        now = _now_iso()
        for x in items or []:
            uid = str(x.get("id", "")).strip()
            if not uid or uid in seen:
                raise ApiError(400, f"帳號「{uid}」空白或重複")
            if x.get("role") not in roles:
                raise ApiError(400, f"帳號「{uid}」的職位不存在")
            seen.add(uid)
            orig = x.get("orig")
            base = old.get(orig) if orig else None
            if orig and not base:
                raise ApiError(400, f"帳號「{orig}」不存在，請重新整理頁面")
            if base and uid != orig:
                raise ApiError(400, f"已建立的帳號不可改名（{orig} → {uid}）：過去的簽核與稽核軌跡都以帳號識別")
            if not base and uid in used:
                raise ApiError(400, f"帳號「{uid}」曾經使用過（含已停用），不可重複使用，請改用其他帳號名稱")
            origs.add(orig)
            a = {"id": uid, "name": str(x.get("name") or uid), "role": x["role"]}
            for k in KEEP:
                if base and base.get(k):
                    a[k] = base[k]
            off = bool(x.get("停用"))
            if off and uid == user["id"]:
                raise ApiError(400, "不能停用目前登入中的帳號")
            if off and not a.get("停用"):
                a.update({"停用": True, "停用人": user["id"], "停用時間": now})
                events.append(("停用帳號", f"{uid}（{a['name']}，{a['role']}）"))
            reopened = bool(not off and base and base.get("停用"))
            if reopened:
                for k in ("停用", "停用人", "停用時間"):
                    a.pop(k, None)
                events.append(("啟用帳號", f"{uid}（{a['name']}，{a['role']}），原停用人 {base.get('停用人', '—')}"))
            if x.get("pw"):
                bad = password_problem(x["pw"], uid)
                if bad:
                    raise ApiError(400, f"帳號「{uid}」：{bad}")
                if base:
                    a.update({k: base[k] for k in ("salt", "hash") if k in base})
                _set_pw(a, x["pw"])
                a["預設密碼"] = False
                if uid != user["id"]:  # 管理員替他人設定：臨時密碼，下次登入須本人修改；記錄重設人
                    a["須改密碼"] = True
                    a["密碼重設"] = {"人": user["id"], "時間": now}
                    reset_ids.add(uid)
                    if base:
                        events.append(("重設密碼", f"{uid}（{a['name']}）：設定臨時密碼，下次登入須本人修改"))
            elif base:
                a["salt"], a["hash"], a["預設密碼"] = base["salt"], base["hash"], base.get("預設密碼", False)
            else:
                raise ApiError(400, f"新帳號「{uid}」需設定密碼")
            was_full = bool(base and roles.get(base["role"], {}).get("full") and not base.get("待核准") and not reopened)
            if roles[a["role"]].get("full") and not was_full and uid != user["id"]:  # 新增、提升或重新啟用全部權限：待核准
                a.update({"待核准": True, "建立人": user["id"], "核准人": ""})
            if not roles[a["role"]].get("full"):
                a.pop("待核准", None)
            out.append(a)
        gone = sorted(set(old) - origs)
        if gone:
            raise ApiError(400, f"帳號不可刪除，請改為停用：{'、'.join(gone)}")
        if not any(roles[a["role"]].get("full") and not a.get("待核准") and not a.get("停用") for a in out):
            raise ApiError(400, "至少要有一個已核准、啟用中、具全部權限的帳號")
        store["accounts"] = out
        store["曾用帳號"] = sorted(used | seen)
        _save(store)
    pend = [a["id"] for a in out if a.get("待核准")]
    audit(user, "修改帳號", "、".join(f"{a['id']}（{a['name']}，{a['role']}{'，停用' if a.get('停用') else ''}）" for a in out)
          + (f"；待核准：{'、'.join(pend)}" if pend else ""))
    for act, detail in events:
        audit(user, act, detail)
    # 停用者與被重設密碼者立即登出（第十二輪：重設密碼後對方舊的登入原本仍有效）
    _drop_tokens_of_removed({a["id"] for a in out if not a.get("停用") and a["id"] not in reset_ids})
    return list_accounts()


def approve_account(user, uid):
    """核准待核准的全部權限帳號：核准人須具全部權限，且不是建立人、也不是該帳號本人。"""
    with _lock:
        store = _load()
        a = next((x for x in store["accounts"] if x["id"] == uid), None)
        if not a or not a.get("待核准"):
            raise ApiError(400, "這個帳號不需要核准")
        if user["id"] in (a.get("建立人"), uid):
            audit(user, "拒絕存取", f"核准帳號 {uid}：核准人不可為建立人或本人")
            raise ApiError(403, "核准人不可為建立人或該帳號本人")
        a["待核准"], a["核准人"] = False, user["id"]
        _save(store)
    audit(user, "核准帳號", f"{uid}（{a['name']}，{a['role']}），建立人 {a.get('建立人', '—')}")
    return list_accounts()


def creator_of(uid):
    """帳號的建立人（建立或提升為全部權限的人）；預設帳號為空字串。"""
    a = next((x for x in _load()["accounts"] if x["id"] == uid), None)
    return (a or {}).get("建立人", "")


def reset_warning(uid, other):
    """覆核人 uid 的密碼最近一次由 other（標記人、編製人或設定修改人）重設時，回傳警示文字；否則空字串。

    知道臨時密碼的人可以自己登入、改密碼後冒用該帳號，系統無法分辨，所以不阻擋（預設只有兩位主管，阻擋會無人可覆核），
    改為在核准紀錄加註，由報告讀者與權限覆核判斷。"""
    a = next((x for x in _load()["accounts"] if x["id"] == uid), None)
    r = (a or {}).get("密碼重設") or {}
    return f"覆核人帳號的密碼曾於 {r.get('時間', '')[:16].replace('T', ' ').replace('-', '/')} 由 {other} 重設" if other and r.get("人") == other else ""


_REVIEW = re.compile(r"^覆核第 \d+–(\d+) 筆")


def review_log(user, upto, note):
    """稽核軌跡覆核：覆核上次覆核之後到第 upto 筆；期間的安全事件若有覆核人本人的紀錄，須由其他主管覆核。"""
    entries = read_log()
    try:
        upto = int(upto)
    except (TypeError, ValueError):
        raise ApiError(400, "覆核範圍錯誤")
    if not 0 < upto <= len(entries):
        raise ApiError(400, "覆核範圍超出軌跡筆數，請重新整理頁面")
    start = 0
    for e in entries:
        m = _REVIEW.match(str(e.get("內容", ""))) if e.get("動作") == "稽核軌跡覆核" else None
        if m:
            start = max(start, int(m.group(1)))
    if upto <= start:
        raise ApiError(400, f"第 {upto} 筆之前已覆核過")
    sec = [e for e in entries[start:upto] if e.get("動作") in SEC_ACTIONS]
    mine = [e for e in sec if e.get("帳號") == user["id"]]
    if mine:
        audit(user, "拒絕存取", f"稽核軌跡覆核：期間有本人的安全事件 {len(mine)} 筆")
        raise ApiError(403, f"覆核期間有你本人的安全事件 {len(mine)} 筆（例如「{mine[0].get('動作')}」），須由其他主管覆核")
    v = verify_log(entries)
    h = entries[upto - 1].get("雜湊", "")[:16]
    audit(user, "稽核軌跡覆核", f"覆核第 {start + 1}–{upto} 筆（至雜湊 {h}）；安全事件 {len(sec)} 筆；"
          f"雜湊鏈{'通過' if v['通過'] else '失敗'}；結論：{str(note or '').strip()[:500] or '—'}")
    return {"起": start + 1, "迄": upto, "安全事件": len(sec)}


def _gains(old_roles, new_roles, renames):
    """這次職位變更是否擴大權限（第十三輪）：一般職位多了可看的項目、取消受查單位、新增資訊稽核，或新增職位。"""
    old = {renames.get(r["name"], r["name"]): r for r in old_roles}
    out = []
    for r in new_roles:
        o = old.get(r["name"])
        if r.get("full"):
            continue
        if not o:
            if r.get("items"):
                out.append(f"新增職位 {r['name']}")
            continue
        more = sorted(set(r.get("items", [])) - set(o.get("items", [])))
        if more or (o.get("受查") and not r.get("受查")) or (r.get("資訊") and not o.get("資訊")):
            out.append(f"{r['name']}" + (f" 增加第 {'、'.join(str(n or '其他') for n in more)} 項" if more else " 權限擴大"))
    return out


def set_roles(user, roles, renames=None, second=None):
    renames = renames or {}
    with _lock:
        store = _load()
        clean = []
        for r in roles or []:
            name = str(r.get("name", "")).strip()
            try:
                [int(n) for n in r.get("items", [])]
            except (TypeError, ValueError):
                raise ApiError(400, f"職位「{name}」的項目格式錯誤")
            if not name:
                raise ApiError(400, "職位名稱不可空白")
            clean.append({"name": name, "items": ITEM_NOS, "full": True} if r.get("full")
                         else {"name": name, "items": [int(n) for n in r.get("items", []) if int(n) in ITEM_NOS],
                               **({"受查": True} if r.get("受查") else {}), **({"資訊": True} if r.get("資訊") else {})})
        gain = _gains(store["roles"], clean, renames)
        if gain:  # 擴大職位權限須另一位主管確認（第十三輪）
            verify_second(user, second, "擴大職位權限（" + "；".join(gain) + "）")
        names = {r["name"] for r in clean}
        old_full = {r["name"] for r in store["roles"] if r.get("full")}
        new_full = {r["name"] for r in clean if r.get("full")}
        for a in store["accounts"]:
            was = a["role"] in old_full
            a["role"] = renames.get(a["role"], a["role"])
            if a["role"] not in names:
                if a.get("停用"):  # 已停用的帳號保留原職位名稱（只供識別）
                    continue
                raise ApiError(400, f"帳號「{a['id']}」使用的職位「{a['role']}」被刪除，請先調整帳號")
            if a["role"] in new_full and not was and a["id"] != user["id"]:  # 職位提升為全部權限：待核准
                a.update({"待核准": True, "建立人": user["id"], "核准人": ""})
            if a["role"] not in new_full:  # 職位取消全部權限：不再需要核准（2026-12-07：原本仍卡在「待核准」不能登入）
                a.pop("待核准", None)
        if not any(a["role"] in new_full and not a.get("待核准") and not a.get("停用") for a in store["accounts"]):
            raise ApiError(400, "至少要有一個已核准、具全部權限的帳號")
        store["roles"] = clean
        _save(store)
    audit(user, "修改職位權限", "；".join(f"{r['name']}：{'全部' if r.get('full') else '、'.join(str(n or '其他') for n in r['items']) or '無'}"
                                      for r in clean))
    return store["roles"]


def reset(user, second=None):
    """預設帳號回到預設密碼與職位、職位回到預設值；自行新增的帳號改為停用（第六輪：帳號不刪除）。

    預設密碼人人知道，等同替這些帳號重設密碼，所以記錄「密碼重設」並逐一記入軌跡；
    第十二輪：須由另一位主管確認，且預設密碼登入後須先修改。"""
    verify_second(user, second, "恢復預設帳號")
    now = _now_iso()
    events = []
    with _lock:
        store = _load()
        defaults = {a["id"]: dict(a) for a in DEFAULT_ACCOUNTS}
        out = []
        for a in store["accounts"]:
            if a["id"] in defaults:
                continue
            if not a.get("停用"):
                a.update({"停用": True, "停用人": user["id"], "停用時間": now})
                events.append(("停用帳號", f"{a['id']}（{a['name']}，{a['role']}）：恢復預設帳號"))
            out.append(a)
        for d in defaults.values():
            if d["id"] != user["id"]:
                d["密碼重設"] = {"人": user["id"], "時間": now}
                events.append(("重設密碼", f"{d['id']}（{d['name']}）：恢復為預設密碼"))
        store["accounts"] = list(defaults.values()) + out
        store["roles"] = [dict(r) for r in DEFAULT_ROLES]
        store["曾用帳號"] = sorted(set(store.get("曾用帳號") or []) | {a["id"] for a in store["accounts"]})
        _save(store)
    audit(user, "重設帳號與職位", "預設帳號回到預設密碼與職位；自行新增的帳號改為停用")
    for act, detail in events:
        audit(user, act, detail)
    _drop_tokens_of_removed(set(defaults))


def _drop_tokens_of_removed(ids):
    with _lock:
        for t in [t for t, v in TOKENS.items() if v["id"] not in ids]:
            TOKENS.pop(t, None)


def drop_missing_tokens():
    """還原帳號後，登出已不存在的帳號。"""
    _drop_tokens_of_removed({a["id"] for a in _load()["accounts"]})
