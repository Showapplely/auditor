"""規則偵測引擎：依《買賣業內控規則》各項「（三）控制重點與資料檢核」逐條檢核交易資料。"""
import math
import re
from collections import defaultdict
from datetime import datetime, timedelta
from functools import lru_cache

import pandas as pd

from settings import category_value, merge

from .calendar_tw import day_type, in_coverage, is_workday
from .meta import LEVEL_WEIGHT, RULES, missing_tables


@lru_cache(maxsize=None)
def W(n):
    """門檻金額：1 萬元以上以萬元表示，否則以元表示。"""
    return f"{n / 1e4:g} 萬元" if n >= 1e4 else f"{n:,.0f} 元"


def ubn_valid(s):
    """營利事業統一編號檢查碼：權數 1,2,1,2,1,2,4,1，各乘積的十位數與個位數相加後總和可被 5 整除；
    第 7 碼為 7 時，乘積 28 可視為 10 或 1，其中一種成立即可。
    （2023 年起由「被 10 整除」放寬為「被 5 整除」，舊編號仍符合新規則。依第二手資料整理，財政部公告原文 [UNVERIFIED]）"""
    s = str(s).strip()
    if not re.fullmatch(r"\d{8}", s):
        return False
    total = sum(sum(divmod(int(d) * w, 10)) for d, w in zip(s, (1, 2, 1, 2, 1, 2, 4, 1)))
    return total % 5 == 0 or (s[6] == "7" and (total + 1) % 5 == 0)


def D(s):
    """日期字串轉 datetime；空白或無法辨識的日期回傳 None（該筆略過日期相關判斷，不讓整批檢查中斷；2026-12-07）"""
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y/%m/%d")
    except (ValueError, TypeError):
        return None


def N(s):
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0


def fmt(d):
    return d.strftime("%Y/%m/%d") if d else ""


def _records(df):
    """比 DataFrame.to_dict("records") 快得多（逐欄 tolist 後組合，避開 Arrow 字串逐格轉換）。"""
    cols = list(df.columns)
    return [dict(zip(cols, row)) for row in zip(*(df[c].tolist() for c in cols))]


@lru_cache(maxsize=None)
def last_bdays(d, n=2, off=(), on=()):
    """該月最後 n 個營業日（依辦公日曆與公司另訂休假日／上班日，見 calendar_tw.py）。"""
    x = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    out = []
    while len(out) < n:
        if is_workday(x, off, on):
            out.append(x)
        x -= timedelta(days=1)
    return out


class Detector:
    def __init__(self, tables, cutoff=None, settings=None):
        """settings：稽核設定（見 settings.py），未提供者用預設值。"""
        self.cfg = merge(settings)[0]
        self.T = {k: _records(v) for k, v in tables.items()}
        self.findings, self.skipped = [], {}
        self._index()
        self.cutoff = cutoff or self._default_cutoff()

    def has(self, *names):
        return all(n in self.T for n in names)

    def _default_cutoff(self):
        """資料截止日預設為最後一張採購單日期。"""
        dates = [D(p["採購日期"]) for p in self.T.get("採購單", []) if p["採購日期"]]
        return max(dates) if dates else datetime.today()

    def _index(self):
        T = self.T
        self.lim = {e["姓名"]: N(e["核決權限金額"]) for e in T.get("員工資料", [])}
        self.title = {e["姓名"]: e["職稱"] for e in T.get("員工資料", [])}
        # 採購課長的權限以稽核設定的「核決上限」（公司核決權限表）為準，不用員工資料各自登錄的金額（2026-12-05）：
        # 原本設定只影響拆單，改了上限越權筆數不變，主圖說明卻寫「課長只能核准○元以下」。其他職稱仍用員工資料
        for name, ttl in self.title.items():
            if ttl == "採購課長":
                self.lim[name] = self.cfg["核決上限"]
        self.gm = {e["姓名"] for e in T.get("員工資料", []) if e["職稱"] == "總經理"}
        self.std = {i["品號"]: N(i["標準進價"]) for i in T.get("品號資料", [])}
        self.cat = {i["品號"]: i.get("分類名稱", "") for i in T.get("品號資料", [])}
        self.ven = {v["廠商代號"]: v for v in T.get("供應廠商資料", [])}
        self.po = {}
        for p in T.get("採購單", []):
            h = self.po.setdefault(p["採購單號"], dict(amt=0, rows=[], **p))
            h["amt"] += N(p["採購金額"]) + N(p["稅額"])
            h["rows"].append(p)
        self.rcv_by_po = defaultdict(list)
        self.rdate, self.rnet = {}, defaultdict(float)
        for x in T.get("進貨驗收單", []):
            self.rcv_by_po[x["採購單號"]].append(x)
            self.rdate[x["驗收/退貨單號"]] = D(x["驗收/退貨日"])
            self.rnet[x["驗收/退貨單號"]] += N(x["原幣未稅金額"])
        self.ap = defaultdict(list)
        for a in T.get("應付憑單", []):
            self.ap[a["憑單單號"]].append(a)
        self.ap_refs = {a["憑證號碼"] for a in T.get("應付憑單", [])}
        self.chg = {c["採購單號"]: c for c in T.get("採購變更單", [])}

    def add(self, code, main, related="", vendor="", person="", d=None, amt="", desc="", level=None):
        """level：這一筆的風險等級與規則預設不同時指定（例如單價偏離達上限）；None 表示沿用規則等級。"""
        self.findings.append({"異常代碼": code, "主要單號": main, "相關單號": related, "廠商代號": vendor,
                              "相關人員": person, "發生日期": d, "金額": amt, "說明": desc, "等級": level})

    def vname(self, vid):
        return self.ven.get(vid, {}).get("簡稱", vid)

    # ---------- 規則 ----------
    def _big(self, amt):
        """第 1 項分級（2026-11-26）：金額達比價門檻（需比價的大額採購）列中風險，其餘維持低風險。"""
        try:
            return "中" if float(amt) >= self.cfg["比價門檻"] else None
        except (TypeError, ValueError):
            return None

    def r_R01a(self):
        g = defaultdict(list)
        for x in self.T["請購單"]:
            g[(x["請購人員"], x["品號"])].append(x)
        seen = set()
        for rows in g.values():
            rows.sort(key=lambda x: x["請購日期"])
            for j, b in enumerate(rows):
                if b["請購單號"] in seen:
                    continue
                qb = N(b["請購數量"])
                for a in rows[:j]:
                    ra = self.rcv_by_po.get(a["採購單號"])
                    qa = N(a["請購數量"])
                    if (a["請購單號"] != b["請購單號"] and ra and D(ra[0]["驗收/退貨日"]) > D(b["請購日期"])
                            and abs(qb - qa) <= 0.05 * qa + 1):
                        seen.add(b["請購單號"])
                        po = self.po.get(b["採購單號"], {})
                        self.add("R01a", b["請購單號"], f"{a['請購單號']};{a['採購單號']};{b['採購單號']}",
                                 po.get("廠商代號", ""), b["請購人員"], D(b["請購日期"]), po.get("amt", ""),
                                 f"上一次請購 {a['請購單號']} 的貨到 {ra[0]['驗收/退貨日']} 才送到，"
                                 f"但 {b['請購日期']} 又申請買同一品項 {b['品號']}（數量 {qa:.0f}→{qb:.0f}）"
                                 + ("；金額已達須比價的門檻" if self._big(po.get("amt", "")) else ""), level=self._big(po.get("amt", "")))
                        break

    def r_R01b(self):
        seen = set()
        for x in self.T["請購單"]:
            if x["請購單號"] not in seen and N(x["庫存數量"]) > N(x["安全存量"]) + N(x["請購數量"]):
                seen.add(x["請購單號"])
                amt = self.po.get(x["採購單號"], {}).get("amt", "")
                self.add("R01b", x["請購單號"], x["採購單號"], "", x["請購人員"], D(x["請購日期"]), amt,
                         f"請購時倉庫還有 {x['庫存數量']}，比最少該留的數量（安全存量）{x['安全存量']} 加上這次要買的 {x['請購數量']} 還多"
                         + ("；金額已達須比價的門檻" if self._big(amt) else ""), level=self._big(amt))

    # 比對項目 → (員工資料欄位, 供應廠商資料欄位)
    MATCH = {"聯絡地址": ("聯絡地址", "聯絡地址"), "電話": ("手機", "TEL(一)"), "匯款帳號": ("匯款帳號", "匯款帳號")}

    def handlers(self):
        """每家供應商的經手採購人員：採購單上的採購人員，加上廠商主檔登錄的採購人員。"""
        out = defaultdict(set)
        for h in self.po.values():
            if h["採購人員"]:
                out[h["廠商代號"]].add(h["採購人員"])
        for v in self.T.get("供應廠商資料", []):
            if v.get("人員名稱"):
                out[v["廠商代號"]].add(v["人員名稱"])
        return out

    def staff_vendor_pairs(self):
        """採購人員 × 經手供應商的基本資料比對（第 2 項比對表），每列標示各項是否相同。"""
        emp = {e["姓名"]: e for e in self.T.get("員工資料", [])}
        rows = []
        for vid, people in self.handlers().items():
            v = self.ven.get(vid)
            if not v:
                continue
            owner = v.get("負責人", "")
            for who in sorted(people):
                e = emp.get(who)
                if not e:
                    continue
                same = {k: bool(e.get(ef)) and e.get(ef) == v.get(vf) for k, (ef, vf) in self.MATCH.items()}
                same["負責人姓名"] = bool(owner) and owner == who
                same["負責人姓氏"] = bool(owner) and owner[0] == who[0]
                rows.append({"採購人員": who, "廠商代號": vid, "廠商名稱": v.get("簡稱", vid), "負責人": owner, **same})
        return rows

    def r_R02a(self):
        fields = self.cfg["員工比對欄位"]
        keys = {}
        for e in self.T["員工資料"]:
            for k in fields:
                if k in self.MATCH and e.get(self.MATCH[k][0]):
                    keys[(k, e[self.MATCH[k][0]])] = e["姓名"]
        names = {e["姓名"] for e in self.T["員工資料"]} if "負責人姓名" in fields else set()
        hand = self.handlers() if "負責人姓氏" in fields else {}
        for v in self.T["供應廠商資料"]:
            hit = [(keys[(k, v[self.MATCH[k][1]])], k) for k in fields
                   if k in self.MATCH and (k, v[self.MATCH[k][1]]) in keys]
            owner = v.get("負責人", "")
            if owner in names:
                hit.append((owner, "負責人姓名"))
            for who in sorted(hand.get(v["廠商代號"], ())):
                if owner and owner[0] == who[0] and who != owner:
                    hit.append((who, "負責人姓氏"))
            if not hit:
                continue
            who, kind = hit[0]
            # 分級（2026-11-26）：共用匯款帳號、負責人就是員工本人＝錢可能直接流向員工，列高風險；
            # 只有地址、電話相同或同姓，可能是巧合或親友，列中風險
            strong = [h for h in hit if h[1] in ("匯款帳號", "負責人姓名")]
            if strong:
                who, kind = strong[0]
            lv = None if strong else "中"
            extra = ""
            if v.get("開業日") and v.get("廠商核准日"):
                days = (D(v["廠商核准日"]) - D(v["開業日"])).days
                if days < 365:
                    extra = f"；公司成立才 {days} 天就被核准成為供應商"
            desc = (f"廠商 {v['簡稱']} 的負責人 {owner} 與負責向它採購的員工 {who} 同姓" if kind == "負責人姓氏"
                    else f"廠商 {v['簡稱']} 的負責人與員工 {who} 同名同姓" if kind == "負責人姓名"
                    else f"廠商 {v['簡稱']} 的{kind}與員工 {who} 相同")
            self.add("R02a", v["廠商代號"], "", v["廠商代號"], who, D(v.get("廠商核准日", "")), "", desc + extra, level=lv)
            for k, h in self.po.items():
                if h["廠商代號"] == v["廠商代號"]:
                    self.add("R02a", k, v["廠商代號"], v["廠商代號"], h["採購人員"], D(h["採購日期"]), h["amt"],
                             f"向和員工 {who} 有關係的廠商 {v['簡稱']} 採購（採購人員 {h['採購人員']}）", level=lv)

    def _related_groups(self):
        key = defaultdict(set)
        for v in self.T["供應廠商資料"]:
            owner = v["負責人"]
            if re.fullmatch(r".?(先生|小姐|太太|女士)", owner):  # 只有稱呼、不是全名，不能據以判斷同一人
                owner = ""
            for k in (("負責人", owner), ("電話", v["TEL(一)"]), ("地址", re.sub(r"\d+樓$", "", v["聯絡地址"]))):
                if k[1]:
                    key[k].add(v["廠商代號"])
        parent = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        why = defaultdict(set)
        for (kind, val), s in key.items():
            if len(s) > 1:
                s = sorted(s)
                for a in s[1:]:
                    parent[find(a)] = find(s[0])
                for a in s:
                    why[a].add(kind)
        groups = defaultdict(set)
        for x in parent:
            groups[find(x)].add(x)
        return [sorted(g) for g in groups.values() if len(g) > 1], why

    def r_R02b(self):
        groups, why = self._related_groups()
        self.rel = {}
        for g in groups:
            for x in g:
                self.rel[x] = set(g)
            ks = set().union(*(why[x] for x in g))
            kinds = "、".join(sorted(ks))
            # 分級（2026-11-26）：同一位負責人＝實質同一人控制，列高風險；只共用電話或地址列中風險
            self.add("R02b", g[0], ";".join(g[1:]), ";".join(g), "", None, "",
                     f"{'、'.join(self.vname(x) for x in g)} 共用{kinds}，應標記為彼此有關係的廠商（關係廠商）", level=None if "負責人" in ks else "中")

    def r_R03(self):
        if not hasattr(self, "rel"):
            self.r_R02b_silent()
        q, win = defaultdict(set), {}
        for x in self.T["詢價報價紀錄"]:
            q[x["詢價單號"]].add(x["廠商代號"])
            if x["得標"] == "Y":
                win[x["詢價單號"]] = (x["採購單號"], x["廠商代號"])
        for k, s in q.items():
            if len(s) > 1 and k in win and all(s <= self.rel.get(a, {a}) for a in s):
                po, vid = win[k]
                h = self.po.get(po, {})
                self.add("R03", po, k, ";".join(sorted(s)), h.get("採購人員", ""), D(h.get("採購日期", "")),
                         h.get("amt", ""), f"比價案 {k} 來報價的廠商（{'、'.join(self.vname(x) for x in sorted(s))}）"
                         f"彼此有關係（關係廠商），最後由 {self.vname(vid)} 得標")

    def r_R02b_silent(self):
        groups, _ = self._related_groups()
        self.rel = {x: set(g) for g in groups for x in g}

    def r_R04(self):
        c = self.cfg
        for k, h in self.po.items():
            for p in h["rows"]:
                s = self.std.get(p["品號"])
                if not s:
                    continue
                r = N(p["採購單價"]) / s
                up = category_value(c, self.cat.get(p["品號"], ""), "單價上限")
                reason = level = None
                if r >= 1 + up / 100 - 1e-9:  # 達單價上限者列高風險，其餘沿用規則等級「中」（2026-11-25）
                    reason, level = f"高於標準進價 {up:g}% 以上，列為高風險", "高"
                elif r >= 1 + c["單價說明門檻"] / 100 - 1e-9 and not p["備註"]:
                    reason = f"高於標準進價 {c['單價說明門檻']:g}% 以上，卻沒有附上價格合理的說明（核價說明）"
                elif r >= 1 + c["單價經理門檻"] / 100 - 1e-9 and self.lim.get(h["核准人員"], 0) < 500_000:
                    reason = (f"高於標準進價 {c['單價經理門檻']:g}% 以上，"
                              f"僅由{self.title.get(h['核准人員'], '')} {h['核准人員']} 核准")
                if reason:
                    self.add("R04", k, "", h["廠商代號"], h["採購人員"], D(h["採購日期"]), h["amt"],
                             f"品號 {p['品號']} 單價 {p['採購單價']}，較標準進價 {s:g} 高 {(r - 1) * 100:.0f}%，{reason}", level)
                    break

    def r_R04b(self):
        for k, h in self.po.items():
            for p in h["rows"]:
                s = self.std.get(p["品號"])
                low = category_value(self.cfg, self.cat.get(p["品號"], ""), "單價下限")
                if not s or not low:
                    continue
                r = N(p["採購單價"]) / s
                if 0 < r <= 1 - low / 100 + 1e-9:
                    self.add("R04b", k, "", h["廠商代號"], h["採購人員"], D(h["採購日期"]), h["amt"],
                             f"品號 {p['品號']} 單價 {p['採購單價']}，較標準進價 {s:g} 低 {(1 - r) * 100:.0f}%，"
                             f"超過下限 {low:g}%")
                    break

    # ---------- 市場參考價（R30，2026-11-18） ----------
    MARKET_DAYS, MARKET_MIN_N, MARKET_MIN_VENDORS = 365, 3, 2

    def _market(self):
        """市場行情表：品號 → [(行情日期, 參考價, 來源)]；報價與採購單價觀察值：品號 → [(日期, 單價, 廠商, 採購單號)]。"""
        if hasattr(self, "_mk"):
            return self._mk, self._obs
        mk, obs = defaultdict(list), defaultdict(list)
        for x in self.T.get("市場行情", []):
            p = N(x.get("市場參考價", ""))
            if x.get("品號") and p > 0:
                mk[x["品號"]].append((D(x.get("行情日期", "")), p, x.get("來源", "") or "市場行情表"))
        for v in mk.values():
            v.sort(key=lambda t: (t[0] is None, t[0] or datetime.min))
        for q in self.T.get("詢價報價紀錄", []):
            p = N(q.get("報價單價", ""))
            if p > 0:
                obs[q["品號"]].append((D(q.get("詢價日期", "")), p, q.get("廠商代號", ""), ""))
        for k, h in self.po.items():
            for p in h["rows"]:
                if N(p["採購單價"]) > 0:
                    obs[p["品號"]].append((D(h["採購日期"]), N(p["採購單價"]), h["廠商代號"], k))
        self._mk, self._obs = mk, obs
        return mk, obs

    def market_ref(self, item, d, vendor, po_no):
        """採購日的市場參考價：(參考價, 來源說明) 或 (None, "")。
        1. 市場行情表：行情日期不晚於採購日的最近一筆；都晚於採購日時取最早一筆。
        2. 報價中位數：採購日前 365 天內該品號的所有報價，加上各廠商的採購單價（不含本張採購單）；至少 3 筆、2 家以上廠商。"""
        mk, obs = self._market()
        rows = mk.get(item)
        if rows:
            before = [r for r in rows if r[0] and d and r[0] <= d]
            dt, p, src = before[-1] if before else rows[0]
            return p, f"市場行情表：{src}，{dt.strftime('%Y/%m/%d') if dt else '日期未填'}"
        if not d:
            return None, ""
        lo = d - timedelta(days=self.MARKET_DAYS)
        pts = [(x[1], x[2]) for x in obs.get(item, []) if x[0] and lo <= x[0] <= d and x[3] != po_no]
        if len(pts) < self.MARKET_MIN_N or len({v for _, v in pts}) < self.MARKET_MIN_VENDORS:
            return None, ""
        ps = sorted(p for p, _ in pts)
        n = len(ps)
        med = ps[n // 2] if n % 2 else (ps[n // 2 - 1] + ps[n // 2]) / 2
        return med, f"報價中位數：近 {self.MARKET_DAYS} 天 {n} 筆、{len({v for _, v in pts})} 家"

    def r_R30(self):
        c = self.cfg
        for k, h in self.po.items():
            d = D(h["採購日期"])
            for p in h["rows"]:
                price = N(p["採購單價"])
                if price <= 0:
                    continue
                ref, src = self.market_ref(p["品號"], d, h["廠商代號"], k)
                if not ref:
                    continue
                cat = self.cat.get(p["品號"], "")
                up, low = category_value(c, cat, "市場價上限"), category_value(c, cat, "市場價下限")
                top = category_value(c, cat, "單價上限")
                r = price / ref
                level = None
                if up and r >= 1 + up / 100 - 1e-9:
                    why = f"高於市場參考價 {(r - 1) * 100:.0f}%（上限 {up:g}%）"
                    if top and r >= 1 + top / 100 - 1e-9:  # 與 R04 相同：偏高達單價上限者列高風險（2026-11-25）
                        why, level = why + f"，達 {top:g}% 以上，列為高風險", "高"
                elif low and r <= 1 - low / 100 + 1e-9:
                    why = f"低於市場參考價 {(1 - r) * 100:.0f}%（下限 {low:g}%）"
                else:
                    continue
                self.add("R30", k, "", h["廠商代號"], h["採購人員"], d, h["amt"],
                         f"品號 {p['品號']} 單價 {p['採購單價']}，市場參考價 {ref:,.2f}（{src}），{why}", level)
                break

    def r_R18(self):
        for k, h in self.po.items():
            cats = {self.cat.get(p["品號"], "") for p in h["rows"]}
            lims = [x for x in (category_value(self.cfg, c, "大額採購門檻") for c in cats) if x]
            if lims and h["amt"] > min(lims):
                self.add("R18", k, "", h["廠商代號"], h["核准人員"], D(h["採購日期"]), h["amt"],
                         f"含稅金額 {h['amt']:,.0f} 元超過大額採購門檻 {min(lims):,.0f} 元"
                         f"（品號分類：{'、'.join(sorted(c for c in cats if c)) or '未分類'}），核准人員 {h['核准人員']}")

    def r_R05a(self):
        for k, h in self.po.items():
            lim = self.lim.get(h["核准人員"])
            if lim is not None and h["amt"] > lim + 5 and k not in self.chg:
                self.add("R05a", k, "", h["廠商代號"], h["核准人員"], D(h["採購日期"]), h["amt"],
                         f"含稅金額 {h['amt']:,.0f} 元，超過核准人 {h['核准人員']}（{self.title.get(h['核准人員'], '')}）"
                         f"可以核准的上限 {lim:,.0f} 元")

    def r_R05b(self):
        for k, h in self.po.items():
            if h["採購人員"] == h["核准人員"]:
                self.add("R05b", k, "", h["廠商代號"], h["採購人員"], D(h["採購日期"]), h["amt"],
                         f"採購人員 {h['採購人員']} 自己核准自己開的採購單")
        seen = set()
        for x in self.T["請購單"]:
            if x["請購人員"] == x["核准人員"] and x["請購單號"] not in seen:
                seen.add(x["請購單號"])
                self.add("R05b", x["請購單號"], x["採購單號"], "", x["請購人員"], D(x["請購日期"]),
                         self.po.get(x["採購單號"], {}).get("amt", ""), f"請購人員 {x['請購人員']} 自己核准自己提出的請購單")

    def r_R05c(self):
        seen = set()
        for x in self.T["進貨驗收單"]:
            if x["採購人員"] == x["驗收人員"] and x["驗收/退貨單號"] not in seen:
                seen.add(x["驗收/退貨單號"])
                self.add("R05c", x["驗收/退貨單號"], x["採購單號"], x.get("廠商代號", ""), x["驗收人員"],
                         D(x["驗收/退貨日"]), "", f"採購人員 {x['採購人員']} 自己點收自己買的貨（同時擔任驗收人員）")

    def r_R05d(self):
        for k, h in self.po.items():
            if not h["請購單號"]:
                self.add("R05d", k, "", h["廠商代號"], h["採購人員"], D(h["採購日期"]), h["amt"],
                         f"採購單沒有對應的請購單，由 {h['採購人員']} 直接開立" + ("；金額已達須比價的門檻" if self._big(h["amt"]) else ""),
                         level=self._big(h["amt"]))

    def r_R06a(self):
        g = defaultdict(list)
        c = self.cfg
        lim, days = c["核決上限"], c["拆單天數"]
        for k, h in self.po.items():
            if lim * c["拆單下緣比例"] / 100 <= h["amt"] <= lim and len(h["rows"]) == 1:
                g[(h["廠商代號"], h["rows"][0]["品號"])].append((D(h["採購日期"]), k, h))
        for (vid, item), v in g.items():
            v.sort(key=lambda x: (x[0], x[1]))
            hit = set()
            for x in v:
                w = [y for y in v if 0 <= (y[0] - x[0]).days <= days]
                if len(w) > 1 and sum(y[2]["amt"] for y in w) > lim:
                    hit |= {y[1] for y in w}
            if hit:
                rel = ";".join(sorted(hit))
                tot = sum(y[2]["amt"] for y in v if y[1] in hit)
                for d, k, h in v:
                    if k in hit:
                        self.add("R06a", k, rel, vid, h["採購人員"], d, h["amt"],
                                 f"同一廠商 {self.vname(vid)}、同一品項 {item}，{days:g} 天內開了 {len(hit)} 張金額都略低於 {W(lim)}（需更高層核准的門檻）的採購單，"
                                 f"加起來 {tot:,.0f} 元")

    def r_R06b(self):
        quoted = {x["採購單號"] for x in self.T.get("詢價報價紀錄", []) if x["採購單號"]}
        has_q = "詢價報價紀錄" in self.T
        for k, h in self.po.items():
            if h["急件"] != "Y":
                continue
            why = []
            if has_q and h["amt"] >= self.cfg["比價門檻"] and k not in quoted:
                why.append(f"金額達 {W(self.cfg['比價門檻'])}應找廠商比價，卻沒有比價")
            r = self.rcv_by_po.get(k)
            if r:
                late = (D(r[0]["驗收/退貨日"]) - D(h["預交日"])).days
                if late >= self.cfg["急件延遲天數"]:
                    why.append(f"實際比約定交貨日晚 {late} 天才到，並不急")
            if why:
                self.add("R06b", k, "", h["廠商代號"], h["採購人員"], D(h["採購日期"]), h["amt"],
                         f"標為急件採購：{'；'.join(why)}")

    def r_R06c(self):
        seen = set()
        for x in self.T["請購單"]:
            d = D(x["請購日期"])
            if x["採購單號"] in seen or not x["需求日期"]:
                continue
            gap = (D(x["需求日期"]) - d).days
            if gap > self.cfg["月底需求間隔"] and d in last_bdays(d, int(self.cfg["月底營業日"]), *self._days()):
                seen.add(x["採購單號"])
                self.add("R06c", x["採購單號"], x["請購單號"], self.po.get(x["採購單號"], {}).get("廠商代號", ""),
                         x["請購人員"], d, self.po.get(x["採購單號"], {}).get("amt", ""),
                         f"在月底最後 {int(self.cfg['月底營業日'])} 個上班日提出請購，但要到 {gap} 天後才需要")

    def r_R07a(self):
        for p in self.T["付款單"]:
            if p["借/貸"] != "借":
                continue
            for a in self.ap.get(p["來源單號"], []):
                rd = self.rdate.get(a["憑證號碼"])
                if rd and D(p["付款日期"]) < rd:
                    self.add("R07a", p["付款單號"], f"{a['憑單單號']};{a['憑證號碼']}", p["廠商代號"], "",
                             D(p["付款日期"]), N(p["本幣金額"]),
                             f"付款日 {p['付款日期']} 比驗收日 {fmt(rd)} 還早，而且不是約定好的預付款")
                    break

    def r_R07b(self):
        by = defaultdict(set)
        for a in self.T["應付憑單"]:
            if a["發票號碼"]:
                by[a["發票號碼"]].add((a["憑單日期"], a["憑單單號"]))
        for inv, v in by.items():
            v = sorted(v)
            for d, k in v[1:]:
                row = self.ap[k][0]
                self.add("R07b", k, v[0][1], row.get("廠商代號", ""), "", D(d), N(row.get("本幣應付總計", "")),
                         f"發票 {inv} 已經在應付憑單 {v[0][1]} 請過款，又被拿來再請一次")

    def r_R07c(self):
        pol = {(p["採購單號"], p["序號"]): p for p in self.T["採購單"]}
        seen = set()
        for x in self.T["進貨驗收單"]:
            p = pol.get((x["採購單號"], x["採購序號"]))
            if not p or x["驗收/退貨單號"] in seen:
                continue
            why = []
            if N(x["驗收數量"]) > N(p["採購數量"]):
                why.append(f"點收數量 {x['驗收數量']} 超過訂購數量 {p['採購數量']}")
            if N(x["單價"]) > N(p["採購單價"]):
                why.append(f"進貨單價 {x['單價']} 高於當初採購單上的單價 {p['採購單價']}")
            if why:
                seen.add(x["驗收/退貨單號"])
                self.add("R07c", x["驗收/退貨單號"], x["採購單號"], x.get("廠商代號", ""), x["採購人員"],
                         D(x["驗收/退貨日"]), N(x["原幣未稅金額"]), "；".join(why))
        for a in self.T["應付憑單"]:
            ref = a["憑證號碼"]
            if ref in self.rnet and N(a["原幣未稅金額"]) > self.rnet[ref] + 1:
                self.add("R07c", a["憑單單號"], ref, a.get("廠商代號", ""), a.get("經辦人員", ""), D(a["憑單日期"]),
                         N(a["原幣未稅金額"]), f"要付給廠商的金額 {N(a['原幣未稅金額']):,.0f} 高於實際點收的金額 {self.rnet[ref]:,.0f}")

    def r_R08(self):
        bad = {}
        for c in self.T["廠商帳號變更紀錄"]:
            if "恢復" in c["備註"]:
                continue
            why = []
            if c["申請人員"] == c["核准人員"]:
                why.append(f"由 {c['申請人員']} 申請，又由他自己核准")
            tel = self.ven.get(c["廠商代號"], {}).get("TEL(一)")
            if tel and c["照會電話"] != tel:
                why.append(f"確認時撥打的電話 {c['照會電話']} 不是廠商原本留存的電話 {tel}")
            if why:
                bad[(c["廠商代號"], c["新匯款帳號"])] = (c, "；".join(why))
        for p in self.T["付款單"]:
            key = (p["廠商代號"], p.get("匯款帳號", ""))
            if p["借/貸"] == "貸" and key in bad:
                c, why = bad[key]
                self.add("R08", p["付款單號"], "", p["廠商代號"], c["申請人員"], D(p["付款日期"]), N(p["本幣金額"]),
                         f"付款 {N(p['本幣金額']):,.0f} 元匯入 {c.get('變更日期', '')} 才改過的收款帳戶 {key[1]}（{why}）")

    def r_R09(self):
        seen = {}
        for e in self.T["供應商評核紀錄"]:
            should = (e["應評交貨評等"], e["應評品質評等"])
            if should != (e["登錄交貨評等"], e["登錄品質評等"]):
                seen.setdefault(e["廠商代號"], []).append(e)
        for vid, rows in seen.items():
            self.add("R09", vid, ";".join(r["評核期間"] for r in rows), vid, rows[0].get("評核人員", ""), None, "",
                     f"{self.vname(vid)} 共 {len(rows)} 季依實際表現應評為交貨 {rows[-1]['應評交貨評等']}／品質 "
                     f"{rows[-1]['應評品質評等']}，系統登錄的卻是 {rows[-1]['登錄交貨評等']}／{rows[-1]['登錄品質評等']}"
                     f"（最近一季準時交貨率 {rows[-1].get('準時交貨率', '')}、退貨率 {rows[-1].get('驗退率', '')}）")

    def r_R10(self):
        for c in self.T["採購變更單"]:
            lim = self.lim.get(c["原核准人員"])
            if lim is not None and N(c["新金額合計"]) > lim and c["確認者名稱"] == c["原核准人員"]:
                h = self.po.get(c["採購單號"], {})
                self.add("R10", c["採購單號"], "", h.get("廠商代號", ""), c["原核准人員"], D(c.get("變更日期", "")),
                         N(c["新金額合計"]), f"修改後金額 {N(c['新金額合計']):,.0f} 元，超過原核准人 {c['原核准人員']} "
                         f"可以核准的上限 {lim:,.0f} 元，卻沒有重新送更高層主管核准")

    def r_R11(self):
        for x in self.T["退貨單"]:
            if x["退貨單號"] not in self.ap_refs:
                self.add("R11", x["退貨單號"], x["來源單號"], x["廠商代號"], x.get("經辦人員", ""), D(x["退貨日期"]),
                         N(x["原幣合計"]), f"退貨含稅 {N(x['原幣合計']):,.0f} 元，沒有從應付給廠商的金額中扣掉")

    def r_R12(self):
        for p in self.T["付款單"]:
            if p["借/貸"] == "借" and N(p["本幣金額"]) > self.cfg["付款總經理門檻"] and p["核准人員"] not in self.gm:
                self.add("R12", p["付款單號"], p["來源單號"], p["廠商代號"], p["核准人員"], D(p["付款日期"]),
                         N(p["本幣金額"]), f"付款 {N(p['本幣金額']):,.0f} 元超過 {W(self.cfg['付款總經理門檻'])}，應由總經理核准，卻由 {p['核准人員']} 核准")

    def r_R13(self):
        for p in self.T["付款單"]:
            if p["類別"] != "票據":
                continue
            why = []
            full = self.ven.get(p["廠商代號"], {}).get("公司全名")
            if full and p.get("受款人") and p["受款人"] != full:
                why.append(f"受款人「{p['受款人']}」與廠商名稱「{full}」不符")
            if p.get("禁止背書轉讓") == "N":
                why.append("沒有註明「禁止背書轉讓」（可能被轉給別人兌領）")
            if not p.get("兌現日") and p.get("到期日") and D(p["到期日"]) + timedelta(days=90) < self.cutoff:
                why.append(f"到期日 {p['到期日']} 已超過 3 個月仍沒人兌現")
            if why:
                self.add("R13", p["付款單號"], p.get("票據號碼", ""), p["廠商代號"], p.get("經辦人員", ""),
                         D(p["付款日期"]), N(p["本幣金額"]), "；".join(why))

    def r_R14(self):
        for k, rows in self.ap.items():
            if rows[0].get("會計科目") != "1266" and not k.startswith("A740"):
                continue
            po = rows[0]["採購/預付購料單號"]
            ratio = self.po.get(po, {}).get("訂金比率", "")
            why = []
            if ratio and N(ratio.rstrip("%")) > self.cfg["預付比率上限"]:
                why.append(f"先付的訂金比例 {ratio} 超過上限 {self.cfg['預付比率上限']:g}%")
            if k not in self.ap_refs and self.rcv_by_po.get(po):  # 貨還沒到就沒沖抵是正常的，有驗收紀錄才列
                why.append("貨到了以後，先付的錢（預付款）沒有從貨款中扣抵")
            if why:
                self.add("R14", k, po, rows[0].get("廠商代號", ""), self.po.get(po, {}).get("採購人員", ""),
                         D(rows[0]["憑單日期"]), N(rows[0].get("本幣應付總計", "")), "；".join(why))

    def r_R15(self):
        rows = self.T["零用金明細"]
        vnames = {v["簡稱"] for v in self.T.get("供應廠商資料", [])}
        g = defaultdict(list)
        for x in rows:
            g[(x["支付日期"], x["受款人"], x["申請人員"])].append(x)
        cap = self.cfg["零用金上限"]
        for x in rows:
            why = []
            if N(x["金額"]) > cap:
                why.append(f"單筆 {N(x['金額']):,.0f} 元超過 {W(cap)}上限")
            same = g[(x["支付日期"], x["受款人"], x["申請人員"])]
            if len(same) > 1 and sum(N(y["金額"]) for y in same) > cap:
                why.append(f"同日付給 {x['受款人']} 共 {len(same)} 筆、合計 {sum(N(y['金額']) for y in same):,.0f} 元")
            if x["費用科目"] == "5110" or x["受款人"] in vnames:
                why.append(f"用零用金付供應商 {x['受款人']} 的貨款（應走正式付款流程）")
            if why:
                self.add("R15", x["零用金單號"], "", "", x["申請人員"], D(x["支付日期"]), N(x["金額"]), "；".join(why))

    def r_R16(self):
        by_v = defaultdict(list)
        for no, h in self.po.items():
            by_v[h["廠商代號"]].append((D(h["採購日期"]), no, h["amt"]))
        for c in self.T["採購合約"]:
            vid, cap = c["廠商代號"], N(c["合約金額上限"])
            s, e = D(c["生效日"]), D(c["到期日"])
            recs = sorted(by_v.get(vid, []))
            why, rel, d, amt = [], [], D(c["簽約日期"]), ""
            after = [x for x in recs if x[0] > e]
            if after:
                why.append(f"合約已在 {fmt(e)} 到期，之後還開了 {len(after)} 張採購單、含稅 {sum(x[2] for x in after):,.0f} 元")
                rel += [x[1] for x in after[:10]]
                d, amt = after[0][0], sum(x[2] for x in after)
            acc = 0
            for x in (x for x in recs if s <= x[0] <= e):
                acc += x[2]
                if acc > cap:
                    tot = sum(y[2] for y in recs if s <= y[0] <= e)
                    why.append(f"累計採購含稅 {tot:,.0f} 元，超過合約約定的金額上限 {cap:,.0f} 元")
                    rel.append(x[1])
                    d, amt = x[0], tot - cap
                    break
            if N(c["逾期罰則每日千分比"]) == 0 or N(c["違約金上限比率"].rstrip("%")) == 0 or N(c["保固月數"]) == 0:
                why.append("合約沒有訂延遲交貨的罰款、違約金或保固條款")
            master = self.ven.get(vid, {}).get("付款條件", "")
            if master and c["付款條件"] != master:
                why.append(f"合約的付款條件「{c.get('付款名稱') or c['付款條件']}」與廠商基本資料上的「{self.ven[vid].get('付款名稱', master)}」不一致")
            if c["法務審閱"] == "N":
                why.append("簽約前沒有給法務看過")
            if self.lim.get(c["核准人員"], 0) < cap:
                why.append(f"核准人 {c['核准人員']} 只能核准 {self.lim.get(c['核准人員'], 0):,.0f} 元以下，低於合約上限 {cap:,.0f} 元")
            if why:
                self.add("R16", c["合約編號"], ";".join(rel), vid, c["核准人員"], d, amt, "；".join(why))

    def esg_rows(self):
        """供應商 ESG 評估資料，套用稽核人員在網站上逐家修改的裁罰次數與認證狀態。"""
        ov = self.cfg["ESG覆寫"]
        return [{**x, **{k: str(v) for k, v in ov.get(x["廠商代號"], {}).items()}} for x in self.T["供應商ESG評估"]]

    def r_R17(self):
        c = self.cfg
        rows = self.esg_rows()
        cat = defaultdict(list)
        for x in rows:
            cat[x["廠商分類名稱"]].append(N(x["碳排放強度"]))
        med = {k: sorted(v)[len(v) // 2] for k, v in cat.items()}
        for x in rows:
            why = []
            pen = N(x["近三年環保裁罰次數"]) + N(x["近三年勞動裁罰次數"])
            if c["ESG裁罰門檻"] and pen >= c["ESG裁罰門檻"]:
                why.append(f"近三年環保及勞動裁罰合計 {pen:.0f} 次")
            m = med[x["廠商分類名稱"]]
            if m and c["ESG碳排倍數"] and N(x["碳排放強度"]) >= c["ESG碳排倍數"] * m and x["ISO14001"] == "N":
                why.append(f"碳排放強度 {N(x['碳排放強度'])} 是同類供應商中位數 {m} 的 {N(x['碳排放強度']) / m:.1f} 倍，而且沒有 ISO 14001 環境管理認證")
            miss = [k for k in c["ESG必要認證"] if x.get(k) == "N"]
            if miss:
                why.append("未取得必要認證 " + "、".join(k.replace("ISO", "ISO ") for k in miss))
            if x["廠商分類名稱"] in c["ESG衝突礦產分類"] and x["衝突礦產聲明"] == "N":
                why.append(f"{x['廠商分類名稱']}供應商沒有提供衝突礦產聲明（保證原料不是來自戰亂地區）")
            if x.get("簽署供應商行為準則") == "N":
                why.append("沒有簽署供應商行為準則（承諾守法、不行賄等）")
            if N(x["ESG自評分數"]) >= c["ESG自評門檻"] and pen > 0:
                why.append(f"自己評分 {N(x['ESG自評分數']):.0f} 分，卻有 {pen:.0f} 次被政府處罰的紀錄")
            if why:
                self.add("R17", x["廠商代號"], "", x["廠商代號"], "", datetime(int(x["評估年度"]), 12, 31), "", "；".join(why))

    # ---------- 執行 ----------
    # ---------- 資料分析測試（R23–R29） ----------
    def _days(self):
        """公司另訂的休假日、上班日（tuple，供快取）。"""
        return tuple(self.cfg.get("另訂休假日") or ()), tuple(self.cfg.get("另訂上班日") or ())

    def r_R23(self):
        """非營業日的交易：週六、週日與人事行政總處辦公日曆的放假日（國定假日、補假），扣除補行上班日；
        另加稽核設定的公司另訂休假日／上班日。日曆未涵蓋的年度只看週末。"""
        off, on = self._days()
        srcs = [("零用金明細", "支付日期", "零用金單號", "申請人員", "金額", "零用金支付"),
                ("採購單", "採購日期", "採購單號", "採購人員", None, "採購單"),
                ("付款單", "付款日期", "付款單號", "經辦人員", "本幣金額", "付款")]
        for table, dcol, ncol, pcol, acol, label in srcs:
            seen = set()
            for x in self.T.get(table, []):
                d = D(x.get(dcol, ""))
                if not d or x[ncol] in seen:
                    continue
                work, why = day_type(d, off, on)
                if work:
                    continue
                seen.add(x[ncol])
                amt = self.po.get(x[ncol], {}).get("amt", "") if table == "採購單" else N(x.get(acol, ""))
                wk = "星期" + "一二三四五六日"[d.weekday()]
                why = why if why == wk else f"{why}，{wk}"
                note = "" if in_coverage(d) else "；這一年不在政府辦公日曆範圍內，只看是不是週末"
                self.add("R23", x[ncol], "", x.get("廠商代號", ""), x.get(pcol, ""), d, amt,
                         f"{label}日期 {x[dcol]} 不是上班日（{why}）{note}")

    def _pay_lines(self):
        """付款單借方（沖帳）列。"""
        return [p for p in self.T["付款單"] if p["借/貸"] == "借" and N(p["本幣金額"]) > 0]

    def r_R24(self):
        """同一憑單被兩張付款單支付，或同廠商同金額在 N 日內再次付款且發票號碼不同。"""
        lines = self._pay_lines()
        days, floor = self.cfg["重複付款天數"], self.cfg["重複付款門檻"]
        inv = {k: rows[0].get("發票號碼", "") for k, rows in self.ap.items()}
        by_src = defaultdict(list)
        for p in lines:
            by_src[p["來源單號"]].append(p)
        hit = set()
        for src, ps in by_src.items():
            ps = sorted(ps, key=lambda x: (x["付款日期"], x["付款單號"]))
            if len({x["付款單號"] for x in ps}) < 2 or src.startswith("A740"):
                continue
            for p in ps[1:]:
                if p["付款單號"] != ps[0]["付款單號"] and p["付款單號"] not in hit:
                    hit.add(p["付款單號"])
                    self.add("R24", p["付款單號"], f"{ps[0]['付款單號']};{src}", p["廠商代號"], p.get("經辦人員", ""),
                             D(p["付款日期"]), N(p["本幣金額"]), f"應付憑單 {src} 已經由付款單 {ps[0]['付款單號']} 付過，又再付了一次")
        by_v = defaultdict(list)
        for p in lines:
            if N(p["本幣金額"]) >= floor:
                by_v[(p["廠商代號"], round(N(p["本幣金額"])))].append(p)
        for (vid, amt), ps in by_v.items():
            ps = sorted(ps, key=lambda x: (x["付款日期"], x["付款單號"]))
            for a, b in zip(ps, ps[1:]):
                if b["付款單號"] in hit or a["付款單號"] == b["付款單號"] or a["來源單號"] == b["來源單號"]:
                    continue
                gap = (D(b["付款日期"]) - D(a["付款日期"])).days
                ia, ib = inv.get(a["來源單號"], ""), inv.get(b["來源單號"], "")
                if gap <= days and ia != ib:
                    hit.add(b["付款單號"])
                    self.add("R24", b["付款單號"], f"{a['付款單號']};{b['來源單號']}", vid, b.get("經辦人員", ""),
                             D(b["付款日期"]), amt, f"{self.vname(vid)} 在 {gap} 天內收到兩筆一樣是 {amt:,.0f} 元的付款"
                             f"（前次付款單 {a['付款單號']}），發票號碼不同（{ia or '無'}／{ib or '無'}）")

    def r_R25(self):
        """付款金額達門檻、為整數金額，且來源憑單沒有進貨驗收依據（非預付）。"""
        unit, floor = self.cfg["整數金額單位"], self.cfg["整數金額門檻"]
        if not unit:
            return
        for p in self._pay_lines():
            amt = N(p["本幣金額"])
            rows = self.ap.get(p["來源單號"], [])
            if amt < floor or round(amt) % round(unit) or not rows or p["來源單號"].startswith("A740"):
                continue
            if any(r.get("憑證號碼") for r in rows):
                continue
            self.add("R25", p["付款單號"], p["來源單號"], p["廠商代號"], p.get("經辦人員", ""), D(p["付款日期"]), amt,
                     f"付款 {amt:,.0f} 元剛好是 {W(unit)}的整數倍，應付憑單 {p['來源單號']} 卻沒有對應的驗收單")

    def r_R26(self):
        """供應商主檔：統一編號格式或檢查碼錯誤；核准後短期內即有大額付款。"""
        for v in self.T["供應廠商資料"]:
            ubn = str(v.get("統一編號", "")).strip()
            if not ubn_valid(ubn):
                kind = "格式不符" if not re.fullmatch(r"[0-9]{8}", ubn) else "檢查碼錯誤"
                self.add("R26", v["廠商代號"], "", v["廠商代號"], v.get("人員名稱", ""), D(v.get("廠商核准日", "")), "",
                         f"{v['簡稱']} 的統一編號「{ubn or '空白'}」{kind}（可能是假公司或登打錯誤）")
        if "付款單" not in self.T:
            return
        days, floor = self.cfg["新供應商付款天數"], self.cfg["新供應商付款門檻"]
        first = {}
        for p in sorted(self._pay_lines(), key=lambda x: (x["付款日期"], x["付款單號"])):
            ok = D(self.ven.get(p["廠商代號"], {}).get("廠商核准日", ""))
            if ok and 0 <= (D(p["付款日期"]) - ok).days <= days and N(p["本幣金額"]) >= floor:
                first.setdefault(p["廠商代號"], p)  # 核准後 N 天內第一筆達門檻的付款（不限第一筆付款），每家列一次
        for vid, p in first.items():
            gap = (D(p["付款日期"]) - D(self.ven[vid]["廠商核准日"])).days
            self.add("R26", p["付款單號"], vid, vid, p.get("經辦人員", ""), D(p["付款日期"]), N(p["本幣金額"]),
                     f"{self.vname(vid)} 在 {self.ven[vid]['廠商核准日']} 才成為供應商，{gap} 天後就收到 {N(p['本幣金額']):,.0f} 元付款")

    def r_R27(self):
        """事後補單：驗收日或發票日早於採購日。"""
        seen = set()
        for x in self.T["進貨驗收單"]:
            po = self.po.get(x["採購單號"])
            if not po or x.get("異動別", "驗收") != "驗收" or x["採購單號"] in seen:
                continue
            pd_ = D(po["採購日期"])
            why = []
            rd, iv = D(x.get("驗收/退貨日", "")), D(x.get("發票日期", ""))
            if pd_ and rd and rd < pd_:
                why.append(f"驗收日 {x['驗收/退貨日']}")
            if pd_ and iv and iv < pd_:
                why.append(f"發票日 {x['發票日期']}")
            if why:
                seen.add(x["採購單號"])
                self.add("R27", x["採購單號"], x["驗收/退貨單號"], po["廠商代號"], po["採購人員"], pd_, po["amt"],
                         "、".join(why) + f" 比採購日 {po['採購日期']} 還早，疑似先交貨才補開採購單")
        for a in self.T.get("應付憑單", []):
            k = a.get("採購/預付購料單號", "")
            po = self.po.get(k)
            if not po or k in seen:
                continue
            pd_, iv = D(po["採購日期"]), D(a.get("發票日期", ""))
            if pd_ and iv and iv < pd_:
                seen.add(k)
                self.add("R27", k, a["憑單單號"], po["廠商代號"], po["採購人員"], pd_, po["amt"],
                         f"應付憑單 {a['憑單單號']} 的發票日 {a['發票日期']} 比採購日 {po['採購日期']} 還早，疑似先開發票才補開採購單")

    def r_R28(self):
        """休眠供應商恢復交易：同一廠商兩次採購相隔超過設定天數，恢復後的採購金額達門檻。"""
        days, floor = self.cfg["休眠供應商天數"], self.cfg["休眠恢復門檻"]
        by_v = defaultdict(list)
        for k, h in self.po.items():
            d = D(h["採購日期"])
            if d:
                by_v[h["廠商代號"]].append((d, k))
        for vid, xs in by_v.items():
            xs.sort()
            for (d0, k0), (d1, k1) in zip(xs, xs[1:]):
                gap = (d1 - d0).days
                h = self.po[k1]
                if gap > days and h["amt"] >= floor:
                    self.add("R28", k1, k0, vid, h["採購人員"], d1, h["amt"],
                             f"{self.vname(vid)} 從 {self.po[k0]['採購日期']} 之後 {gap} 天都沒有往來，一恢復交易就採購 {h['amt']:,.0f} 元")

    def r_R29(self):
        """發票號碼格式：2 碼英文字軌＋8 碼數字；空白（預付、無發票）不檢查。"""
        seen = set()
        for a in self.T["應付憑單"]:
            inv = str(a.get("發票號碼", "")).strip()
            k = a["憑單單號"]
            if not inv or k in seen or re.fullmatch(r"[A-Z]{2}[0-9]{8}", inv):
                continue
            seen.add(k)
            self.add("R29", k, inv, a.get("廠商代號", ""), a.get("經辦人員", ""), D(a.get("憑單日期", "")),
                     N(a.get("本幣應付總計", "")), f"發票號碼「{inv}」不是正確的格式（2 個英文字母加 8 個數字）")

    # ---------- 資訊一般控制（第 13 項，R19–R22） ----------
    PERMS = ("請購", "採購", "採購核准", "驗收", "應付立帳", "付款", "廠商主檔維護")

    def _accounts(self):
        emps = {e.get("員工代號", ""): e for e in self.T.get("員工資料", []) if e.get("員工代號")}
        return self.T["ERP使用者帳號權限"], emps

    def r_R19(self):
        accts, emps = self._accounts()
        grace = self.cfg["離職停用寬限天數"]
        for a in accts:
            e = emps.get(a["員工代號"])
            left = D(e.get("離職日", "")) if e else None
            if not left:
                continue
            why = []
            off = D(a.get("停用日期", ""))
            if a["帳號狀態"] != "停用":
                why.append("帳號還能使用")
            elif off and (off - left).days > grace:
                why.append(f"離職 {(off - left).days} 天後才停用帳號")
            last = D(a.get("最後登入日", ""))
            if last and last > left:
                why.append(f"離職後還在 {a['最後登入日']} 登入過")
            if why:
                self.add("R19", a["使用者帳號"], a["員工代號"], "", e["姓名"], last or left, "",
                         f"{e['姓名']}（{e.get('部門', '')}）於 {e['離職日']} 離職：" + "；".join(why))

    def r_R20(self):
        accts, emps = self._accounts()
        for a in accts:
            if a["帳號狀態"] == "停用" or a["員工代號"] in emps:
                continue
            perms = [k for k in self.PERMS if a.get(k) == "Y"]
            self.add("R20", a["使用者帳號"], "", "", "", D(a.get("最後登入日", "")), "",
                     f"帳號 {a['使用者帳號']}（{a['權限群組']}）找不到是哪位員工在用" + (f"，卻能做 {'、'.join(perms)}" if perms else ""))

    def r_R21(self):
        accts, emps = self._accounts()
        for a in accts:
            if a["帳號狀態"] == "停用":
                continue
            bad = [f"{x}＋{y}" for x, y in self.cfg["權限衝突組合"] if a.get(x) == "Y" and a.get(y) == "Y"]
            if bad:
                who = emps.get(a["員工代號"], {}).get("姓名", "")
                self.add("R21", a["使用者帳號"], a["員工代號"], "", who, D(a.get("最後登入日", "")), "",
                         f"帳號 {a['使用者帳號']}（{who or '找不到對應員工'}，{a['權限群組']}）同時能做 {'、'.join(bad)}，這些工作應由不同人負責")

    def r_R22(self):
        accts, emps = self._accounts()
        days = self.cfg["閒置帳號天數"]
        if not days:
            return
        for a in accts:
            if a["帳號狀態"] == "停用":
                continue
            last = D(a.get("最後登入日", ""))
            idle = (self.cutoff - last).days if last else None
            if idle is None or idle > days:
                who = emps.get(a["員工代號"], {}).get("姓名", "")
                self.add("R22", a["使用者帳號"], a["員工代號"], "", who, last, "",
                         f"帳號 {a['使用者帳號']}（{who or '找不到對應員工'}）" + (f"已經 {idle} 天沒登入，帳號卻還開著" if idle is not None else "從來沒登入過，帳號卻還開著"))

    def run(self, codes=None):
        """codes：只執行指定的規則代碼；None 表示全部。每次呼叫重新收集結果。"""
        self.findings, self.skipped = [], {}
        for code, m in RULES.items():
            if codes is not None and code not in codes:
                continue
            miss = missing_tables(code, self.T)
            if miss:
                self.skipped[code] = "缺少資料表：" + "、".join(miss)
                continue
            n = len(self.findings)
            try:  # 一條規則失敗只標註該條無法執行，不中斷其他規則（2026-11-25）
                getattr(self, "r_" + code)()
            except Exception as e:  # noqa: BLE001
                del self.findings[n:]
                why = f"缺少欄位或資料表「{e.args[0]}」" if isinstance(e, KeyError) and e.args else "資料格式不符"
                self.skipped[code] = f"無法執行：{why}"
        df = pd.DataFrame(self.findings, columns=["異常代碼", "主要單號", "相關單號", "廠商代號", "相關人員",
                                                  "發生日期", "金額", "說明", "等級"])
        df = df.drop_duplicates(["異常代碼", "主要單號"])
        for col in ("name", "func", "clause", "level", "advice"):
            df[{"name": "異常類型", "func": "對應功能", "clause": "內控條次", "level": "風險等級",
                "advice": "建議查核方向"}[col]] = df["異常代碼"].map(lambda c: RULES[c][col])
        df["風險等級"] = df["等級"].where(df["等級"].notna(), df["風險等級"])  # 單筆指定的等級優先（2026-11-25）
        df = df.drop(columns="等級")
        df["金額"] = pd.to_numeric(df["金額"], errors="coerce")
        df["發生日期"] = pd.to_datetime(df["發生日期"], errors="coerce")
        df["廠商名稱"] = df["廠商代號"].map(lambda v: "、".join(self.vname(x) for x in str(v).split(";") if x))
        rep = self._repeat_counts(df)
        df["風險分數"] = [self._score(r, rep) for _, r in df.iterrows()] if len(df) else pd.Series(dtype=float)
        return df.sort_values(["風險分數", "金額"], ascending=False).reset_index(drop=True)

    @staticmethod
    def _repeat_counts(df):
        """同一人員或廠商出現在幾種不同異常，用來提高重複出現者的風險分數。"""
        cnt = defaultdict(set)
        for code, who, vid in df[["異常代碼", "相關人員", "廠商代號"]].itertuples(index=False):
            for k in (who, vid):
                if k:
                    cnt[k].add(code)
        return {k: len(v) for k, v in cnt.items()}

    @staticmethod
    def _score(row, rep):
        s = LEVEL_WEIGHT[row["風險等級"]]
        if pd.notna(row["金額"]) and row["金額"] > 0:
            s += min(25, math.log10(row["金額"]) * 4)
        if max(rep.get(row["相關人員"], 0), rep.get(row["廠商代號"], 0)) >= 3:
            s += 15
        return round(min(100, s), 1)
