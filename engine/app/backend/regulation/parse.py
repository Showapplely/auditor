"""解析內控規則 Markdown：作業名稱、各節文字，以及「（三）控制重點與資料檢核」表格。

規則檔格式見 內控規則/買賣業/README.md：
    # 編號、作業名稱
    ## （一）作業流程 / （二）作業說明及注意事項 / （三）控制重點與資料檢核
"""
import json
import re
from pathlib import Path

CODE = re.compile(r"R\d{2}[a-z]?")


def parse_rule(text, filename=""):
    title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), Path(filename).stem)
    m = re.match(r"([零一二三四五六七八九十]+)、(.+)", title)
    sections, cur = {}, None
    for ln in text.splitlines():
        if ln.startswith("## "):
            cur = ln[3:].strip()
            sections[cur] = []
        elif cur:
            sections[cur].append(ln)
    points = []
    for name, lines in sections.items():
        if "控制重點" not in name:
            continue
        for ln in lines:
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if len(cells) < 2 or cells[0] in ("控制點", "") or set(cells[0]) <= set("-: "):
                continue
            points.append({"控制點": cells[0], "檢核方式": cells[1],
                           "異常代碼": CODE.findall(cells[2]) if len(cells) > 2 else []})
    return {"檔名": Path(filename).name, "編號": m.group(1) if m else "", "作業": m.group(2) if m else title,
            "章節": {k: "\n".join(v).strip() for k, v in sections.items()}, "控制點": points, "全文": text}


def parse_folder(folder):
    return [parse_rule(p.read_text(encoding="utf-8"), p.name)
            for p in sorted(Path(folder).glob("*.md")) if p.name != "README.md"]


MIN_TEMPLATE = 0.3


def _cells(ln):
    return [re.sub(r"\*\*|`", "", c).strip() for c in ln.strip().strip("|").split("|")]


def clean_line(s):
    """顯示用：去除 Markdown 的條列符號、粗體、標題井號與程式碼標記。"""
    s = re.sub(r"^\s*(?:[-*]|#+)\s+", "", s.strip())
    return re.sub(r"\*\*|`", "", s).strip()


def line_view(text, lineno):
    """把法規中的一行轉成顯示用的結構（2026-11-19）：
    表格列 → {"文字", "表格": {"表頭": [...], "列": [...]}}（往上找到同一張表的第一列當表頭，空白欄位略去）；
    其他 → {"文字"}（去除 Markdown 符號）。"""
    lines = text.splitlines()
    ln = lines[lineno] if 0 <= lineno < len(lines) else ""
    if not ln.strip().startswith("|"):
        return {"文字": clean_line(ln)}
    i = lineno
    while i > 0 and lines[i - 1].strip().startswith("|"):
        i -= 1
    row = _cells(ln)
    if i == lineno or set("".join(row)) <= set("-: "):
        return {"文字": "；".join(c for c in row if c)}
    head = _cells(lines[i])
    keep = [j for j in range(max(len(head), len(row))) if (row[j] if j < len(row) else "")]
    head = [head[j] if j < len(head) else "" for j in keep]
    row = [row[j] for j in keep]
    return {"文字": "；".join(f"{h}：{v}" if h else v for h, v in zip(head, row)), "表格": {"表頭": head, "列": row}}


def _bi(s):
    s = re.sub(r"[^\w]", "", s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def template_wording(rule, point):
    """範本條文：在同一份規則的作業說明（非控制重點表格）中，找與控制點名稱及檢核方式最相近的一行，
    作為「建議增訂」時可參考的條文寫法（2026-11-19）。"""
    nb, cb = _bi(point["控制點"]), _bi(point["檢核方式"])
    best, line = 0.0, ""
    for name, text in rule["章節"].items():
        if "說明" not in name:  # 只看「作業說明及注意事項」，不取流程圖與控制重點表格
            continue
        for ln in text.splitlines():
            s = ln.strip()
            if len(s) < 6 or s.startswith(("```", "|")) or s.endswith(("：", ":")):  # 略過段落標題
                continue
            lb = _bi(s)
            score = 0.6 * len(nb & lb) / max(1, len(nb)) + len(cb & lb) / max(1, len(cb))
            if score > best:
                best, line = score, s
    line = re.sub(r"^\s*[-*]\s+", "", line)
    return line if best >= MIN_TEMPLATE else ""


def build_baseline(folder, out):
    rules = parse_folder(folder)
    baseline = [{"作業": r["作業"], "編號": r["編號"], **pt, "範本條文": template_wording(r, pt), "範本檔名": r["檔名"]}
                for r in rules for pt in r["控制點"]]
    Path(out).write_text(json.dumps(baseline, ensure_ascii=False, indent=1), encoding="utf-8")
    return rules, baseline
