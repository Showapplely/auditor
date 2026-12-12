"""資料表關聯圖（ER 模型）與參照完整性檢查（2026-11-19）。

依本次上傳的標準表，列出各表的主鍵、外鍵與表間關聯；對每條關聯檢查參照完整性：
子表的外鍵值是否都能在父表找到（找不到者為「孤兒紀錄」）。
單號欄混有多種單別時（例如付款單的來源單號可能是應付憑單或預付單），只比對與父表同一單別（前 4 碼）的值，
其他單別另計，不算孤兒。孤兒紀錄不一定是錯誤（可能是期初資料、作廢單或其他系統的單據），需人工確認。
"""
from collections import Counter

# 各表被外鍵參照的單號欄（連線用）
PK = {"請購單": "請購單號", "詢價報價紀錄": "詢價單號", "採購單": "採購單號", "採購變更單": "採購單號", "進貨驗收單": "驗收/退貨單號",
      "退貨單": "退貨單號", "應付憑單": "憑單單號", "付款單": "付款單號", "供應廠商資料": "廠商代號", "員工資料": "員工代號",
      "品號資料": "品號", "零用金明細": "零用金單號", "廠商帳號變更紀錄": "廠商代號", "供應商評核紀錄": "廠商代號",
      "採購合約": "合約編號", "供應商ESG評估": "廠商代號", "ERP使用者帳號權限": "使用者帳號", "市場行情": "品號"}

# (子表, 子欄位, 父表, 父欄位, 說明, 只比對同單別)
RELATIONS = [
    ("請購單", "品號", "品號資料", "品號", "請購的品號", False),
    ("請購單", "請購人員", "員工資料", "姓名", "請購人員", False),
    ("詢價報價紀錄", "請購單號", "請購單", "請購單號", "詢價所依據的請購單", False),
    ("詢價報價紀錄", "廠商代號", "供應廠商資料", "廠商代號", "報價廠商", False),
    ("詢價報價紀錄", "品號", "品號資料", "品號", "詢價品號", False),
    ("詢價報價紀錄", "採購單號", "採購單", "採購單號", "得標後開立的採購單", False),
    ("採購單", "請購單號", "請購單", "請購單號", "採購所依據的請購單", False),
    ("採購單", "廠商代號", "供應廠商資料", "廠商代號", "採購對象", False),
    ("採購單", "品號", "品號資料", "品號", "採購品號", False),
    ("採購單", "採購人員", "員工資料", "姓名", "採購人員", False),
    ("採購單", "核准人員", "員工資料", "姓名", "核准人員", False),
    ("採購變更單", "採購單號", "採購單", "採購單號", "被變更的採購單", False),
    ("進貨驗收單", "採購單號", "採購單", "採購單號", "驗收所依據的採購單", False),
    ("進貨驗收單", "廠商代號", "供應廠商資料", "廠商代號", "交貨廠商", False),
    ("進貨驗收單", "驗收人員", "員工資料", "姓名", "驗收人員", False),
    ("退貨單", "來源單號", "進貨驗收單", "驗收/退貨單號", "退貨所依據的驗收單", False),
    ("退貨單", "廠商代號", "供應廠商資料", "廠商代號", "退貨廠商", False),
    ("應付憑單", "採購/預付購料單號", "採購單", "採購單號", "立帳所依據的採購單", False),
    ("應付憑單", "憑證號碼", "進貨驗收單", "驗收/退貨單號", "立帳所依據的驗收單", True),
    ("應付憑單", "廠商代號", "供應廠商資料", "廠商代號", "立帳廠商", False),
    ("付款單", "來源單號", "應付憑單", "憑單單號", "付款所沖銷的應付憑單", True),
    ("付款單", "廠商代號", "供應廠商資料", "廠商代號", "付款廠商", False),
    ("廠商帳號變更紀錄", "廠商代號", "供應廠商資料", "廠商代號", "變更帳號的廠商", False),
    ("供應商評核紀錄", "廠商代號", "供應廠商資料", "廠商代號", "受評廠商", False),
    ("採購合約", "廠商代號", "供應廠商資料", "廠商代號", "簽約廠商", False),
    ("供應商ESG評估", "廠商代號", "供應廠商資料", "廠商代號", "受評廠商", False),
    ("供應廠商資料", "採購人員", "員工資料", "員工代號", "主要採購人員", False),
    ("ERP使用者帳號權限", "員工代號", "員工資料", "員工代號", "帳號對應的員工", False),
    ("零用金明細", "申請人員", "員工資料", "姓名", "零用金申請人", False),
    ("市場行情", "品號", "品號資料", "品號", "行情的品號", False),
]
# 各表的主鍵（唯一識別一筆資料的欄位；明細表為複合主鍵，2026-11-25）。
# 外鍵參照的是單號（PK），即單據表頭；同一張單據的多筆明細以序號等欄位區分。
PK_COLS = {"請購單": ["請購單號", "序號"], "詢價報價紀錄": ["詢價單號", "廠商代號", "品號"], "採購單": ["採購單號", "序號"],
           "採購變更單": ["採購單號", "變更版次", "序號"], "進貨驗收單": ["驗收/退貨單號", "序號"], "退貨單": ["退貨單號", "序號"],
           "應付憑單": ["憑單單號", "憑證號碼"], "付款單": ["付款單號", "借/貸", "來源單號"],
           "廠商帳號變更紀錄": ["廠商代號", "變更日期"], "供應商評核紀錄": ["評核期間", "廠商代號"],
           "供應商ESG評估": ["評估年度", "廠商代號"], "市場行情": ["品號", "行情日期"]}
EXAMPLES = 10


def _vals(df, col):
    s = df[col].astype(str).str.strip()
    return s[(s != "") & (s.str.lower() != "nan") & (s != "-")]


def model(tables):
    names = sorted(set(PK) | set(tables), key=lambda n: list(PK).index(n) if n in PK else 99)
    fks = Counter()
    rels = []
    for child, ccol, parent, pcol, desc, same_prefix in RELATIONS:
        r = {"子表": child, "子欄位": ccol, "父表": parent, "父欄位": pcol, "說明": desc}
        if child not in tables or parent not in tables:
            r["狀態"] = "缺少" + "、".join(n for n in (child, parent) if n not in tables)
            rels.append(r)
            continue
        cdf, pdf = tables[child], tables[parent]
        if ccol not in cdf or pcol not in pdf:
            r["狀態"] = "缺少欄位"
            rels.append(r)
            continue
        fks[(child, ccol)] += 1
        keys = set(_vals(pdf, pcol))
        vals = _vals(cdf, ccol)
        other = 0
        if same_prefix:
            prefixes = {k[:4] for k in keys}
            mask = vals.str[:4].isin(prefixes)
            other = int((~mask).sum())
            vals = vals[mask]
        miss = vals[~vals.isin(keys)]
        per_parent = vals[vals.isin(keys)].value_counts()
        # 子表以單號＋序號為一筆時，同一單號會出現多列；基數以「不重複的子表單據」計
        own = PK.get(child)
        if own and own in cdf and own != ccol:
            uniq = cdf.loc[vals.index, [own, ccol]].drop_duplicates()
            per_parent = uniq[uniq[ccol].isin(keys)][ccol].value_counts()
        r.update({"狀態": "已檢查", "參照筆數": int(len(vals)), "孤兒筆數": int(len(miss)), "其他單別": other,
                  "孤兒例": sorted(set(miss))[:EXAMPLES], "孤兒值數": int(miss.nunique()),
                  "基數": "1：N" if len(per_parent) and int(per_parent.max()) > 1 else "1：1",
                  "最多子筆數": int(per_parent.max()) if len(per_parent) else 0,
                  "父表未被參照": int(len(keys - set(vals)))})
        rels.append(r)
    out = []
    for n in names:
        df = tables.get(n)
        out.append({"名稱": n, "有資料": df is not None, "筆數": int(len(df)) if df is not None else 0,
                    "主鍵": PK.get(n, ""), "主鍵欄位": PK_COLS.get(n, [PK[n]] if n in PK else []), "外鍵": [c for (t, c) in fks if t == n],
                    "欄位": [str(c) for c in df.columns if not str(c).startswith("_")] if df is not None else []})
    checked = [r for r in rels if r["狀態"] == "已檢查"]
    return {"表": out, "關聯": rels,
            "摘要": {"資料表": sum(t["有資料"] for t in out), "關聯": len(checked),
                   "有孤兒的關聯": sum(r["孤兒筆數"] > 0 for r in checked), "孤兒筆數": sum(r["孤兒筆數"] for r in checked)}}
