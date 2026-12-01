#!/bin/bash
# Trigger eval (uses YOUR Claude usage: one headless session per case; agy runs in dry-run mode).
# usage: run_case.sh <case_id> [round]      results under $AGY_EVAL_DIR (default ~/.cache/agy-collab/evals)
# all:   for id in $(python3 -c "import json;print(' '.join(c['id'] for c in json.load(open('cases.json'))))"); do ./run_case.sh $id 1 & done; wait; python3 analyze.py
E=${AGY_EVAL_DIR:-$HOME/.cache/agy-collab/evals}; S=$(cd "$(dirname "$0")" && pwd); ID=$1; R=${2:-1}; C=$E/runs/r$R/$ID; rm -rf $C; mkdir -p $C
tar xzf $S/fixture.tgz -C $C && mv $C/fixture $C/proj
P=$(python3 -c "import json,sys; print([c['prompt'] for c in json.load(open('$S/cases.json')) if c['id']=='$ID'][0])")
export AGY_COLLAB_DRYRUN=$C/agy_calls.jsonl
cd $C/proj && perl -e "alarm 1500; exec @ARGV" claude -p "$P" --output-format stream-json --verbose --max-turns 40 \
  --permission-mode auto --settings "{\"env\":{\"AGY_COLLAB_DRYRUN\":\"$C/agy_calls.jsonl\"}}" \
  < /dev/null > $C/out.ndjson 2> $C/err.log
echo "exit=$?" > $C/done
