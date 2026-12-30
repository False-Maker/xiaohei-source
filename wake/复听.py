#!/usr/bin/env python3
"""真机应过、挡过的每一声，拿固件里那份 ear.cc 在 Mac 上再听一遍，看“应之前再听一遍”该定几成。只读，几秒钟。
用法：python3 复听.py [还要几成，不写是 60]
根据自有验证集调整阈值。
真机挡下来的存成 near，文件名上的分数过了门槛（90）；后面标着“又喊了一声”的，多半是挡错了。"""
import re, subprocess, sys
from pathlib import Path
H = Path(__file__).parent; bar = int(sys.argv[1]) if sys.argv[1:] else 60
rows = [l.rstrip("\n").split("\t") + [""] * 3 for l in open(H / "攒的/记录.txt", encoding="utf-8")]
rows = [r for r in rows if (m := re.search(r"-(hit|near)-(\d+)$", r[0])) and int(m[2]) >= 90 and (H / f"攒的/{r[1]}/{r[0]}.pcm").exists()]   # 第六版装上以后的，文件名里没有年份
out = subprocess.run([H / "试固件.sh", "90", "0", *(H / f"攒的/{r[1]}/{r[0]}.pcm" for r in rows)], capture_output=True, text=True, check=True).stdout
assert rows, "一段都没挑中"
got = [int(x) for x in re.findall(r"^整段再听 (\d+)", out, re.M)]; assert len(got) == len(rows)
for n, r in sorted(zip(got, rows), key=lambda x: (x[1][1], x[0])): print(f"{r[1]}\t再听 {n}\t{'挡' if n < bar else '应'}\t{r[0]}\t{r[2][:18]}\t之后：{r[3][:34]}")
for kind in ("真", "不准", "乱应"): x = [n for n, r in zip(got, rows) if r[1] == kind]; print(f"{kind} {len(x)} 声，挡掉 {sum(n < bar for n in x)}")
