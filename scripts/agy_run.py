#!/usr/bin/env python3
"""agy-collab: run Antigravity CLI (agy, Gemini) headless as a second expert for Claude Code.

Usage (normally via the ~/.local/bin/agy-collab symlink):
    agy-collab MODE [options] -p "prompt"        # or -f prompt.md, or prompt on stdin

MODE
    ask       read-only: independent opinion / design / debugging hypothesis
    idea      read-only + web search: divergent brainstorming (many, varied, some bold ideas)
    review    read-only: critique code, analysis, report or manuscript
    research  read-only + web: literature, novelty, package/guideline facts
    work      sandboxed: may run code and write ONLY inside its run folder
    edit      may edit project files Claude assigned (commands sandboxed)

Model: frontier Gemini family at its highest effort, auto-detected from `agy models`
and cached per agy version. Per the user's rule this is ALWAYS used: --model / --effort /
AGY_COLLAB_MODEL are ignored (never run a lower effort).
Patient-level data folders are read-denied unless --allow-data is passed
(only after the user has agreed, per their medical-data rule).
Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
STATE_DIR = Path(os.environ.get("AGY_COLLAB_HOME", Path.home() / ".cache" / "agy-collab"))
STATE_FILE = STATE_DIR / "model_cache.json"
RUN_LOG = STATE_DIR / "runs.jsonl"
UPDATE_STAMP = STATE_DIR / "last_update_check"
AGY_SETTINGS = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
# The user's background for Gemini lives outside the repo (personal); a generic default is used if absent.
PROFILE_FILE = Path(os.environ.get("AGY_COLLAB_PROFILE", Path.home() / ".config" / "agy-collab" / "profile.md")).expanduser()
# Extra top-level data folder names of your own projects (one per line), also kept outside the repo.
EXTRA_DATA_NAMES_FILE = PROFILE_FILE.parent / "data_dirs.txt"
DEFAULT_PROFILE = ("做医学数据科学与生物统计研究（生存与预测模型、影像与 EHR 分析、统计分析计划、论文与报告）。"
                   "主要用 Python，报告用 LaTeX，交付对象是医生、合作者和期刊。")
FALLBACK_MODEL = "gemini-4-neon-xhigh"
EFFORT_ORDER = ["low", "medium", "high", "xhigh", "max"]
EFFORT_RE = re.compile(r"^(?P<family>.+?)-(?P<effort>low|medium|high|xhigh|max)$")
MODES = ("ask", "idea", "review", "research", "work", "edit")
# Generous: only a guard against a hung run, never a cap on thinking (the user lifted all compute limits, 2026-12-01).
DEFAULT_TIMEOUT = {"ask": "60m", "idea": "60m", "review": "60m", "research": "60m", "work": "120m", "edit": "120m"}
# Transient network failures between agy and Google (proxy chain drops the TLS handshake -> "EOF", DNS blips,
# model list not loadable -> "not recognized"). In runs.jsonl 12-02..12-09 every such failure cleared within
# 29 s (median) to 7 min (max), so retry with backoff instead of failing. Quota, "not eligible" (exit IP region)
# and "Verification Required" are not transient and are not retried.
TRANSIENT_RE = re.compile(
    r"\bEOF\b|network issue|no such host|dial tcp|connection (?:reset|refused)|i/o timeout|TLS handshake|"
    r"context deadline exceeded|not recognized as a known model|\bUNAVAILABLE\b|\b50[23]\b",
    re.I,
)
RETRY_DELAYS = (30, 60, 120, 240)  # seconds (+ jitter); ~7.5 min in total
CONTINUE_MSG = ("上一轮因网络中断而提前结束，已有的工作都还在。请从中断处继续完成原任务，"
                "然后按原任务要求的格式给出完整的最终回答。")
# Folders that hold patient-level data in the user's project layout (v1.2) and in older projects.
LAYOUT_DATA_DIRS = ["02_data", "06_exchange"]
GENERIC_DATA_NAMES = re.compile(
    r"^(raw|rawdata|raw_data|data|dataset|datasets|interim|processed|exchange|phi|private|"
    r"local_private|dicom|nifti|images|wsi)$",
    re.I,
)
SKIP_WALK = {".git", "node_modules", "__pycache__", ".venv", "venv", "_archive", ".ipynb_checkpoints",
             ".pytest_cache", ".mypy_cache", ".ruff_cache"}
NOISE_FILES = {".DS_Store"}
# Nested patient-level folders/files seen in the user's projects: 04_results/<run>/_private/,
# 04_results/<run>/local_private/, *_PRIVATE.csv, per_patient_LOCAL.csv, _scratch/<backup>/rawdata/ ...
NESTED_PRIVATE_DIR = re.compile(r"^(_?private|local_private|phi|raw|rawdata|raw_data)$", re.I)
PRIVATE_FILE = re.compile(r"_(PRIVATE|LOCAL)(\.|_|$)")
GUARD_SKIP = SKIP_WALK - {"_archive"}  # old versions can hold patient files too, so scan them


# ----------------------------------------------------------------------------- helpers
def agy_bin() -> str:
    path = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")
    if not Path(path).exists():
        sys.exit("agy-collab: agy CLI not found (expected ~/.local/bin/agy)")
    return path


def agy_version(agy: str) -> str:
    try:
        return subprocess.run([agy, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:
        return "unknown"


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def pick_frontier(lines: list[str]) -> dict:
    """First Gemini (non-orchestrator) family listed by `agy models` is the picker's top model
    (Antigravity lists its newest flagship first); choose that family's highest effort."""
    slugs = [ln.split("\t")[0].split()[0] for ln in lines if ln.strip() and not ln.startswith("Fetching")]
    fams: dict[str, list[str]] = {}
    order: list[str] = []
    for s in slugs:
        if not s.startswith("gemini-") or "orchestrator" in s:
            continue
        m = EFFORT_RE.match(s)
        fam, eff = (m["family"], m["effort"]) if m else (s, "")
        if fam not in fams:
            fams[fam] = []
            order.append(fam)
        fams[fam].append(eff)
    if not order:
        return {}
    fam = order[0]
    efforts = sorted((e for e in fams[fam] if e), key=EFFORT_ORDER.index)
    model = f"{fam}-{efforts[-1]}" if efforts else fam
    return {"family": fam, "efforts": efforts, "model": model, "all": slugs}


def resolve_model(agy: str, version: str, refresh: bool = False) -> dict:
    cache = load_json(STATE_FILE, {})
    fresh = (
        cache.get("agy_version") == version
        and time.time() - cache.get("checked_at", 0) < 24 * 3600
        and cache.get("model")
    )
    if fresh and not refresh:
        return cache
    try:
        out = subprocess.run([agy, "models"], capture_output=True, text=True, timeout=90).stdout
        info = pick_frontier(out.splitlines())
    except Exception:
        info = {}
    if not info:
        return cache if cache.get("model") else {"model": FALLBACK_MODEL, "family": "gemini-4-neon", "efforts": []}
    info.update(agy_version=version, checked_at=time.time())
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return info


def maybe_background_update() -> None:
    """Fallback for the launchd job: if no update check in 24 h, fire one detached (non-blocking)."""
    try:
        if UPDATE_STAMP.exists() and time.time() - UPDATE_STAMP.stat().st_mtime < 24 * 3600:
            return
        script = SKILL_DIR / "scripts" / "agy_update.sh"
        subprocess.Popen(["/bin/bash", str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


def user_profile() -> str:
    try:
        text = PROFILE_FILE.read_text(encoding="utf-8").strip()
        return text or DEFAULT_PROFILE
    except OSError:
        return DEFAULT_PROFILE


def find_project_root(start: Path) -> Path:
    for p in [start, *start.parents]:
        if (p / "project.toml").exists() or (p / "AGENTS.md").exists() or (p / ".git").exists():
            if p != Path.home():
                return p
    return start


def extra_data_names() -> set[str]:
    try:
        lines = EXTRA_DATA_NAMES_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {ln.strip().lower() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")}


def data_guard_paths(root: Path) -> list[Path]:
    paths: list[Path] = []
    if root == Path.home() or root == Path("/"):
        return paths
    extra = extra_data_names()
    for d in LAYOUT_DATA_DIRS:
        if (root / d).exists():
            paths.append(root / d)
    try:
        for child in root.iterdir():
            if child.is_dir() and (GENERIC_DATA_NAMES.match(child.name) or child.name.lower() in extra) and child not in paths:
                paths.append(child)
    except OSError:
        pass
    # bounded walk for nested private folders and *_PRIVATE / *_LOCAL files
    top = set(paths)
    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        keep = []
        for d in dirnames:
            p = here / d
            if d in GUARD_SKIP or p in top:
                continue
            if NESTED_PRIVATE_DIR.match(d):
                paths.append(p)
            elif len(p.parts) - base_depth < 6:
                keep.append(d)
        dirnames[:] = keep
        paths += [here / f for f in filenames if PRIVATE_FILE.search(f)]
        if len(paths) > 500:
            break
    return paths


HEADING = re.compile(r"^ {0,3}(#{1,6}) +(.*)$")
FENCE = re.compile(r"^ {0,3}(```|~~~)")
KEY_HEADING = re.compile(r"^(?:[一二三四五六七八九十\d]+[、.．]\s*)?(?:要点|全部条目索引|条目索引|索引)\s*(?:[（(].*[)）])?\s*$")


def head_and_outline(text: str, cap: int = 6000) -> tuple[str, str, list[str]]:
    """Front block of a long answer (verdict + 要点 + 索引, sub-headings included) and an outline of the
    remaining sections with line ranges for Read offset/limit. Lines are split on "\\n" only, matching
    the file written with write_text; headings inside fenced code blocks are ignored."""
    lines = text.split("\n")
    heads: list[tuple[int, int, str]] = []
    fence = False
    for i, ln in enumerate(lines):
        if FENCE.match(ln):
            fence = not fence
        elif not fence and (m := HEADING.match(ln)):
            heads.append((i, len(m[1]), m[2].strip()))
    key_level, cut = None, None
    for i, lvl, title in heads:
        if KEY_HEADING.match(title.strip("*` ")):
            key_level = lvl if key_level is None else min(key_level, lvl)
        elif key_level is not None and lvl <= key_level:
            cut = i
            break
    if key_level is not None:
        end = cut if cut is not None else len(lines)
        head, note = "\n".join(lines[:end]).rstrip(), f"以上为 L1–L{end}"
    else:
        head = text[:2500]
        head = head.rsplit("\n", 1)[0] if "\n" in head else head
        end = head.count("\n") + 1
        note = f"未找到“要点”标题，按字数截取 L1–L{end}"
    if len(head) > cap:
        head = head[:cap].rsplit("\n", 1)[0]
        end = head.count("\n") + 1
        note = f"开头部分过长，只显示 L1–L{end}"
    body = [h for h in heads if h[0] >= end]
    outline = []
    for k, (i, lvl, title) in enumerate(body):
        stop = body[k + 1][0] if k + 1 < len(body) else len(lines)
        outline.append(f"L{i + 1}–L{stop}: {'#' * lvl} {title if len(title) <= 80 else title[:80] + '…'}")
    return head, note, outline


def make_run_dir(root: Path, mode: str, name: str, override: str | None) -> Path:
    stamp = dt.datetime.now().strftime("%m%d_%H%M%S")
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", name or mode).strip("_")[:40] or mode
    if override:
        base = Path(override).expanduser().resolve()
    elif (root / "_scratch").is_dir():
        base = root / "_scratch" / "agy"
    else:
        base = STATE_DIR / "runs"
    run = base / f"{stamp}_{mode}_{slug}"
    run.mkdir(parents=True, exist_ok=True)
    return run


def find_run_dir(conv: str, root: Path) -> Path | None:
    """Reuse the folder of the run that started this conversation, so follow-ups sit next to it
    (and a `work` follow-up sees its earlier work/ files)."""
    if RUN_LOG.exists():
        for line in reversed(RUN_LOG.read_text(encoding="utf-8").splitlines()):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("conversation_id") == conv and Path(rec.get("run_dir", "")).is_dir():
                return Path(rec["run_dir"])
    for meta in [*(root / "_scratch" / "agy").glob("*/meta*.json"), *(STATE_DIR / "runs").glob("*/meta*.json")]:
        if load_json(meta, {}).get("conversation_id") == conv:
            return meta.parent
    return None


def snapshot(root: Path, limit: int = 200_000) -> dict[str, float]:
    seen: dict[str, float] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_WALK and not (Path(dirpath) == root and d in LAYOUT_DATA_DIRS)]
        for f in filenames:
            if f in NOISE_FILES or f.endswith((".pyc", ".aux", ".log", ".fls", ".fdb_latexmk", ".synctex.gz")):
                continue
            p = os.path.join(dirpath, f)
            try:
                seen[p] = os.stat(p).st_mtime
            except OSError:
                continue
            if len(seen) >= limit:
                return seen
    return seen


# ----------------------------------------------------------------------------- prompt + settings
PREAMBLE = """你是 Gemini（Google Antigravity CLI，无头模式），作为**独立的第二位专家**与 Claude Code（主导 agent）协作。
Claude 会核实你给出的每一条结论再采纳，所以事实、数字和引用请优先保证**准确、可核实**，宁可说"不确定"，也不要编。
想法和方案则欢迎发散、大胆：你和 Claude 是并行独立思考的两方，Claude 会把双方想法放在一起按理由取舍（不按来源），所以请给出你真正认为最好的方案，不必迁就常规。设想写明是设想即可。

用户背景：{profile}

运行信息
- 项目根目录：{root}
- 你的工作目录：{cwd}
- 本次模式：{mode} —— {mode_rule}
{context_rule}

数据安全（硬性要求）
{data_rule}
- 输出中不出现患者姓名、身份证号、住院号等身份字段。

回答要求
- 用中文写，Markdown；第一行用一句话给出总体结论。
- 紧接着用 `## 要点` 作标题给要点清单：最多 8 条，按对结论或决策的影响排序，每条一行（标签或严重度 + 位置 + 一句话），末尾注明详见哪一节（如"→ 二.3"）。没有会改变结论的问题就写明"无会改变结论的问题"。
- 条目（问题、想法、建议）总数超过 8 条时，要点之后用 `## 全部条目索引` 作标题再给索引：每条一行（标签 + 一句话 + 所在小节）。
- 然后用带编号的 Markdown 标题分节展开细节。Claude 会先读结论、要点和索引，再只读需要核实的小节，所以每节要能单独看懂。
- 每条判断给出证据：文件路径:行号、具体数字及其出处、或可核实的 DOI/URL；区分确定的和推测的。
- 不要客套，不要复述任务；不确定的地方直接写明需要 Claude 或用户核实什么。
- 篇幅按重要性分配：会改变结论的问题写完整（证据、原因、改法），次要问题一条一两行。
"""

# Project background: the task names the files that matter. STATUS.md / README.md hold Claude's earlier conclusions
# and in big projects run to hundreds of lines (2026-12-09: 33 of 46 runs in one project read 120-250 lines of
# STATUS, ~10-16k tokens each), so idea/ask stay independent of them and other modes read only the current state.
CONTEXT_RULES = {
    "independent": ("- 项目背景以下面的任务说明为准，需要什么文件就读任务里点名的文件；不熟悉项目约定时可以读 AGENTS.md。"
                    "不要通读 README.md、STATUS.md：里面是主导 agent 已有的结论，读了会影响你独立判断。"),
    "default": ("- 项目背景以下面的任务说明为准，需要什么文件就读任务里点名的文件。还需要了解项目时，约定看 AGENTS.md，"
                "现状只读 STATUS.md 的“当前状态”一节（不读工作日志）；不要通读 README.md。"),
}
MODE_RULES = {
    "ask": "只读。独立思考后给出你的判断、方案或假设；不能改文件、不能运行命令。如果有多种合理做法，列出取舍。",
    "idea": ("只读发散：不能改文件、不能运行命令，可用 search_web 找先例和灵感。目标是**多而不同**：给 8 个以上想法，"
             "覆盖不同角度（方法、数据与变量、研究设计、临床问题本身、结果呈现），其中至少 3 个是非常规、大胆或从别的领域借来的；"
             "不要只给教科书式的常规做法，也不必自己先筛掉看似难做的（Claude 会筛），但写明你看到的障碍。"
             "每个想法写：是什么（一句话）、为什么可能有效、需要什么数据或代价、最快怎么验证（最好是一两天内能做的小实验）、主要风险，"
             "并标注【稳妥】【值得一试】【大胆】；有文献或先例支撑的附来源，纯设想标明\"设想\"。"
             "\"要点\"清单里列你认为最值得先试的 3–5 个。"),
    "review": ("只读审查。不能改文件、不能运行命令。目的是抓错，不是把结论往保守里收：只报真正的问题，不为显得严格而凑问题，"
               "也不把正常的研究取舍写成缺陷。每条标一类：【错误】会导致错误结果或错误说法（代码 bug、泄漏、数字、口径或方法描述与实际不符），"
               "这是唯一必须改的一类；【措辞】主张与证据强度不相称，说过头或说少了都算，说过头时给一个保住主张又站得住的写法"
               "（加限定、换更精确的表述、补一个小分析），不要只建议删掉；【补充】可选改进（稳健性、敏感性分析、局限、可复现性），"
               "可放进讨论或以后做，不影响主线。每条写：位置、问题、证据、怎么改。没有【错误】就在要点里写明。"
               "最后单列一节\"已检查且未发现问题的方面\"，让 Claude 知道你的覆盖范围。"),
    "research": ("只读项目 + 联网检索。先用 search_web 找候选；再在终端里用 curl/python 调用 Crossref"
                 "（api.crossref.org/works/<DOI>）、PubMed E-utilities、Europe PMC、arXiv API 核实题名、作者、年份、期刊和摘要，"
                 "项目里已有的 PDF 可用 python（pypdf）读取。你没有直接打开网页的工具。每条事实附来源（DOI、PMID 或 URL），"
                 "并注明核实方式（API 元数据/摘要、本地 PDF、仅搜索摘要）；不要凭记忆列文献，区分\"已核实\"与\"推测\"。"
                 "只能在当前工作目录（本次 run 的 work/）里写文件，不要删除文件。"),
    "work": ("可运行代码（终端沙箱内），但**只能在当前工作目录（本次 run 的 work/ 文件夹）里写文件**；项目文件一律只读，"
             "需要的输入请读取原路径而不是复制改写。禁读目录在沙箱里会让递归扫描（pytest 收集、glob、os.walk）报 PermissionError，请把扫描范围限定在具体目录（如 `pytest tests/ --rootdir=tests -p no:cacheprovider`）。不要删除任何文件或目录（包括 __pycache__），不要用 rm。完成后报告：做了什么、产出文件（相对 work/ 的路径）、关键数字、复现命令。"),
    "edit": ("可以修改项目文件，但**只改任务里明确指派给你的文件/目录**，其他文件一律不动；不删除文件或目录（包括 __pycache__，不要用 rm）、不覆盖旧结果。"
             "命令在沙箱中运行；禁读目录会让递归扫描（pytest 收集、glob、os.walk）报 PermissionError，"
             "请把扫描范围限定在具体目录（如 `pytest tests/ --rootdir=tests -p no:cacheprovider`）。完成后逐个列出改动的文件、改了什么、为什么，以及你做过的验证。"),
}


def build_settings(mode: str, root: Path, run_dir: Path, guard: list[Path]) -> dict:
    user = load_json(AGY_SETTINGS, {})
    perms = user.get("permissions", {}) or {}
    allow = list(perms.get("allow", []) or [])
    # Headless runs cannot answer prompts, and an auto-denied "ask" can abort the final answer
    # (seen 2026-12-01: `rm -rf __pycache__` hit the user's ask list -> empty response). Deny them instead.
    deny = list(perms.get("deny", []) or []) + list(perms.get("ask", []) or [])
    ask: list[str] = []
    deny += [f"read_file({p})" for p in guard]  # deny read => deny write too
    s: dict = {"artifactReviewPolicy": "always-proceed", "allowNonWorkspaceAccess": False}
    if mode in ("ask", "idea", "review"):
        s.update(toolPermission="request-review", agentMode="", enableTerminalSandbox=True)
        deny += ["write_file(*)", "command(*)"]          # search_web still works under request-review
    elif mode == "research":
        # Headless agy does not expose read_url_content (tested 2026-12-01, any preset). Instead let it run
        # curl/python in the sandbox (network opened by the read_url grant) against Crossref / PubMed / Europe PMC /
        # arXiv APIs and local PDFs; like `work`, it may write only inside its run folder.
        s.update(toolPermission="proceed-in-sandbox", agentMode="accept-edits", enableTerminalSandbox=True)
        allow += ["read_url(*)"]
        deny += ["execute_url(*)", "download_url(*)"]
    if mode == "work":
        s.update(toolPermission="proceed-in-sandbox", agentMode="accept-edits", enableTerminalSandbox=True)
    if mode in ("work", "research"):
        allow += [f"read_file({root})"]
        try:  # file tools may not write anywhere in the project except the run folder
            protected = [c for c in root.iterdir() if c.name != "_scratch"]
        except OSError:
            protected = []
        if run_dir.is_relative_to(root):
            deny += [f"write_file({c})" for c in protected]
            scratch = root / "_scratch"
            if scratch.is_dir():
                deny += [f"write_file({c})" for c in scratch.iterdir() if c.name != "agy"]
        elif root not in (Path.home(), Path("/")):
            deny += [f"write_file({root})"]
    if mode == "edit":
        s.update(toolPermission="proceed-in-sandbox", agentMode="accept-edits", enableTerminalSandbox=True)
    s["permissions"] = {"allow": allow, "ask": ask, "deny": deny}
    return s


# ----------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(prog="agy-collab", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=MODES + ("models", "update", "status"))
    ap.add_argument("-p", "--prompt", help="task prompt (else -f file, else stdin)")
    ap.add_argument("-f", "--prompt-file")
    ap.add_argument("-C", "--cwd", default=os.getcwd(), help="project directory (default: current)")
    ap.add_argument("-n", "--name", default="", help="short run name for the folder")
    ap.add_argument("--model", default=os.environ.get("AGY_COLLAB_MODEL"))
    ap.add_argument("--effort", choices=EFFORT_ORDER)
    ap.add_argument("--timeout", help="e.g. 20m (default depends on mode)")
    ap.add_argument("--resume", metavar="CONVERSATION_ID", help="follow up in an earlier agy conversation")
    ap.add_argument("--allow-data", action="store_true", help="lift the patient-data read guard (user consent required)")
    ap.add_argument("--deny", action="append", default=[], help="extra path agy must not read (repeatable)")
    ap.add_argument("--out", help="override run folder parent")
    ap.add_argument("--max-print", type=int, default=3000,
                    help="responses longer than this print only verdict + 要点 + index + a line-numbered outline; "
                         "Claude then reads only the sections it needs from response.md (keeps its context small)")
    a = ap.parse_args()

    agy = agy_bin()
    version = agy_version(agy)

    if a.mode == "update":
        return subprocess.call(["/bin/bash", str(SKILL_DIR / "scripts" / "agy_update.sh"), "--verbose"])
    if a.mode in ("models", "status"):
        info = resolve_model(agy, version, refresh=(a.mode == "models"))
        print(f"agy {version}\nfrontier model: {info.get('model')}  (family {info.get('family')}, efforts {info.get('efforts')})")
        if a.mode == "status":
            print(f"last update check: {dt.datetime.fromtimestamp(UPDATE_STAMP.stat().st_mtime) if UPDATE_STAMP.exists() else 'never'}")
            print(f"runs logged: {sum(1 for _ in open(RUN_LOG)) if RUN_LOG.exists() else 0}  ({RUN_LOG})")
        return 0

    if a.prompt:
        task = a.prompt
    elif a.prompt_file:
        task = Path(a.prompt_file).expanduser().read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        task = sys.stdin.read()
    else:
        ap.error("no prompt given (-p, -f or stdin)")
    if not task.strip():
        ap.error("empty prompt")

    dry = os.environ.get("AGY_COLLAB_DRYRUN")  # trigger evals: record the call, skip agy
    if dry:
        with open(dry, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"time": dt.datetime.now().isoformat(timespec="seconds"), "mode": a.mode,
                                 "cwd": str(Path(a.cwd).resolve()), "name": a.name, "prompt": task[:3000]},
                                ensure_ascii=False) + "\n")
        print(f"[agy-collab] {a.mode} | SUCCESS | dry-run | 0.0 min | conversation dry-run")
        print("----- agy response -----\n（演练模式：未实际调用 agy。没有发现需要修改的问题。）")
        return 0

    maybe_background_update()

    start_dir = Path(a.cwd).expanduser().resolve()
    root = find_project_root(start_dir)
    prior = find_run_dir(a.resume, root) if a.resume else None
    run_dir = prior or make_run_dir(root, a.mode, a.name, a.out)
    n_resp = len(list(run_dir.glob("response*.md")))
    tag = f"_{n_resp + 1}" if n_resp else ""          # follow-ups: prompt_2.md / response_2.md ...
    guard = [] if a.allow_data else data_guard_paths(root)
    guard += [Path(p).expanduser().resolve() for p in a.deny]

    # model: the user's rule (2026-12-01) is ALWAYS the frontier family at its highest effort, never lower.
    # --model / --effort / AGY_COLLAB_MODEL are accepted for compatibility but ignored.
    info = resolve_model(agy, version)
    model = info.get("model") or FALLBACK_MODEL
    if a.model or a.effort:
        print(f"[agy-collab] note: 用户规定一律用最好的模型和最高推理强度，已忽略 --model/--effort/AGY_COLLAB_MODEL，使用 {model}",
              file=sys.stderr)

    agy_cwd = run_dir / "work" if a.mode in ("work", "research") else root
    agy_cwd.mkdir(parents=True, exist_ok=True)

    if guard:
        shown = [p for p in guard if p.parent == root][:8]
        rest = len(guard) - len(shown)
        data_rule = ("- 以下路径存放患者级数据，已对你禁读，不要尝试绕过（也不要用命令去读）：\n"
                     + "\n".join(f"  - {p}" for p in shown)
                     + (f"\n  - 以及另外 {rest} 处：项目中任意层级的 _private/、local_private/、raw/ 目录和文件名带 _PRIVATE、_LOCAL 的文件"
                        if rest else "")
                     + "\n- 其他位置的逐行病例文件（如逐例预测、病例级 xlsx/csv/parquet、影像 nii/dcm）同样不要打开；"
                       "只看代码、汇总结果、报告和文档。需要数据层面的信息时，写明你需要什么，由 Claude 提供汇总。")
    elif a.allow_data:
        data_rule = ("- 用户已同意本次任务读取项目数据。只读取完成任务所需的最少数据，不复制、不外传原始数据，"
                     "输出只给汇总结果。")
    else:
        data_rule = "- 不要打开任何患者级（逐行病例）数据文件；只看代码、汇总结果、报告和文档。"

    preamble = PREAMBLE.format(root=root, cwd=agy_cwd, mode=a.mode, mode_rule=MODE_RULES[a.mode], data_rule=data_rule,
                               profile=user_profile(),
                               context_rule=CONTEXT_RULES["independent" if a.mode in ("ask", "idea") else "default"])
    full_prompt = task if a.resume else f"{preamble}\n---\n任务（来自 Claude）：\n\n{task.strip()}\n"
    (run_dir / f"prompt{tag}.md").write_text(full_prompt, encoding="utf-8")

    settings = build_settings(a.mode, root, run_dir, guard)
    (run_dir / "settings.json").write_text(json.dumps(settings, ensure_ascii=False, indent=1), encoding="utf-8")

    tools: dict[str, int] = {}
    denied: list[str] = []
    err_log = run_dir / "stderr.log"

    def run_once(prompt: str, conv: str | None, timeout: str, tag: str) -> tuple[dict, int]:
        # built per call: `model` may be refreshed between network retries
        cmd = [agy, "--output-format", "stream-json", "--model", model, "--settings", json.dumps(settings, ensure_ascii=False),
               "--disable-slash-commands", "-p", prompt, "--print-timeout", timeout] + (["--conversation", conv] if conv else [])
        res: dict = {}
        with open(run_dir / "events.ndjson", "a", encoding="utf-8") as ev, \
                open(err_log, "a", encoding="utf-8") as er, \
                open(run_dir / "progress.log", "a", encoding="utf-8", buffering=1) as pg:
            pg.write(f"{dt.datetime.now():%H:%M:%S} start {tag} {a.mode} {model} in {agy_cwd}\n")
            proc = subprocess.Popen(cmd, cwd=agy_cwd, stdout=subprocess.PIPE, stderr=er, stdin=subprocess.DEVNULL,
                                    text=True, bufsize=1)
            assert proc.stdout is not None
            for line in proc.stdout:
                ev.write(line)
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if obj.get("event") == "result":
                    res = obj.get("result", {})
                elif obj.get("event") == "step_update":
                    su = obj.get("step_update", {})
                    if su.get("step_type") == "tool" and su.get("state") in ("DONE", "ERROR"):
                        name = su.get("tool_name", "?")
                        tools[name] = tools.get(name, 0) + 1
                        info = su.get("tool_info") or {}
                        msg = str((info.get("error") or {}).get("message", ""))
                        if "ermission denied" in msg or "deny rule" in msg or "denied permission" in msg:
                            denied.append(f"{name}: {msg.split('Permission denied for ')[-1][:140]}")
                        arg = json.dumps(info.get("parameters", {}), ensure_ascii=False)[:160]
                        pg.write(f"{dt.datetime.now():%H:%M:%S} {su.get('state')} {name} {arg}\n")
            rc = proc.wait()
            pg.write(f"{dt.datetime.now():%H:%M:%S} end {tag} {res.get('status', f'exit {rc}')}\n")
        return res, rc

    before = snapshot(root) if a.mode == "edit" else {}
    t0 = time.time()
    timeout = a.timeout or DEFAULT_TIMEOUT[a.mode]
    prompt, conv = full_prompt, a.resume
    retries: list[str] = []
    while True:
        err_start = err_log.stat().st_size if err_log.exists() else 0
        result, rc = run_once(prompt, conv, timeout, f"retry{len(retries)}" if retries else "main")
        if (result.get("response") or "").strip() or result.get("status") == "SUCCESS":
            break
        with open(err_log, encoding="utf-8", errors="replace") as fh:
            fh.seek(err_start)
            msg = f"{result.get('error') or ''}\n{fh.read()[-2000:]}"
        if not TRANSIENT_RE.search(msg) or len(retries) >= len(RETRY_DELAYS):
            break
        wait = RETRY_DELAYS[len(retries)] + random.uniform(0, 10)  # jitter: parallel runs fail together
        first = " ".join((result.get("error") or msg.strip().splitlines()[-1]).split())[:200]  # msg matched, so non-empty
        retries.append(f"{dt.datetime.now():%H:%M:%S} {first}")
        note = f"network error, retry {len(retries)}/{len(RETRY_DELAYS)} in {wait:.0f}s: {first}"
        print(f"[agy-collab] {note}", file=sys.stderr)
        with open(run_dir / "progress.log", "a", encoding="utf-8") as pg:
            pg.write(f"{dt.datetime.now():%H:%M:%S} {note}\n")
        time.sleep(wait)
        if "not recognized as a known model" in msg:
            model = resolve_model(agy, version, refresh=True).get("model") or model
        if result.get("conversation_id"):  # cut off mid-run: continue the same conversation, keep its work
            prompt, conv = CONTINUE_MSG, result["conversation_id"]
    recovered = False
    if not (result.get("response") or "").strip() and result.get("conversation_id"):
        # the turn ended without a final message (e.g. interrupted by a denied tool): ask once for the answer
        follow = ("上一轮在给出最终回答之前就结束了（可能被一次权限拒绝打断）。工作成果都还在。请不要再运行命令或修改文件，"
                  "直接按原任务要求的格式给出完整的最终回答。")
        r2, rc = run_once(follow, result["conversation_id"], "30m", "recover")
        if (r2.get("response") or "").strip():
            result, recovered = r2, True
    elapsed = time.time() - t0

    response = result.get("response", "") or ""
    resp_file = run_dir / f"response{tag}.md"
    resp_file.write_text(response, encoding="utf-8")
    changed: list[str] = []
    if a.mode == "edit":
        after = snapshot(root)
        changed = sorted(p for p, m in after.items() if before.get(p) != m and not p.startswith(str(run_dir)))
    elif a.mode in ("work", "research"):
        changed = sorted(str(p) for p in (run_dir / "work").rglob("*")
                         if p.is_file() and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts)

    meta = {
        "time": dt.datetime.now().isoformat(timespec="seconds"), "mode": a.mode, "project": str(root),
        "run_dir": str(run_dir), "model": model, "agy_version": version, "status": result.get("status", f"exit {rc}"),
        "error": result.get("error"), "conversation_id": result.get("conversation_id"),
        "duration_s": round(elapsed, 1), "usage": result.get("usage"), "tools": tools,
        "permission_denials": denied[:20], "denied_actions": result.get("denied_actions"), "recovered_answer": recovered,
        "network_retries": retries,
        "changed_files": changed[:200], "data_guard": [str(p) for p in guard],
    }
    (run_dir / f"meta{tag}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(RUN_LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({k: meta[k] for k in ("time", "mode", "project", "model", "status", "duration_s", "usage", "run_dir",
                                                  "conversation_id")},
                            ensure_ascii=False) + "\n")

    # concise report for Claude
    usage = result.get("usage") or {}
    print(f"[agy-collab] {a.mode} | {meta['status']} | {model} | {elapsed/60:.1f} min | "
          f"tokens {usage.get('total_tokens', '?')} | conversation {meta['conversation_id']}")
    print(f"[agy-collab] run folder: {run_dir}")
    if denied:
        print(f"[agy-collab] {len(denied)} blocked action(s) (normal when it tried something outside its mode): "
              + "; ".join(denied[:3]))
    if retries:
        print(f"[agy-collab] note: {len(retries)} transient network error(s) on the way to Google, retried automatically"
              + ("" if meta["status"] == "SUCCESS" else "; still failing — the proxy/network is down, see SKILL.md §7"))
    if recovered:
        print("[agy-collab] note: the first turn ended without an answer; recovered it with one follow-up in the same conversation")
    if changed:
        print(f"[agy-collab] files written/changed ({len(changed)}):")
        for p in changed[:40]:
            print(f"  - {p}")
    if meta["error"]:
        print(f"[agy-collab] error: {meta['error'][:800]}")
    print("----- agy response -----")
    if len(response) > a.max_print:
        # Long answer: print verdict + 要点 + index and a line-numbered outline only. Gemini's full answer stays in
        # response.md; Claude reads just the sections it will act on, so its own context stays small.
        head, note, outline = head_and_outline(response)
        print(head)
        print(f"\n…[{note}；全文 {len(response)} 字、{response.count(chr(10)) + 1} 行，在 {resp_file}。"
              f"不要整篇读：按要点只读需要核实的小节（Read 加 offset/limit）]")
        if outline:
            print("其余小节（起止行号）：")
            print("\n".join(outline[:60]))
            if len(outline) > 60:
                print(f"…另有 {len(outline) - 60} 个小节未列出")
    else:
        print(response)
    return 0 if meta["status"] == "SUCCESS" else 1


if __name__ == "__main__":
    sys.exit(main())
