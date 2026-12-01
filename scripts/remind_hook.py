#!/usr/bin/env python3
"""agy-collab PostToolUse hook (Write|Edit): when Claude writes a deliverable or analysis code in a research
project, remind it ONCE per session per category to run the agy cross-check. Silent otherwise.
Costs a few ms; never blocks; any error -> exit 0 silently."""
import json
import os
import re
import sys
import tempfile

RULES = [  # (category, path regex, reminder)
    ("deliverable", re.compile(r"/(05_reports|07_manuscript)/|/06_exchange/[^/]*_to_"),
     "你刚写了交付类文件（报告/稿件/交付包）。按 agy-collab skill：定稿前在后台跑 `agy-collab review`（主张与证据、表述）"
     "和 `agy-collab work`（正文数字逐个对照结果表，prompts.md §8），自己继续写，结果回来逐条核实。"),
    ("results", re.compile(r"/04_results/[^/]+/README\.md$"),
     "你刚写了结果 README。按 agy-collab skill：结论要写进报告或交给别人之前，后台跑 `agy-collab review` 审查产生这些结果的"
     "分析代码（泄漏、样本流向、检验方法），必要时 `work` 核对 README 数字与结果表。"),
    ("protocol", re.compile(r"/00_admin/protocol/"),
     "你刚写了研究方案/SAP。按 agy-collab skill：让 `agy-collab ask` 在不看你结论的前提下独立出一份方案，再合并分歧。"),
    ("analysis", re.compile(r"/03_code/.+\.(py|R|r|qmd|Rmd)$"),
     "你在写分析代码。按 agy-collab skill：代码跑出结果、写进 README 或报告之前，后台跑一次 `agy-collab review`。"),
]


def main() -> None:
    data = json.load(sys.stdin)
    if os.environ.get("AGY_COLLAB_NO_REMIND"):
        return
    path = str((data.get("tool_input") or {}).get("file_path", ""))
    if "/_scratch/" in path or "/_archive/" in path:
        return
    for cat, rx, msg in RULES:
        if rx.search(path):
            break
    else:
        return
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id", "nosession")))[:80]
    mark = os.path.join(tempfile.gettempdir(), "agy-collab-remind", f"{sid}.{cat}")
    if os.path.exists(mark):
        return
    os.makedirs(os.path.dirname(mark), exist_ok=True)
    open(mark, "w").close()
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUse",
        "additionalContext": f"【agy-collab 提醒】{msg}（本会话已做过、任务很小或用户说不用时忽略。本提醒每类只出现一次。）"}},
        ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
