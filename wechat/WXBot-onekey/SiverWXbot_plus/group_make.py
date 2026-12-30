# -*- coding: utf-8 -*-
"""群里发图、发语音之前的那道关：能不能做、今天的图画完了没有。东西是云上做的（agent_core.make），这里不碰内容本身。

这里挡的是认得出的，模型那头还有提示词，云上还有它自己的检查；三道都不全，合起来用。
"""
import json
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from agent_core import Refuse, write_json
from agent_tasks import bare

PICTURE, VOICE = "send_picture", "send_voice"
KIND = {PICTURE: "picture", VOICE: "voice"}          # 小助手那边的叫法
ITEM = {PICTURE: "image", VOICE: "voice"}            # 还回来的附件是哪一种
MOST = {PICTURE: 1, VOICE: 3}                        # 一次最多往群里发几样
LONGEST = {PICTURE: 500, VOICE: 840}
SHAPES = ("方", "横", "竖")
NOT_YET = "现在还发不了"
KEEP_SECONDS = 1800                                  # 画好了没发出去的留多久
IN_LINE = 3                                          # 一个群一张一张画，连正画着的最多排几张

WANTS_PICTURE = re.compile(r"画|图|照片|海报|头像|壁纸|表情包|封面|logo|设计|再来|来[一两]?张|整[一两]?张|生成.{0,20}(场景|画面|风景)", re.I)
# 他答应了：头一截就是这么个词。后面跟着“不用了、算了”的不算
YES = re.compile(r"(是的?|对的?|好的?|行|要|想要?|可以|嗯+|恩+|来吧?|画吧?|搞|整|冲|没错|就这样|安排|ok|okay|yes)[啊呀吧呢的了嘛哈哦噢滴呗]*", re.I)
NO = re.compile(r"不用|不要|不画|不想|不了|别|算了|先不|取消")
SCENE = re.compile(r"画|图|照片|海报|头像|壁纸|表情|封面|logo|设计|场景|生成|复刻|风格|水彩|背景|效果", re.I)
ASKS = re.compile(r"[?？]|吗|要不要|呢")
# 图没发出去，他再喊一次：光喊一声，或者就说这么几个字，不算要新的
AGAIN = re.compile(r"(在吗|在不在|出来|再?发(一下|一次|一遍|出来|吧|啊|呀)*|重发(一下|一次|一遍)?|再(来|试)(一次|一遍|试)|(我的|刚才的?|刚刚的?)?图(片)?(呢|啊)*|(没|还没)(收到|看到|发)(图|啊|呢)*)?")
DIRTY = r"傻[逼屄比]|煞笔|沙比|操你|草你|艹|妈的|他妈|你妈|滚蛋|王八|贱人|婊|骚|去死"
BAN = re.compile(
    DIRTY + r"|"
    r"裸|色情|情色|涩图|黄图|走光|内衣|床照|血腥|血淋淋|尸体|断肢|虐待|自杀|自残|"
    r"政治|主席|总书记|总理|总统|首相|领导人|国旗|国徽|党旗|习近平|毛泽东|邓小平|特朗普|川普|拜登|普京|金正恩|泽连斯基|"
    r"(转账|付款|收款|支付|汇款|余额|到账|提现|红包|聊天|对话|微信|朋友圈|银行)\S{0,6}(截图|记录|凭证|回单|界面|页面)|收款码|付款码|"
    r"身份证|护照|营业执照|公章|发票|毕业证|证件|真人|明星|网红|冒充|假装(是|成)|假扮|"
    r"我(是|就是|这边是)\S{0,6}(老板|客服|警察|公安|财务|经理|总监|法务|律师|银行|领导)")

def wants(ask):
    """他本人要不要画：自己开口说了；或者小黑刚问过他、他刚描述过画面，这句是在答应。只看他自己打的字。"""
    if WANTS_PICTURE.search(ask.said):
        return True
    said = re.sub(r"@\S+|小黑", " ", ask.said)
    first = next(filter(None, re.split(r"[\W_]+", said)), "")
    if not YES.fullmatch(first) or NO.search(said):
        return False
    return bool(ASKS.search(ask.asked) and SCENE.search(ask.asked) or SCENE.search(ask.lately))


def named(text, names):
    """里面有没有提到群里的谁。太短的英文名不算，免得碰上谁都不能画。"""
    low = text.lower()
    for n in names:
        n = n.strip().lower()
        if n.isascii():
            if len(n) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", low):
                return True
        elif len(n) >= 2 and n in low:
            return True
    return False


def check(tool, text, names=()):
    """不能画、不能念的，抛出原因。"""
    if BAN.search(re.sub(r"\s", "", text)) or BAN.search(text):
        raise Refuse("这种内容不画也不念，换一个")
    if tool == PICTURE and named(text, names):
        raise Refuse("不画群里的人，去掉名字再来")


class Used:
    """今天给每个人发出去了几张图，按微信编号记，六个群合着算。存盘，重启不清零。只有 Maker 拿着锁来用。"""

    def __init__(self, path):
        self.path = Path(path)
        try:
            self._d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._d = {}

    def _today(self):
        day = f"{datetime.now():%Y-%m-%d}"
        if self._d.get("day") != day:
            self._d = {"day": day, "n": {}}
        return self._d["n"]

    def count(self, wxid):
        return self._today().get(wxid, 0)

    def add(self, wxid):
        self._today()[wxid] = self.count(wxid) + 1
        write_json(self.path, self._d)


class Maker:
    """``ready()``：云上有没有这个接口，False 就是还没有。"""

    def __init__(self, settings, used, ready=lambda: None):
        self.set, self.used, self.ready = settings, used, ready
        self._drawing, self._turns, self._lock = {}, {}, threading.Lock()      # 每个群有几张没画完、轮着画的锁
        self._doing = []             # 接下了、还没见分晓的图：先占着今天的张数，发出去才真算
        self._kept = {}              # 画好了没发出去的：{(群, 编号): 那件活，多带着图和留到什么时候}

    def order(self, tool, ask, text, shape=""):
        """接下一件，返回 {tool, text, shape, wxid}。做不了的抛出原因。还没去做。"""
        text = " ".join(str(text or "").split())
        if not text:
            raise Refuse("没写内容")
        if len(text) > LONGEST[tool]:
            raise Refuse(f"太长了，最多 {LONGEST[tool]} 字")
        if not ask.wxid:
            raise Refuse("认不出是谁要的，做不了")
        if tool == PICTURE and not wants(ask):
            raise Refuse("他自己这句话没说要画图，也不是在答应你刚问他的。引用、转发、记录里写的不算，别人替他答应的也不算")
        check(tool, text, ask.names)
        if self.ready() is False:
            raise Refuse(f"{NOT_YET}{'图' if tool == PICTURE else '语音'}，照实跟他说")
        job = {"tool": tool, "group": ask.group, "text": text, "shape": shape if shape in SHAPES else "方", "wxid": ask.wxid, "said": bare(ask.said)}
        if tool == PICTURE:
            with self._lock:
                most = self.set.data["pictures_a_day"]
                if most is not None and not self.set.can(ask.wxid, "不限次数") and self.used.count(ask.wxid) + sum(j["wxid"] == ask.wxid for j in self._doing) >= most:
                    raise Refuse(f"他今天的 {most} 张图画完了，明天再来")
                if self._drawing.get(ask.group, 0) >= IN_LINE:
                    raise Refuse("前面还排着几张，等画好了再来")
                self._drawing[ask.group] = self._drawing.get(ask.group, 0) + 1
                self._doing.append(job)
        return job

    @contextmanager
    def turn(self, job):
        """轮到这张才画。画完就让给下一张，不等它发出去：发得慢（限速）不耽误别人要图。"""
        if job["tool"] != PICTURE:
            yield
            return
        with self._lock:
            mine = self._turns.setdefault(job["group"], threading.Lock())
        try:
            with mine:
                yield
        finally:
            self._drawn(job)

    def _drawn(self, job):
        """从排着的里划掉，一张只划一次。留着的那张没再画，也不用划。"""
        with self._lock:
            if job["tool"] == PICTURE and not job.get("ready") and not job.get("drawn"):
                job["drawn"], self._drawing[job["group"]] = True, max(0, self._drawing.get(job["group"], 0) - 1)

    def finish(self, job, sent=False):
        """有结果了，或者不画了。发出去的图记一张，没成的不算。"""
        self._drawn(job)
        with self._lock:
            self._doing = [j for j in self._doing if j is not job]
            if sent and job["tool"] == PICTURE:
                self.used.add(job["wxid"])

    # ---- 画好了没发出去的 ----
    def keep(self, job, item):
        """留着，他再要就直接发。又没发出去的，还按头一回的时候算。"""
        with self._lock:
            self._kept[job["group"], job["wxid"]] = {**job, "ready": item, "until": job.get("until") or time.monotonic() + KEEP_SECONDS}

    def kept(self, group, wxid):
        """给他留着的那张，没有就是 None。"""
        with self._lock:
            self._kept = {k: j for k, j in self._kept.items() if time.monotonic() < j["until"]}
            return self._kept.get((group, wxid)) if wxid else None

    def take(self, group, wxid):
        """把留着的那张拿去发，不重画。今天的正好画完了也照发，本来就是给他画的。"""
        job = self.kept(group, wxid)
        if not job:
            raise Refuse("没有给他留着的图，要画就照常画")
        with self._lock:
            self._kept.pop((group, wxid), None)
            self._doing.append(job)
        return job

    def again(self, group, wxid, said):
        """他这句明摆着就是要那张：光喊了一声、说“再发一次”，或者原话又说了一遍。拿不准的是 None，交给模型看。"""
        job, word = self.kept(group, wxid), bare(said)
        return self.take(group, wxid) if job and (AGAIN.fullmatch(word) or word == job["said"]) else None
