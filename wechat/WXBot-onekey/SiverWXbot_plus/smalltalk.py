"""仅供本人私聊使用。闲聊不进通知队列，错过就算了。"""
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

BJ = timezone(timedelta(hours=8))
DAY = 86400
GAP = 3 * DAY
IDLE = 6 * 3600
WINDOW = 180
LINES = tuple(f"乙号，今天想聊聊{t}吗？" for t in ("天气", "美食", "旅行", "读书", "花", "电影", "音乐", "风景", "摄影", "宠物"))

# 拒绝从宽，恢复只认本人直接、完整的一句。不把“这事烦”和“你烦”混起来。
STOP = re.compile(
    r"(?:别|不用|不必|不要|不许|不准|禁止|莫|不想让?你|不希望你|不需要你?|不喜欢你|能不能不|不可以|少)"
    r"(?:再|老是?|总是?|经常|没事儿?|随便|过?来|这么|这样|一直|主动|天天|每天|整天|动不动|就|给我|跟我|和我|私下|自己|有事没事){0,8}"
    r"(?:频繁)?(?:找我|烦[我人]|刷屏|打扰|骚扰|打搅|联系我|私聊|发(?:来|我|微信|信息|消息|短信|这些|这种|给我|无聊|了)|聊(?:天|了)|吵我|来这套|说话|打招呼|没话找话|问候|冒出来)"
    r"|(?:你|小黑)(?:整天|天天|老是?|总是?|一直)(?:给我)?发(?:这些|这种)?(?:消息|信息|微信|东西)?(?:真|很|太)?烦"
    r"|有需要我找你|等我来找你|有事我叫你|别没事找事"
    r"|(?:停止|关掉?|取消|关闭|停掉|暂停)(?:你的?|小黑|微信|自动|主动|的|日常){0,5}(?:闲聊|聊天|问候|联系|搭话|找我|私聊|消息|打招呼)"
    r"|(?:小黑|你|我嫌你|我觉得你)(?:这样子?(?:让我(?:觉得)?|我会觉得)?)?"
    r"(?:这家伙|也|真的?|太|很|好|有点儿?|可|特别|怎么|咋|这么|真是|又|老是?|总是?|实在|挺|够|越来越|忒|让人|有些|来){0,7}"
    r"(?:烦(?!恼|心|躁|闷|什么|啥|哪|不着)|讨厌死|吵(?:啊|死|了|人|我|$)|打扰到?我|骚扰我|话太多|啰嗦|啰唆|啰里啰嗦|聒噪)"
    r"|我(?:好|很|特别|真的?|有点儿?|挺|太){0,3}烦(?:死)?你(?!一下|一会儿|帮|能)|给我发的消息(?:太多|太频繁)|不想再?收到(?:这些|这种)消息"
    r"|(?:^|[，,。!?！？]|你|小黑|给我|你发的|你发这|你这些)(?:消息|发得|发的|发消息)(?:也|实在|真|太|有点|这么){0,4}(?:多了?|频繁|烦|密了)"
    r"|(?:不想|不喜欢)(?:再)?(?:和你聊|跟你聊|你主动|收到你的|被打扰)|有事我(?:会|再|自己)?找你|有事再(?:来)?找我"
    r"|打扰到我了|你这是骚扰|让我清[静净]|你(?:老|总是?|一直)(?:来)?找我.{0,6}烦|你(?:怎么|咋)(?:老是?|总是?|一直)发(?:微信|消息|信息)")
DIRECT = re.compile(
    r"(?:小黑[，,]?)?(?:好|真|太|够|有点|很|特别|真的|真是|这么|可真){0,4}(?:烦|吵)(?:人|死|透|不烦|了|啦|啊|哦|呀|呢|呐|你|吧|诶)*"
    r"|别发了|别聊了|消停点[吧儿]*|安静点[吧儿]*|闭嘴|别吵了?|够了|别打扰|太吵了?")
BUSY = re.compile(r"(?<![帮不])忙|(?<![不积])累|(?<![不贫])困(?!难)|没空|没时间|开会|不方便|改天|回头聊|下次聊|晚点聊|先不聊|休息|先这样|睡了|心情不好|难受|(?<!麻)烦|不舒服|别闹|想静一静|消停两天")
RESUME = re.compile(
    r"(?:小黑)?(?:以后|今后|从现在起|现在|有空|没事|平时)?(?:你)?(?:以后|现在)?"
    r"(?:(?:可以|欢迎|允许你|记得)(?:再|继续|偶尔|常|随时|主动|来){0,5}(?:找我(?:聊聊天?|说话|闲聊|聊天?)?|跟我聊(?:聊天?|天)?|和我聊(?:聊天?|天)?|给我发(?:微信|消息|信息)|主动聊(?:天)?|主动闲聊|再聊|继续聊)"
    r"|(?:恢复|重新开启|重新打开|开启)(?:你的|微信)?主动(?:闲聊|聊天|联系|找我|问候)"
    r"|(?:再|继续|常|偶尔)?主动(?:来)?找我(?:聊聊天?|聊天?|闲聊|说话)?)"
    r"(?:了|啊|呀|吧|哦|啦|哈)*")


def intent(own, waiting=False):
    if not isinstance(own, str):
        return ""
    if own.startswith("[语音：") and own.endswith("]"):
        return ""
    s = re.sub(r"\s+", "", own).strip("，,。.!！~～、")
    # “你不烦”“我没嫌你烦”不算拒绝。后面另有“别再发了”仍要停。
    clean = re.sub(r"(?:不|没|没有|才不|不是)(?:会|觉得|是|说|嫌|觉得你会){0,3}(?:你|小黑)(?:这样子?)?(?:真的?)?(?:很|太)?(?:烦人?|话太多|啰嗦|吵)|(?:你|小黑)?(?:一点都|一点也|并|真)?不烦(?:人)?", "", s)
    clean = re.sub(r"(?:哪能|怎么会)嫌(?:你|小黑)烦人?", "", clean)
    clean = re.sub(r"(?:他们?|她们?|甲号|客户|同事|别人|大家)(?:都|老|跟我|刚才|又){0,3}(?:说|觉得|嫌|问)[：:]?[^，。！？!?,]*", "", clean)
    short = re.sub(r"^小黑[，,]?", "", clean).strip("？?")
    if STOP.search(clean) or DIRECT.fullmatch(short) or (waiting and short in {
            "别了", "不需要", "不想聊", "我不想聊了", "不想聊了", "免了", "别再发", "停",
            "别说了", "别再来了", "别再来啦", "你怎么又来了", "消停会儿"}):
        return "stop"
    if RESUME.fullmatch(s.replace("，", "").replace(",", "")) and "？" not in own and "?" not in own:
        return "resume"
    if BUSY.search(clean.replace("帮我个忙", "").replace("帮个忙", "").replace("帮我一个忙", "")):
        return "busy"
    return ""


def daytime(now):
    dt = datetime.fromtimestamp(now, BJ)
    minute = dt.hour * 60 + dt.minute
    return 600 <= minute < 690 or 900 <= minute < 1050


def schedule(now, days=1):
    # 取下一个白天的一个时刻，不靠每次轮询抽概率。离线不重放。
    day = datetime.fromtimestamp(now, BJ).replace(hour=0, minute=0, second=0, microsecond=0)
    minute = random.randrange(240)
    return (day + timedelta(days=days, minutes=minute + (600 if minute < 90 else 810))).timestamp()


def state(chat, now):
    if "smalltalk" not in chat.d:
        chat.d["smalltalk"] = dict(due=schedule(now), stopped=False, waiting=False, last=0, recent=[])
    return chat.d["smalltalk"]


def hear(chat, msg, now):
    """accept 已核对本人、消息时间、去重，持锁调用。和收件一起落盘。"""
    kind, own = msg["kind"], msg["own"]
    if kind not in ("text", "voice", "quote") or msg.get("note") or not isinstance(own, str):
        return
    if kind == "voice":
        if not (own.startswith("[语音：") and own.endswith("]")):
            return
        own = own[4:-1]
    s = state(chat, now)
    flag = intent(own, s["waiting"])
    at = datetime.fromisoformat(msg["time"]).timestamp()
    if flag == "busy":
        # 即使正处于长期停止、同秒回复或随后又明确开启，忙累也至少留足一周。
        s.update(due=max(s["due"], schedule(now, 8)))
    if flag == "stop":
        s.update(stopped=True, stopped_at=max(at, s.get("stopped_at", 0)), waiting=False)
        msg["talk_hint"] = "乙号不想被打扰，主动闲聊已长期关闭，只有她本人明确说可以再聊才恢复。简短接住，不追问、不逗。照常办正事。"
        return
    # 只认本人新说的话。引用、转述、附件、确认和晚到的旧消息不能解除停止。
    if (kind == "quote" or msg.get("quote") or msg.get("quoted") or msg.get("things") or msg.get("missing")
            or msg.get("mixed_confirm") or at <= max(s.get("stopped_at", 0), s["last"])):
        return
    if (flag == "resume" and kind == "text" and not msg.get("standalone") and not msg.get("quoted")
            and msg.get("text", own) == own and (s["stopped"] or s["waiting"])):
        s.update(stopped=False, waiting=False, due=max(s["due"], schedule(now, 4)))
        msg["talk_hint"] = "乙号本人刚明确同意恢复，已恢复白天偶尔主动打招呼。只简单答应，不催。"
        return
    if s["stopped"]:
        return
    answering = s["waiting"]
    work = msg.get("standalone") or re.search(r"帮我|帮忙|处理|派活|查一下|做个|文件|工作|提醒|发票|报表|表格|合同|项目", own)
    if flag == "busy":
        if not work:
            s["waiting"] = False
        msg["talk_hint"] = "先收住玩笑，别追问。主动闲聊会缓一周，正常办事照旧。"
    elif answering and not work and own.strip():
        s["waiting"] = False
    else:
        return
    if answering and not work and s.get("line") and s["last"] and 0 <= at - s["last"] < DAY:
        msg["talk_hint"] = "你之前主动对乙号说过「" + s["line"] + "」。" + msg.get("talk_hint", "")


def aunt(settings, uid):
    import agent_core
    import relay
    return bool(uid and settings.who(uid) == agent_core.AUNT and relay.allowed(settings, uid))


def enabled(home):
    flag = home / "允许主动闲聊"
    return flag.is_file() and not flag.is_symlink()


def eligible(chat, now):
    import agent_core
    if (chat.hub.stop.is_set() or not chat.login() or not aunt(chat.hub.set, chat.wxid)
            or chat.polled is None or time.monotonic() - chat.polled >= 60
            # held 是切换时保留的防重清单。只为当前待办和本人正在领取的通知让路。
            or any(chat.d[k] for k in ("inbox", "out", "drawing")) or chat.live_notices
            or agent_core.quiet(chat.hub.set.data["brain"], datetime.fromtimestamp(now, BJ))):
        return False
    return all(now - datetime.fromisoformat(row["time"]).timestamp() >= IDLE for row in chat.d["rows"][-8:])


def tick(hub, sender):
    """收发入口持有独占锁。发之前先落盘，等收据时仍能接收停止指令。"""
    if hub.stop.is_set() or not enabled(hub.home):
        return
    chat = next((c for c in hub.bosses if aunt(hub.set, c.wxid)), None)
    if not chat or not chat.sending.acquire(blocking=False):
        return
    try:
        with chat.lock:
            now = time.time()
            if "smalltalk" not in chat.d:
                state(chat, now)
                chat.save()
                return
            s = chat.d["smalltalk"]
            if s["stopped"] or s["waiting"] or now < s["due"]:
                return
            if (now >= s["due"] + WINDOW or now - s["last"] < GAP or not daytime(now)
                    or not eligible(chat, now)):
                s["due"] = schedule(now)
                chat.save()
                return
            line = random.choice([t for t in LINES if t not in s["recent"]])
            part = dict(id="smalltalk-" + uuid4().hex, kind="smalltalk", text=line, created=now)
            s.update(last=now, waiting=True, due=schedule(now, random.randint(4, 6)),
                     recent=(s["recent"] + [line])[-8:], line="")
            chat.save()
        try:
            result = hub.port.send(chat.wxid, part)
        except Exception as exc:
            logging.getLogger("personal").warning("闲聊回执不明，不补发 %s", type(exc).__name__)
            return
        with chat.lock:
            if result == "sent":
                s["line"] = line
                chat._keep(dict(id=part["id"], time=datetime.fromtimestamp(now).isoformat(),
                                sender=sender, wxid="", me=True, kind="text", own=line,
                                text=line, quote="", things=[]))
            elif result == "retry":
                # 明确没有送出。只等下次机会，不把原话排进补发队列。
                s["waiting"] = False
            chat.save()
    finally:
        chat.sending.release()
