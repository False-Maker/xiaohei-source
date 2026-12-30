# -*- coding: utf-8 -*-
"""把一个人移出群：群信息面板 → “移出” → 弹出来的小窗里搜名字、打勾 → 再点“移出”。小黑得是群主或者管理员。

小窗里搜出来的那一行读不到名字，勾上以后右边写着“移除某某”、上头写着“已选择1个联系人”，靠这两样核对勾的是谁。
宁可不踢，也别踢错：这个名字群里只有 TA 叫、一共只勾了一个、右边写的真是 TA，才点“移出”。差一样就说为什么，点取消。
这儿只管窗口，该不该踢不归它管；踢没踢成由 wxauto_compat 的 kick 到群名单里核对。

最后点“移出”以后微信还会不会再问一遍，没真踢过人，不知道：弹出来带“移出”“确定”的就再点一下。
"""
import re
import time

from wechatauto.uia_driver import _find_by, auto

import mention
import record_media

PICKER = "微信移出群成员"
SURE = ("移出", "确定", "确认")
OPEN_SECONDS, DONE_SECONDS = 5, 8
MOST = 10                    # 搜出来最多挨个看几行


def _find(root, seconds=4, **want):
    end = time.monotonic() + seconds
    while True:
        hit = _find_by(root, lambda c: all(getattr(c, k) == v for k, v in want.items()), max_depth=30, deadline=time.monotonic() + 4)
        if hit is not None or time.monotonic() > end:
            return hit
        time.sleep(0.2)


def button(cells):
    """成员格子的位置 → “移出”点哪儿。它读不到，只知道排在所有成员、“添加”的后面，一行几个照着数。cells：[(左, 上, 右, 下)]。"""
    lefts, tops = sorted({c[0] for c in cells}), sorted({c[1] for c in cells})
    if len(tops) < 2:
        return None
    row, col = divmod(len(cells) + 1, len(lefts))
    left, _, right, _ = cells[0]
    return lefts[col] + (right - left) // 2, tops[0] + (tops[1] - tops[0]) * row + (right - left) // 2      # 格子上半截是头像，下半截是名字，点头像那块


def _picker(uia, main):
    """群信息面板已经开着：点“移出”，返回小窗的句柄，没出来是 None。"""
    grid = _find(uia._win, AutomationId="chat_member_list")
    boxes = [c.BoundingRectangle for c in grid.GetChildren()] if grid is not None else []
    at = button([(r.left, r.top, r.right, r.bottom) for r in boxes])
    if not at or not record_media._on(main, *at):
        return None
    uia._click_at(*at)
    end = time.monotonic() + OPEN_SECONDS
    while time.monotonic() < end:
        if hwnd := next((h for h, name in record_media._windows().items() if name == PICKER), None):
            return hwnd
        time.sleep(0.2)


def _search(uia, root, name):
    """搜这个名字，返回搜出来的几行。连着两回一样多才算停稳了。"""
    box = _find(root, ClassName="mmui::XValidatorTextEdit")
    if box is None:
        return []
    uia._click_ctrl(box)
    uia._set_text(box, name)
    last, end = -1, time.monotonic() + 4
    time.sleep(0.6)
    while time.monotonic() < end:
        found = _find(root, 0, AutomationId="sp_search_list")
        rows = found.GetChildren() if found is not None else []
        if rows and len(rows) == last:
            return rows
        last = len(rows)
        time.sleep(0.4)
    return []


def _picked(root):
    """→ (勾了几个, 右边写的是谁)。读不出来的是 (-1, "")。"""
    box = _find(root, 1, AutomationId="sp_choice_contact_list")
    count = re.search(r"\d+", box.Name or "") if box is not None else None
    row = _find_by(box, lambda c: (c.ClassName or "").endswith("SPChoiceContactRow"), max_depth=6, deadline=time.monotonic() + 2) if count else None
    return int(count[0]) if count else -1, mention._neat((row.Name or "").removeprefix("移除")) if row is not None else ""


def _choose(uia, root, only):
    """勾上 TA。返回没成的原因。勾着别人的当场去掉。"""
    seen = 0
    for name in only:
        for row in _search(uia, root, name)[:MOST]:
            seen += 1
            uia._click_ctrl(row)
            time.sleep(0.5)
            count, who = _picked(root)
            if count == 1 and who in only:
                return ""
            if count:                        # 勾上的是别人，或者看不出来
                uia._click_ctrl(row)
                time.sleep(0.5)
                if _picked(root)[0]:
                    return "勾错了人又去不掉，没敢往下点"
    return "搜出来的里头没有能移出的 TA" if seen else "没搜到 TA"


def _confirm(uia, root, hwnd, before):
    """点“移出”，又弹出来问一遍的再点一下。小窗关了、没有新弹出来的才算完。返回没成的原因。"""
    sure = _find(root, 1, AutomationId="confirm_btn")
    if sure is None or not sure.IsEnabled or sure.Name != "移出":
        return "“移出”按钮点不了"
    uia._click_ctrl(sure)
    pid, asked, still, end = uia._pid_from_hwnd(hwnd), 0, 0, time.monotonic() + DONE_SECONDS
    while time.monotonic() < end:
        time.sleep(0.4)
        now = record_media._windows()
        new = [h for h in now if h not in before and h != hwnd and uia._pid_from_hwnd(h) == pid]
        if hwnd not in now and not new:
            still += 1
            if still > 1:
                return ""
            continue
        still = 0
        for one in (*new, *([hwnd] if hwnd in now else [])):
            again = _find_by(auto.ControlFromHandle(one), lambda c: c.ControlTypeName == "ButtonControl" and c.Name in SURE and c.AutomationId != "confirm_btn", max_depth=25, deadline=time.monotonic() + 1)
            if again is not None and asked < 2:
                uia._click_ctrl(again)
                asked += 1
                break
    return "点了“移出”，窗口还没关"


def kick(uia, names, taken):
    """开着的就是这个群：把 TA 移出去。返回空的，或者没成的原因。names：TA 在这个群里的几个叫法。taken：群里别人的叫法。"""
    others = set(map(mention._neat, taken))
    only = [n for n in dict.fromkeys(map(mention._neat, names)) if n and n not in others]
    if not only:
        return "跟群里别人重名，分不清"
    main, hwnd = int(uia._win.NativeWindowHandle), None
    uia._force_foreground(main)
    more = _find(uia._win, Name="聊天信息", ClassName="mmui::XButton")
    if more is None:
        return "没找到群信息那个按钮"
    panel = lambda seconds=0: _find(uia._win, seconds, ClassName="mmui::ChatRoomMemberInfoView")
    try:
        if panel() is None:
            uia._click_ctrl(more)
            if panel(OPEN_SECONDS) is None:
                return "群信息没打开"
            time.sleep(0.6)
        before = record_media._windows()
        hwnd = _picker(uia, main)
        if not hwnd:
            return "没点出移出成员的窗口"
        root = auto.ControlFromHandle(hwnd)
        return _choose(uia, root, only) or _confirm(uia, root, hwnd, before)
    finally:
        if hwnd and hwnd in record_media._windows():
            if (no := _find(auto.ControlFromHandle(hwnd), 1, AutomationId="cancel_btn")) is not None:
                uia._click_ctrl(no)
            else:
                record_media._close(hwnd)
            time.sleep(0.5)
        if panel() is not None:
            uia._click_ctrl(more)
