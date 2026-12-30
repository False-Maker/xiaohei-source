# -*- coding: utf-8 -*-
"""小黑认识的人：甲号、乙号以外的，一人一行，放在大脑那儿（GET /v1/people），桌上和微信用的是同一份，这里只存着上次取到的。

一行是 {"name": 咱们怎么叫, "nick": 微信昵称, "id": 微信编号, "about": 什么人、怎么相处}，昵称和编号可能是空的。
这份只管认人；能叫小黑动什么、甲号 和乙号是谁，照旧只看 agent.json 的 people。
认人只认编号，昵称谁都能改：没编号的不带〔〕，只当资料。怎么用在提示词里，见 agent_core 的 mark、_whois、_mentioned。
"""
import json
from pathlib import Path

from agent_core import TAKEN, flat, write_json


def tidy(rows):
    """收拾成四样都有的字。叫甲号、乙号、机器人的不要：〔〕里这几个字有别的意思，别让人顶了。"""
    out = [{key: flat(p.get(key)) for key in ("name", "nick", "id", "about")} for p in rows if isinstance(p, dict)]
    return [p for p in out if p["name"] and p["name"] not in TAKEN]


class Known:
    """``fetch()`` 给出 [一行一个人]，没连着是 None。"""

    def __init__(self, path, fetch, log=print):
        self.path, self.fetch, self.log = Path(path), fetch, log
        try:
            self.rows = tidy(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            self.rows = []

    def refresh(self):
        """取一次。没连着、取不到、那头还没有这个接口，都接着用上次那份；空的列表是真没有。"""
        try:
            got = self.fetch()
        except Exception:
            return
        if not isinstance(got, list) or (rows := tidy(got)) == self.rows:
            return
        self.rows = rows
        try:
            write_json(self.path, rows)
        except OSError as ex:
            self.log(f"认识的人没存下来，先用着：{ex}")
        self.log(f"认识的人更新了一份，{len(rows)} 个")
