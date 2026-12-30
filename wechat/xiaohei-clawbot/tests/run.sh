#!/bin/bash
# 每一类单开一个进程，同时跑。全过退出码是 0
cd "$(dirname "$0")" || exit 1
out=$(mktemp -d); bad=0
for c in $(grep -oP '^class \K\w+(?=\((\w*Case|unittest\.TestCase)\))' test_*.py -h | grep -vxE "(Media|Bound)?Case"); do
  f=$(grep -lP "^class $c\(" test_*.py | head -1)
  (timeout 100 ../venv/bin/python -B -m unittest "$(basename "$f" .py).$c" > "$out/$c" 2>&1; echo $? > "$out/$c.code") &
done
wait
for f in "$out"/*.code; do
  c=${f%.code}; echo "$(basename "$c")：$(grep -E '^(OK|FAILED|Ran)' "$c" | tr '\n' ' ')"
  [ "$(cat "$f")" = 0 ] || { bad=1; grep -vE '^\s*$|[~^]{6,}|RuntimeWarning' "$c" | tail -"${1:-45}"; }
done
rm -rf "$out"; exit $bad
