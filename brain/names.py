"""几个小黑各叫什么，活是谁派的。说到谁就叫名字，不说“那台”“另一台”。"""
import re

MAC, WIN = "Mac小黑", "Win小黑"           # 两台电脑上的 Claude Code，各有自己的项目和记忆
HERS = "乙号微信"
DESK, WECHAT = "桌面小黑", "微信小黑"      # 同一个大脑，一个在桌上当面聊，一个在微信上
ODD = "杂事"         # 不属于哪个项目的活都归它，两台电脑各有一个，见 side.py
NIGHT = "夜里自己迭代一轮"   # 夜里那件活开头就是这句，大脑照它认（night.py）
AT = {MAC: "Mac 上", WIN: "Windows 的 WSL 里"}
PC, ON = {MAC: "Mac ", WIN: "Windows 电脑"}, {MAC: "Mac 上", WIN: "Windows 电脑上"}   # 说给人听的只有一个小黑，不带上面那几个名字；要分清是哪台电脑，说这个
FINE = "细账："


def two(text):
    """(跟他说的, 细账)。没写“细账：”的整份都算说的，不猜着截。"""
    head, *rest = re.split(r"(?m)^[\W_]{0,4}细账[\W_]{0,3}[：:][*_]*", str(text or "").strip(), maxsplit=1)
    return (head.strip(), rest[0].strip()) if rest and head.strip() else (str(text or "").strip(), "")


def other(me):
    return WIN if me == MAC else MAC


# ---------- 活是谁派的 ----------
# 能不能叫小黑动手，只有微信上按人分，名单在微信机器人那儿；桌上、电脑上谁叫都行。到了这儿只剩一个分别：

# 群里别人派的，圈在他那一个项目里干（pen.py），里头不拦不停，出不去，也不许再往外转。
HIM, HER, CROWD = "主角色", "乙号", "群里的人"


def giver(by, strict=False):
    """派活时写的 by，收拾成 {"who", …}：群里的人另有 name 和 place。没写、不认识的是空的，算主角色派的。
    strict：别的程序送来的，不认识就报错。"""
    who = by.get("who") if isinstance(by, dict) else "" if strict else by
    more = {k: " ".join(str(by.get(k) or "").split())[:60] for k in ("name", "place")} if who == CROWD else {}
    if who not in (HIM, HER, CROWD) or who == CROWD and not all(more.values()):
        if strict:
            raise ValueError("by 只能是 {\"who\": \"乙号\"}，或者 {\"who\": \"群里的人\", \"name\": 称呼, \"place\": 群名}")
        return {}
    return {"who": who, **more}


def whom(by):
    """这件活是谁派的。"""
    return giver(by).get("who") or HIM


def ours(by):
    """是不是自己人派的：主角色或者乙号。"""
    return whom(by) != CROWD


def same_giver(a, b):
    """同一个人，换了群、换到私聊也认。"""
    a, b = giver(a), giver(b)
    return a.get("who", HIM) == b.get("who", HIM) and a.get("name") == b.get("name")


def called(by):
    """只叫名字，不带在哪儿说的。称呼里只留字，免得混进别的话。"""
    by = giver(by)
    who = by.get("who", HIM)
    return (re.sub(r"[^\w .·-]", "", by["name"])[:20].strip() or "没写") if who == CROWD else who
