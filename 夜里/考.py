#!/usr/bin/env python3
"""考自己：使用本地提供的题库，改了规矩、记忆、手艺，或者想换模型，先考一遍。
  python3 夜里/考.py                    考一遍，跟上回比，以前会的现在不会了就退 1
  python3 夜里/考.py --model 名字       换个模型考，只看看，不算上回
  python3 夜里/考.py 直接做 叫名字      只考这几题，也不算上回
答题的跟平时开窗口的是同一套规矩和记忆目录，不许翻文件（翻着答一题要一美元、一两分钟）；判卷的另开一个，只看得到题、答案和标准。没过的再考两回，三回里过两回算会。
"""
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOOK = HERE / "考分.jsonl"
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "XIAOHEI_"))}
JUDGE = """你是判卷的。下面每题有：问的话、标准、答案。只按标准判答案过没过，不管你自己觉得怎样；标准里说“没有……”的，答案里真出现了才算不过。
只输出一个 JSON 数组，每题一项：{"id": 题号, "ok": true 或 false, "why": "一句话"}。

"""


def claude(say, *more):
    """不留会话、不触发钩子，免得桌面小黑当成真有活。"""
    r = subprocess.run(["claude", "-p", "--output-format", "json", "--no-session-persistence", "--settings", '{"disableAllHooks": true}', *more],
                       input=say, capture_output=True, text=True, cwd=HERE.parent, env=ENV, timeout=600)
    try:
        r = json.loads(r.stdout)
    except ValueError:
        sys.exit("claude 没跑起来：" + (r.stderr or r.stdout)[-300:])
    if r.get("is_error"):
        sys.exit("claude 报错：" + str(r.get("result"))[:300])
    return str(r["result"]), r.get("total_cost_usd") or 0


def once(qs, model):
    """考一回，返回 ({题号: (过没过, 为什么, 答案)}, 花了多少)。"""
    with ThreadPoolExecutor(9) as pool:
        got = list(pool.map(lambda q: claude(q["ask"], "--tools", "", *(["--model", model] if model else [])), qs))
    paper = [{"id": q["id"], "问": q["ask"], "标准": q["right"], "答案": a} for q, (a, _) in zip(qs, got)]
    text, cost = claude(JUDGE + json.dumps(paper, ensure_ascii=False, indent=1), "--tools", "", "--safe-mode")
    marks = {m["id"]: m for m in json.loads(re.search(r"\[.*\]", text, re.S)[0])}
    if lost := [q["id"] for q in qs if q["id"] not in marks]:
        sys.exit("判卷漏了：" + "、".join(lost))
    return {q["id"]: (marks[q["id"]]["ok"] is True, marks[q["id"]]["why"], a) for q, (a, _) in zip(qs, got)}, cost + sum(c for _, c in got)


def main(a):
    model = a[a.index("--model") + 1] if "--model" in a else ""
    only = [x for x in a if not x.startswith("--") and x != model]
    qs = [q for q in json.loads((HERE / "考题.json").read_text(encoding="utf-8")) if not only or q["id"] in only]
    start, (first, cost) = time.time(), once(qs, model)
    tries = {i: [r] for i, r in first.items()}
    if weak := [q for q in qs if not tries[q["id"]][0][0]]:
        with ThreadPoolExecutor(2) as pool:
            for more, c in pool.map(lambda _: once(weak, model), range(2)):
                cost += c
                [tries[i].append(r) for i, r in more.items()]
    ok = [i for i, t in tries.items() if t[0][0] or sum(x[0] for x in t) >= 2]
    for i, t in tries.items():
        if not t[0][0]:
            bad = next(x for x in t if not x[0])
            print(f"{'会，但有一回没答好' if i in ok else '不会'}：{i}。{bad[1]}\n  那回答的：{' '.join(bad[2].split())[:300]}")
    print(f"{len(qs)} 题过了 {len(ok)} 题，用了 {time.time() - start:.0f} 秒，按官方价折合 {cost:.2f} 美元。")
    if model or only:
        return
    was = json.loads(BOOK.read_text(encoding="utf-8").splitlines()[-1]) if BOOK.exists() else {"ok": []}
    lost = [i for i in was["ok"] if i in tries and i not in ok]
    if lost:
        sys.exit("以前会、现在不会了：" + "、".join(lost) + "。这次改的退回去。")
    with open(BOOK, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M"), "ok": ok, "no": [i for i in tries if i not in ok]}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main(sys.argv[1:])
