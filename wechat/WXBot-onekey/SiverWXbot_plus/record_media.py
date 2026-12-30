# -*- coding: utf-8 -*-
"""转发的聊天记录里的图；还有聊天里的视频，都得点一下微信才去下。

卡片点开了微信才去下，滚到哪张下哪张。落在 msg/attach/<群编号的 md5>/<年-月>/Rec/<一串>/Img/，
文件名是记录里第几条，带 _t 的是小图，加密跟普通图一样。不靠文件名认，只认记录里写着的指纹，免得拿错别的记录的。
"""
import glob
import hashlib
import os
import re
import time
from functools import cached_property

EXTRA = 64                   # 加密后最多比原图多几个字节，实测 31
CLOSE = 0x0010               # WM_CLOSE


class Pictures:
    """一个群里转发记录的图。dl：库里取图的那个。"""

    def __init__(self, dl, room):
        self.dl, self.room, self.got = dl, room, {}

    @cached_property
    def dir(self):
        return os.path.join(self.dl.db.account_dir, "msg", "attach", hashlib.md5(self.room.encode()).hexdigest())

    def _find(self, md5, size):
        if not md5 or not size:
            return None
        if md5 not in self.got:
            for path in glob.glob(os.path.join(glob.escape(self.dir), "*", "Rec", "*", "Img", "*")):
                try:
                    if size <= os.path.getsize(path) <= size + EXTRA and hashlib.md5(data := self.dl.decrypt_image(path)).hexdigest() == md5:
                        self.got[md5] = data
                        break
                except (OSError, ValueError):        # 正写着、解不开的，当还没有
                    continue
        return self.got.get(md5)

    def full(self, m):
        return self._find(m.get("md5"), m.get("size"))

    def small(self, m):
        return self._find(m.get("small_md5"), m.get("small_size"))


def _squash(text):
    return re.sub(r"\s+", "", text or "")


def _windows():
    """这会儿看得见的顶层窗口：{句柄: 标题}。"""
    import win32gui
    out = {}
    win32gui.EnumWindows(lambda h, _: out.update({h: win32gui.GetWindowText(h)}) if win32gui.IsWindowVisible(h) else None, None)
    return out


def _front():
    import win32gui
    return win32gui.GetForegroundWindow()


def _on(hwnd, x, y):
    """屏幕上这一点露在最外面的是不是这个窗口。被别的程序盖着就不能点。"""
    import win32con
    import win32gui
    return win32gui.GetAncestor(win32gui.WindowFromPoint((int(x), int(y))), win32con.GA_ROOT) == hwnd


def _close(hwnd):
    import win32gui
    win32gui.PostMessage(hwnd, CLOSE, 0, 0)


def spot(uia, fits):
    """开着的这个会话里，那一条点哪儿。fits(界面上的字) 说是不是它；同样的有几条就点最下面的，屏幕上没有返回空。"""
    rows = uia._message_list()
    if rows is None:
        return None
    box = rows.BoundingRectangle
    for one in reversed(rows.GetChildren()):
        r = one.BoundingRectangle
        if box.top < (r.top + r.bottom) // 2 < box.bottom and fits(_squash(one.Name)):
            return uia._row_content_point(r)
    return None


def open_card(uia, card, title, done, seconds=20, pause=0.6):
    """会话已经开着：点开那张卡片，往下滚到底，done() 说图齐了就停。返回 "" 或者没成的原因。只关这次点开的窗口。"""
    main, end = uia._win.NativeWindowHandle, time.monotonic() + seconds
    fits = lambda name: name.startswith(_squash(card)[:80])
    uia._force_foreground(main)
    time.sleep(pause)
    at = spot(uia, fits)
    for _ in range(6):                       # 后面又说了好多句，卡片滚上去了
        if at or time.monotonic() > end:
            break
        r = uia._message_list().BoundingRectangle if uia._message_list() is not None else None
        if r is None or not _on(main, x := (r.left + r.right) // 2, y := (r.top + r.bottom) // 2):
            break
        uia._wheel_at(x, y, 360)
        time.sleep(pause)
        at = spot(uia, fits)
    if not at:
        return "屏幕上没找到那张卡片"
    if not _on(main, *at):
        return "微信被别的窗口盖着，没敢点"
    before = _windows()
    uia._click_at(*at)
    hwnd = None
    while not hwnd and time.monotonic() < end:
        time.sleep(0.3)
        now = _windows()
        hwnd = next((h for h, name in now.items() if h != main and name == title and (h not in before or h == _front())), None)      # 本来就有人开着的，点了只是翻到前面
    if not hwnd:
        return "点了，记录没打开"
    try:
        import win32gui
        uia._force_foreground(hwnd)
        while time.monotonic() < end and not done():
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            x, y = (left + right) // 2, (top + bottom) // 2
            if _on(hwnd, x, y):
                uia._wheel_at(x, y, -240)
            time.sleep(pause)
    finally:
        if hwnd not in before:
            _close(hwnd)
    return ""


def open_video(uia, long, done, seconds, pause=0.3):
    """会话已经开着：点一下那条视频，微信就去下，下完 done() 为真。返回 "" 或者没成的原因。

    界面上写着“视频 下载0:13”，按时长 long（秒）认是哪条。没下过的点一下只下载、不弹窗，13 秒的两秒多下完。
    """
    main, end, rolled = uia._win.NativeWindowHandle, time.monotonic() + seconds, False
    fits = lambda name: name.startswith("视频") and name.endswith(f"{long // 60}:{long % 60:02d}")
    uia._force_foreground(main)
    time.sleep(pause)
    try:
        while not (at := spot(uia, fits)):       # 后面又说了好多句，滚上去了
            r = uia._message_list().BoundingRectangle if uia._message_list() is not None else None
            if time.monotonic() > end or r is None or not _on(main, x := (r.left + r.right) // 2, y := (r.top + r.bottom) // 2):
                return "屏幕上没找到那条视频"
            for _ in range(4):
                uia._wheel_at(x, y, 1200)
            rolled = True
            time.sleep(pause)
        if not _on(main, *at):
            return "微信被别的窗口盖着，没敢点"
        uia._click_at(*at)
        while not done():
            if time.monotonic() > end + pause:
                return "点了，还没下完"
            time.sleep(pause)
        return ""
    finally:
        if rolled:
            uia.scroll_message_list_to_bottom()      # 不滚回去，后面来的图微信不去下
