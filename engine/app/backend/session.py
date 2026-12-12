"""一次分析的工作階段：上傳的報表、法規、辨識結果與各項檢測結果。

展示版只存在記憶體，重新啟動伺服器即清空；閒置超過 3 小時或超過同時保留上限時，最久未使用的會被清除。
"""
import hashlib
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field

import pandas as pd

from completeness import check as completeness
from pii import mask
from guardian.meta import REQUIRED
from guardian.rules import Detector
from ingest.reader import normalize_dates, read_table
from ingest.recognize import recognize
from items import coverage
from regulation.analyze import analyze
from regulation.convert import to_text
from regulation.params import sim_current
from regulation.parse import parse_rule
from settings import DEFAULTS, merge

ANSWER_COLS = {"案件編號", "異常代碼", "主要單號"}
MODES = {1: "內控法規設計分析", 2: "內部報表風險分析", 3: "法規＋報表綜合分析"}


@dataclass
class Session:
    mode: int
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    files: list = field(default_factory=list)  # 每個上傳報表的辨識資訊
    tables: dict = field(default_factory=dict)  # 標準表名稱 → DataFrame
    answer: pd.DataFrame | None = None
    regulations: list = field(default_factory=list)  # parse_rule 的結果
    results: dict = field(default_factory=dict)  # 項次 → 儀表板資料
    reg_result: dict | None = None  # 法規分析結果快取
    settings: dict = field(default_factory=dict)  # 稽核設定（已與預設值合併）
    shared: set = field(default_factory=set)  # 分享給哪些帳號檢視（第十三輪：其他帳號須由建立人或主管分享才能讀取）
    owner: str = ""  # 建立這次分析的帳號（本機完整版；2026-11-26 第十二輪：只有建立人與稽核主管可以變更）
    item_dfs: dict = field(default_factory=dict)  # 項次 → 該項執行時的全部異常（第 12 項與報告彙整用）
    finding_keys: dict = field(default_factory=dict)  # 項次 → {「代碼|主要單號」}（工作底稿只接受實際偵測到的異常）
    _detector: Detector | None = None

    # ---------- 報表 ----------
    def add_report(self, data: bytes, filename: str):
        sha = hashlib.sha256(data).hexdigest()  # 稽核軌跡：記錄所分析檔案的內容指紋
        try:
            df, meta = read_table(data, filename)
        except Exception as e:  # 單一檔案失敗不影響其他檔案
            info = {"檔名": filename, "狀態": "讀取失敗", "訊息": str(e), "SHA256": sha}
            self.files.append(info)
            return info
        if ANSWER_COLS <= set(df.columns):
            self.answer = df
            info = {"檔名": filename, "狀態": "標註答案", "報表": "異常標註答案", "資料筆數": len(df),
                    "訊息": "標註答案檔，不參與檢測", "SHA256": sha}
            self.files.append(info)
            return info
        r = recognize(df.columns, filename)
        use = r["報表"] if r["報表"] in REQUIRED else (r["可作為"][0] if r["可作為"] else None)
        if use:
            normalize_dates(df)  # 日期欄統一為 YYYY/MM/DD（2026-12-07）
            self.tables[use] = df
            status, msg = "可使用", f"作為「{use}」"
        elif r["報表"]:
            status, msg = "已辨識", "欄位不足以作為檢測資料表" + (
                "；" + "；".join(f"作為「{t}」缺 {'、'.join(m)}" for t, m in r["部分符合"].items()) if r["部分符合"] else "")
        else:
            status, msg = "無法辨識", "欄位與已知的鼎新報表都不相符"
        info = {"檔名": filename, "狀態": status, "報表": r["報表"], "來源": r["來源"], "模組": r["模組"],
                "相似度": r["相似度"], "作為": use, "資料筆數": meta["資料筆數"], "略過彙總列": meta["略過彙總列"],
                "訊息": msg, "SHA256": sha}
        self.files = [f for f in self.files if f.get("作為") != use or not use]  # 同一標準表以最後上傳者為準
        self.files.append(info)
        self._detector, self.results, self.reg_result = None, {}, None
        self.item_dfs, self.finding_keys = {}, {}
        return info

    def add_regulation(self, data: bytes, filename: str):
        try:
            text = to_text(data, filename)
        except Exception as e:  # 單一檔案失敗不影響其他檔案
            return {"檔名": filename, "狀態": "讀取失敗", "訊息": str(e)}
        # 空白檔或編碼無法辨識（解碼後滿是「�」）不當成已解析的法規（2026-12-07）
        if not text.strip():
            return {"檔名": filename, "狀態": "讀取失敗", "訊息": "檔案沒有文字內容"}
        if text.count("�") > max(5, len(text) * 0.02):
            return {"檔名": filename, "狀態": "讀取失敗", "訊息": "無法辨識檔案的文字編碼（支援 UTF-8 與 Big5）"}
        rule = parse_rule(text, filename)
        rule["SHA256"] = hashlib.sha256(data).hexdigest()
        self.regulations = [x for x in self.regulations if x["檔名"] != rule["檔名"]] + [rule]
        self.reg_result = None
        self.results.pop(11, None)  # 第十一輪：第 11 項的「目前制度」取自法規，法規變動後須重算
        return {"檔名": filename, "狀態": "已解析", "作業": rule["作業"], "控制點數": len(rule["控制點"])}

    def clear_regulations(self):
        self.regulations, self.reg_result = [], None
        self.results.pop(11, None)

    def analyze_regulations(self):
        """法規設計分析；模式 3 另與報表偵測結果交叉比對。結果快取到法規或報表變動為止。"""
        if self.reg_result is None:
            findings = skipped = None
            if self.mode == 3 and self.tables:
                findings = self.detector.run()
                skipped = dict(self.detector.skipped)
            self.reg_result = analyze(self.regulations, findings, skipped, self.cfg)
        return self.reg_result

    def set_settings(self, user):
        """更新稽核設定；結果全部重算。回傳格式不符而沿用預設值的警告。"""
        cfg, warn = merge(user)
        if cfg != self.cfg:
            self.settings = cfg
            self._detector, self.results, self.reg_result = None, {}, None
            self.item_dfs, self.finding_keys = {}, {}
        return warn

    # ---------- 單據查詢（異常詳情：列出與主要單號、相關單號有關的原始資料列，2026-11-19） ----------
    DOC_COL = re.compile(r"單號|編號|代號|號碼|使用者帳號|^品號$")
    DOC_LIMIT = 20

    def _doc_index(self):
        """值 → [(資料表, 欄位, 列號)]；只索引單號、編號、代號類欄位。上傳或刪除資料時重建。"""
        key = tuple(sorted((k, len(v)) for k, v in self.tables.items()))
        if getattr(self, "_docidx_key", None) == key:
            return self._docidx
        idx = {}
        for name, df in self.tables.items():
            for col in df.columns:
                if not self.DOC_COL.search(str(col)):
                    continue
                for i, v in enumerate(df[col].tolist()):
                    s = str(v).strip() if v is not None else ""
                    if s and s.lower() != "nan":
                        idx.setdefault(s, []).append((name, col, i))
        self._docidx, self._docidx_key = idx, key
        return idx

    def find_docs(self, nos):
        """nos：單號清單（最多 8 個）。回傳每個單號在各資料表中的資料列（每表最多 20 列，個資已遮蔽）。"""
        idx = self._doc_index()
        out = []
        for no in [str(x).strip() for x in nos if str(x).strip()][:8]:
            hits = {}
            for name, col, i in idx.get(no, []):
                h = hits.setdefault(name, {"欄位": set(), "列": []})
                h["欄位"].add(col)
                if i not in h["列"]:
                    h["列"].append(i)
            tables = []
            for name, h in hits.items():
                df = self.tables[name]
                rows = df.iloc[h["列"][:self.DOC_LIMIT]]
                cols = [c for c in df.columns if not str(c).startswith("_")]
                tables.append({"資料表": name, "符合欄位": sorted(h["欄位"]), "總筆數": len(h["列"]), "欄位": cols,
                               "列": [[mask(_cell(v)) for v in r] for r in rows[cols].itertuples(index=False)]})
            # 單號本身所在的表排最前面（例如採購單號先列採購單），其次筆數少的表
            tables.sort(key=lambda x: (OWN_KEY.get(x["資料表"]) not in x["符合欄位"], x["總筆數"], x["資料表"]))
            out.append({"單號": no, "表": tables})
        return out

    def fingerprint(self):
        """全部上傳檔案的合併指紋：同一組檔案不論上傳順序都相同，用來對應異常處理狀態與稽核軌跡。"""
        hs = sorted([f.get("SHA256", "") for f in self.files] + [r.get("SHA256", "") for r in self.regulations])
        return hashlib.sha256("|".join(hs).encode()).hexdigest()[:16] if hs else None

    @property
    def cfg(self):
        return self.settings or merge()[0]

    def sim_current(self):
        """第 11 項模擬的「目前制度」與來源：稽核設定有調整者優先，其次為法規中擷取到的門檻，其餘用系統預設。"""
        cur = sim_current(self.analyze_regulations()["參數"]) if self.regulations else {}
        src = {k: "公司法規" for k in cur}
        cfg = self.cfg
        for k, sk in (("核決上限", "核決上限"), ("比價門檻", "比價門檻"), ("單價容忍度", "單價說明門檻")):
            if cfg[sk] != DEFAULTS[sk]:
                cur[k], src[k] = cfg[sk], "稽核設定"
        return cur, src, cfg["拆單下緣比例"]  # 第十輪：模擬的拆單誘因區與 R06a 用同一個比例

    # ---------- 檢測 ----------
    @property
    def detector(self):
        if self._detector is None:
            self._detector = Detector(self.tables, settings=self.cfg)
        return self._detector

    def coverage(self):
        return coverage(set(self.tables))

    def summary(self):
        return {"id": self.id, "模式": self.mode, "模式名稱": MODES[self.mode], "檔案": self.files,
                "標準表": sorted(self.tables), "有標註答案": self.answer is not None,
                "法規": [{"檔名": r["檔名"], "作業": r["作業"], "控制點數": len(r["控制點"]), "SHA256": r.get("SHA256")}
                       for r in self.regulations],
                "資料指紋": self.fingerprint(), "完整性": completeness(self.tables) if self.tables else [],
                "涵蓋": self.coverage(), "已執行": sorted(self.results), "自訂設定": self.cfg != DEFAULTS,
                "建立人": self.owner, "共享": sorted(self.shared)}


# 各資料表本身的單號欄（異常詳情排序用）
OWN_KEY = {"採購單": "採購單號", "請購單": "請購單號", "進貨驗收單": "驗收/退貨單號", "應付憑單": "憑單單號", "付款單": "付款單號",
           "供應廠商資料": "廠商代號", "員工資料": "員工代號", "品號資料": "品號", "詢價報價紀錄": "詢價單號", "退貨單": "退貨單號",
           "零用金明細": "零用金單號", "採購合約": "合約編號", "ERP使用者帳號權限": "使用者帳號", "採購變更單": "採購單號"}


def _cell(v):
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y/%m/%d")
    s = str(v)
    return "" if s.lower() in ("nan", "nat", "none") else s


SESSIONS: "OrderedDict[str, Session]" = OrderedDict()  # 依最近使用排序
LAST_USED: dict[str, float] = {}
# 公開網站的記憶體保護：最多同時保留的工作階段數，以及閒置多久清除
MAX_SESSIONS = 60
IDLE_SECONDS = 3 * 3600


def _evict():
    now = time.time()
    for sid in [k for k, t in LAST_USED.items() if now - t > IDLE_SECONDS]:
        SESSIONS.pop(sid, None)
        LAST_USED.pop(sid, None)
    while len(SESSIONS) > MAX_SESSIONS:
        sid, _ = SESSIONS.popitem(last=False)
        LAST_USED.pop(sid, None)


def new_session(mode: int) -> Session:
    s = Session(mode)
    SESSIONS[s.id] = s
    LAST_USED[s.id] = time.time()
    _evict()
    return s


def drop_session(sid: str):
    SESSIONS.pop(sid, None)
    LAST_USED.pop(sid, None)


def get_session(sid: str):
    s = SESSIONS.get(sid)
    if s:
        SESSIONS.move_to_end(sid)
        LAST_USED[sid] = time.time()
    _evict()
    return SESSIONS.get(sid)
