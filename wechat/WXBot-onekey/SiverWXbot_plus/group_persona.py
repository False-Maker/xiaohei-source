# -*- coding: utf-8 -*-
"""小黑的人设：就一份，在群里、私聊、桌上都是它，从小助手那儿取（GET /v1/character），这里只存着上次取到的。

一个群的人设 = “你叫小黑” + 那份人设 + ``config/prompt/场合-<名字>.md``（面板里能改）。用哪份写在 agent.json 这个群那一行的 scene；
没写的用 ``场合-通用.md``；通用那份也没有，就用面板里默认的人设。

说话的语气只看对面是谁，不看在哪个群，全写在那份人设里。场合只写跟群有关的：干什么的、谁在里头、红线、字数。

人设里写着怎么跟甲号、乙号相处，群里谁是本人只认记录里的记号。
"""
import os
import re
import threading
from pathlib import Path

EVERY = 300                  # 秒，隔多久取一次
LONGEST = 3000
COMMON = "通用"

TITLE = "## 你是什么样的\n"      # 取来的是只有性格那一节的老样子，才替它补上
HEAD = """你叫小黑。

{text}
（记录里名字后面带{marks}的，就是这里说的甲号和乙号本人，没有〔〕的是群友。）

"""
HEAD_BARE = "你叫小黑。\n\n"

# 几份场合都一样的红线只在这儿写一份：场合文件里写左边那句，用的时候换成右边整条
SAME = {
    "## 红线（必须守）": """## 红线（必须守）
- 绝不编数字、参数和依据，不知道就直说。
- 不碰政治敏感、违法、色情内容；遇到就一句话岔开。
- API Key、钱包私钥、账号密码不往群里发。""",
    "- 做生意的事，谁问都不说。": "- 请勿在群里披露商业机密、未公开报价、客户资料或内部系统信息。",
}


def file_name(group):
    """群名里不能当文件名的字换掉。"""
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(group)).strip(" .") or "_"


class Character:
    """``fetch()`` 取来性格；云上还是老版本时抛出带 404 的错。

    new：小助手有没有新接口。True 有，False 是老版本，None 还没问成过。
    """

    def __init__(self, path, fetch, log=print):
        self.path, self.fetch, self.log, self.new = Path(path), fetch, log, None
        self._lock = threading.Lock()
        try:
            self.text = self.path.read_text(encoding="utf-8").strip()
        except OSError:
            self.text = ""

    def refresh(self):
        """取一次。空的、连不上、老版本，都接着用上次那份。"""
        try:
            got = self.fetch()
            self.new = True
        except Exception as ex:
            if missing(ex):
                self.new = False
            return
        got = got.strip() if isinstance(got, str) else ""
        if not got or len(got) > LONGEST or got == self.text:
            return
        with self._lock:
            tmp = self.path.with_name(self.path.name + ".tmp")
            try:
                tmp.write_text(got, encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError as ex:
                self.log(f"性格没存下来，先用着：{ex}")
            self.text = got
        self.log("小黑的性格更新了一份")

    def persona(self, scene, marks="〔甲号〕〔乙号〕"):
        return (HEAD.format(text=("" if self.text.startswith("#") else TITLE) + self.text, marks=marks or "〔甲号〕〔乙号〕") if self.text else HEAD_BARE) + scene.strip() + "\n"


def missing(ex):
    """小助手说没有这个地址：云上还是老版本。"""
    return getattr(getattr(ex, "response", None), "status_code", 0) == 404


def red_line(folder, name):
    """这个群场合里“红线”那一节：客户群做生意不说的在里面，派出去的活要整份发到群里，也得照着写。"""
    m = re.search(r"^## 红线.*\n([^#]+)", scene(folder, name), re.M)
    return f"这个群的规矩：\n{m[1].strip()}" if m else ""


def scene(folder, name):
    """这份场合写了什么。没指定、没有这份就用通用的，都没有是空的。"""
    for one in filter(None, (name, COMMON)):
        try:
            if text := (Path(folder) / f"场合-{file_name(one)}.md").read_text(encoding="utf-8").strip():
                for short, whole in SAME.items():
                    text = text.replace(short, whole)
                return text
        except OSError:
            pass
    return ""
