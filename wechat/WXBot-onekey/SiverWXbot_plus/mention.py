# -*- coding: utf-8 -*-
"""群里真艾特一个人：打“@”和名字头几个字，在弹出来的名单里点中 TA，再贴正文、回车。对方会收到提醒，跟只打“@名字”几个字不是一回事。

名单是微信里编号 MentionPopover 的那一块，里头一个列表，一行一个人，写着 TA 在群里显示的名字。
宁可不艾特，也别艾特错：这个名字群里只有 TA 叫、名单上只有一行整个对上、点完输入框里真是 TA，才往下走。差一样就说为什么，
由 wxauto_compat 的 send_at 清干净输入框、把名字写在开头照样发。这儿只管窗口，不看是哪个群、该不该发。

艾特全体成员（say_all）是同一套，点名单上的“所有人”。那一行只有群主和管理员才有。
"""
import re
import time

from wechatauto import rhythm
from wechatauto.uia_driver import _aid_hit, _find_by, auto

AIDS = ("chat_mention_list", "MentionPopover")
POP_SECONDS = 3               # 打完字最多等名单多久
ALL = "所有人"                 # 名单头一行可能是这个，艾特一个人时谁起这个名字也不点
EVERYBODY = "notify@all"       # 艾特全体的消息，微信在“艾特了谁”那栏记的是它


def _neat(text):
    """微信在 @名字 后面放的是个特殊空格，名字里也有各种空白，都当一个空格。"""
    return " ".join((text or "").split())


def _list(uia, end):
    """弹出来的名单，没有就是 None。它可能单开一个小窗口，也可能画在主窗口里。"""
    hwnd = int(uia._win.NativeWindowHandle)
    for root in [*map(auto.ControlFromHandle, uia._search_popup_hwnds(hwnd, uia._pid_from_hwnd(hwnd))), uia._win]:
        hit = _find_by(root, lambda c: _aid_hit(c.AutomationId, AIDS), max_depth=25, deadline=end)
        if hit is not None:
            return hit if hit.ControlTypeName == "ListControl" else _find_by(hit, lambda c: c.ControlTypeName == "ListControl", max_depth=10, deadline=end)


def _rows(uia):
    """名单上的人：[(名字, 那一行)]。连着两回看到的一样才算停稳了，免得点下去正好挪了一行。没弹出来是空的。"""
    end, last = time.monotonic() + POP_SECONDS, []
    while time.monotonic() < end:
        found = _list(uia, end)
        rows = [(_neat((c.Name or "").split("\n")[0]), c) for c in found.GetChildren()] if found is not None else []
        if rows and [n for n, _ in rows] == [n for n, _ in last]:
            return rows
        last = rows
        time.sleep(0.2)
    return []


def clear(uia, box):
    """输入框清干净没有。读不到里面是什么的，当干净了。"""
    for _ in range(3):
        uia._click_ctrl(box)
        box.SendKeys("{Ctrl}a{Delete}", waitTime=0.1)
        if not uia._read_edit_value(box):
            return True
        time.sleep(0.2)
    return False


def _pick(uia, box, names, only):
    """在空的输入框里点出一个真的 @TA。返回 (输入框里现在是什么, 没成的原因)。only：群里只有 TA 才叫的那几个名字。"""
    heads, seen = [m[0] for n in only if (m := re.search(r"[^\W_]+", n))], 0
    for typed in dict.fromkeys(["@" + (h[:-1] or h) for h in heads] + ["@"]):      # 少打一个字：点上了没有，看内容变没变就知道
        if not clear(uia, box):
            return "", "输入框清不干净"
        box.SendKeys(typed, waitTime=0.1)
        rows = _rows(uia)
        seen = max(seen, len(rows))
        hits = [c for n, c in rows if n in only]
        if len(hits) > 1:
            return "", "名单上有重名的"
        if hits:
            uia._click_ctrl(hits[0])
            end = time.monotonic() + POP_SECONDS
            while (got := uia._read_edit_value(box) or "") == typed and time.monotonic() < end:
                time.sleep(0.2)
            if got != typed and _neat(got) in {f"@{n}" for n in names} | {"\ufffc"}:      # 后一种：微信把 @ 的人当成一整个图标放在框里
                return got, ""
            return "", f"点了名单，输入框里却是“{got[:20]}”"
    return "", f"名单上没有 TA，一共看到 {seen} 行" if seen else "名单没弹出来"


def say(uia, title, names, taken, msg):
    """艾特 TA 再说 msg。按了回车返回空的；没按就返回为什么，输入框里可能还剩半截，调用的去清。

    title：开着的该是哪个会话。names：TA 在这个群里的几个叫法。taken：群里别人的叫法。
    """
    names = [n for n in map(_neat, names) if n]
    only = [n for n in names if n not in set(map(_neat, taken)) | {ALL}]
    if not only:
        return "跟群里别人重名，分不清"
    box = uia._chat_input()
    if box is None:
        return "没找到输入框"
    head, why = _pick(uia, box, names, only)
    return why or _send(uia, title, box, head, msg)


def say_all(uia, title, msg):
    """艾特全体成员再说 msg。返回的跟 say 一样。"""
    box = uia._chat_input()
    if box is None:
        return "没找到输入框"
    head, why = _pick(uia, box, [ALL], [ALL])
    return why or _send(uia, title, box, head, msg)


def _send(uia, title, box, head, msg):
    """框里已经有 head 了：贴正文，回车。"""
    uia._clip_set(msg)
    box.SendKeys("{Ctrl}{End}{Ctrl}v", waitTime=0.1)
    rhythm.gate("send")           # 可能要等上一阵，等完再看一遍
    rhythm.nap(0.2)
    ok, got, _ = uia._paste_landed(box, head + msg)
    if not ok or not _neat(got).startswith(_neat(head)):
        return "正文没贴进去"
    if uia.current_chat() != title:
        return "回车前开着的已经不是这个群"
    try:
        box.SendKeys("{Enter}", waitTime=0.05)
    except Exception:             # 报了错也可能已经按下去了，由调用的到微信库里核对
        pass
    return ""
