# -*- coding: utf-8 -*-
"""测试公用的权限表：四种虚构角色。boss 主角色，user_b 乙号，hand 只有一个项目的，别的编号都是普通群友。"""
import tempfile
from pathlib import Path

import agent_core as A

BOSS = {"who": "主角色", "name": "DemoA", "can": ["全部"]}
AUNT = {"who": "乙号", "name": "例乙", "can": ["全部"]}
HAND = {"name": "Demo", "can": ["assign", "Win小黑/示例项目甲"]}
PEOPLE = {"boss": BOSS, "user_b": AUNT, "hand": HAND}
_box = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
_n = [0]


def rooms(groups, rows={}):
    """群名单，一行一个群。groups：几个群名，或者 {群名: 编号}；rows：{群名: 那一行还写了什么}。"""
    ids = groups if isinstance(groups, dict) else {g: f"{g}@chatroom" for g in groups}
    return {room: {"name": g, **rows.get(g, {})} for g, room in ids.items()}


def settings(here=("G",), people=PEOPLE, log=print, rows={}, **more):
    """真的 Settings，存在临时目录里。"""
    _n[0] += 1
    path = Path(_box.name) / f"{_n[0]}.json"
    A.write_json(path, {"enabled": True, "people": people, "rooms": rooms(here, rows), **more})
    return A.Settings(path, log)
