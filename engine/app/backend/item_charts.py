"""各檢查項目的專屬主圖資料。

每個函式接收 (tables, findings)，回傳前端 charts.js 的 mainChart 規格：
    {"type": scatter｜graph｜heatmap｜bars｜funnel｜hbar, "title": ..., "note": ..., ...}
正常資料點過多時以固定間隔抽樣（異常點全數保留），圖上註明抽樣筆數。
"""
import re
from collections import defaultdict

import pandas as pd

MAX_NORMAL = 600


def _n(s):
    return pd.to_numeric(s, errors="coerce")


def _docs(f, codes):
    """異常結果中，指定規則的主要單號與相關單號集合。"""
    sub = f[f["異常代碼"].isin(codes)]
    out = set(sub["主要單號"])
    for r in sub["相關單號"].fillna(""):
        out |= {x for x in str(r).split(";") if x}
    return out


def _sample(df, n=MAX_NORMAL):
    return df if len(df) <= n else df.iloc[:: max(1, len(df) // n)].head(n)


def _split(df, mask, x, y, label):
    """依異常與否切成兩組散布點，正常組抽樣。"""
    bad, good = df[mask], _sample(df[~mask])
    pts = lambda d: [[a, round(b, 3), c] for a, b, c in zip(d[x], d[y], d[label])]
    note = f"正常資料抽樣 {len(good):,} / {int((~mask).sum()):,} 筆" if len(good) < (~mask).sum() else ""
    return [{"name": "正常", "points": pts(good)}, {"name": "異常", "points": pts(bad), "color": "high"}], note


def _po_headers(t):
    po = t["採購單"].copy()
    po["amt"] = _n(po["採購金額"]).fillna(0) + _n(po["稅額"]).fillna(0)
    return po.groupby("採購單號").agg(日期=("採購日期", "first"), 廠商代號=("廠商代號", "first"),
                                    核准人員=("核准人員", "first"), 金額=("amt", "sum")).reset_index()


def item1(t, f):
    r = t["請購單"].copy()
    safe = _n(r["安全存量"]).where(lambda s: s > 0)
    r["x"] = (_n(r["庫存數量"]) / safe).clip(upper=8)
    r["y"] = (_n(r["請購數量"]) / safe).clip(upper=8)
    r = r.dropna(subset=["x", "y"])
    r["label"] = r["請購單號"] + "｜" + r["品名"]
    series, note = _split(r, r["請購單號"].isin(_docs(f, ["R01a", "R01b"])), "x", "y", "label")
    return {"type": "scatter", "title": "庫存水位與請購量", "x": "請購時庫存 ÷ 安全存量", "y": "請購量 ÷ 安全存量",
            "series": series, "lines": [{"name": "庫存 = 安全存量 ＋ 請購量（右下方即庫存充足）", "points": [[1, 0], [8, 7]]}],
            "note": note}


def item2(t, f):
    ven = t["供應廠商資料"].set_index("廠商代號")
    # 排序：集合的順序每次執行不同，圖的排列與建置結果會跟著變（2026-12-05）
    vids = sorted({x for v in f.loc[f["異常代碼"].isin(["R02a", "R02b"]), "廠商代號"].fillna("") for x in str(v).split(";") if x})
    nodes, links = {}, []
    for vid in vids:
        nodes[vid] = {"id": vid, "name": ven.at[vid, "簡稱"] if vid in ven.index else vid, "category": "供應商"}
    # 供應商之間：共用負責人、電話、地址
    vv = ven.loc[ven.index.intersection(list(vids))]
    for kind, col in (("同負責人", "負責人"), ("同電話", "TEL(一)"), ("同址", "聯絡地址")):
        g = defaultdict(list)
        for vid, val in vv[col].items():
            val = re.sub(r"\d+樓$", "", str(val)) if col == "聯絡地址" else str(val)
            if val and not re.fullmatch(r".?(先生|小姐|太太|女士)", val):
                g[val].append(vid)
        for ids in g.values():
            links += [{"source": a, "target": b, "label": kind} for i, a in enumerate(ids) for b in ids[i + 1:]]
    # 供應商與員工：地址、電話、帳號相同；以及該員工經手的採購
    if "員工資料" in t:
        emp = t["員工資料"]
        keys = {}
        for _, e in emp.iterrows():
            for col, kind in (("聯絡地址", "同址"), ("手機", "同電話"), ("匯款帳號", "同帳號")):
                if e[col]:
                    keys[e[col]] = (e["姓名"], kind)
        for vid in vids:
            if vid not in ven.index:
                continue
            for col in ("聯絡地址", "TEL(一)", "匯款帳號"):
                hit = keys.get(ven.at[vid, col])
                if hit:
                    nodes.setdefault("E:" + hit[0], {"id": "E:" + hit[0], "name": hit[0], "category": "員工"})
                    links.append({"source": "E:" + hit[0], "target": vid, "label": hit[1]})
        buys = f[(f["異常代碼"] == "R02a") & f["主要單號"].str.startswith("A331")]
        for (vid, who), n in buys.groupby(["廠商代號", "相關人員"]).size().items():
            nodes.setdefault("E:" + who, {"id": "E:" + who, "name": who, "category": "員工"})
            links.append({"source": "E:" + who, "target": vid, "label": f"經手採購 {n} 張"})
    # 同一對節點的多條關係合併成一條線，避免標籤重疊
    merged = {}
    for lk in links:
        k = tuple(sorted((lk["source"], lk["target"])))
        labels = merged.setdefault(k, {"source": lk["source"], "target": lk["target"], "labels": []})["labels"]
        if lk["label"] not in labels:
            labels.append(lk["label"])
    uniq = [{"source": m["source"], "target": m["target"], "label": "、".join(m["labels"])} for m in merged.values()]
    return {"type": "graph", "title": "可疑關係圖譜", "nodes": list(nodes.values()), "links": uniq,
            "note": "節點為涉及異常的供應商與員工；連線標示共用的資料。可拖曳節點。"}


def item3(t, f):
    q = t["詢價報價紀錄"].copy()
    q["價"] = _n(q["報價單價"])
    # 同一詢價單可能含多個品號，落標價須與「同品號」的得標價比較
    win = q[q["得標"] == "Y"].groupby(["詢價單號", "品號"])["價"].first()
    q = q[q["得標"] != "Y"].join(win.rename("得標價"), on=["詢價單號", "品號"], how="inner")
    q["y"] = (q["價"] / q["得標價"] - 1) * 100
    q["label"] = q["詢價單號"] + "｜" + q["廠商簡稱"]
    q = q.dropna(subset=["y"]).sort_values("詢價日期")
    series, note = _split(q, q["詢價單號"].isin(_docs(f, ["R03"])), "詢價日期", "y", "label")
    return {"type": "scatter", "xType": "time", "title": "落標價高於得標價的幅度", "x": "詢價日期", "y": "落標價高於得標價（%）",
            "series": series, "note": (note + "；" if note else "") + "圍標時落標價常呈固定比例，在圖上排成水平線。"}


def item4(t, f, cfg=None):
    po = t["採購單"].copy()
    std = t["品號資料"].set_index("品號")["標準進價"].pipe(_n)
    po["y"] = (_n(po["採購單價"]) / po["品號"].map(std) - 1) * 100
    po["label"] = po["採購單號"] + "｜" + po["品名"]
    po = po.dropna(subset=["y"]).sort_values("採購日期")
    series, note = _split(po, po["採購單號"].isin(_docs(f, ["R04", "R04b"])), "採購日期", "y", "label")
    c = cfg or {"單價說明門檻": 10, "單價經理門檻": 20, "單價上限": 30, "單價下限": 30, "分類門檻": {}}
    bands = [{"y": c["單價說明門檻"], "name": f"{c['單價說明門檻']:g}%：須附核價說明"},
             {"y": c["單價經理門檻"], "name": f"{c['單價經理門檻']:g}%：須採購經理以上核准"},
             {"y": c["單價上限"], "name": f"{c['單價上限']:g}%：上限"}]
    if c["單價下限"]:
        bands.append({"y": -c["單價下限"], "name": f"−{c['單價下限']:g}%：下限（偏低）"})
    if c["分類門檻"]:
        note = (note + "；" if note else "") + "部分品號分類另訂上下限，圖上的線為全公司預設。"
    if "R30" in set(f["異常代碼"]) if len(f) else False:
        note = (note + "；" if note else "") + "本圖以標準進價為基準，紅點為 R04、R04b；偏離市場參考價的 R30 見下方異常明細（說明欄列出參考價與來源）。"
    return {"type": "scatter", "xType": "time", "title": "採購單價偏離標準進價", "x": "採購日期", "y": "偏離標準進價（%）",
            "series": series, "bands": bands, "note": note}


R16_CHECKS = [("合約到期仍下單", "到期"), ("超過合約上限", "超過合約金額上限"), ("缺罰則或保固", "罰則"),
              ("付款條件不一致", "付款條件"), ("未經法務或權限不足", "法務|權限")]


def item5(t, f):
    sub = f[f["異常代碼"] == "R16"]
    rows = [f"{r['主要單號']}｜{r['廠商名稱']}" for _, r in sub.iterrows()]
    cells = [[j, i, 1 if re.search(pat, r["說明"]) else 0] for i, (_, r) in enumerate(sub.iterrows())
             for j, (_, pat) in enumerate(R16_CHECKS)]
    n14 = int((f["異常代碼"] == "R14").sum())
    return {"type": "heatmap", "title": "合約條款風險矩陣", "x": [c for c, _ in R16_CHECKS], "y": rows, "cells": cells,
            "binary": True, "note": f"紅色格為該合約違反的條款。另有預付貨款異常（R14）{n14} 筆，見下方明細。"}


AMT_BINS = [(0, 100_000, "10 萬以下"), (100_000, 500_000, "10–50 萬"), (500_000, 2_000_000, "50–200 萬"),
            (2_000_000, float("inf"), "200 萬以上")]
TITLES = ["採購課長", "採購經理", "協理", "總經理"]


def item6(t, f, cfg=None):
    lim = (cfg or {}).get("核決上限", 100_000)
    cap = f"{lim / 1e4:g} 萬元" if lim >= 1e4 else f"{lim:,.0f} 元"
    h = _po_headers(t)
    title = t["員工資料"].set_index("姓名")["職稱"]
    h["職稱"] = h["核准人員"].map(title).fillna("其他")
    h["級距"] = pd.cut(h["金額"], [b[0] for b in AMT_BINS] + [float("inf")], labels=[b[2] for b in AMT_BINS], right=True)
    # 採購單呈現變更後金額；變更後超出原核准人權限者屬 R10，一併計入
    codes = ["R05a", "R05b", "R10"]
    bad = h["採購單號"].isin(_docs(f, codes))
    ys = [x for x in TITLES if x in set(h["職稱"])] + sorted(set(h["職稱"]) - set(TITLES))
    cells, cell_docs = [], {}
    for j, (_, _, lab) in enumerate(AMT_BINS):
        for i, ttl in enumerate(ys):
            m = (h["級距"] == lab) & (h["職稱"] == ttl)
            if m.any():  # [x, y, 違規張數, 總張數, 違規比率]；顏色依違規比率
                v, n = int((m & bad).sum()), int(m.sum())
                cells.append([j, i, v, n, round(v / n, 4)])
                if v:  # 點格子時列出這些採購單的異常（2026-12-05：原本只顯示「此圖為彙總數值」）
                    cell_docs[f"{j},{i}"] = sorted(h.loc[m & bad, "採購單號"].astype(str))
    return {"type": "heatmap", "title": "採購金額 × 核准層級", "x": [b[2] for b in AMT_BINS], "y": ys, "cells": cells,
            "cellDocs": cell_docs, "cellCodes": codes, "cellUnit": "張採購單",
            "note": "格內為「越權、自行核准或變更後未重新核准的張數／採購單總張數」，顏色越深表示違規比率越高。"
                    f"依核決權限（稽核設定），課長只能核准 {cap}以下。"}


def item7(t, f):
    """每月各日的請購張數；本項各規則的異常依各筆的發生日疊在上方，點長條列出該日該類異常。
    2026-11-26：原本只畫月底集中，其他規則（拆單、急件濫用、非營業日交易、事後補單）圖上看不到也點不到。"""
    r = t["請購單"].drop_duplicates("請購單號").copy()
    r["日"] = pd.to_datetime(r["請購日期"], format="%Y/%m/%d", errors="coerce").dt.day
    days = list(range(1, 32))
    # 本項的所有規則（拆單、急件濫用、月底集中、非營業日交易、事後補單…）依規則表順序各畫一種顏色
    from guardian.meta import RULES
    codes = [c for c, m in RULES.items() if m["func"].startswith("7.")]
    kinds = [(c, RULES[c]["name"], f"cat-{k % 6 + 1}") for k, c in enumerate(codes)]
    flagged = f[f["異常代碼"].isin(codes)]
    hit = set(flagged["主要單號"].astype(str)) | set(_docs(f, ["R06c"]))
    po = r["採購單號"].astype(str) if "採購單號" in r else pd.Series("", index=r.index)
    ok = ~(r["請購單號"].astype(str).isin(hit) | po.isin(hit))
    fd = pd.to_datetime(flagged["發生日期"], errors="coerce").dt.day
    # 一般請購的長條也帶上該日全部異常（代碼|單號），色塊太薄點不到時，點同一天的任何位置都能看到當天的異常
    every = [";".join(flagged.loc[fd == d, "異常代碼"].astype(str) + "|" + flagged.loc[fd == d, "主要單號"].astype(str)) for d in days]
    series = [{"name": "一般請購", "data": [int(((r["日"] == d) & ok).sum()) for d in days], "codes": ["*"] * len(days), "ids": every}]
    for code, name, col in kinds:
        s = flagged[flagged["異常代碼"] == code]
        dd = pd.to_datetime(s["發生日期"], errors="coerce").dt.day
        if s.empty:
            continue
        series.append({"name": name, "data": [int((dd == d).sum()) for d in days], "color": col,
                       "codes": [code] * len(days), "ids": [";".join(s.loc[dd == d, "主要單號"].astype(str)) for d in days]})
    return {"type": "bars", "title": "請購與異常在每月各日的分布", "categories": [f"{d}日" for d in days], "stack": True,
            "series": series,
            "note": "「一般請購」依請購日；異常依各筆的發生日（例如拆單與急件濫用為採購日、月底集中為請購日）。點任一天的長條可看該日的全部異常，點有顏色的部分只看該類。"}


R08_CHECKS = [("R07a", "未驗收先付款"), ("R07b", "同一發票重複付款"), ("R07c", "三單比對不符"), ("R11", "退貨未沖減應付")]


def item8(t, f):
    """各階段總額差距通常不到 1%，畫成漏斗看不出差異；改畫各類比對異常的金額，階段總額寫在註記。"""
    po = t["採購單"]
    rcv = t["進貨驗收單"]
    rcv = rcv[rcv["異動別"] == "驗收"] if "異動別" in rcv else rcv
    ap = t["應付憑單"]
    stages = [("採購", (_n(po["採購金額"]).fillna(0) + _n(po["稅額"]).fillna(0)).sum()),
              ("驗收", (_n(rcv["原幣未稅金額"]).fillna(0) + _n(rcv["原幣稅額"]).fillna(0)).sum()),
              ("立帳", (_n(ap["原幣未稅金額"]).fillna(0) + _n(ap["原幣稅額"]).fillna(0)).sum())]
    if "付款單" in t:
        pay = t["付款單"]
        stages.append(("付款", _n(pay.loc[pay["借/貸"] == "借", "本幣金額"]).fillna(0).sum()))
    flow = " → ".join(f"{k} {v / 1e8:.3f} 億" for k, v in stages)
    gap = stages[2][1] - stages[1][1]
    amt = [round(float(f.loc[f["異常代碼"] == c, "金額"].fillna(0).sum()) / 1e4, 1) for c, _ in R08_CHECKS]
    cnt = [int((f["異常代碼"] == c).sum()) for c, _ in R08_CHECKS]
    return {"type": "bars", "title": "各類比對異常涉及金額", "categories": [n for _, n in R08_CHECKS], "unit": "萬元",
            "series": [{"name": "涉及金額（萬元）", "data": amt, "color": "high", "counts": cnt,
                        "codes": [c for c, _ in R08_CHECKS]}],
            "note": f"各階段含稅總額：{flow}。立帳與驗收相差 {gap / 1e4:,.1f} 萬元（含退貨與預付沖抵），請對照下方明細。"}


def item9(t, f):
    ev = t["供應商評核紀錄"].copy()
    ev["準時"] = _n(ev["準時交貨率"].str.rstrip("%"))
    ev["驗退"] = _n(ev["驗退率"].str.rstrip("%"))
    last = ev.sort_values("評核期間").groupby("廠商代號").agg(
        簡稱=("廠商簡稱", "last"), 準時=("準時", "mean"), 驗退=("驗退", "mean"), 期間=("評核期間", "last")).reset_index()
    last["分數"] = (0.6 * last["準時"] + 0.4 * (100 - (last["驗退"] * 10).clip(upper=100))).round(1)
    bad = set(f.loc[f["異常代碼"] == "R09", "主要單號"])
    low = last.sort_values("分數").head(15)
    return {"type": "hbar", "title": "供應商信用評分（最低 15 家）", "max": 100,
            "categories": [f"{r.簡稱}" for r in low.itertuples()],
            "data": [{"value": r.分數, "level": "高" if r.廠商代號 in bad else "中" if r.分數 < 85 else "低",
                      "tip": f"準時率 {r.準時:.1f}%｜驗退率 {r.驗退:.2f}%"} for r in low.itertuples()],
            "note": "評分＝準時交貨率 × 60% ＋（100 − 驗退率 × 10）× 40%，以各季平均計算（展示用公式）。紅色為評等登錄不實的供應商。"}


def item10(t, f):
    e = t["供應商ESG評估"].copy()
    e["ci"] = _n(e["碳排放強度"])
    e["ratio"] = e["ci"] / e.groupby("廠商分類名稱")["ci"].transform("median")
    e["pen"] = _n(e["近三年環保裁罰次數"]).fillna(0) + _n(e["近三年勞動裁罰次數"]).fillna(0)
    spend = _po_headers(t).groupby("廠商代號")["金額"].sum() / 1e4 if "採購單" in t else pd.Series(dtype=float)
    e["x"] = e["廠商代號"].map(spend).fillna(0).round(1)
    e["label"] = e["廠商簡稱"] + "｜裁罰 " + e["pen"].astype(int).astype(str) + " 次"
    bad = e["廠商代號"].isin(set(f.loc[f["異常代碼"] == "R17", "主要單號"]))
    series, _ = _split(e, bad, "x", "ratio", "label")
    return {"type": "scatter", "title": "ESG 風險 × 採購金額", "x": "年度採購金額（萬元）", "y": "碳排放強度 ÷ 同類中位數",
            "series": series, "bands": [{"y": 2.5, "name": "2.5 倍：須取得 ISO 14001"}],
            "note": "右上方是採購金額大、碳排又高的供應商，優先要求改善。紅點另含裁罰、衝突礦產、行為準則等其他 ESG 缺失。"}


PERMS = ["請購", "採購", "採購核准", "驗收", "應付立帳", "付款", "廠商主檔維護"]


def item13(t, f):
    """權限群組 × 作業權限：格內為「有異常的帳號數／具此權限的啟用帳號數」。"""
    a = t["ERP使用者帳號權限"]
    a = a[a["帳號狀態"] != "停用"]
    bad = set(f["主要單號"]) if len(f) else set()
    groups = sorted(set(a["權限群組"]), key=lambda g: -int((a["權限群組"] == g).sum()))
    cells, cell_docs = [], {}
    for j, perm in enumerate(PERMS):
        for i, g in enumerate(groups):
            m = (a["權限群組"] == g) & (a[perm] == "Y")
            if m.any():
                hit = a.loc[m, "使用者帳號"].isin(bad)
                v, n = int(hit.sum()), int(m.sum())
                cells.append([j, i, v, n, round(v / n, 4)])
                if v:  # 點格子時列出這些帳號的異常（2026-12-05）
                    cell_docs[f"{j},{i}"] = sorted(a.loc[m, "使用者帳號"][hit].astype(str))
    return {"type": "heatmap", "title": "權限群組 × 作業權限", "x": PERMS, "y": groups, "cells": cells, "unit": "個帳號",
            "cellDocs": cell_docs, "cellUnit": "個帳號",
            "note": "格內為「有異常的帳號數／具此權限的啟用帳號數」，顏色越深表示異常比率越高。"
                    "同一列出現不相容的權限（例如採購與驗收）即為權限衝突。"}


BUILDERS = {1: item1, 2: item2, 3: item3, 4: item4, 5: item5, 6: item6, 7: item7, 8: item8, 9: item9, 10: item10, 13: item13}


def main_chart(no, tables, findings, cfg=None):
    fn = BUILDERS.get(no)
    if not fn:
        return None
    try:
        return fn(tables, findings, cfg) if no in (4, 6) else fn(tables, findings)
    except KeyError as e:  # 部分可執行時缺少畫圖所需的資料表
        return {"type": "none", "note": f"缺少繪製主圖所需的資料：{e}"}
