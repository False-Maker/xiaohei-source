# -*- coding: utf-8 -*-
"""他在私聊里说“发到白组”：把刚给他的那条结果、刚发来的图和文件，或者他引用的那条，原样发到群里，不用派活。

parse 认是不是在说这个，groups 认是哪个群，find 从私聊记录里挑是哪一条，clean 去掉只跟他自己有关的话。真发在 agent_glue 的 _pass_on。
哪条是活的结果，拿账上每件活的结果对开头（openings、which），对上了就知道是哪件、从哪个群派的。不靠“某某干完了”这种话认，怎么说会变。
发出去收不回来，所以只认整句就是这个意思的；夹着别的事的、认不出群的，都当没听见，照旧交给脑子。
"""
import re
from collections import namedtuple
from datetime import timedelta

import agent_tasks
import bundle
import job_files
from plain_text import plain

ROWS, HOURS = 80, 12         # 往前翻多少句；他没引用时，多久以内的才算“刚才那条”
PART = 1500                  # 一条微信最多多少字，长的结果是分几条发给他的
SHORT = 15                   # 没引用时，这么短的一句（“好。”“在呢”）不算要发的东西
WAIT = 300                   # 秒：问了他哪个群，等他多久

Want = namedtuple("Want", "where what asking")
What = namedtuple("What", "text things job", defaults=("", (), None))      # 要发的：字；原样转的图、文件、视频（私聊记录里的那几条）；是哪件活的结果
WANT = re.compile(
    r"(?:(?:@?小黑|那|就|你|请|麻烦|帮我|帮忙|给我|直接|可以|行|好的?|嗯|对|没事|能不能|可不可以|能)[，,、：:]?)*"
    r"(?:(?:把|将)(?P<what>.{1,30}?)|(?P<bare>(?:刚才|刚刚|上面|上)?[这那]?一?[个条段份句张些]?的?(?:结论|结果|内容|消息|话|报告|图片?|照片|截图|文件|文档|表格?|视频)?))"
    r"(?:直接|整份|原文|原样|都|也|再|给我)*(?:转发|发送|发|转|贴)(?:一下|一份|一条)?(?:到|去|进|给|在)?"
    r"(?P<where>.{1,40}?)(?:去|吧|呗|一下|就行|就好|就可以了?|可以吗|行吗|好吗|吗|嘛|么|[。！!~～？?])*")
NOT = re.compile(r"别|不要|不用|不发|没发|先不|为什么|怎么|咋|谁")
ASKING = re.compile(r"吗|么|嘛|[？?]|能不能|可不可以")
RESULT = re.compile(r"结论|结果|报告")
KIND = {"image": re.compile(r"图片?|照片|截图"), "file": re.compile(r"文件|文档|表格?|压缩包"), "video": re.compile(r"视频")}
ONE = re.compile(r"[这那一][张个份条段]")      # 只要一样。没这么说的，挨着发来的几样一起转
FILLER = re.compile(r"刚才|刚刚|上面|最后|整份|全部|所有|原文|微信|私聊|东西|内容|消息|结论|结果|报告|记录|[这那]|[个条段份件句张些]|[的你说给我里一话活事]")
# 云上老版本写在结果前面的那句，账上没有的（当场查的、太早的）靠它认，转出去时不带。云上换了新说法就可以删
HEAD = re.compile(r"(?:\A|\n\n)(?:派给[^\s，]{1,20}的活，(?P<project>[^\n]{1,60}?)那件(?:干完了|没做成)|刚才问[^\n]{1,40}?的，查到了)：\s*")
START, CLEAR = 24, 6         # 拿结果开头几个字去对；不到这么多字的，得整条一样才算
TAIL = re.compile(r"\n想接着干：.*\Z", re.S)
NOTICE = re.compile(r"等你看。$|^派出去了|^.{0,40}我(?:这就|先|现在|再)?去[^\n]{1,30}$|^发到「|^发到哪个群|^要发哪一条|^能，回|^没找到你引用的")      # 只是报个信，当没说过
PROMPT = re.compile(r"点头|回一?[个句]?“|对吗")      # 等他答的，不是给群里看的
# 只抹真写出来的密码、密钥。他点名要发的，“初始密码建议改”这种话、地址、电话都照原文
SECRET = [re.compile(p, re.I | re.S) for p in (
    r"-----BEGIN.*?(?:-----END[^-]*-----|\Z)", r"\b(?:sk|pk|ghp|gho|AKIA|LTAI|AIza|eyJ)[-_A-Za-z0-9.]{8,}", r"(?<=://)[^\s/@:]+:[^\s/@]+(?=@)",
    r"(?:(?<=密码|口令|密钥|私钥)|(?<=验证码))\s*(?:[:：=]|是|为)?\s*[\"'`“]?[\x21-\x7e]{4,}",
    r"(?<=password|passcode)\s*[:：=是]\s*[\x21-\x7e]+|(?<=passwd|secret)\s*[:：=是]\s*[\x21-\x7e]+|(?<=token)\s*[:：=是]\s*[\x21-\x7e]+|(?<=pwd|key)\s*[:：=是]\s*[\x21-\x7e]+")]
WORDS, THINGS = ("text", "quote"), ("image", "file", "video")
MOST = 9                     # 一回最多转几样
CANT = "语音、表情、转发的聊天记录我原样转不了，你长按那条直接转发吧。"
LOST = "没找到你引用的那条，你长按它直接转发吧。"
WHICH = "要发哪一条？长按引用它，再说一遍发到哪个群。"
NOTE = "【带话】"            # 私聊的预览和回执，不能当成“刚才那条”再转出去


def parse(said):
    """这句是不是整句都在叫我往群里发。不是就返回 None。"""
    s = re.sub(r"\s+", "", said or "")
    if len(s) > 60 or NOT.search(s) or not (m := WANT.fullmatch(s)):
        return None
    return Want(m["where"], m["what"] or m["bare"] or "", bool(ASKING.search(s)))


def _bare(name):
    return re.sub(r"^(?:那个|这个|我们|咱们)|(?:群里面|群里|群聊|群|里面|里)$", "", re.sub(r"[\s「」“”\"'《》【】]", "", name)).lower()


def groups(where, names):
    """他说的是哪几个群 → (认准了的, 拿不准的)。只说“群里”是两个空的；对不上任何群是 None。"""
    if not _bare(where) and "群" in where:
        return [], []
    sure = []
    parts = [p for p in re.split(r"[、,，和跟]", where) if p]
    for part in parts:
        key = _bare(part)
        got = [n for n in names if _bare(n) == key] or [n for n in names if len(key) > 1 and key in _bare(n)]
        if len(got) != 1:
            return ([], got) if got and len(parts) == 1 else None
        sure += [n for n in got if n not in sure]
    return (sure, []) if sure else None


def openings(jobs):
    """每件活的结果发出去时开头是什么：[(开头, 哪件)]。jobs：账上的活，新的在前。"""
    return [(start, j) for j in jobs if (start := plain(TAIL.sub("", agent_tasks.front(job_files.take(j.get("result"))[0])))[:START].strip())]


def which(text, starts):
    """这条是哪件活的结果，从哪个字开始 → (哪件, 位置)，不是就是 (None, 0)。前面垫着一句回话、一个称呼的也认。"""
    for start, j in starts:
        i = text.find(start)
        if i >= 0 and (len(start) >= CLEAR and (not i or text[i - 1] in "\n，：") or text.strip() == start):
            return j, i
    return ({"project": m["project"] or ""}, m.end()) if (m := HEAD.search(text)) else (None, 0)


def _whole(rows, i, starts):
    """→ (整条的话, 是哪件活的结果, 最后一条是第几行)。长的结果是切成几条发的，把前后几条接回来；附在一句回话后面的，只要结果那段。"""
    new = lambda text: which(text, starts)[0] and which(text, starts)[1] < PART // 2
    def joined(a, b):
        return (a["me"] and b["me"] and len(a["own"]) >= PART - 3 and not new(b["own"])
                and not a["own"].startswith(NOTE) and not b["own"].startswith(NOTE)
                and b["time"] - a["time"] <= timedelta(minutes=10))      # 断过的过一阵才补上后半份
    a = b = i
    while a and joined(rows[a - 1], rows[a]):
        a -= 1
    while b + 1 < len(rows) and joined(rows[b], rows[b + 1]):
        b += 1
    text = "".join(m["own"] for m in rows[a:b + 1]).strip()
    job, at = which(text, starts)
    return (agent_tasks.front(text[at:]), job, b) if job else (text, None, b)


def _together(rows, i, step):
    """从第 i 行起，往前（-1）或往后（1）数，同一个人前后脚发来的图、文件、视频，先发的在前。"""
    out = []
    while 0 <= i < len(rows) and len(out) < MOST and rows[i]["kind"] in THINGS:
        if out and (rows[i]["me"] != out[-1]["me"] or abs(rows[i]["time"] - out[-1]["time"]) > timedelta(minutes=10)):
            break
        out.append(rows[i])
        i += step
    return tuple(out[::step])


def find(rows, now, what="", quote="", starts=()):
    """要发的是哪一条 → (What, 说不成的话)，有一个是空的；都空：他说的那样东西我这儿没有，不是在叫我转。rows：私聊最近的话，旧的在前。starts：见 openings。

    没引用时只认刚说的、刚发来的那条。中间隔着别的、拿不准的，宁可问一句，也不往前翻一条旧的发出去。活的结果带着文件一起来的，一起转。
    """
    if quote:
        i = bundle._start(rows, quote)
        if i is None:
            return None, CANT if re.match(r"(?:[^:\n]{1,40}: )?\[", quote) else LOST
        if rows[i]["own"].startswith(NOTE):
            return None, WHICH
        if rows[i]["kind"] not in WORDS:
            return None, CANT
        text, job, _ = _whole(rows, i, starts)
        return What(text, job=job), ""
    # 刚看过带话预览的人再说“发到群里”，既不能转预览，也不能跳过它误转更早的东西。
    result = bool(RESULT.search(what))
    kinds = [] if result else [k for k, words in KIND.items() if words.search(what)]
    if not (kinds or result):
        last = next((m for m in reversed(rows) if m["me"] or m["kind"] in THINGS), None)
        if last and last["own"].startswith(NOTE):
            return None, WHICH
    key = FILLER.sub("", re.sub("|".join(KIND[k].pattern for k in kinds), "", what) if kinds else what).lower()
    near = [(i, m) for i, m in enumerate(rows) if now - m["time"] <= timedelta(hours=HOURS)][::-1]
    said = [(t, j, end) for t, j, end in (_whole(rows, i, starts) for i, m in near if m["me"] and m["kind"] in WORDS and not m["own"].startswith(NOTE)) if j or len(t) >= SHORT and not NOTICE.search(t)]
    ready = [] if kinds else [one for one in said if one[1] or not PROMPT.search(one[0])]
    things = [] if result else [i for i, m in near if m["kind"] in (kinds or (*THINGS, "merge"))]
    if key:                                  # “把示例项目的结果发到白组”：得真有一条说到它的，或者文件叫这个名字
        ready = [one for one in ready if key in f"{(one[1] or {}).get('project', '')} {one[0]}".lower()]
        things = [i for i in things if rows[i]["kind"] == "file" and key in rows[i]["own"].lower()]
    text, job, end = ready[0] if ready else ("", None, -1)
    files = _together(rows, end + 1, 1) if job else ()
    files = files if files and files[0]["me"] else ()
    if things and things[0] > end + len(files):
        if rows[things[0]]["kind"] == "merge":
            return None, CANT
        return What(things=_together(rows, things[0], -1)[-1 if key or ONE.search(what) else 0:]), ""
    if not ready:
        return None, "" if kinds or key and not result else WHICH
    if not key and not job:
        after = {e for _, _, e in said if things and not rows[things[0]]["me"] and e > things[0]}
        if ready[0] != said[0] or result and any(j for _, j, _ in ready) or after == {end}:      # 他发来一张图，我接着说了一条：说不准要转哪个
            return None, WHICH
    return What(text, files, job), ""


def clean(text):
    """→ (发到群里的样子, 抹掉过东西没有)。去掉只能在他电脑上用的命令，别的照原文。"""
    text = shown = TAIL.sub("", text).strip()
    for p in SECRET:
        shown = p.sub("（略）", shown)
    return shown, shown != text


def _those(things):
    n, kinds = len(things), {m["kind"] for m in things}
    return f"那{f' {n} ' if n > 1 else ''}{'张图' if kinds == {'image'} else '段视频' if kinds == {'video'} else '个文件' if kinds == {'file'} else '样东西'}"


def brief(what):
    """回他一句发的是什么。"""
    if what.job:
        return (f"是「{what.job['project']}」那份结果" if what.job.get("project") else "是刚才查到的那份") + (f"，带着{_those(what.things)}" if what.things else "")
    if what.things:
        return f"是「{what.things[0]['own'].partition('] ')[2]}」" if [m["kind"] for m in what.things] == ["file"] else f"是{_those(what.things)}"
    line = " ".join(what.text.split())
    return f"是“{line[:18]}{'…' if len(line) > 18 else ''}”那条"
