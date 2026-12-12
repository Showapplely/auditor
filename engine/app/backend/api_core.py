"""API 的共用邏輯：伺服器版（main.py，FastAPI）與瀏覽器版（browser_api.py，Pyodide）都呼叫這裡，行為一致。

錯誤一律拋出 ApiError(狀態碼, 中文說明)，由兩個外層各自轉成 HTTP 錯誤或 JSON。
"""
import re
from datetime import datetime
from pathlib import Path

from dashboard import run_item
from er import model as er_model
from guardian.meta import GRADE_NOTE, RULES, tables_text
from items import ITEMS, OTHER_CODES

ITEMS_CODES = {it["no"]: it["codes"] for it in ITEMS} | {0: OTHER_CODES}
from report.build import build_report
from report.word import to_docx
from session import MODES, SESSIONS, drop_session, get_session, new_session
from settings import CERTS, DEFAULTS, EMPLOYEE_FIELDS, ESG_OVERRIDE_FIELDS, CONFLICT_CHOICES, RATIONALE
from simulate import simulate

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = {"A_15筆": "小型範例（15 張採購單，適合講解）", "B_5000筆": "完整範例（5,000 張採購單，含 38 種異常）"}
SAMPLE_REG_DIR = ROOT / "內控規則"
SAMPLE_REGS = {"買賣業_缺失示範": "缺失示範版（刻意刪除控制點、改寫模糊門檻）", "買賣業": "完整版（19 項作業）"}

MAX_UPLOAD = 20 * 2**20  # 單檔上限 20 MB
MAX_FILES = 60           # 一次上傳的檔案數上限


class ApiError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def session_of(sid):
    s = get_session(sid)
    if not s:
        raise ApiError(404, "工作階段不存在或已過期，請重新開始")
    return s


def _calendar_text():
    from guardian.calendar_tw import calendar, coverage
    years, _ = coverage()
    if not years:
        return "未載入辦公日曆，只依週六、週日判斷"
    return f"已載入 {years[0]}–{years[-1]} 年，{calendar().get('取得日期', '')} 取自政府資料開放平臺"


def meta():
    return {"模式": MODES, "範例資料": SAMPLES, "範例法規": SAMPLE_REGS,
            "檢查項目": [{k: v for k, v in it.items() if k in ("no", "name", "desc", "codes", "depends")} for it in ITEMS],
            "其他規則": OTHER_CODES,
            "辦公日曆": _calendar_text(),
            # 規則說明（控制台與儀表板的細項用，2026-11-19）
            "規則": {c: {"名稱": m["name"], "風險等級": m["level"], "分級": GRADE_NOTE.get(c, ""), "條次": m["clause"], "資料表": tables_text(c), "建議": m["advice"],
                       "原因": m.get("cause", ""), "影響": m.get("effect", ""), "權責單位": m.get("unit", ""), "白話": m.get("plain", "")} for c, m in RULES.items()},
            "稽核設定": {"預設": DEFAULTS, "依據": {k: {"類型": t, "說明": s} for k, (t, s) in RATIONALE.items()}, "員工比對欄位": EMPLOYEE_FIELDS, "認證": CERTS, "ESG覆寫欄位": ESG_OVERRIDE_FIELDS,
                     "權限衝突選項": CONFLICT_CHOICES}}


def er(sid):
    """資料表關聯圖（ER 模型）與參照完整性檢查。"""
    s = session_of(sid)
    if not s.tables:
        raise ApiError(400, "尚未上傳報表")
    return er_model(s.tables)


def docs(sid, nos):
    """異常詳情的原始單據：nos 為逗號分隔或清單的單號。"""
    s = session_of(sid)
    if isinstance(nos, str):
        nos = [x for x in re.split(r"[,;，；]", nos) if x.strip()]
    if not s.tables:
        raise ApiError(400, "尚未上傳報表")
    return {"單據": s.find_docs(nos or [])}


def delete(sid):
    """刪除工作階段（上傳的報表、法規與分析結果）；稽核軌跡與工作底稿不受影響。"""
    s = session_of(sid)
    out = {"已刪除": True, "報表檔數": len(s.files), "法規檔數": len(s.regulations), "資料指紋": s.fingerprint()}
    drop_session(sid)
    return out


def create(mode, owner="", settings=None):
    """owner：建立人（本機完整版）；settings：要套用的稽核設定（本機完整版為伺服器上的共用設定）。"""
    if mode not in MODES:
        raise ApiError(400, "模式只能是 1、2、3")
    s = new_session(mode)
    s.owner = owner or ""
    if settings:
        s.set_settings(settings)
    return s.summary()


def owner_of(sid):
    s = get_session(sid)
    return s.owner if s else ""


def can_read(sid, uid):
    """讀取工作階段（第十三輪）：建立人、分享對象；沒有建立人的（網頁版、舊工作階段）不限。具全部權限者由呼叫端另行放行。"""
    s = get_session(sid)
    return not s or not s.owner or uid == s.owner or uid in s.shared


def share(sid, ids):
    s = session_of(sid)
    s.shared = {str(x).strip() for x in ids or [] if str(x).strip() and str(x).strip() != s.owner}
    return s.summary()


PERSON_COL = re.compile(r"姓名|人員|經辦|核准人|請購人|採購人|驗收人|申請人|負責人|聯絡人|建立者|修改者|使用者名稱")


def employee_names(sid):
    """這次上傳的員工資料中的姓名（遮蔽用，第十四輪）。"""
    s = get_session(sid)
    df = (s.tables.get("員工資料") if s else None)
    if df is None or "姓名" not in df:
        return set()
    return {str(x).strip() for x in df["姓名"] if len(str(x).strip()) >= 2}


def high_keys(sid, nos):
    """這些項目中全部的高風險異常（未達重大性者不計；第十四輪：不受明細 500 筆上限影響）。"""
    from dashboard import material_mask
    s = session_of(sid)
    out = set()
    for n in nos:
        df = s.item_dfs.get(n)
        if df is None or not len(df):
            continue
        df = df[~material_mask(df, s.cfg["重大性門檻"])]
        out |= {f"{c}|{m}" for c, m, lv in zip(df["異常代碼"], df["主要單號"], df["風險等級"]) if lv == "高"}
    return out


def mask_docs(sid, r):
    """原始單據的遮蔽（第十四輪）：人員類欄位整欄遮蔽，其餘欄位中出現的員工姓名也遮蔽。"""
    names = sorted(employee_names(sid), key=len, reverse=True)
    pat = re.compile("|".join(map(re.escape, names))) if names else None
    out = []
    for d in r["單據"]:
        tabs = []
        for t in d["表"]:
            hide = [bool(PERSON_COL.search(str(c))) for c in t["欄位"]]
            rows = [["（已遮蔽）" if h and v else (pat.sub("（已遮蔽）", v) if pat and isinstance(v, str) else v) for v, h in zip(row, hide)]
                    for row in t["列"]]
            tabs.append({**t, "列": rows})
        out.append({**d, "表": tabs})
    return {"單據": out}


def mask_people(obj, extra=()):
    """受查單位看到的結果遮蔽人員姓名（第十三輪）：「相關人員」等欄位與說明文字中出現的姓名一律改為「（已遮蔽）」。"""
    names = set()

    def collect(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("相關人員", "人員", "姓名", "採購人員", "經辦人") and isinstance(v, str):
                    names.update(x.strip() for x in re.split(r"[;；、,，]", v) if len(x.strip()) >= 2)
                else:
                    collect(v)
        elif isinstance(o, list):
            for v in o:
                collect(v)
    collect(obj)
    names |= set(extra)  # 第十四輪：另加員工資料中的全部姓名（說明文字中的核准人等）
    pat = re.compile("|".join(sorted(map(re.escape, names), key=len, reverse=True))) if names else None

    def walk(o):
        if isinstance(o, dict):
            return {k: ([] if k == "高風險人員" else "（已遮蔽）" if k in ("相關人員", "人員", "姓名", "採購人員", "經辦人") and v else walk(v))
                    for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        if isinstance(o, str) and pat:
            return pat.sub("（已遮蔽）", o)
        return o
    return walk(obj)


def live_shas():
    """記憶體中各工作階段使用中的檔案指紋（刪除留存檔時保留仍在使用者）。"""
    return {f.get("SHA256") for s in list(SESSIONS.values()) for f in [*s.files, *s.regulations]}


def live_findings(fp):
    """記憶體中、資料指紋為 fp 的工作階段：{"執行": 已執行的項次, "異常": {項次: {「代碼|主要單號」}}}。
    工作底稿只接受實際執行過的項目與實際偵測到的異常（2026-11-26 第十二輪）。"""
    done, keys = set(), {}
    for s in list(SESSIONS.values()):
        if fp and s.fingerprint() == fp:
            done |= set(s.results)
            for no, ks in s.finding_keys.items():
                keys.setdefault(no, set()).update(ks)
    return {"執行": done, "異常": keys}


def visible_doc_numbers(sid, nos):
    """nos 這些項目的結果中，異常明細出現的主要單號與相關單號（一般職位查詢原始單據的範圍）。"""
    s = session_of(sid)
    out = set()
    for no in nos:
        for x in (s.results.get(no) or {}).get("明細", []):
            for v in (x.get("主要單號"), x.get("相關單號")):
                out.update(y.strip() for y in re.split(r"[,;，；、\s]+", str(v or "")) if y.strip())
    return out


def _too_big(name):
    return {"檔名": name, "狀態": "讀取失敗", "訊息": f"檔案超過 {MAX_UPLOAD // 2**20} MB 上限"}


def upload_reports(sid, files):
    """files：[(檔名, bytes 或 None)]；None 表示超過大小上限。"""
    s = session_of(sid)
    if len(files) > MAX_FILES:
        raise ApiError(400, f"一次最多上傳 {MAX_FILES} 個檔案")
    for name, data in files:
        if data is None or len(data) > MAX_UPLOAD:
            s.files.append(_too_big(name))
        else:
            s.add_report(data, name)
    return s.summary()


def upload_regulations(sid, files):
    s = session_of(sid)
    if len(files) > MAX_FILES:
        raise ApiError(400, f"一次最多上傳 {MAX_FILES} 個檔案")
    infos = [_too_big(name) if data is None or len(data) > MAX_UPLOAD else s.add_regulation(data, name)
             for name, data in files]
    return {**s.summary(), "本次法規": infos}


def load_sample(sid, name="B_5000筆", reg="買賣業_缺失示範"):
    s = session_of(sid)
    if s.mode in (2, 3):
        if name not in SAMPLES:
            raise ApiError(400, "沒有這組範例資料")
        for p in sorted((ROOT / "測試資料" / name).glob("*.csv")):
            s.add_report(p.read_bytes(), p.name)
    if s.mode in (1, 3):
        if reg not in SAMPLE_REGS:
            raise ApiError(400, "沒有這組範例法規")
        s.clear_regulations()  # 切換範例法規時不與前一組混在一起
        for p in sorted((SAMPLE_REG_DIR / reg).glob("*.md")):
            if p.name != "README.md":
                s.add_regulation(p.read_bytes(), p.name)
    return s.summary()


def run(sid, no):
    s = session_of(sid)
    if s.mode == 1:
        raise ApiError(400, "模式 1 只分析法規，不執行報表檢測")
    if no not in range(0, 14):
        raise ApiError(404, "沒有這個項目")
    r = run_item(s, no)
    return {k: v for k, v in r.items() if k != "_codes"}


def run_simulation(sid, params):
    s = session_of(sid)
    if "採購單" not in s.tables:
        raise ApiError(400, "模擬需要採購單資料")
    return simulate(s.tables, params or {}, *s.sim_current())


def _options(s):
    """設定頁需要的選項：品號分類、ESG 供應商（含上傳資料的原始值）。"""
    t = s.tables
    cats = (t["品號資料"]["分類名稱"].value_counts().sort_index().items() if "品號資料" in t
            and "分類名稱" in t["品號資料"] else [])
    esg = []
    if "供應商ESG評估" in t:
        for _, r in t["供應商ESG評估"].iterrows():
            esg.append({"廠商代號": r["廠商代號"], "廠商名稱": r.get("廠商簡稱", r["廠商代號"]),
                        "分類": r.get("廠商分類名稱", ""), **{k: r.get(k, "") for k in ESG_OVERRIDE_FIELDS}})
    return {"品號分類": [{"名稱": k, "品號數": int(v)} for k, v in cats if k],
            "ESG供應商": esg, "ESG供應商分類": sorted({x["分類"] for x in esg if x["分類"]}),
            "員工比對欄位": EMPLOYEE_FIELDS, "認證": CERTS, "ESG覆寫欄位": ESG_OVERRIDE_FIELDS}


def get_settings(sid):
    s = session_of(sid)
    return {"設定": s.cfg, "預設": DEFAULTS, "是否預設": s.cfg == DEFAULTS, "選項": _options(s)}


def put_settings(sid, body):
    s = session_of(sid)
    if body is not None and not isinstance(body, dict):
        raise ApiError(400, "設定格式錯誤")
    warn = s.set_settings(body or {})
    return {**get_settings(sid), "警告": warn}


def regulation_analysis(sid):
    s = session_of(sid)
    if s.mode == 2:
        raise ApiError(400, "模式 2 只分析報表，不分析法規")
    if not s.regulations:
        raise ApiError(400, "尚未上傳內控法規")
    return s.analyze_regulations()


def _with_data(sid):
    s = session_of(sid)
    if not s.tables and not s.regulations:
        raise ApiError(400, "尚未上傳資料，無法產生報告")
    return s


def _items(v):
    """報告範圍的項次：「3,5」或清單；空值＝不限制。"""
    if v is None or v == "":
        return None
    xs = v.split(",") if isinstance(v, str) else v
    return [int(x) for x in xs if str(x).strip().lstrip("-").isdigit()]


def report(sid, items=None):
    return build_report(_with_data(sid), _items(items))


def report_docx(sid, owners=None, items=None, post=None):
    """回傳 (檔名, Word 檔內容)。owners：{「異常代碼|主要單號」: 負責人}；items：報告範圍的項次；post：產生 Word 前處理報告內容（例如遮蔽姓名）。"""
    s = _with_data(sid)
    rep = build_report(s, _items(items))
    return f"內控建議報告_模式{s.mode}_{datetime.now():%Y%m%d}.docx", to_docx(post(rep) if post else rep, owners)


def results(sid):
    return session_of(sid).results


def regulations(sid):
    return session_of(sid).regulations


# 瀏覽器版用的路由表：(方法, 路徑樣式, 處理函式)；路徑參數與查詢字串交給處理函式
ROUTES = [
    ("GET", r"/api/meta", lambda m, q, b: meta()),
    ("POST", r"/api/sessions", lambda m, q, b: create(int(q.get("mode", 0)))),
    ("GET", r"/api/sessions/(?P<sid>[^/]+)", lambda m, q, b: session_of(m["sid"]).summary()),
    ("DELETE", r"/api/sessions/(?P<sid>[^/]+)", lambda m, q, b: delete(m["sid"])),
    ("GET", r"/api/sessions/(?P<sid>[^/]+)/docs", lambda m, q, b: docs(m["sid"], q.get("no", ""))),
    ("GET", r"/api/sessions/(?P<sid>[^/]+)/er", lambda m, q, b: er(m["sid"])),
    ("POST", r"/api/sessions/(?P<sid>[^/]+)/sample",
     lambda m, q, b: load_sample(m["sid"], q.get("name", "B_5000筆"), q.get("reg", "買賣業_缺失示範"))),
    ("POST", r"/api/sessions/(?P<sid>[^/]+)/items/(?P<no>\d+)", lambda m, q, b: run(m["sid"], int(m["no"]))),
    ("POST", r"/api/sessions/(?P<sid>[^/]+)/simulate", lambda m, q, b: run_simulation(m["sid"], b)),
    ("GET", r"/api/sessions/(?P<sid>[^/]+)/settings", lambda m, q, b: get_settings(m["sid"])),
    ("POST", r"/api/sessions/(?P<sid>[^/]+)/settings", lambda m, q, b: put_settings(m["sid"], b)),
    ("POST", r"/api/sessions/(?P<sid>[^/]+)/regulation-analysis", lambda m, q, b: regulation_analysis(m["sid"])),
    ("GET", r"/api/sessions/(?P<sid>[^/]+)/report", lambda m, q, b: report(m["sid"], (q or {}).get("items"))),
    ("GET", r"/api/sessions/(?P<sid>[^/]+)/results", lambda m, q, b: results(m["sid"])),
    ("GET", r"/api/sessions/(?P<sid>[^/]+)/regulations", lambda m, q, b: regulations(m["sid"])),
]


def dispatch(method, path, query=None, body=None):
    for meth, pat, fn in ROUTES:
        m = re.fullmatch(pat, path)
        if m and meth == method:
            return fn(m.groupdict(), query or {}, body)
    raise ApiError(404, "沒有這項功能")
