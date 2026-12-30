# -*- coding: utf-8 -*-
"""群里的语音转成的字，按微信库里的编号记着：一条只转一回，存盘，重启了也还在。转是云上转的（agent_core.listen）。"""
import json
import re
import threading
from pathlib import Path

KEEP, LONG = 500, 600        # 最多记几条、一条最多多少字
BLANK = re.compile(r"\[语音(?: \d+秒)?\](?!.*\[语音)", re.S)      # wx_content 给语音留的占位，引用的在最后面
CALLED = re.compile(r"^\W*小[嘿嗨飞孩](?=[，,。！!？?\s]|$)")      # 开口喊的“小黑”，听写常听成这几个


def tidy(text):
    """要放进记录的括号里：换行、括号去掉，免得冒充别人说话。"""
    return CALLED.sub("小黑", " ".join(re.sub(r"[\[\]〔〕【】]", " ", str(text or "")).split())[:LONG])


class Voices:
    def __init__(self, path=None):
        self.path, self._lock, self.known = path and Path(path), threading.Lock(), {}
        try:
            self.known = {k: v for k, v in json.loads(self.path.read_text(encoding="utf-8")).items() if isinstance(v, str)}
        except (OSError, ValueError, AttributeError):
            pass

    def hear(self, key, listen):
        """→ 这条说的什么。没转过才 listen()，没转成它自己会抛。"""
        if key in self.known:
            return self.known[key]
        text = tidy(listen())
        if key and text:
            with self._lock:
                self.known = dict([*self.known.items(), (key, text)][-KEEP:])
                if self.path:
                    tmp = self.path.with_name(self.path.name + ".tmp")
                    tmp.write_text(json.dumps(self.known, ensure_ascii=False, indent=1), encoding="utf-8")
                    tmp.replace(self.path)
        return text

    def fill(self, rows):
        """聊天记录里转过字的语音，写上说的什么，引用着的也写。返回新的一份。"""
        def one(m):
            text = self.known.get(m.get("thing"))
            return {**m, "text": BLANK.sub(lambda _: f"[语音：{text}]", m["text"])} if text else m
        return list(map(one, rows))
