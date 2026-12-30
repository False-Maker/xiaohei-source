"""官方私聊共用的指令和原文校验，不含个人微信窗口操作。"""
import re
import unicodedata

import job_asks
import pass_on
import relay

# 好友指令必须点明“好友”。没写的仍按原来的群带话、转发或普通聊天处理。
START = re.compile(relay.PREFIX + r"(?P<verb>发给|给|跟|向)\s*(?:微信)?好友\s*")
SAY = re.compile(r"(?P<name>[^：:\n]{1,88}?)[ \t]*(?:[捎带传](?:个话|一?句话?|话)|说(?:一?句(?:话)?)?|发微信|发消息)[ \t]*")
CONFIRM = "确认发给好友"
CODE = re.compile(r"[0-9]{6}")
CANCEL = "取消好友带话"
END = "——原文结束——"
NO = "没发。好友带话已失效，请重新发一条完整指令。"
HOW = "没发。请单独打字说“给好友「完整备注或昵称」带句话：原文”，一次只给一人带一句新话。"
WHICH = "没发。无法唯一核实这位好友，请换个完整、独有的备注或昵称再说。"
UNSURE = "没能核实是否发出，请查看聊天记录。我不会重发。"
DENIED = "没发。只有甲号本人在已绑定的私聊里能让我给好友带话。"
CLOSED = "已取消，没发给好友。"
REDACTED = "这条消息涉及带话或确认信息，内容已隐藏。我没有据此转发。"
ANSWERS = relay.YES | job_asks.YES | job_asks.NO | job_asks.ALWAYS | {"确认", "是", "发送", "取消", "算了", "别发", "不用发"}
MIXED = ("quote", "quoted", "quotes_me", "thing", "things", "sticker", "forward", "forwarded",
         "is_forward", "record", "merge", "file", "at", "at_me", "model", "generated", "note")


def reserved(text):
    """旧确认、无效指令也不能滑进群带话、提问或模型。"""
    if not isinstance(text, str):
        return False
    s = text.strip()
    if s.startswith((CONFIRM, CANCEL, "确认发送给好友", "确认好友带话")):
        return True
    m = START.match(s)
    return bool(m and re.search(r"[:：「」]|[捎带传](?:个话|一?句话?|话)|发微信|发消息", s[m.end():]))


def protected(text):
    """排除引用、语音转写和附在别的话后面的控制句，防止原文交给私聊模型。"""
    if not isinstance(text, str) or "好友" not in text:
        return False
    return bool(CONFIRM in text or pass_on.NOTE + "还没发。微信好友" in text or reserved(text)
                or re.search(r"(?:发给|给|跟|向)\s*(?:微信)?好友[^：:\n]{0,100}(?:[:：]|带句话|发微信|发消息)", text))


def control(text):
    """普通出件不转发带话预览、控制句或闲聊开场白。整段检查，不能漏掉下一行原文。"""
    import smalltalk
    return isinstance(text, str) and bool(
        protected(text) or pass_on.NOTE in text or CODE.fullmatch(text.strip())
        or re.search(r"(?:好友带话|确认码|单独回)[^\n]{0,15}[0-9]{6}", text)
        or END in text or text.strip() in smalltalk.LINES)


def _clean(text):
    from group_route import INTERNAL
    return (isinstance(text, str) and text and relay.safe(text) and not INTERNAL.search(text)
            and not any(unicodedata.category(c) in {"Cf", "Cs", "Zl", "Zp"} for c in text)
            and not any(t in text for t in (pass_on.NOTE, END, CONFIRM, "[引用 ", "[聊天记录", "[转发")))


def _name(name):
    return (0 < len(name) <= 80 and _clean(name) and not re.search(r'[\n\t「」“”"@、,，；;]', name)
            and name not in {"微信", "文件传输助手", "filehelper", "订阅号", "折叠的群聊", "所有人", "大家", "自己", "我"})


def parse(text):
    """只吃指令部分的格式，冒号后的原文不拼接、不截短、不去空格。"""
    m = START.match(text)
    if not m or len(text) > pass_on.PART + 128:
        return None
    parts = re.split(r"[：:]", text[m.end():], maxsplit=1)
    if len(parts) != 2 or not parts[1].strip():
        return None
    name, body = parts[0].strip(), parts[1]
    if m["verb"] != "发给":
        say = SAY.fullmatch(name)
        if not say:
            return None
        name = say["name"].strip()
    if name.startswith("「") and name.endswith("」"):
        name = name[1:-1]
    if (not _name(name) or relay.VAGUE.fullmatch(body) or relay.DRAFT.fullmatch(body)
            or protected(body) or re.search(r"(?:^|\n)\s*(?:发给|给|跟|向)(?:微信)?好友", body)
            or re.search(r"(?:^|[\n，,。；;！？!?])\s*(?:然后|并且|还|也|再|另外|同时)*"
                         r"(?:转?发(?:到|给|去)|(?:给|去|到|跟|向).{1,80}(?:发消息|发微信|群.{0,3}说|带句话))", body)):
        return None
    return name, body
