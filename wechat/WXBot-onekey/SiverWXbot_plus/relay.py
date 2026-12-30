"""私聊带一句新话。两种私聊共用辨认和隐私检查；不引入微信窗口，也不把带话交给派活。

原来“把刚才那条发到…”仍归 pass_on。只有明确说要接群里上文时才拟稿；是否发、往哪发和确认都不用模型。
"""
import re
import threading
import time
from collections import deque
from typing import NamedTuple

import agent_core
import agent_tasks
import group_persona
import pass_on

SECONDS = 120
YES = {"对", "确认发送"}
NO = "没发。没有等着确认的带话，要发请重新说群名和原文。"
WHICH = "没发。要带哪句话？请说“去某某群说：原文”。"
WHERE = "没发。请只说一个群的完整群名和要带的原文。"
DENIED = "没发。只能在有完整权限的本人私聊里带话。"
UNSAFE = "没发。这句话里有不适合公开或无法原样发送的内容，请换一句。"
OFF = "没发。我现在没有可用的发群通道，也不会稍后补发。"
# 不把人名、口令、卡号或被 clean 截掉尾巴的内容放回预览。原话不做 Markdown 或表情包转换。
HIDDEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
PREFIX = r"(?:(?:@?小黑|麻烦|劳驾|请|你|帮我|替我|帮忙|给我|一下|再)[，,\s]*)*"
VERB = r"(?:带|捎|传)(?:个话|一?句话?|个口信|话)|(?:说|回复?)(?:一声|声|一句话?|一下|下(?=[：:，,]))?|发(?:[个条]?消息|一?句话?|一条消息)"
# 只在指令部分吃掉空白，冒号后的换行、标点和重复空格照原文。
SAY = re.compile(PREFIX + r"(?:去|到|在|往|向|跟|给)\s*(?P<where>[^：:\n]{0,80}?)\s*(?:里面?|中)?[，,\s]*"
                 r"(?:帮我|替我|给我)?(?:跟大家|给大家|跟他们|给他们)?(?:就)?(?P<verb>" + VERB + r")(?P<rest>.*)", re.S)
POST = re.compile(PREFIX + r"(?:发到|发去|发给)\s*(?P<where>[^：:，,\n]{1,80}?)\s*(?:里面?)?(?:[，,]\s*(?:就)?说|[：:])(?P<rest>.*)", re.S)
EDIT = re.compile(r"(?:不对[，,\s]*)?(?:改成|换成|改为|改说|就说|原文是)\s*[：:]?\s*(.+)", re.S)
CHANGE = re.compile(r"(?:改发到|换到|改到|改去|换成发到)\s*(.+)")
DRAFT = re.compile(r"(?:刚才那句|刚才那条|上面那条|上面那句|按上文|根据上文|接着上文|根据群里上文)?[吧。！!]*")
VAGUE = re.compile(r"(?:点什么|什么|啥|一下|下|一句|句话|这句|那句|刚才那句|刚才那条|之前那句|随便说点什么|[.。…]+|吧|呗|吗|呢|嘛|啊)[呢吧吗？?！!。]*")
MULTI = re.compile(r"[、，,；;\n]|群(?:里|里面)?(?:和|还有|跟|及|与|或|以及|再|都|也)|所有群|几个群|各个群|两个群")


class Request(NamedTuple):
    where: str
    text: str
    draft: bool = False


class Target(NamedTuple):
    group: str                 # 配置中的名字
    room: str                  # 微信编号
    title: str                 # 本次亲眼核对的群名


class Pending(NamedTuple):
    target: Target
    text: str
    receipt: tuple             # 预览在本人私聊中的消息编号
    until: float
    account: str               # 发预览的微信账号


def preview_text(target, text):
    return (f"{pass_on.NOTE}还没发。群名：「{target.title}」\n发送原文：\n{text}\n——原文结束——\n"
            "两分钟内，下一条单独回“对”或“确认发送”才发；回“取消”就不发。")


def allowed(settings, wxid):
    who = settings.who(wxid)
    return (who in agent_core.PRIVATE and settings.private.get(who, {}).get("wxid") == wxid
            and settings.can(wxid, agent_core.ALL))


def parse(own):
    s = own.strip()
    m = SAY.fullmatch(s) or POST.fullmatch(s)
    if not m:
        return None
    where, verb = m["where"].strip(), m.groupdict().get("verb", "")
    # 转发旧消息、讨论以前说过的话，不是带新话。
    rest = m["rest"].strip()
    if "群" not in where and not where.startswith(("「", "“", "【")) and not where.endswith("组") and not re.match(r"[捎带传]", verb):
        return None
    if verb.startswith(("说", "回")) and re.match(r"[过了](?:什么|啥)|[过了].{0,20}[吗么没？?]$", rest):
        return None
    if MULTI.search(where) or not pass_on._bare(where):
        where = ""
    draft = verb.startswith("回") and bool(DRAFT.fullmatch(rest))
    text = re.sub(r"^[，,：:]\s*", "", rest).strip()
    if draft or (not rest.startswith(("：", ":")) and VAGUE.fullmatch(text)):
        text = ""
    return Request(where, text, draft)


def safe(text):
    return (not HIDDEN.search(text) and agent_core.mask(text) == text == pass_on.clean(text)[0]
            and not re.search(agent_core.WHOLE, text, re.I) and not agent_core.NAMES.search(text))


def offline(req):
    if not req.where:
        return WHERE
    if not req.text:
        return OFF if req.draft else WHICH
    if not safe(req.text):
        return UNSAFE
    return OFF + "可复制原文：\n" + req.text


def resolve(bot, where):
    """只比完整群名（可在名字后加一个“群”），不按片段、排序或改名前的名字猜。未接的同名群也算。"""
    cfg, settings = bot.config, bot.agent_set
    if (not where or MULTI.search(where) or not cfg.group_switch or cfg.group_listen_only
            or not bot.run_flag or bot.stop_requested()):
        return None
    name = where.strip('「」“”【】" ')
    names = {name, name.removesuffix("群").rstrip('」”】" ')} - {""}
    live = [(room, row["name"]) for room, row in bot.wx.rooms().items() if row["name"] in names]
    if len(live) != 1:
        return None
    room, title = live[0]
    rows = settings.data["rooms"]
    group = rows.get(room, {}).get("name")
    if (not group or not room.endswith("@chatroom") or not safe(title) or "\n" in title
            or any(r != room and d["name"] in names | {group} for r, d in rows.items())
            or group not in cfg.group or not settings.on(group) or settings.night(group)
            or not bot.wx.bound(group, room, title)):
        return None
    return Target(group, room, title)


MEMORY_HEADER = "你一直记得的："
RECENT_HEADER = "你刚在别处聊过的："
PRIVATE_HEADER = "他们俩的私事，群里不说，问起直说“这个不在这儿说”。乙号跟你说过的、你帮乙号做过的都算，还有下面列的："


FRIEND_RULES = "\0好友带话"
WORK_HEADER = "你在电脑上刚干的："
OLD_PRIVATE = {"他们俩的私事，群里不说：", "他们俩的私事，群里不说，谁问起都直说“这个不在群里说”："}


def _private_items(now):
    """按 got_now 和 Private.told 的整行格式取末段。None 表示无法核实，空列表才是没有条目。"""
    if not isinstance(now, str):
        return None
    now = now.replace("\r\n", "\n")
    if HIDDEN.search(now) or not now.startswith(MEMORY_HEADER+"\n") or re.search(r"[\x85\u2028\u2029]", now):
        return None
    lines = [line for line in now.split("\n") if line]
    if not lines or lines[0] != MEMORY_HEADER:
        return None
    # 引用标题的条目仍是条目。未知行、重复或错序的标题一律拒绝。
    headers = [line for line in lines if not (line.startswith("- ") and line[2:].strip())]
    current = ([MEMORY_HEADER, PRIVATE_HEADER], [MEMORY_HEADER, RECENT_HEADER, PRIVATE_HEADER])
    # 旧短标题只和旧版完整的工作段一起认。新格式缺字不能按旧标题放行。
    legacy = (headers[:-1] in ([MEMORY_HEADER, WORK_HEADER], [MEMORY_HEADER, RECENT_HEADER, WORK_HEADER],
                              [MEMORY_HEADER, WORK_HEADER, RECENT_HEADER])
              and headers[-1] in OLD_PRIVATE | {PRIVATE_HEADER})
    if headers not in current and not legacy:
        return None
    start = lines.index(headers[-1])
    if RECENT_HEADER in headers and not lines[lines.index(RECENT_HEADER)+1].startswith("- "):
        return None
    items = [line[2:].strip() for line in lines[start + 1:]]
    if any(not agent_tasks.letters(item) or item.endswith(("…", "...")) for item in items):
        return None
    return items


def permitted_friend(bot, who, text):
    """不借用任何群的成员资格，不把好友或原文传入近况接口。"""
    return _permitted(bot, who, None, text)


def _aunt_private(words, name):
    """额外保护私聊原话和替她办过的事，包括没写进清单的。普通问候仍可带。"""
    words = re.sub(r"示例别称乙|(?<![a-z])demob(?![a-z])", "乙号", words.replace(name, "乙号"))
    if "乙号" not in words:
        return False
    return bool(re.search(
        r"私下|私聊|悄悄|偷偷|单独跟|私信|原话|聊天记录|私底下|私自发"
        r"|(?:跟|给|对|和|向|告诉|发给|交代|嘱咐|让|委托|请|托|叫)(?:我|你|小黑)(?:说|提|讲|聊|谈|发|过|帮|办|做|的)"
        r"|乙号.{0,12}(?:说过|说了|告诉|讲过|聊过|跟我聊|找我聊|发给我|给我发|(?:让|叫|请|托|找)(?:我|你|小黑))"
        r"|(?:帮|替|给|为|受).{0,8}(?:乙号|她).{0,18}(?:做|办|干|改|写|查|整|弄|算|核|对账|搞|处|忙|跑|修|制|清|看|画|汇|编|交|任务|工作|项目)"
        r"|(?:我|你|小黑)(?:之前|已经|刚|曾经|还|又|曾)?(?:帮|替)乙号(?:过|的|了)"
        r"|乙号.{0,16}(?:材料|报表|账单|发票|项目|任务|文件|结算|委托|帮她|替她|交代的|做过的事)", words))


def _permitted(bot, who, group, text):
    if not safe(text):
        return False
    try:
        name = agent_tasks.letters(agent_core.AUNT_HERE.split("就是", 1)[1].split("，", 1)[0])
        words = agent_tasks.letters(text)
        if not name or _aunt_private(words, name):
            return False
        if name in words and (group is None or agent_core.AUNT not in bot.agent.there(group)):
            return False
        if (group is None or group_persona.SAME["- 做生意的事，谁问都不说。"] in bot._red_line(group)) and re.search(
                r"上游|供应商|渠道|进价|售价|报价|倍率|成本|余额|利润|赚多少|用量|计费|多收|退款|客户数|漏洞|后台", words):
            return False
        items = _private_items(bot.agent.now(who, FRIEND_RULES if group is None else group))
    except Exception:
        return False
    if items is None:
        return False
    for line in items:
        for part in [line, *re.split(r"[，。；：、\s]+", line)]:
            key = agent_tasks.letters(part)
            if key and (len(key) >= 2 or part == line) and (key in words or len(words) >= 4 and words in key):
                return False
    return True


def permitted(bot, who, target, text):
    """按现有的群成员、私事清单和场合复核。只取规则，不把要带的话交给脑子。"""
    if not safe(text):
        return False
    group = target.group
    name = agent_core.AUNT_HERE.split("就是", 1)[1].split("，", 1)[0]
    if name in agent_tasks.letters(text) and agent_core.AUNT not in bot.agent.there(group):
        return False
    line = bot._red_line(group)
    if group_persona.SAME["- 做生意的事，谁问都不说。"] in line and re.search(
            r"上游|供应商|渠道|进价|售价|报价|倍率|成本|余额|利润|赚多少|用量|计费|多收|退款|客户数|漏洞|后台", text):
        return False
    try:
        now = bot.agent.now(who, group)
    except Exception:
        return False
    lines = [line.strip() for line in now.splitlines()] if isinstance(now, str) else []
    # 没有私事时仍有这两段。取不到或回得不完整，不能当成空清单。
    if "你一直记得的：" not in lines or "你在电脑上刚干的：" not in lines:
        return False
    words, private = agent_tasks.letters(text), False
    for line in lines:
        # 只按整行标题切段，跳过标题本身。空行和条目里引用的标题都不能截断清单。
        if not line.startswith("- ") and line.endswith(("：", ":")):
            private = bool(re.fullmatch(r"他们俩的私事，群里不说(?:，.+)?[：:]", line))
            continue
        if not private:
            continue
        for part in re.split(r"[，。；：、\s]+", line):
            key = agent_tasks.letters(part)
            if len(key) >= 2 and (key in words or len(words) >= 4 and words in key):
                return False
    return True


def draft(bot, target):
    """只在指定群有可接的话时，复用群的回答和隐私规则，工具集为空。"""
    try:
        rows = bot._recent(target.room, 12)
        if not rows or rows[-1]["me"] or rows[-1]["kind"] not in pass_on.WORDS:
            return ""
        ask = agent_core.Ask(target.group, "", "群友", room=target.room)
        said = bot.agent.answer(ask, "只接着这个群最后一句拟一句简短回复。只写回复正文，不能确定就只写【不确定】。不要说已经发送、执行或答应办事。",
                                bot._get_group_prompt(target.group), rows).strip()
        return "" if "【不确定】" in said or "\n" in said else said
    except Exception:
        return ""                 # 没有可用上文，问带哪句，不转去私聊模型猜


class Session:
    """一个绑定私聊一个实例。预览送达才生效，取走才尝试发，不能从记录恢复。"""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = None
        self.seen = deque(maxlen=128)
        self.until = 0

    def handle(self, bot, who, chat, msg, own):
        with self.lock:
            key = (getattr(msg, "shard", None), getattr(msg, "id", None))
            if key in self.seen:
                return True
            old, self.pending = self.pending, None
            typed = msg.type == "text" and msg.content == own and not getattr(msg, "thing", "")
            req = parse(own) if msg.type in pass_on.WORDS else None
            if not req and not old and own != "确认发送":
                if own != "对":
                    return False
                if time.monotonic() >= self.until and pass_on.NOTE not in msg.content:
                    if not getattr(msg, "time", None) or not bot.wx.after_note(chat.wxid, key, pass_on.NOTE):
                        return False
            if old and not req and own not in YES:
                if typed and (edit := EDIT.fullmatch(own)):
                    req = Request(old.target.title, edit[1].strip())
                elif typed and (change := CHANGE.fullmatch(own)):
                    req = Request(change[1].strip(), old.text)
                elif msg.type not in pass_on.WORDS or pass_on.parse(own):
                    return False          # 不吞附件或原来的转发，旧确认已经作废
            self.seen.append(key)
            self.until = time.monotonic() + SECONDS
            bot._pass_wait.pop(chat.who, None)
            if getattr(chat, "chat_type", None) != "friend" or not allowed(bot.agent_set, chat.wxid):
                return DENIED
            if not typed or not key[1]:
                return NO
            if req:
                return self.preview(bot, who, chat, key, req)
            if own not in YES:
                return "已取消，没发。"
            if not old or time.monotonic() >= old.until:
                return NO
            target = old.target

            def valid():
                return (time.monotonic() < old.until and allowed(bot.agent_set, chat.wxid)
                        and bot._private.get(who) == chat.who and bot.wx.bound(chat.who, chat.wxid, chat.who)
                        and resolve(bot, target.title) == target and bot.wx.account() == old.account
                        and bot.wx.next_text(chat.wxid, key, own, old.receipt, preview_text(target, old.text)))

            if not valid() or not permitted(bot, who, target, old.text):
                return NO
            receipt = bot.wx.send_once(old.text, target.group, target.room, target.title, valid)
            if receipt is None:
                return "没能核实是否发出，请查看群里。我不会重发。"
            return f"已发到「{target.title}」。" if receipt else "没发成，不会补发。"

    def preview(self, bot, who, chat, key, req):
        if not req.where:
            return WHERE
        target = resolve(bot, req.where)
        if not target:
            return offline(req)
        text = draft(bot, target) if req.draft else req.text
        if not text:
            return WHICH
        preview = preview_text(target, text)
        if len(preview) > pass_on.PART or not permitted(bot, who, target, text):
            return UNSAFE
        account = bot.wx.account()
        receipt = bot.wx.send_once(preview, chat.who, chat.wxid, chat.who,
                                   lambda: account and bot.wx.account() == account and allowed(bot.agent_set, chat.wxid)
                                   and resolve(bot, req.where) == target and bot.wx.last_incoming(chat.wxid, key))
        if not receipt:
            return "没发。预览没能确认送达，请重新说一遍。"
        self.pending = Pending(target, text, receipt, time.monotonic() + SECONDS, account)
        return True
