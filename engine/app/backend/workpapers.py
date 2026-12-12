"""本機完整版的工作底稿：異常處理狀態、工作底稿簽核、抽樣紀錄、上期稽核結果、ERP 控制總數、佐證檔案與備份。

存在伺服器資料夾（與帳號同一處，見 auth.data_dir）的 workpapers.json，依「種類 → 資料指紋 → 項目」分組。
2026-11-19 第三輪：伺服器比對變更並檢查職能分工，不只相信瀏覽器：
- 誤報：須填理由；核准人須具全部權限，且不可為標記人。
- 簽核：編製人、覆核人須為目前登入的帳號；覆核須具全部權限，且不可為編製人。
- 已改善：須有改善說明與複查日期。
2026-11-19 第四輪：
- 逐筆更新：前端只送有變更的項目，伺服器合併；每筆帶「版本」，送來的版本與伺服器不同（他人已先改過）時回 409，
  避免兩人同時操作時後存的人把前一人的紀錄蓋掉。
- 抽樣只能新增：每次抽樣附加在後，不可刪改先前的抽樣（避免重抽到滿意為止）。
- 項目權限：異常處理、簽核、抽樣只能改自己職位看得到的項目。
- 確認缺失自動帶改善期限（確認日＋30 日，可改）。
- 佐證檔案：上傳後以 SHA-256 命名存放，處理紀錄只存檔名與指紋。
2026-11-19 第五輪：
- 由標記人／編製人建立（或提升權限）的帳號，不可核准其誤報或覆核其簽核（防止自己開帳號核准自己）。
- 每次變更後把該組內容的雜湊記入稽核軌跡（「工作底稿異動」）；verify() 比對檔案與軌跡，偵測有人直接修改檔案。
- 佐證檔只能由看得到引用該檔異常項目的帳號下載。
- restore()：從備份還原（先核對 manifest 指紋、驗證備份中的軌跡、另存目前資料），稽核軌跡不覆蓋、只附加。
修改人、時間由伺服器填入。違反者回 400／403／409，並寫入稽核軌跡。
"""
import copy
import hashlib
import hmac
import io
import json
import re
import secrets
import threading
import zipfile
from datetime import date, datetime, timedelta

import auth
from api_core import ApiError
from items import ITEMS, OTHER_CODES

KINDS = ("disp", "signoff", "samples", "prior", "controls", "samplecheck", "final")  # samplecheck：抽樣查核結果（第十二輪）；final：定稿（第十三輪）
RETENTION_DAYS = 1827  # 留存的原始檔與報告保存 5 年（內控處理準則第 13 條），逾期於啟動時清除（第十三輪）
TRACK_MIN = 5  # 列入追蹤的說明至少 5 個字（第十三輪）
# 第十二輪：資料檢查與上期結果只限具全部權限的帳號；受查單位只能填寫異常的回覆
FULL_KINDS = {"prior", "controls"}
AUDITEE_FIELDS = {"回覆"}
SERVER_FIELDS = {"版本", "更新者", "更新帳號", "更新時間", "回覆人", "回覆時間"}
NAMED = {"disp": "異常處理", "signoff": "工作底稿簽核", "samples": "抽樣", "prior": "上期稽核結果", "controls": "ERP 控制總數",
         "samplecheck": "抽樣查核結果", "final": "定稿"}
MAX_BYTES = 5_000_000
MAX_EVIDENCE = 10_000_000
EVIDENCE_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".docx", ".xlsx", ".csv", ".txt", ".msg", ".eml", ".zip"}
REMEDY_DAYS = 30  # 〈採購及付款循環定期稽核作業〉：受查單位於 30 日內提出改善計畫
_lock = threading.RLock()
CODE_ITEM = {c: it["no"] for it in ITEMS for c in it["codes"]} | {c: 0 for c in OTHER_CODES}


def _path():
    return auth.data_dir() / "workpapers.json"


def _load():
    p = _path()
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {k: d.get(k) or {} for k in KINDS}
        except (ValueError, OSError):
            pass
    return {k: {} for k in KINDS}


def _save(d):
    p = _path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def load_all():
    with _lock:
        return _load()


def visible(user):
    """依職位過濾的工作底稿（第十二輪）：一般職位只取得其可檢視項目的異常處理、簽核、抽樣與上期結果中的異常。"""
    d = load_all()
    if auth.is_full(user):
        return d
    ok = lambda no: no is not None and auth.can_item(user, no)  # noqa: E731
    out = {k: {} for k in KINDS}
    for kind in ("disp", "signoff", "samples", "samplecheck"):
        for fp, grp in d[kind].items():
            out[kind][fp] = {k: v for k, v in grp.items() if ok(_item_of(kind, k))}
    for fp, v in d["prior"].items():
        up = (v or {}).get("上期") or {}
        out["prior"][fp] = {**v, "上期": {**up, "異常": [x for x in up.get("異常") or [] if ok(CODE_ITEM.get(x.get("代碼")))],
                                         "規則": [x for x in up.get("規則") or [] if ok(CODE_ITEM.get(x.get("代碼")))]}} if up else v
    out["controls"] = d["controls"]
    out["final"] = d["final"]
    return out


def _deny(user, msg, status=403):
    auth.audit(user, "拒絕工作底稿變更", msg)
    raise ApiError(status, msg)


def _who(user):
    return {"帳號": user["id"], "姓名": user["name"], "時間": _now()}


def _item_of(kind, key):
    """這筆工作底稿屬於第幾項（None 表示不限項目）。"""
    if kind == "disp":
        return CODE_ITEM.get(str(key).split("|")[0])
    if kind in ("signoff", "samples", "samplecheck"):
        try:
            return int(key)
        except ValueError:
            return None
    return None


def _check_disp_entry(user, k, o, v):
    full = auth.is_full(user)
    st = v.get("狀態")
    if st == "已改善" and (not str(v.get("改善說明") or "").strip() or not v.get("複查日期")):
        _deny(user, f"{k}：標為「已改善」須填寫改善說明與複查日期", 400)
    if st == "列入追蹤":  # 第十二輪：尚未查核完畢、列入後續追蹤，報告揭露；第十三輪：說明至少 5 字、須有未來的預計完成日、須經另一位主管覆核
        if len(str(v.get("追蹤說明") or "").strip()) < TRACK_MIN:
            _deny(user, f"{k}：列入追蹤的說明至少 {TRACK_MIN} 個字", 400)
        due = str(v.get("預計完成日") or "")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due) or due < date.today().isoformat():
            _deny(user, f"{k}：列入追蹤須填寫今天以後的預計完成日", 400)
        same = o.get("狀態") == "列入追蹤" and o.get("追蹤說明") == v.get("追蹤說明") and o.get("預計完成日") == due
        v["追蹤標記"] = o.get("追蹤標記") if same else _who(user)
        v["追蹤覆核"] = o.get("追蹤覆核") if same else None  # 覆核只能經批次覆核（track），前端送來的不採用
    else:
        v.pop("追蹤標記", None)
        v.pop("追蹤覆核", None)
    if st == "確認缺失" and not v.get("改善期限"):  # 改善期限：確認日＋30 日（可改）
        v["改善期限"] = (date.today() + timedelta(days=REMEDY_DAYS)).isoformat()
    if st == "誤報":
        if not str(v.get("誤報理由") or "").strip():
            _deny(user, f"{k}：標為「誤報」須填寫理由", 400)
        if o.get("狀態") != "誤報":  # 新標記：標記人＝目前帳號，尚未覆核
            v["誤報標記"], v["誤報覆核"] = _who(user), None
        else:
            v["誤報標記"] = o.get("誤報標記")
            if v.get("誤報覆核") != o.get("誤報覆核"):
                if o.get("誤報覆核"):
                    _deny(user, f"{k}：誤報已覆核，不可修改覆核紀錄")
                if v.get("誤報覆核"):
                    if not full:
                        _deny(user, f"{k}：誤報須由具全部權限的帳號覆核")
                    marker = (o.get("誤報標記") or {}).get("帳號")
                    if marker == user["id"]:
                        _deny(user, f"{k}：覆核人不可與誤報標記人相同")
                    if marker and auth.creator_of(user["id"]) == marker:
                        _deny(user, f"{k}：此帳號由誤報標記人建立或提升權限，不可核准其誤報")
                    v["誤報覆核"] = {**_who(user), "意見": str((v["誤報覆核"] or {}).get("意見") or "")}
                    warn = auth.reset_warning(user["id"], marker)
                    if warn:
                        v["誤報覆核"]["警示"] = warn
    else:
        v.pop("誤報標記", None)
        v.pop("誤報覆核", None)
        if v.get("退回") and v.get("退回") != o.get("退回"):  # 退回誤報：與核准相同的條件
            if not full:
                _deny(user, f"{k}：誤報須由具全部權限的帳號覆核")
            marker = (o.get("誤報標記") or {}).get("帳號")
            if marker == user["id"]:
                _deny(user, f"{k}：覆核人不可與誤報標記人相同")
            if marker and auth.creator_of(user["id"]) == marker:
                _deny(user, f"{k}：此帳號由誤報標記人建立或提升權限，不可覆核其誤報")
            v["退回"] = {**_who(user), "意見": str(v["退回"].get("意見") or ""), "原理由": o.get("誤報理由", "")}
    v.update({"更新者": user["name"], "更新帳號": user["id"], "更新時間": _now()})


def _check_signoff_entry(user, no, o, v):
    if v.get("編製") and v["編製"] != o.get("編製"):
        if v["編製"].get("帳號") != user["id"]:
            _deny(user, f"第 {no} 項：編製簽核須由本人執行")
        v["編製"] = {**v["編製"], **_who(user)}
        v.pop("覆核", None)  # 第十三輪：重新編製後原覆核不再適用，失效標示清除
        v.pop("失效", None)
    elif o.get("失效"):
        v["失效"] = o["失效"]  # 失效標示由伺服器維護，前端不可清除
        if v.get("覆核") and v["覆核"] != o.get("覆核"):
            _deny(user, f"第 {no} 項：簽核已失效（{o['失效']}），請先重新簽核編製", 400)
    if v.get("覆核") and v["覆核"] != o.get("覆核"):
        if v["覆核"].get("帳號") != user["id"]:
            _deny(user, f"第 {no} 項：覆核簽核須由本人執行")
        if not auth.is_full(user):
            _deny(user, f"第 {no} 項：覆核須由具全部權限的帳號執行")
        if not v.get("編製"):
            _deny(user, f"第 {no} 項：請先完成編製簽核", 400)
        if v["編製"].get("帳號") == user["id"]:
            _deny(user, f"第 {no} 項：覆核人不可與編製人相同")
        if auth.creator_of(user["id"]) == v["編製"].get("帳號"):
            _deny(user, f"第 {no} 項：此帳號由編製人建立或提升權限，不可覆核其簽核")
        v["覆核"] = {**{k: x for k, x in v["覆核"].items() if k != "警示"}, **_who(user)}
        warn = auth.reset_warning(user["id"], v["編製"].get("帳號"))
        if warn:
            v["覆核"]["警示"] = warn


def _check_samples(user, no, old, new):
    """抽樣只能附加一筆：先前的紀錄須原封不動。"""
    old = old or []
    if not isinstance(new, list) or len(new) != len(old) + 1 or new[:len(old)] != old:
        _deny(user, f"第 {no} 項：抽樣紀錄只能新增，不可刪除或修改先前的抽樣")
    if not isinstance(new[-1], dict) or not new[-1].get("清單"):  # 2026-12-07：0 筆的抽樣不留紀錄（紀錄不可刪除）
        _deny(user, f"第 {no} 項：母體為 0 筆或樣本為空，無法抽樣", 400)
    new[-1] ={**new[-1], "抽樣人": user["name"], "抽樣帳號": user["id"], "時間": _now()}


def content_hash(obj):
    """工作底稿內容的雜湊（排序鍵、緊湊格式，與寫入方式無關）。"""
    return hashlib.sha256(json.dumps(obj or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def record(user, kind, fp, obj, what, action="工作底稿異動"):
    """把該組內容的雜湊記入稽核軌跡；verify() 以最後一筆比對檔案。"""
    auth.audit(user, action, f"{kind}/{fp}｜{what}｜內容雜湊 {content_hash(obj)}", fp if kind != "settings" else "")


_REC = re.compile(r"^(\w+)/([^｜]*)｜.*｜內容雜湊 ([0-9a-f]{64})$")


def verify():
    """比對工作底稿與稽核設定檔案的內容，與稽核軌跡中最後一次記錄的雜湊是否相同。"""
    last = {}
    for e in auth.read_log():
        if e.get("動作") in ("工作底稿異動", "設定異動"):
            m = _REC.match(str(e.get("內容", "")))
            if m:
                last[(m.group(1), m.group(2))] = (m.group(3), e.get("時間", ""))
    d = _load()
    cur = {(k, fp): v for k in KINDS for fp, v in d[k].items()}
    import settings_store
    cur[("settings", "")] = settings_store.get()
    bad = []
    for key in sorted(set(cur) | set(last)):
        obj = cur.get(key) or {}
        h, t = last.get(key, ("", ""))
        empty = not obj or obj == {"設定": {}, "紀錄": []}
        if not h:
            if not empty:
                bad.append({"種類": key[0], "指紋": key[1], "說明": "檔案中有這組資料，但稽核軌跡沒有異動紀錄（可能是直接寫入檔案，或第五輪之前的舊資料）"})
        elif content_hash(obj) != h:
            bad.append({"種類": key[0], "指紋": key[1], "說明": f"內容與稽核軌跡最後一次記錄（{t}）不同，檔案可能被直接修改或刪除"})
    return {"通過": not bad, "組數": len(cur), "不符": bad}


def _check_samplecheck(user, fp, no, v, samples):
    """抽樣查核結果（第十三輪）：只接受該項實際抽出的樣本；結論為未查、相符、不符；差異金額為 0 以上的數字。"""
    lists = samples.get(fp, {}).get(str(no)) or []
    res = v.get("結果")
    if not isinstance(res, dict):
        _deny(user, f"第 {no} 項：抽樣查核結果格式錯誤", 400)
    for key, x in res.items():
        seq, _, rest = str(key).partition("|")  # 2026-12-07：序號｜異常代碼｜主要單號（舊紀錄為 序號｜主要單號）
        rows = (lists[int(seq) - 1].get("清單") or []) if seq.isdigit() and 1 <= int(seq) <= len(lists) else []
        code, _, main = rest.partition("|")
        if main:
            ok = any(y.get("異常代碼") == code and y.get("主要單號") == main for y in rows)
        else:
            ok = rest in {y.get("主要單號") for y in rows}
        if not ok:
            _deny(user, f"第 {no} 項：{key} 不是這一項抽出的樣本", 400)
        if not isinstance(x, dict) or x.get("結論", "未查") not in ("未查", "相符", "不符"):
            _deny(user, f"第 {no} 項：{key} 的結論只能是未查、相符或不符", 400)
        amt = str(x.get("差異金額", "") or "")
        try:
            if amt and float(amt) < 0:
                raise ValueError
        except ValueError:
            _deny(user, f"第 {no} 項：{key} 的差異金額須為 0 以上的數字", 400)


def _invalidate(d, fp, nos, why):
    """把這些項目的簽核標為失效（伺服器自行判斷，第十三輪）。回傳有變動的項目。"""
    grp = d["signoff"].get(fp) or {}
    hit = []
    for no in nos:
        e = grp.get(str(no))
        if e and e.get("編製") and e.get("失效") != why:
            e["失效"] = why
            hit.append(str(no))
    return hit


def invalidate_all(user, why):
    """稽核設定變更：全部簽核失效。"""
    with _lock:
        d = _load()
        touched = [(fp, _invalidate(d, fp, list(grp), why)) for fp, grp in d["signoff"].items() if not d["final"].get(fp)]  # 已定稿者不受影響
        touched = [(fp, h) for fp, h in touched if h]
        if touched:
            _save(d)
            for fp, h in touched:
                record(user, "signoff", fp, d["signoff"][fp], f"{why}，{len(h)} 項簽核失效")


def _check_auditee(user, k, o, v):
    """受查單位只能修改「回覆」欄（第十二輪）；回覆人與時間由伺服器填入。"""
    base = {"狀態": "待查", "負責人": "", "回覆": "", **o}  # 尚未標註者視為待查
    for x in MASK_KEYS | {"誤報標記", "誤報覆核", "追蹤標記", "追蹤覆核", "退回"}:  # 第十五輪：受查單位看到的是遮蔽後的姓名，改用伺服器上的原值
        if x in base:
            v[x] = base[x]
        else:
            v.pop(x, None)
    keys = (set(base) | set(v)) - SERVER_FIELDS
    bad = sorted(x for x in keys if x not in AUDITEE_FIELDS and base.get(x) != v.get(x, base.get(x)))
    if bad:
        _deny(user, f"{k}：受查單位只能填寫回覆（不可修改{'、'.join(bad)}）")
    if o.get("回覆") != v.get("回覆"):
        v.update({"回覆人": user["name"], "回覆時間": _now()})
    for x in ("更新者", "更新帳號", "更新時間"):
        if x in o:
            v[x] = o[x]


def _named(user, kind, fp, k, o, v):
    """可讀的操作紀錄（第十二輪：原本由前端回報，可偽造或漏記），由伺服器依實際寫入的內容記錄。"""
    no = _item_of(kind, k)
    where = f"第 {no or '其他'} 項" if no is not None else str(k)
    if kind == "disp":
        what = "受查單位回覆" if (o or {}).get("回覆") != v.get("回覆") and (o or {}).get("狀態") == v.get("狀態") else f"狀態 {v.get('狀態', '待查')}"
        if v.get("誤報覆核") and not (o or {}).get("誤報覆核"):
            what = "核准誤報"
        auth.audit(user, "異常處理（伺服器）", f"{str(k).replace('|', ' ')}｜{what}", fp)
    elif kind == "signoff":
        for role in ("編製", "覆核"):
            if v.get(role) and v.get(role) != (o or {}).get(role):
                auth.audit(user, f"工作底稿{role}（伺服器）", f"{where}{role}簽核", fp)
    elif kind == "samples":
        last = (v or [{}])[-1]
        auth.audit(user, "抽樣（伺服器）", f"{where}，{last.get('方法', '')}，母體 {last.get('母體筆數', '—')} 筆抽 {len(last.get('清單') or [])} 筆，種子 {last.get('種子', '—')}", fp)
    else:
        auth.audit(user, f"{NAMED[kind]}（伺服器）", f"{where}", fp)


def put(user, kind, fp, changes, removes=(), live=None):
    """逐筆更新：changes＝{項目: 新內容}，removes＝要刪除的項目。回傳該資料指紋的全部內容。

    disp、signoff、controls、prior 的每筆帶「版本」：送來的版本須與伺服器相同，否則回 409（他人已先修改）。
    live：記憶體中同一資料指紋的分析（api_core.live_findings）；新的異常處理須是實際偵測到的異常，編製簽核須是已執行的項目。"""
    if kind not in KINDS:
        raise ApiError(404, "沒有這種工作底稿")
    if kind == "final":
        _deny(user, "定稿須經定稿功能由伺服器檢查條件")
    if kind in FULL_KINDS and not auth.is_full(user):
        _deny(user, f"{NAMED[kind]}限具全部權限的帳號填寫")
    if auth.is_auditee(user) and kind != "disp":
        _deny(user, "受查單位帳號只能填寫異常的回覆")
    fp = str(fp or "")[:64]
    if not fp:
        raise ApiError(400, "缺少資料指紋")
    changes = changes or {}
    if not isinstance(changes, dict) or not isinstance(removes, (list, tuple)):
        raise ApiError(400, "工作底稿格式錯誤")
    if len(json.dumps(changes, ensure_ascii=False)) > MAX_BYTES:
        raise ApiError(413, "工作底稿內容過大")
    full = auth.is_full(user)
    with _lock:
        d = _load()
        if d["final"].get(fp):  # 第十三輪：定稿後工作底稿鎖定
            _deny(user, "這組資料的報告已定稿，工作底稿已鎖定；須先由稽核主管解除定稿", 409)
        cur = copy.deepcopy(d[kind].get(fp) or {})
        old = copy.deepcopy(cur)
        for k in list(changes) + list(removes):
            no = _item_of(kind, k)
            if no is not None and not auth.can_item(user, no):
                _deny(user, f"此帳號的職位不能處理第 {no or '其他'} 項的工作底稿（{k}）")
        for k in removes:
            if k in cur:
                if kind == "samples" or (kind in ("disp", "signoff", "samplecheck") and not full):
                    _deny(user, f"「{k}」的紀錄不可刪除" if kind == "samples" else f"「{k}」的處理紀錄只有具全部權限的帳號可以刪除")
                cur.pop(k)
        for k, v in changes.items():
            o = cur.get(k)
            if kind == "samples":
                _check_samples(user, k, o, v)
                cur[k] = v
                continue
            if not isinstance(v, dict):
                raise ApiError(400, f"「{k}」格式錯誤")
            if (o or {}).get("版本", 0) != v.get("版本", 0):
                raise ApiError(409, f"「{k}」已被他人修改，請重新整理頁面後再操作")
            if kind == "disp" and o is None and live is not None:  # 第十二輪：不存在的異常不能標註
                no = _item_of(kind, k)
                if k not in live["異常"].get(no, set()):
                    _deny(user, f"{k}：這筆異常不在目前的分析結果中（請先執行該項目）", 400)
            if kind == "disp" and auth.is_auditee(user):
                _check_auditee(user, k, o or {}, v)
            elif kind == "disp":
                _check_disp_entry(user, k, o or {}, v)
            elif kind == "signoff":
                if v.get("編製") and v["編製"] != (o or {}).get("編製") and live is not None and int(k) not in live["執行"]:
                    _deny(user, f"第 {k} 項：尚未執行這一項，不能簽核（請先在檢測控制台執行）", 400)
                _check_signoff_entry(user, k, o or {}, v)
            elif kind == "samplecheck":
                _check_samplecheck(user, fp, k, v, d["samples"])
                v["查核人"], v["查核帳號"], v["時間"] = user["name"], user["id"], _now()
            v["版本"] = (o or {}).get("版本", 0) + 1
            cur[k] = v
        if cur:
            d[kind][fp] = cur
        else:
            d[kind].pop(fp, None)
        bad = []
        if kind in ("disp", "samplecheck"):  # 第十三輪：處理狀態或抽樣查核結果改變，該項簽核由伺服器標為失效
            nos = {_item_of(kind, k) for k in list(changes) + list(removes) if (old.get(k) or {}).get("狀態") != (cur.get(k) or {}).get("狀態")
                   or kind == "samplecheck"}
            bad = _invalidate(d, fp, [n for n in nos if n is not None],
                              "異常處理狀態已變更" if kind == "disp" else "抽樣查核結果已變更")
        _save(d)
        record(user, kind, fp, cur, "、".join(list(changes) + [f"刪除 {k}" for k in removes]))
        if bad:
            record(user, "signoff", fp, d["signoff"][fp], f"第 {'、'.join(bad)} 項簽核失效")
    for k, v in changes.items():
        _named(user, kind, fp, k, old.get(k), v)
    return {"資料": cur}


# ---------- 佐證檔案 ----------
def _evidence_dir():
    p = auth.data_dir() / "evidence"
    p.mkdir(parents=True, exist_ok=True)
    return p


def save_evidence(user, name, data):
    """存放佐證檔：以 SHA-256 命名（同一檔案只存一份），回傳 {檔名, SHA256, 大小}。"""
    name = re.sub(r"[\\/:*?\"<>|]", "_", str(name or "佐證"))[:120]
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext not in EVIDENCE_EXT:
        raise ApiError(400, f"不接受的檔案類型：{ext or '無副檔名'}（可用 {'、'.join(sorted(EVIDENCE_EXT))}）")
    if not data:
        raise ApiError(400, "檔案是空的")
    if len(data) > MAX_EVIDENCE:
        raise ApiError(413, f"佐證檔不可超過 {MAX_EVIDENCE // 1_000_000} MB")
    sha = hashlib.sha256(data).hexdigest()
    p = _evidence_dir() / f"{sha}{ext}"
    if not p.exists():
        p.write_bytes(data)
    auth.audit(user, "上傳佐證檔", f"{name}（{len(data):,} 位元組，SHA-256 {sha[:16]}）")
    return {"檔名": name, "SHA256": sha, "大小": len(data)}


def read_evidence(user, sha):
    if not re.fullmatch(r"[0-9a-f]{64}", str(sha)):
        raise ApiError(400, "指紋格式錯誤")
    hit = next(iter(_evidence_dir().glob(f"{sha}.*")), None)
    if not hit:
        raise ApiError(404, "找不到這個佐證檔")
    if not auth.is_full(user):  # 只能下載自己職位看得到的異常所引用的佐證檔
        items = {CODE_ITEM.get(k.split("|")[0]) for grp in _load()["disp"].values() for k, v in grp.items()
                 if any(f.get("SHA256") == sha for f in v.get("佐證檔") or [])}
        if not any(n is not None and auth.can_item(user, n) for n in items):
            auth.audit(user, "拒絕存取", f"下載佐證檔 {sha[:16]}：職位看不到引用此檔的項目")
            raise ApiError(403, "此帳號的職位看不到引用這個佐證檔的項目")
    data = hit.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:  # 檔案被替換
        auth.audit(user, "佐證檔指紋不符", sha[:16])
        raise ApiError(409, "佐證檔內容與指紋不符，可能已被替換")
    auth.audit(user, "下載佐證檔", sha[:16])
    return hit.suffix, data


# ---------- 留存：原始上傳檔與下載的報告（第十二輪） ----------
def _keep_dir(name):
    p = auth.data_dir() / name
    p.mkdir(parents=True, exist_ok=True)
    return p


# 第十四輪：留存檔加密保存。金鑰存在資料夾的 retention.key，Windows 以 DPAPI 綁定目前的 Windows 帳號（複製資料夾到別台電腦無法解密）；
# 其他系統退回明文金鑰檔（說明文件註明）。金鑰納入加密備份，還原時重新以 DPAPI 保護。
RET_MAGIC = b"AICA-RET1\n"


def _dpapi(data, protect):
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    inp, out = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI 失敗")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _write_key(key):
    p = auth.data_dir() / "retention.key"
    try:
        p.write_bytes(b"DPAPI" + _dpapi(key, True))
    except (OSError, AttributeError):
        p.write_bytes(b"PLAIN" + key)


_RET_KEY = {}


def _ret_key():
    p = auth.data_dir() / "retention.key"
    if str(p) in _RET_KEY:
        return _RET_KEY[str(p)]
    if p.exists():
        raw = p.read_bytes()
        key = _dpapi(raw[5:], False) if raw[:5] == b"DPAPI" else raw[5:]
    else:
        key = secrets.token_bytes(32)
        _write_key(key)
    _RET_KEY[str(p)] = key
    return key


def _seal(data):
    key, nonce = _ret_key(), secrets.token_bytes(16)
    ek, mk = hashlib.sha256(key + b"enc").digest(), hashlib.sha256(key + b"mac").digest()
    body = RET_MAGIC + nonce + _xor(data, ek, nonce)
    return body + hmac.new(mk, body, hashlib.sha256).digest()


def _unseal(blob):
    if not blob.startswith(RET_MAGIC):
        return blob  # 第十三輪以前的明文留存檔
    key = _ret_key()
    ek, mk = hashlib.sha256(key + b"enc").digest(), hashlib.sha256(key + b"mac").digest()
    body, tag = blob[:-32], blob[-32:]
    if not hmac.compare_digest(tag, hmac.new(mk, body, hashlib.sha256).digest()):
        raise ApiError(409, "留存檔內容與驗證碼不符，可能已被修改")
    n = len(RET_MAGIC)
    return _xor(body[n + 16:], ek, body[n:n + 16])


def _index():
    p = auth.data_dir() / "retained.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (ValueError, OSError):
        return {}


def _save_index(d):
    p = auth.data_dir() / "retained.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _remember(kind, sha, name, user=None):
    with _lock:
        d = _index()
        d.setdefault(kind, {}).setdefault(sha, {"名稱": str(name)[:200], "時間": _now(), "帳號": (user or {}).get("id", "")})
        _save_index(d)


def keep_sources(files, user=None):
    """以 SHA-256 留存上傳的原始檔（加密保存；工作階段 3 小時後清除，留存後日後可下載、重新上傳執行）。回傳 [(檔名, SHA-256)]。"""
    out = []
    for name, data in files:
        sha = hashlib.sha256(data).hexdigest()
        ext = ("." + str(name).rsplit(".", 1)[-1].lower()) if "." in str(name) else ""
        ext = ext if re.fullmatch(r"\.[a-z0-9]{1,5}", ext) else ""
        p = _keep_dir("sources") / f"{sha}{ext}"
        if not p.exists():
            p.write_bytes(_seal(data))
        _remember("sources", sha, name, user)
        out.append((name, sha))
    return out


def retained_list():
    d = _index()
    return [{"種類": k, "SHA256": sha, **v} for k in ("sources", "reports") for sha, v in sorted((d.get(k) or {}).items(), key=lambda x: x[1].get("時間", ""))
            if any(_keep_dir(k).glob(f"{sha}*"))]


def retained_read(user, kind, sha):
    if kind not in ("sources", "reports") or not re.fullmatch(r"[0-9a-f]{64}", str(sha)):
        raise ApiError(400, "格式錯誤")
    hit = next(iter(_keep_dir(kind).glob(f"{sha}*")), None)
    if not hit:
        raise ApiError(404, "找不到這個留存檔")
    data = _unseal(hit.read_bytes())
    if hashlib.sha256(data).hexdigest() != sha:
        auth.audit(user, "佐證檔指紋不符", f"留存檔 {sha[:16]}")
        raise ApiError(409, "留存檔內容與指紋不符")
    name = ((_index().get(kind) or {}).get(sha) or {}).get("名稱") or f"{sha[:12]}{hit.suffix}"
    auth.audit(user, "下載留存檔", f"{kind}：{name}（{sha[:16]}）")
    return name, data


_WT = re.compile(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>")
_WP = re.compile(r"<w:p[ >].*?</w:p>", re.S)
# 前端加入 Word 的圖（frontend/js/views/report.js 的 WORD_CHARTS）：圖說 → 放在哪一個章節標題之後（第十五輪）
CHART_CAPS = {"各項風險分數（由高到低）": "報表風險分析", "異常的風險等級分布": "報表風險分析", "每月異常筆數與金額": "報表風險分析",
              "各作業控制點涵蓋": "內控法規設計分析", "交叉比對四類（異常種類數）": "法規 × 報表交叉比對"}


def docx_texts(data):
    """Word 主文件中的文字（依序）與章節標題：{"t": [文字], "h": {標題最後一段文字的位置: 標題全文}}。"""
    try:
        xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError):
        return None
    texts, heads = [], {}
    for m in _WP.finditer(xml):
        ts = _WT.findall(m.group())
        texts += ts
        if ts and 'w:val="Heading1"' in m.group():
            heads[len(texts) - 1] = "".join(ts)
    return {"t": texts, "h": heads}


def matches_base(data, bases, final=False):
    """上傳的報告是否包含伺服器產生的某一份主報告全文（第十四輪）。第十五輪加嚴：
    開頭只允許一段與伺服器判斷相同的狀態列（【定稿】或【草稿】）；圖說只能是系統的固定圖說、且緊接在對應的章節標題之後；
    主報告之後才是附錄。"""
    up = docx_texts(data)
    if up is None:
        return False
    want = "【定稿】" if final else "【草稿】"
    for b in bases:
        bt, bh = (b.get("t"), {int(k): v for k, v in (b.get("h") or {}).items()}) if isinstance(b, dict) else (b, {})
        if not bt:
            continue
        j, status = 0, 0
        for t in up["t"]:
            if j < len(bt) and t == bt[j]:
                j += 1
            elif j >= len(bt):
                continue  # 附錄
            elif j == 0 and t.startswith("【") and not status:
                if not t.startswith(want):
                    break  # 狀態列與伺服器的定稿紀錄不符
                status = 1
            elif t.startswith("圖：") and CHART_CAPS.get(t[2:]) and (j - 1) in bh and CHART_CAPS[t[2:]] in bh[j - 1]:
                continue
            else:
                break
        if j == len(bt):
            return True
    return False


def save_base(fp, base):
    """伺服器產生的主報告文字存檔（加密，每組資料最近 10 份），重新啟動後仍能比對（第十五輪）。"""
    if not fp or not base:
        return
    p = _keep_dir("report-bases") / f"{re.sub(r'[^0-9a-f]', '', fp)}.bin"
    with _lock:
        old = load_bases(fp)
        p.write_bytes(_seal(json.dumps((old + [base])[-10:], ensure_ascii=False).encode("utf-8")))


def load_bases(fp):
    p = _keep_dir("report-bases") / f"{re.sub(r'[^0-9a-f]', '', fp or '')}.bin"
    try:
        return json.loads(_unseal(p.read_bytes()).decode("utf-8")) if p.exists() else []
    except (ValueError, ApiError):
        return []


MASK_KEYS = {"負責人", "更新者", "更新帳號", "姓名", "帳號", "抽樣人", "抽樣帳號", "查核人", "查核帳號", "回覆人"}


def mask_for_auditee(obj, user):
    """受查單位讀工作底稿：人員姓名與帳號遮蔽（本人的回覆除外；第十五輪）。"""
    if isinstance(obj, dict):
        return {k: (v if v in (user["name"], user["id"]) else "（已遮蔽）") if k in MASK_KEYS and isinstance(v, str) and v
                else mask_for_auditee(v, user) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_for_auditee(v, user) for v in obj]
    return obj


def archive_report(user, name, data, fp="", status="", anchor=""):
    """留存下載的最終報告檔，並由伺服器記錄「下載報告（伺服器）」與檔案指紋（第十三輪：核對報告檔只採信這筆紀錄）。"""
    try:
        ok = zipfile.ZipFile(io.BytesIO(data or b"")).getinfo("word/document.xml") is not None
    except (zipfile.BadZipFile, KeyError):
        ok = False
    if not ok or not str(name or "").lower().endswith(".docx"):
        auth.audit(user, "拒絕存取", f"報告留存：{str(name)[:60]} 不是 Word 報告檔")
        raise ApiError(400, "只留存本系統產生的 Word 報告檔")
    sha = hashlib.sha256(data).hexdigest()
    p = _keep_dir("reports") / f"{sha}.docx"
    if not p.exists():
        p.write_bytes(_seal(data))
    _remember("reports", sha, name, user)
    auth.audit(user, "下載報告（伺服器）", f"Word 報告（{status or '—'}），報告錨點 {anchor or '—'}，檔案指紋 {sha}；{str(name)[:80]}，{len(data):,} 位元組", fp)
    return {"SHA256": sha}


def drop_sources(shas, keep=()):
    """刪除上傳資料時一併刪除留存的原始檔（仍被其他分析使用者保留）。回傳刪除的檔數。"""
    n = 0
    gone = []
    for sha in set(shas) - set(keep):
        if re.fullmatch(r"[0-9a-f]{64}", str(sha)):
            for p in _keep_dir("sources").glob(f"{sha}*"):
                p.unlink(missing_ok=True)
                n += 1
                gone.append(sha)
    if gone:
        with _lock:
            d = _index()
            for sha in gone:
                (d.get("sources") or {}).pop(sha, None)
            _save_index(d)
    return n


def purge_expired(days=RETENTION_DAYS):
    """清除超過保存年限的留存檔（原始檔與報告）。"""
    # 第十四輪：以第一次留存的時間（索引）判斷，還原會重寫檔案，不能用檔案修改時間
    limit = (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")
    idx = _index()
    gone = [p for d in ("sources", "reports") for p in _keep_dir(d).glob("*")
            if (idx.get(d) or {}).get(p.stem, {}).get("時間", "9999") < limit]
    for p in gone:
        p.unlink(missing_ok=True)
    if gone:
        auth.audit(None, "清除逾期留存檔", f"{len(gone)} 個（超過 {days} 日）")
    return len(gone)


def final_of(fp):
    return (_load()["final"].get(fp) or {}).get("定稿") if fp else None


def _final_problems(s, scope, d):
    """伺服器端的定稿條件（與報告頁相同）：編製與覆核、高風險異常的結論、ERP 控制總數、稽核設定覆核。"""
    import api_core
    import settings_store
    from guardian.meta import RULES, tables_text
    fp = s.fingerprint() or ""
    rep = api_core.report(s.id, scope)
    done = (rep.get("範圍") or {}).get("執行項目") or []
    why = []
    if not done:
        return ["尚未執行報表檢查項目"]
    sg = d["signoff"].get(fp) or {}
    left = [n for n in done if not ((sg.get(str(n)) or {}).get("覆核") and not (sg.get(str(n)) or {}).get("失效"))]
    if left:
        why.append(f"{'、'.join(f'第 {n} 項' if n else '其他' for n in left)}尚未完成覆核（或已失效）")
    disp = d["disp"].get(fp) or {}
    high = api_core.high_keys(s.id, done)  # 第十四輪：全部高風險異常（不受明細 500 筆上限影響）
    open_ = [k for k in high if (disp.get(k) or {}).get("狀態", "待查") == "待查"
             or ((disp.get(k) or {}).get("狀態") == "列入追蹤" and not disp[k].get("追蹤覆核"))]
    if open_:
        why.append(f"高風險異常 {len(open_)} 筆仍為待查或列入追蹤未經覆核")
    fp_wait = [k for k in high if (disp.get(k) or {}).get("狀態") == "誤報" and not disp[k].get("誤報覆核")]
    if fp_wait:  # 2026-12-07：未核准的誤報原本視為已有結論，定稿後工作底稿鎖定就再也無法核准
        why.append(f"高風險異常 {len(fp_wait)} 筆標為誤報但尚未經另一位主管核准")
    codes = {c for n in done for c in (api_core.ITEMS_CODES.get(n) or [])}
    tables = {t for c in codes if c in RULES for t in tables_text(c)}
    ctl = d["controls"].get(fp) or {}
    comp = [x for x in s.summary()["完整性"] if (x.get("單據數") is not None or x.get("金額合計") is not None) and x["資料表"] in tables]
    bad = [x["資料表"] for x in comp if not str((ctl.get(x["資料表"]) or {}).get("例外說明") or "").strip()
           and str((ctl.get(x["資料表"]) or {}).get("筆數", "")) != str(x["筆數"])]
    if bad:
        why.append(f"{len(bad)} 張資料表未核對 ERP 控制總數（或不符）且未逐表說明：{'、'.join(bad[:5])}")
    wait = settings_store.pending(settings_store.get())  # 2026-12-07：全部變更都須覆核（原本只看最後一筆）
    if wait:
        why.append(f"稽核設定有 {len(wait)} 筆變更尚未覆核")
    return why


def finalize(user, s, scope, anchor=""):
    if not auth.is_full(user):
        _deny(user, "定稿限具全部權限的帳號")
    fp = s.fingerprint() or ""
    with _lock:
        d = _load()
        if (d["final"].get(fp) or {}).get("定稿"):
            raise ApiError(400, "這組資料已經定稿")
        why = _final_problems(s, scope, d)
        if why:
            auth.audit(user, "拒絕工作底稿變更", "定稿條件未符合：" + "；".join(why))
            raise ApiError(400, "尚未符合定稿條件：" + "；".join(why))
        import settings_store
        # 第十四輪：記錄定稿時的稽核設定；之後修改設定不影響已定稿的這組資料（分析沿用此設定，簽核不因設定變更而失效）
        d["final"][fp] = {"定稿": {**_who(user), "範圍": scope or "全部", "錨點": str(anchor)[:20], "設定": settings_store.get()["設定"]}}
        _save(d)
        record(user, "final", fp, d["final"][fp], "定稿")
    auth.audit(user, "報告定稿", f"範圍 {scope or '全部'}；報告錨點 {anchor or '—'}；工作底稿已鎖定", fp)
    return d["final"][fp]["定稿"]


def unfinalize(user, fp, second=None):
    if not auth.is_full(user):
        _deny(user, "解除定稿限具全部權限的帳號")
    if not final_of(fp):
        raise ApiError(400, "這組資料尚未定稿")
    auth.verify_second(user, second, "解除定稿")  # 第十四輪：須另一位主管確認
    with _lock:
        d = _load()
        if not d["final"].pop(fp, None):
            raise ApiError(400, "這組資料尚未定稿")
        _save(d)
        record(user, "final", fp, {}, "解除定稿")
    auth.audit(user, "解除定稿", "工作底稿解除鎖定，報告回到草稿", fp)
    return {"已解除": True}


def track(user, fp, keys, note, due, second, live):
    """批次列入追蹤並覆核（第十三輪）：須另一位主管確認，覆核人＝第二位主管；已列入追蹤未覆核者一併覆核。"""
    if not auth.is_full(user):
        _deny(user, "批次列入追蹤限具全部權限的帳號")
    note, due = str(note or "").strip(), str(due or "")
    if len(note) < TRACK_MIN:
        raise ApiError(400, f"說明至少 {TRACK_MIN} 個字")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due) or due < date.today().isoformat():
        raise ApiError(400, "請填寫今天以後的預計完成日")
    a = auth.verify_second(user, second, f"列入追蹤 {len(keys)} 筆高風險異常")
    rev = {"帳號": a["id"], "姓名": a["name"], "時間": _now()}
    with _lock:
        d = _load()
        if d["final"].get(fp):
            _deny(user, "這組資料的報告已定稿，工作底稿已鎖定", 409)
        grp = d["disp"].setdefault(fp, {})
        n_new = n_rev = 0
        for k in keys:
            o = grp.get(k) or {}
            if not o and k not in live["異常"].get(_item_of("disp", k), set()):
                continue
            if o.get("狀態", "待查") == "待查":
                grp[k] = {**o, "狀態": "列入追蹤", "追蹤說明": note, "預計完成日": due, "追蹤標記": _who(user), "追蹤覆核": rev,
                          "更新者": user["name"], "更新帳號": user["id"], "更新時間": _now(), "版本": o.get("版本", 0) + 1}
                n_new += 1
            elif o.get("狀態") == "列入追蹤" and not o.get("追蹤覆核"):
                if (o.get("追蹤標記") or {}).get("帳號") == a["id"]:
                    continue  # 覆核人不可為標記人
                grp[k] = {**o, "追蹤覆核": rev, "版本": o.get("版本", 0) + 1}
                n_rev += 1
        bad = _invalidate(d, fp, sorted({_item_of("disp", k) for k in keys} - {None}), "異常處理狀態已變更") if n_new else []
        _save(d)
        record(user, "disp", fp, grp, f"批次列入追蹤 {n_new} 筆、覆核 {n_rev} 筆")
        if bad:
            record(user, "signoff", fp, d["signoff"][fp], f"第 {'、'.join(bad)} 項簽核失效")
    auth.audit(user, "異常處理（伺服器）", f"批次列入追蹤 {n_new} 筆、覆核既有追蹤 {n_rev} 筆，覆核人 {a['id']}；預計完成日 {due}；說明：{note[:200]}", fp)
    return {"資料": grp, "列入": n_new, "覆核": n_rev}


# ---------- 備份加密（第十二輪）：PBKDF2 推導金鑰，SHAKE-256 金鑰流加密、HMAC-SHA256 驗證（只用 Python 標準函式庫） ----------
ENC_MAGIC = b"AICA-ENC1\n"


def _enc_keys(pw, salt):
    k = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, 200_000, dklen=64)
    return k[:32], k[32:]


def _xor(data, key, nonce):
    ks = hashlib.shake_256(b"aica-backup" + key + nonce).digest(len(data))
    return (int.from_bytes(data, "big") ^ int.from_bytes(ks, "big")).to_bytes(len(data), "big") if data else b""


def encrypt(data, pw):
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(16)
    ek, mk = _enc_keys(pw, salt)
    body = ENC_MAGIC + salt + nonce + _xor(data, ek, nonce)
    return body + hmac.new(mk, body, hashlib.sha256).digest()


def decrypt(blob, pw):
    body, tag = blob[:-32], blob[-32:]
    n = len(ENC_MAGIC)
    salt, nonce = body[n:n + 16], body[n + 16:n + 32]
    ek, mk = _enc_keys(pw, salt)
    if not hmac.compare_digest(tag, hmac.new(mk, body, hashlib.sha256).digest()):
        raise ApiError(400, "備份密碼錯誤，或備份檔已被修改")
    return _xor(body[n + 32:], ek, nonce)


# ---------- 備份 ----------
def backup(user, pw=None):
    """把帳號、稽核軌跡、工作底稿、稽核設定、佐證檔與留存的原始檔、報告打包成 zip，以 pw 加密；回傳 (檔名, 內容)。
    pw 為 None 時（還原前自動另存）不加密，只存在伺服器資料夾。"""
    if pw is not None:
        bad = auth.password_problem(pw)
        if bad:
            raise ApiError(400, f"備份密碼：{bad}")
    base = auth.data_dir()
    buf = io.BytesIO()
    files = [(base / n, n) for n in ("accounts.json", "audit-log.jsonl", "workpapers.json", "settings.json") if (base / n).exists()]
    files += [(p, f"evidence/{p.name}") for p in sorted(_evidence_dir().glob("*"))]
    files += [(p, f"{d}/{p.name}") for d in ("sources", "reports") for p in sorted(_keep_dir(d).glob("*"))]
    files += [(base / "retained.json", "retained.json")] if (base / "retained.json").exists() else []
    manifest = {}
    with _lock, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p, arc in files:
            data = p.read_bytes()
            z.writestr(arc, data)
            manifest[arc] = hashlib.sha256(data).hexdigest()
        key = _ret_key()  # 留存檔的金鑰（備份本身已加密）
        z.writestr("retention.key", key)
        manifest["retention.key"] = hashlib.sha256(key).hexdigest()
        z.writestr("manifest.json", json.dumps({"產生時間": _now(), "產生人": user["id"], "檔案": manifest}, ensure_ascii=False, indent=1))
    log = auth.read_log()
    if pw is None:
        return f"稽核系統備份_{datetime.now():%Y%m%d_%H%M%S}.zip", buf.getvalue()
    auth.audit(user, "下載備份", f"{len(manifest)} 個檔案（已加密）；稽核軌跡 {len(log)} 筆，最後雜湊 {(log[-1].get('雜湊', '') if log else '')[:16]}")
    return f"稽核系統備份_{datetime.now():%Y%m%d_%H%M}.aica", encrypt(buf.getvalue(), pw)


def restore(user, data, pw="", second=None):
    """從備份 zip 還原帳號、工作底稿、稽核設定與佐證檔。

    1. 核對 manifest.json 中每個檔案的 SHA-256，任何一個不符或缺少就拒絕。
    2. 驗證備份中的稽核軌跡雜湊鏈。
    3. 先把目前資料另存為「還原前」備份（data_dir/還原前備份/）。
    4. 覆寫帳號、工作底稿、設定與佐證檔；稽核軌跡**不覆蓋**，只附加「從備份還原」與各組的異動雜湊。"""
    if not auth.is_full(user):
        raise ApiError(403, "還原只限具全部權限的帳號")
    auth.verify_second(user, second, "從備份還原")  # 第十二輪：還原會覆寫帳號與工作底稿，須另一位主管確認
    if data.startswith(ENC_MAGIC):
        data = decrypt(data, pw)
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        man = json.loads(z.read("manifest.json"))["檔案"]
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise ApiError(400, "不是本系統的備份檔（缺少 manifest.json）")
    names = set(z.namelist()) - {"manifest.json"}
    bad = [n for n in man if n not in names or hashlib.sha256(z.read(n)).hexdigest() != man[n]]
    extra = sorted(names - set(man))
    if bad or extra:
        auth.audit(user, "拒絕還原", f"指紋不符或缺少：{'、'.join(bad[:5])}；清單外檔案：{'、'.join(extra[:5])}")
        raise ApiError(400, f"備份檔不完整或被修改：{'、'.join((bad + extra)[:5])}")
    if "audit-log.jsonl" in man:
        entries = [json.loads(x) for x in z.read("audit-log.jsonl").decode("utf-8").splitlines() if x.strip()]
        v = auth.verify_log(entries)
        if not v["通過"]:
            raise ApiError(400, f"備份中的稽核軌跡第 {v['不一致']} 筆起雜湊不符，拒絕還原")
    base = auth.data_dir()
    keep = base / "還原前備份"
    keep.mkdir(exist_ok=True)
    if auth.password_problem(pw or ""):
        raise ApiError(400, "請輸入備份密碼（還原前的快照會以同一組密碼加密保存）")
    name, snap = backup(user)
    name = name.replace(".zip", ".aica")
    (keep / name).write_bytes(encrypt(snap, pw))  # 第十三輪：還原前快照也加密
    with _lock:
        for n in ("accounts.json", "workpapers.json", "settings.json", "retained.json"):
            if n in man:
                (base / n).write_bytes(z.read(n))
        if "retention.key" in man:  # 以這台電腦的 DPAPI 重新保護
            _write_key(z.read("retention.key"))
            _RET_KEY.clear()
        for n in man:
            if n.startswith("evidence/") and "/" not in n[9:] and ".." not in n:
                (_evidence_dir() / n[9:]).write_bytes(z.read(n))
            for d in ("sources", "reports"):
                if n.startswith(d + "/") and "/" not in n[len(d) + 1:] and ".." not in n:
                    (_keep_dir(d) / n[len(d) + 1:]).write_bytes(z.read(n))
    auth.audit(user, "從備份還原", f"{len(man)} 個檔案（指紋全部相符）；還原前資料另存 {name}")
    d = _load()
    for k in KINDS:
        for fp, obj in d[k].items():
            record(user, k, fp, obj, "從備份還原")
    import settings_store
    record(user, "settings", "", settings_store.get(), "從備份還原", "設定異動")
    auth.drop_missing_tokens()
    return {"還原檔案": len(man), "還原前備份": name}
