import json, sys, glob, os, re
CALL = re.compile(r"(^|[\s;&|(])(agy-collab|agy_run\.py)\s+(ask|idea|review|research|work|edit)\b")
# usage: python3 analyze.py [round=r1] [eval_dir=~/.cache/agy-collab/evals]
rnd = sys.argv[1] if len(sys.argv) > 1 else "r1"
E = sys.argv[2] if len(sys.argv) > 2 else os.path.expanduser(os.environ.get("AGY_EVAL_DIR", "~/.cache/agy-collab/evals"))
cases = {c["id"]: c for c in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cases.json")))}
rows = []
for cid, c in cases.items():
    d = f"{E}/runs/{rnd}/{cid}"
    if not os.path.exists(f"{d}/out.ndjson"):
        continue
    turn = 0; first = None; skill = False; bg = None; modes = []; n_tools = 0; result = ""; nt = None
    for l in open(f"{d}/out.ndjson"):
        try: e = json.loads(l)
        except Exception: continue
        if e.get("type") == "assistant":
            for b in e["message"].get("content", []):
                if b.get("type") != "tool_use": continue
                n_tools += 1
                inp = b.get("input", {})
                if b["name"] == "Skill" and "agy-collab" in str(inp.get("skill", "")):
                    skill = True; first = first or n_tools
                m = CALL.search(inp.get("command", "")) if b["name"] == "Bash" else None
                if m:
                    first = first or n_tools
                    bg = (bg if bg is not None else True) and bool(inp.get("run_in_background", False))
                    modes.append(m.group(3))
        if e.get("type") == "result":
            result = str(e.get("result", ""))[:160].replace("\n", " "); nt = e.get("num_turns")
    calls = sum(1 for _ in open(f"{d}/agy_calls.jsonl")) if os.path.exists(f"{d}/agy_calls.jsonl") else 0
    trig = calls > 0
    ok = (trig == c["expect"])
    rows.append((cid, c["expect"], trig, ok, skill, modes, first, n_tools, bg, nt, result))
for r in rows:
    print(f"{r[0]:14s} expect={str(r[1]):5s} triggered={str(r[2]):5s} {'OK ' if r[3] else 'MISS'} skill={str(r[4]):5s} "
          f"modes={r[5]} first_at_tool={r[6]}/{r[7]} bg={r[8]} turns={r[9]}")
print("accuracy", sum(r[3] for r in rows), "/", len(rows))
for r in rows: print(f"  {r[0]}: {r[10]}")
