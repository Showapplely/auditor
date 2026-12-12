"""第 11 項：內控數位雙生模擬。

以實際採購資料重算三個制度參數調整後的「作業成本」與「估計損失」：
- 採購課長核決上限：超過者須經理以上覆核（覆核工時）；上限以下 85% 以內的採購屬拆單誘因區。
- 三家比價門檻：達門檻須詢價比價（比價工時）；未比價金額按假設比率估計多付金額。
- 單價容忍度：超過者須核價說明（核價工時）；容忍範圍內的溢價不會被審查，視為損失。
所有工時、時薪、比率皆為展示假設，於結果中列出。
"""
import numpy as np
import pandas as pd

CURRENT = {"核決上限": 100_000, "比價門檻": 100_000, "單價容忍度": 10}
RANGES = {"核決上限": (30_000, 500_000, 10_000), "比價門檻": (30_000, 500_000, 10_000), "單價容忍度": (0, 40, 1)}
ASSUME = {"高階覆核每張（分鐘）": 30, "詢價比價每案（分鐘）": 120, "核價說明每筆（分鐘）": 20, "時薪（元）": 600,
          "未比價多付比率": 0.03, "拆單誘因區": 0.85, "拆單損失比率": 0.02}
ASSUME_NOTE = ["溢價＝比標準進價貴出來的錢。有寫核價說明、被審查過的溢價，假設都能議價追回；容忍範圍內沒人審查的溢價，全部算成損失。",
               "金額落在核決上限 85%～100% 之間的採購，視為「拆單誘因區」（可能是把大單拆小來躲主管覆核），其金額的 2% 計為可能損失。",
               "未達比價門檻的採購，假設比三家比價多付 3%。",
               "模擬為靜態：假設門檻調整後，採購人員的下單金額分布不變。實際上拆單者會跟著新門檻調整金額，"
               "所以調高核決上限的效益會被高估。"]


def prepare(tables):
    po = tables["採購單"]
    amt = pd.to_numeric(po["採購金額"], errors="coerce").fillna(0)
    tax = pd.to_numeric(po["稅額"], errors="coerce").fillna(0)
    head = (amt + tax).groupby(po["採購單號"]).sum().to_numpy()
    std = pd.to_numeric(tables["品號資料"].set_index("品號")["標準進價"], errors="coerce") if "品號資料" in tables else None
    if std is not None:
        price = pd.to_numeric(po["採購單價"], errors="coerce")
        qty = pd.to_numeric(po["採購數量"], errors="coerce")
        s = po["品號"].map(std)
        ok = price.notna() & qty.notna() & s.notna() & (s > 0)
        dev = ((price - s) / s * 100)[ok].to_numpy()
        excess = ((price - s) * qty)[ok].to_numpy()
    else:
        dev = excess = np.array([])
    return {"head": head, "dev": dev, "excess": excess}


def evaluate(d, p, a=ASSUME):
    head, dev, excess = d["head"], d["dev"], d["excess"]
    lim, qt, tol = p["核決上限"], p["比價門檻"], p["單價容忍度"]
    n_review = int((head > lim).sum())
    n_quote = int((head >= qt).sum())
    n_price = int((dev > tol).sum())
    hours = (n_review * a["高階覆核每張（分鐘）"] + n_quote * a["詢價比價每案（分鐘）"] + n_price * a["核價說明每筆（分鐘）"]) / 60
    unquoted = float(head[head < qt].sum())
    leak = float(excess[(dev > 0) & (dev <= tol)].sum())
    near = float(head[(head >= lim * a["拆單誘因區"]) & (head <= lim)].sum())  # 與 R06a 相同：下緣含等於
    cost = hours * a["時薪（元）"]
    loss = unquoted * a["未比價多付比率"] + leak + near * a["拆單損失比率"]
    return {"高階覆核張數": n_review, "詢價比價案數": n_quote, "核價說明筆數": n_price, "作業工時": round(hours, 1),
            "作業成本": round(cost), "未比價金額": round(unquoted), "容忍範圍內溢價": round(leak),
            "估計損失": round(loss), "拆單誘因區金額": round(near), "總成本": round(cost + loss)}


def ranges(cur):
    """拉桿範圍（第十輪）：現行門檻超出預設範圍時（例如比價門檻 2 萬、核決上限 100 萬）擴大到包含現行門檻，
    並讓刻度對齊現行門檻；否則一打開模擬值就被壓到邊界，使用者沒動也顯示有變動。"""
    out = {}
    for k, (lo, hi, step) in RANGES.items():
        c = float(cur[k])
        lo, hi = min(lo, c), max(hi, c)
        lo = c - ((c - lo) // step) * step
        out[k] = (int(lo) if float(lo).is_integer() else lo, int(hi) if float(hi).is_integer() else hi, step)
    return out


def curve(d, p, key, points=25, rng=None, a=ASSUME):
    lo, hi, _ = (rng or RANGES)[key]
    out = []
    for x in np.linspace(lo, hi, points):
        r = evaluate(d, {**p, key: float(x)}, a)
        out.append({"x": round(float(x), 1), "作業成本": r["作業成本"], "估計損失": r["估計損失"], "總成本": r["總成本"]})
    return out


def simulate(tables, params, current=None, source=None, split=None):
    """current：現行門檻（稽核設定或上傳法規擷取），未提供者採系統預設 CURRENT；source：各門檻的來源說明；
    split：稽核設定的「拆單下緣比例」（%），拆單誘因區與 R06a 檢測用同一個比例（第十輪）。"""
    cur = {**CURRENT, **(current or {})}
    rng = ranges(cur)
    p = {}
    for k, v in cur.items():
        try:
            p[k] = float(params.get(k, v))
        except (TypeError, ValueError):
            p[k] = float(v)
        lo, hi, _ = rng[k]
        p[k] = min(hi, max(lo, p[k])) if p[k] == p[k] else float(v)  # NaN 視為未調整
    a, note = ASSUME, ASSUME_NOTE
    if split is not None and float(split) != ASSUME["拆單誘因區"] * 100:
        a = {**ASSUME, "拆單誘因區": float(split) / 100}
        note = [x.replace("85%～100%", f"{float(split):g}%～100%") for x in ASSUME_NOTE]
    d = prepare(tables)
    src = {k: (source or {}).get(k) or ("公司法規" if k in (current or {}) else "系統預設") for k in CURRENT}
    return {"參數": p, "目前制度": cur, "目前制度來源": src, "範圍": rng, "假設": a, "假設說明": note,
            "採購單數": int(len(d["head"])), "目前": evaluate(d, cur, a), "模擬": evaluate(d, p, a),
            "曲線": {k: curve(d, p, k, rng=rng, a=a) for k in CURRENT}}
