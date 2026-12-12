"""第 12 項的「非規則異常探勘」：不依賴事先定義的規則，找出值得人工查核的線索。

1. Benford 首位數字分析：自然產生的金額，首位數字為 d 的比例約為 log10(1 + 1/d)。
   以平均絕對偏差（MAD）判斷符合程度；門檻採 Nigrini 對首位數字的建議
   （0.006／0.012／0.015，[UNVERIFIED] 出處：Nigrini, Benford's Law, 2012，待核對原書）。
2. 多變量離群分數：每張採購單轉成行為特徵（沿用原 guardian/ml.py 的特徵設計），
   以中位數與四分位距標準化後，取偏離最大的三個特徵合計為離群分數。只用 numpy／pandas，瀏覽器版也能執行。

這兩項結果是「線索」，不是缺失：不計入風險分數，由稽核人員判斷是否調閱。
"""
import math
from collections import defaultdict

import numpy as np
import pandas as pd

BENFORD = {d: math.log10(1 + 1 / d) for d in range(1, 10)}
MAD_LEVELS = [(0.006, "高度符合"), (0.012, "可接受"), (0.015, "勉強可接受"), (float("inf"), "不符合")]
MIN_N = 300  # 筆數太少時 Benford 分析不具意義

FEATURES = {
    "單價偏離率": "單價相對標準進價的偏離",
    "金額(對數)": "採購金額規模",
    "權限使用率": "金額占核准人權限的比例",
    "交期天數": "採購日到預交日",
    "延遲天數": "實際到貨晚於預交日",
    "驗退率": "驗退數量比例",
    "急件": "是否為急件",
    "未詢價大額": "達比價門檻卻無報價紀錄",
    "月底下單": "於月底最後 3 天下單",
    "先付後驗天數": "付款早於驗收的天數",
    "廠商集中度": "採購人員集中向該廠商下單的比例",
}
TOP_N = 20


def _num(s):
    return pd.to_numeric(s, errors="coerce").fillna(0)


def _date(s):
    return pd.to_datetime(s, format="%Y/%m/%d", errors="coerce")


def _first_digit(v):
    v = abs(v)
    if v < 10:  # 個位數金額（例如 1 元）不列入，避免小額雜訊
        return None
    return int(f"{v:e}"[0])


def benford_one(values, label):
    digits = [d for d in (_first_digit(v) for v in values) if d]
    n = len(digits)
    if n < MIN_N:
        return {"資料": label, "筆數": n, "結論": f"筆數不足 {MIN_N}，不做分析"}
    cnt = {d: digits.count(d) for d in range(1, 10)}
    obs = {d: cnt[d] / n for d in range(1, 10)}
    mad = sum(abs(obs[d] - BENFORD[d]) for d in range(1, 10)) / 9
    level = next(name for lim, name in MAD_LEVELS if mad <= lim)
    # 各數字的 z 檢定（含連續性校正），|z| > 1.96 表示該數字明顯偏離
    zs = {}
    for d in range(1, 10):
        p = BENFORD[d]
        z = (abs(obs[d] - p) - 1 / (2 * n)) / math.sqrt(p * (1 - p) / n)
        zs[d] = round(max(z, 0) if obs[d] >= p else -max(z, 0), 2)
    over = [d for d in range(1, 10) if zs[d] > 1.96]
    return {"資料": label, "筆數": n, "MAD": round(mad, 4), "結論": level,
            "實際": {d: round(obs[d] * 100, 1) for d in range(1, 10)},
            "預期": {d: round(BENFORD[d] * 100, 1) for d in range(1, 10)},
            "z": zs, "偏高數字": over}


def benford(tables):
    out = []
    if "採購單" in tables:
        po = tables["採購單"]
        amt = (_num(po["採購金額"]) + _num(po["稅額"])).groupby(po["採購單號"]).sum()
        out.append(benford_one(amt.tolist(), "採購單金額（含稅）"))
    if "付款單" in tables:
        pay = tables["付款單"]
        out.append(benford_one(_num(pay.loc[pay["借/貸"] == "借", "本幣金額"]).tolist(), "付款金額"))
    if "零用金明細" in tables:
        out.append(benford_one(_num(tables["零用金明細"]["金額"]).tolist(), "零用金支付金額"))
    return out


def benford_chart(item):
    if "實際" not in item:
        return None
    return {"type": "bars", "title": f"Benford 首位數字：{item['資料']}", "categories": [str(d) for d in range(1, 10)],
            "unit": "%", "series": [{"name": "實際比例", "data": [item["實際"][d] for d in range(1, 10)], "color": "brand"},
                                    {"name": "Benford 預期", "data": [item["預期"][d] for d in range(1, 10)], "color": "mid"}],
            "note": f"{item['筆數']:,} 筆，平均絕對偏差 MAD {item['MAD']}（{item['結論']}）。"
                    + (f"首位數字 {'、'.join(map(str, item['偏高數字']))} 明顯偏高，可篩出該數字開頭的金額抽查。" if item["偏高數字"] else "")}


def po_features(T, cfg):
    po = T["採購單"].copy()
    po["amt"] = _num(po["採購金額"]) + _num(po["稅額"])
    std = dict(zip(T["品號資料"]["品號"], _num(T["品號資料"]["標準進價"]))) if "品號資料" in T else {}
    po["ratio"] = _num(po["採購單價"]) / po["品號"].map(std).replace(0, np.nan)
    g = po.groupby("採購單號")
    f = pd.DataFrame({
        "廠商代號": g["廠商代號"].first(), "採購人員": g["採購人員"].first(), "核准人員": g["核准人員"].first(),
        "採購日期": _date(g["採購日期"].first()), "預交日": _date(g["預交日"].first()),
        "急件": (g["急件"].first() == "Y").astype(int), "金額": g["amt"].sum(), "單價偏離率": g["ratio"].max() - 1,
    })
    f["單價偏離率"] = f["單價偏離率"].fillna(0)
    f["金額(對數)"] = np.log10(f["金額"].clip(lower=1))
    lim = dict(zip(T["員工資料"]["姓名"], _num(T["員工資料"]["核決權限金額"]))) if "員工資料" in T else {}
    f["權限使用率"] = (f["金額"] / f["核准人員"].map(lim).replace(0, np.nan)).clip(upper=5).fillna(0)
    f["交期天數"] = (f["預交日"] - f["採購日期"]).dt.days
    if "進貨驗收單" in T:
        r = T["進貨驗收單"]
        rg = r.groupby("採購單號")
        rd = _date(rg["驗收/退貨日"].first())
        f["驗收日"] = rd
        f["延遲天數"] = (rd - f["預交日"]).dt.days.reindex(f.index)
        f["驗退率"] = (_num(r["驗退數量"]).groupby(r["採購單號"]).sum()
                     / _num(r["驗收數量"]).groupby(r["採購單號"]).sum().replace(0, np.nan))
    if "詢價報價紀錄" in T:
        quoted = set(T["詢價報價紀錄"]["採購單號"])
        f["未詢價大額"] = ((f["金額"] >= cfg["比價門檻"]) & ~f.index.isin(quoted)).astype(int)
    f["月底下單"] = ((f["採購日期"] + pd.offsets.MonthEnd(0) - f["採購日期"]).dt.days <= 2).astype(int)
    if {"付款單", "應付憑單"} <= set(T) and "驗收日" in f:
        ap = T["應付憑單"].drop_duplicates("憑單單號").set_index("憑單單號")["採購/預付購料單號"]
        pay = T["付款單"][T["付款單"]["借/貸"] == "借"]
        first_pay = _date(pay["付款日期"]).groupby(pay["來源單號"].map(ap)).min()
        f["先付後驗天數"] = (f["驗收日"] - first_pay.reindex(f.index)).dt.days.clip(lower=0)
    share = defaultdict(float)
    for (buyer, vid), n in f.groupby(["採購人員", "廠商代號"]).size().items():
        share[(buyer, vid)] = n
    tot = f.groupby("採購人員").size()
    f["廠商集中度"] = [share[(b, v)] / tot[b] for b, v in zip(f["採購人員"], f["廠商代號"])]
    for c in FEATURES:
        if c not in f:
            f[c] = 0
        f[c] = f[c].fillna(0).astype(float)
    return f


def _fmt(name, v):
    if name in ("單價偏離率", "權限使用率", "驗退率", "廠商集中度"):
        return f"{v * 100:.0f}%"
    if name == "金額(對數)":
        return f"{10 ** v:,.0f}元"
    if name in ("急件", "未詢價大額", "月底下單"):
        return "是" if v else "否"
    return f"{v:.0f}天"


def outliers(T, cfg, rule_docs=frozenset(), rule_vendors=frozenset(), vendor_name=None):
    """回傳離群分數最高的 TOP_N 張採購單，並標示規則是否已涵蓋。"""
    if "採購單" not in T:
        return []
    f = po_features(T, cfg)
    names = list(FEATURES)
    X = f[names].to_numpy()
    if not len(X):  # 採購單沒有資料列（只有標題）時不探勘（2026-12-07）
        return []
    med = np.median(X, axis=0)
    q75, q25 = np.percentile(X, [75, 25], axis=0)
    scale = np.where(q75 - q25 > 0, q75 - q25, X.std(axis=0) + 1e-9)
    Z = np.clip((X - med) / scale, -20, 20)
    top3 = np.sort(np.abs(Z), axis=1)[:, -3:].sum(axis=1)
    f["離群分數"] = top3
    order = np.argsort(-top3)[:TOP_N]
    mx = float(top3[order[0]]) if len(order) else 1.0
    rows = []
    for i in order:
        no = f.index[i]
        z, vals = Z[i], f.iloc[i]
        idx = np.argsort(-np.abs(z))[:3]
        reason = "；".join(f"{names[k]} {_fmt(names[k], vals[names[k]])}（{'偏高' if z[k] > 0 else '偏低'}）"
                          for k in idx if abs(z[k]) >= 2)
        vid = vals["廠商代號"]
        rel = "單據已列異常" if no in rule_docs else "廠商已列異常" if vid in rule_vendors else "規則未涵蓋"
        rows.append({"採購單號": no, "離群分數": round(float(top3[i]) / mx * 100, 1), "規則關聯": rel,
                     "主要偏離特徵": reason, "廠商名稱": (vendor_name or {}).get(vid, vid), "採購人員": vals["採購人員"],
                     "採購日期": vals["採購日期"].strftime("%Y/%m/%d") if pd.notna(vals["採購日期"]) else None,
                     "金額": float(vals["金額"])})
    return rows


def explore(T, cfg, findings, vendor_name=None):
    docs = set(findings["主要單號"]) | {x for v in findings["相關單號"].fillna("") for x in str(v).split(";") if x}
    vendors = {x for v in findings["廠商代號"].fillna("") for x in str(v).split(";") if x}
    bf = benford(T)
    out = outliers(T, cfg, docs, vendors, vendor_name)
    return {"Benford": bf, "Benford圖": [c for c in (benford_chart(b) for b in bf) if c],
            "離群": out, "規則未涵蓋": sum(r["規則關聯"] == "規則未涵蓋" for r in out),
            "說明": "以下是不依固定規則、用統計方法找到的可疑線索，不計入風險分數。Benford 分析檢查金額開頭數字的分布是否自然（人為捏造的金額常不自然）；"
                  "離群分數比較每張採購單和大多數採購單差多少（取差異最大的三個方面），標示「規則未涵蓋」者是固定規則沒有抓到的新線索。"}
