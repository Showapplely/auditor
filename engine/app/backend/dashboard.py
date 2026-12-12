"""把規則引擎的偵測結果整理成每一項的儀表板資料（JSON）。

每項固定版型：風險燈號與分數、指標卡、圖表資料、異常明細、改善建議。
有標註答案時另計算「驗證」欄（開發核對用，網站不顯示；見 scripts/check_detection.py）。
第 11 項（數位雙生模擬）於 P2 實作；第 12 項（自主稽核代理人）依序執行第 1–10 項、第 13 項與其他，彙整結果。
"""
import math

import pandas as pd

from explore import explore
from guardian.evaluate import evaluate
from guardian.meta import RULES
from item_charts import main_chart
from items import ITEMS, OTHER_CODES
from simulate import simulate

MAX_ROWS = 500  # 只用於第 2 項的人員 × 廠商比對表；異常明細全部送出（2026-12-05）
ITEM_BY_NO = {it["no"]: it for it in ITEMS} | {
    0: dict(no=0, name="其他（付款控管）", desc="匯款帳號變更、支票、零用金", codes=OTHER_CODES)}


def level_of(score):
    return "高" if score >= 70 else "中" if score >= 40 else "低"


def item_score(df):
    """單項風險分數＝最高單筆風險分數 × 90% ＋ 筆數加分（1.5 × log2（1＋筆數），最多 10）。

    2026-11-25 改：原為最高單筆＋3 × log2（1＋筆數）並封頂 100，完整範例有 3 項同為 100 分而分不出高下。
    新公式在異常變多或變嚴重時不會下降，且最大值自然是 100（單筆 100 分且達 101 筆以上），不需要封頂。"""
    if df.empty:
        return 0.0
    return round(0.9 * float(df["風險分數"].max()) + min(10.0, 1.5 * math.log2(1 + len(df))), 1)


def rule_level(code, rows=None):
    """規則的風險等級：預設等級與該規則各筆異常的等級取最高（2026-11-26 第十二輪：R04、R30 有單筆為高，規則仍標中）。"""
    lv = RULES[code]["level"]
    if rows is not None and len(rows) and "風險等級" in rows:
        lv = min([lv, *rows["風險等級"].dropna().tolist()], key="高中低".index)
    return lv


def level_range(rows):
    """這條規則各筆異常實際出現的等級（高→低）；有兩種以上時網站一起顯示（2026-11-26）。"""
    if rows is None or not len(rows) or "風險等級" not in rows:
        return []
    have = set(rows["風險等級"].dropna())
    return [k for k in "高中低" if k in have]


def merged(session, nos, fallback):
    """彙整多個項目的異常：直接合併各項執行時的結果（2026-11-26 第十二輪），同一筆異常的分數與單項執行時相同。

    原本重新執行全部規則，「同一人員或廠商出現在 3 種以上異常」的加分依範圍而不同，同一筆在單項與全部執行的分數不一致。
    沒有各項結果（例如舊的工作階段）時回傳 fallback。"""
    dfs = [session.item_dfs[n] for n in nos if n in session.item_dfs]
    if not dfs:
        return fallback
    df = pd.concat(dfs, ignore_index=True).drop_duplicates(["異常代碼", "主要單號"])
    return df.sort_values(["風險分數", "金額"], ascending=False).reset_index(drop=True)


ITEM_WEIGHT = {"高": 3, "中": 2, "低": 1}
AGENT_NOTE = ("整體風險＝各項風險分數的加權平均：重要（可能造成較大損失）的項目佔比較重。各項權重依其規則中最高的風險等級：高 3、中 2、低 1；"
              "資料不足而未執行的項目不列入（展示用公式）。分數 70 以上為高風險、40 以上未滿 70 為中風險。")


def item_weight(codes):
    return max((ITEM_WEIGHT[RULES[c]["level"]] for c in codes), default=1)


def agent_score(parts):
    """第 12 項整體風險：各項分數依權重加權平均（只算有執行的項目）。"""
    ws = [(item_weight(ITEM_BY_NO[p["項次"]]["codes"]), float(p["風險"]["分數"])) for p in parts if p["狀態"] != "資料不足"]
    total = sum(w for w, _ in ws)
    return round(sum(w * s for w, s in ws) / total, 1) if total else 0.0


def _clean(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.strftime("%Y/%m/%d")
    return v


def _rows(df, cols):
    """異常明細全部送出（2026-12-05）：原本每項只送前 500 筆，筆數統計卻用全部，
    超過 500 筆時點規則、月份、廠商、圖上的點都列不出排在後面的異常，匯出 CSV、抽樣母體與排除誤報的重算也不完整。
    畫面上的明細表另限顯示筆數（item.js），不影響篩選與匯出。"""
    return [{c: _clean(r[c]) for c in cols} for _, r in df[cols].iterrows()]


def _top(df, col, label, n=10):
    s = df[col].fillna("").astype(str).str.split(";").explode()
    s = s[s != ""]
    return [{label: k, "筆數": int(v)} for k, v in s.value_counts().head(n).items()]


def material_mask(df, threshold):
    """未達重大性：有金額且低於門檻者。沒有金額的異常（例如供應商關聯）不受影響。"""
    if not threshold or df.empty:
        return pd.Series(False, index=df.index)
    return df["金額"].notna() & (df["金額"] < threshold)


def audit_span(tables):
    """查核期間＝採購單日期的最早與最晚日（與報告「查核期間」相同）；沒有採購單時為 None。"""
    po = tables.get("採購單")
    if po is None or po.empty or "採購日期" not in po:
        return None
    d = pd.to_datetime(po["採購日期"], format="%Y/%m/%d", errors="coerce").dropna()
    return (d.min(), d.max()) if len(d) else None


def build(df, codes, skipped, answer=None, vendor_name=None, materiality=0, span=None):
    """materiality：重大性門檻。未達重大性的異常仍列在明細（標示），但不計入分數、指標、圖表統計與建議。"""
    full = df.copy()
    full["未達重大性"] = material_mask(full, materiality)
    full = pd.concat([full[~full["未達重大性"]], full[full["未達重大性"]]])  # 未達重大性者排在明細最後
    df = full[~full["未達重大性"]]
    amt = df["金額"].fillna(0)
    by_rule = []
    for c in codes:
        sub = df[df["異常代碼"] == c]
        by_rule.append({"代碼": c, "名稱": RULES[c]["name"], "風險等級": rule_level(c, sub), "等級範圍": level_range(sub), "筆數": len(sub),
                        "金額": float(sub["金額"].fillna(0).sum()), "條次": RULES[c]["clause"]})
    month = df.dropna(subset=["發生日期"]).assign(月=lambda x: x["發生日期"].dt.strftime("%Y/%m"))
    trend_note = ""
    if span is not None:  # 趨勢圖只畫查核期間內的月份（2026-11-19）；期間外的異常仍計入筆數與分數
        lo, hi = span[0].strftime("%Y/%m"), span[1].strftime("%Y/%m")
        before, after = int((month["月"] < lo).sum()), int((month["月"] > hi).sum())
        if before or after:
            trend_note = (f"另有 {before + after} 筆異常的發生日期在查核期間（{span[0]:%Y/%m/%d}～{span[1]:%Y/%m/%d}）以外"
                          f"（期間前 {before} 筆、期間後 {after} 筆，例如廠商建檔日、合約日或期後付款），未畫入圖中，仍計入異常筆數與分數。")
        month = month[(month["月"] >= lo) & (month["月"] <= hi)]
    trend = [{"月份": m, "筆數": int(len(g)), "金額": float(g["金額"].fillna(0).sum())}
             for m, g in month.groupby("月")]
    vendors = _top(df, "廠商代號", "廠商代號")
    for v in vendors:
        v["廠商名稱"] = (vendor_name or {}).get(v["廠商代號"], v["廠商代號"])
    score = item_score(df)
    out = {
        # 等級不低於最高單筆（2026-11-26 第十二輪）：分數含 0.9 係數，只有一筆中風險異常時分數會落到「低」
        "風險": {"分數": score, "等級": level_of(max(score, float(df["風險分數"].max()))) if len(df) else "低"},
        "指標": {"異常筆數": int(len(df)), "涉及金額": float(amt.sum()),
               "涉及廠商數": len({x for v in df["廠商代號"].fillna("") for x in str(v).split(";") if x}),
               "涉及人員數": int(df["相關人員"].replace("", pd.NA).dropna().nunique())},
        "規則": by_rule,
        "等級分布": {k: int((df["風險等級"] == k).sum()) for k in ("高", "中", "低")},  # 依每一筆的等級（同一規則可能有兩種）
        "略過": {c: skipped.get(c, "") for c in codes if c in skipped},
        "趨勢": trend,
        "趨勢備註": trend_note,
        "高風險廠商": vendors,
        "高風險人員": _top(df, "相關人員", "人員"),
        "明細": _rows(full, ["風險分數", "風險等級", "異常代碼", "異常類型", "主要單號", "相關單號", "廠商名稱",
                           "相關人員", "發生日期", "金額", "說明", "內控條次", "建議查核方向", "未達重大性"]),
        "明細總數": int(len(full)),
        "重大性": {"門檻": materiality, "未達筆數": int(full["未達重大性"].sum()),
                "未達金額": float(full.loc[full["未達重大性"], "金額"].fillna(0).sum())},
        "建議": [{"代碼": c, "名稱": RULES[c]["name"], "建議": RULES[c]["advice"], "白話": RULES[c]["plain"]}
               for c in codes if (df["異常代碼"] == c).any()],
    }
    if answer is not None:
        ev = evaluate(full, answer)  # 偵測率以全部偵測結果計算（重大性只影響計分）
        ev = ev[ev["異常代碼"].isin(codes)]
        out["驗證"] = [{k: _clean(v) for k, v in r.items()} for r in ev.to_dict("records")]
    return out


COMPARE_FIELDS = ["聯絡地址", "電話", "匯款帳號", "負責人姓名", "負責人姓氏"]


def staff_vendor_table(det, cfg):
    """第 2 項：採購人員 × 經手供應商的基本資料比對。有任一項相同者排前面。"""
    rows = det.staff_vendor_pairs()
    for r in rows:
        r["相同項目"] = [k for k in COMPARE_FIELDS if r[k]]
        r["列入檢核"] = [k for k in r["相同項目"] if k in cfg["員工比對欄位"]]
    rows.sort(key=lambda r: (-len(r["列入檢核"]), -len(r["相同項目"]), r["採購人員"], r["廠商代號"]))
    return {"欄位": COMPARE_FIELDS, "列入檢核欄位": cfg["員工比對欄位"], "組數": len(rows),
            "有相同組數": sum(bool(r["相同項目"]) for r in rows), "列": rows[:MAX_ROWS],
            "說明": "「經手」是指採購單上的採購人員，以及廠商基本資料登錄的負責採購人員。勾選「列入檢核」的項目相同時才列為異常（R02a），"
                  "其他相同項目只供稽核人員參考；姓氏相同很常見，只比對經手該供應商的採購人員，列中風險。"}


PARTS = [*range(1, 11), 13, 0]  # 第 12 項彙整的項目


def aggregate(session, nos):
    """只彙整已執行的部分項目（2026-11-25）：建議報告只涵蓋使用者實際執行、且職位可檢視的項目。
    與第 12 項相同的計算方式（各項加權平均、合併明細），但不做非規則探勘。nos 中沒有結果的項目略過。"""
    parts = [session.results[n] for n in PARTS if n in nos and "風險" in session.results.get(n, {})]
    if not parts:
        return None
    det = session.detector
    vname = {k: v.get("簡稱", k) for k, v in det.ven.items()}
    codes = [c for p in parts for c in p.get("執行規則", [])]
    df = det.run(codes)  # 取得略過規則；異常改用各項執行時的結果
    df = merged(session, [p["項次"] for p in parts], df)
    out = build(df, codes, det.skipped, session.answer, vname, session.cfg["重大性門檻"], audit_span(session.tables))
    score = agent_score(parts)
    out["風險"] = {"分數": score, "等級": level_of(score)}
    out["評分說明"] = AGENT_NOTE
    out["各項"] = [{"項次": p["項次"], "名稱": p["名稱"], "狀態": p["狀態"], **p["風險"],
                  "權重": item_weight(ITEM_BY_NO[p["項次"]]["codes"]) if p["項次"] in ITEM_BY_NO else 1,
                  "異常筆數": p["指標"]["異常筆數"], "涉及金額": p["指標"]["涉及金額"]} for p in parts]
    return {"項次": 12, "名稱": "已執行項目彙整", "狀態": "可執行", **out}


def run_item(session, no):
    det = session.detector
    vname = {k: v.get("簡稱", k) for k, v in det.ven.items()}
    if no == 11:
        if "採購單" not in session.tables:
            return {"項次": 11, "名稱": ITEM_BY_NO[11]["name"], "待實作": "模擬需要採購單資料，請先上傳。"}
        result = {"項次": 11, "名稱": ITEM_BY_NO[11]["name"], "說明": ITEM_BY_NO[11]["desc"], "狀態": "可執行",
                  "模擬": simulate(session.tables, {}, *session.sim_current())}
        session.results[11] = result
        return result
    if no == 12:
        parts = [run_item(session, n) for n in [*range(1, 11), 13, 0]]
        parts = [p for p in parts if "待實作" not in p and "模擬" not in p]
        codes = [c for p in parts for c in p["_codes"]]
        df = det.run(codes)  # 取得略過規則；異常改用各項執行時的結果（同一筆分數與單項相同）
        df = merged(session, [p["項次"] for p in parts], df)
        out = build(df, codes, det.skipped, session.answer, vname, session.cfg["重大性門檻"], audit_span(session.tables))
        score = agent_score(parts)
        out["風險"] = {"分數": score, "等級": level_of(score)}
        out["評分說明"] = AGENT_NOTE
        try:  # 非規則異常探勘（線索，不計分）
            out["探勘"] = explore(session.tables, session.cfg, df, vname)
        except (KeyError, ValueError) as e:
            out["探勘"] = {"錯誤": f"資料不足，無法進行探勘：{e}"}
        out["各項"] = [{"項次": p["項次"], "名稱": p["名稱"], "狀態": p["狀態"], **p["風險"],
                      "權重": item_weight(ITEM_BY_NO[p["項次"]]["codes"]),
                      "異常筆數": p["指標"]["異常筆數"], "涉及金額": p["指標"]["涉及金額"]} for p in parts]
        for p in parts:
            session.results[p["項次"]] = {k: v for k, v in p.items() if k != "_codes"}
        status = "可執行" if any(p["狀態"] != "資料不足" for p in parts) else "資料不足"
        if status == "資料不足":  # 沒有任何項目能執行：不顯示「低風險」（2026-12-07）
            out["風險"] = {"分數": 0.0, "等級": "未執行"}
        result = {"項次": 12, "名稱": ITEM_BY_NO[12]["name"], "狀態": status, "_codes": codes, **out}
    else:
        it = ITEM_BY_NO[no]
        cov = next(c for c in session.coverage() if c["項次"] == no)
        codes = cov["可執行規則"]
        df = det.run(codes) if codes else det.run([])
        session.item_dfs[no] = df
        session.finding_keys[no] = {f"{c}|{m}" for c, m in zip(df["異常代碼"], df["主要單號"])}
        skipped = {**det.skipped, **{c: "缺少資料表：" + "、".join(t) for c, t in cov["略過規則"].items()}}
        mat = session.cfg["重大性門檻"]
        out = build(df, it["codes"], skipped, session.answer, vname, mat, audit_span(session.tables))
        out["主圖"] = main_chart(no, session.tables, df[~material_mask(df, mat)], session.cfg)
        if no == 2 and {"員工資料", "供應廠商資料"} <= set(session.tables):
            out["比對表"] = staff_vendor_table(det, session.cfg)
        status = cov["狀態"]
        failed = [c for c in codes if str(det.skipped.get(c, "")).startswith("無法執行")]
        if failed:  # 執行時才發現資料不符的規則（2026-11-25）：全部失敗視同資料不足，部分失敗為部分可執行
            codes = [c for c in codes if c not in failed]
            status = "部分可執行" if codes else "資料不足"
        if status == "資料不足":  # 沒有執行不等於沒有異常：不給風險等級（2026-11-25）
            out["風險"] = {"分數": 0.0, "等級": "未執行"}
        # 執行規則：實際執行的規則代碼，建議報告只彙整部分項目時使用（2026-11-25）
        result = {"項次": no, "名稱": it["name"], "說明": it["desc"], "狀態": status, "_codes": codes, "執行規則": codes, **out}
    session.results[no] = {k: v for k, v in result.items() if k != "_codes"}
    return result
