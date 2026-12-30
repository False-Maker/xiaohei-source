# -*- coding: utf-8 -*-
"""按了发送、服务器却没收到的话（刚好掉线、被踢），等连上了补发一遍。

送没送到看微信库：送到的有服务器给的编号，没送到的没有编号、状态是 5。要不要补全从库里现算，不另外记，所以重启也不会漏、不会补重：
同一句话后来送到过，就算补上了；补过还是没送到的，库里会多一条没送到的，照条数隔得越来越久，三次还不行就算了。
只补文字。图和文件没送到，发的那头当场就知道，见 wxauto_compat 的 _refused。
"""
import hashlib
import json
import time
from datetime import timedelta
from pathlib import Path

from agent_core import write_json

EVERY = 60                       # 秒：多久看一遍
KEEP = 3600                      # 秒：过了这么久的不补了，补出来也没头没脑
WAITS = (60, 300, 900)           # 秒：第几次没送到以后，隔多久再补
FAILED = 5


class Once:
    """带话不补。回车前只存会话和文字合起来的指纹，不存原文、意图或确认。只在界面锁内写。"""
    def __init__(self, folder):
        self.path = Path(folder) / "no_retry.json"

    @staticmethod
    def key(user, text):
        return hashlib.sha256((user + "\0" + text.replace("\r\n", "\n").strip()).encode()).hexdigest()

    def read(self):
        try:
            entries = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return {k: t for k, t in entries.items() if t > time.time()}

    def mark(self, user, text):
        # 即使回车后进程立刻退出，下一次连上也不会补。跨过整个可补窗口。
        write_json(self.path, {**self.read(), self.key(user, text): time.time() + KEEP * 2})


def due(rows, now):
    """一个会话最近的话，旧的在前，自己的带 state (状态, 服务器编号) → 该补的 [原文]，早没送到的在前。"""
    mine = {}
    for m in rows:
        if m["me"] and m["kind"] == "text" and m.get("state") and m["own"].strip():
            mine.setdefault(m["own"], []).append(m)
    out = []
    for text, same in mine.items():
        sent = max((i for i, m in enumerate(same) if m["state"][1]), default=-1)
        lost = same[sent + 1:]
        if lost and all(m["state"][0] == FAILED for m in lost) and len(lost) <= len(WAITS) \
                and now - lost[0]["time"] <= timedelta(seconds=KEEP) and now - lost[-1]["time"] >= timedelta(seconds=WAITS[len(lost) - 1]):
            out.append((lost[0]["time"], text))
    return [text for _, text in sorted(out, key=lambda x: x[0])]
