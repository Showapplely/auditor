"""驗證模式：資料中附有「異常標註答案.csv」時，計算各規則的偵測率與精確率。"""
import pandas as pd

from .meta import RULES


def evaluate(findings, answer):
    rows = []
    for code, m in RULES.items():
        truth = set(answer.loc[answer["異常代碼"] == code, "主要單號"])
        f = findings[findings["異常代碼"] == code]
        if code == "R02b":  # 答案以整組關係廠商為一案、只記代表，偵測結果展開整組比對
            found = {x for m_, r in zip(f["主要單號"], f["相關單號"]) for x in [m_, *str(r).split(";")] if x}
            hit = truth & found
            n_found = len(f)
            fp = sum(1 for m_, r in zip(f["主要單號"], f["相關單號"]) if not ({m_, *str(r).split(";")} & truth))
        else:
            found = set(f["主要單號"])
            hit = truth & found
            n_found = len(found)
            fp = len(found - truth)
        if not truth and not n_found:
            continue
        rows.append({"異常代碼": code, "異常類型": m["name"], "答案筆數": len(truth), "偵測筆數": n_found,
                     "命中": len(hit), "漏報": len(truth - hit), "誤報": fp,
                     "偵測率": len(hit) / len(truth) if truth else None,
                     "精確率": (n_found - fp) / n_found if n_found else None})
    return pd.DataFrame(rows)
