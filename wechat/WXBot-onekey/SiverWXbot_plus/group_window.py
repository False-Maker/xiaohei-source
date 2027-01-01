"""Windows 中文独立群窗口。只在已启用发送且目标唯一时操作，截图只在内存中核验。"""
import asyncio
import ctypes
import re
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import win32api as api
import win32con as key
import win32gui as ui
import win32process
from PIL import ImageGrab, ImageOps
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import Buffer

from group_adapter import receipt
from wxauto_compat import _locked, rhythm

LOCK = threading.RLock()


class Blocked(Exception):
    pass


def need(ok, reason="发送窗口不符"):
    if not ok:
        raise Blocked(reason)


async def recognize(im):
    data = im.convert("RGBA").tobytes("raw", "BGRA")
    src = Buffer(len(data))
    src.length = len(data)
    memoryview(src)[:] = data
    bmp = SoftwareBitmap.create_copy_from_buffer(src, BitmapPixelFormat.BGRA8, *im.size)
    try:
        engine = OcrEngine.try_create_from_user_profile_languages()
        need(engine, "本地文字识别不可用")
        result = await engine.recognize_async(bmp)
        return [line.text.replace(" ", "") for line in result.lines]
    finally:
        bmp.close()


def words(im, cutoff, scale=1):
    view = ImageOps.autocontrast(im.convert("L"), cutoff=cutoff)
    if scale != 1:
        view = view.resize((view.width * scale, view.height * scale))
    return asyncio.run(recognize(view))


def rectangles(im, low, high):
    edges = cv2.Canny(np.asarray(im), low, high)
    contours = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]
    return {cv2.boundingRect(c) for c in contours}


def matches(rows, alias, nickname):
    return bool(alias and nickname and nickname.replace(" ", "") in rows and
                any(re.fullmatch(r"微信号[^A-Za-z0-9_-]" + re.escape(alias), t) for t in rows))


def uid_of(w):
    return win32process.GetWindowThreadProcessId(w)[1]


def point(w, pos):
    return ui.GetAncestor(ui.WindowFromPoint(pos), 2) == w


def foreground(w):
    need(not _locked() and ui.GetForegroundWindow() == w and ui.IsWindowVisible(w) and not ui.IsIconic(w))


def grab(w, box):
    foreground(w)
    im = ImageGrab.grab(bbox=box)
    foreground(w)
    return im


def move(w, pos):
    foreground(w)
    need(point(w, pos))
    api.SetCursorPos(pos)
    time.sleep(.12)
    foreground(w)
    need(ui.GetCursorPos() == pos and point(w, pos))


def press(w, pos):
    foreground(w)
    need(ui.GetCursorPos() == pos and point(w, pos))
    api.mouse_event(key.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    try:
        time.sleep(.06)
    finally:
        api.mouse_event(key.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


class Windows:
    def __init__(self, wx, gui):
        self.wx, self.gui = wx, gui
        self.pid, self.main = gui.pid, gui.main_hwnd
        self.me = wx._self_wxid
        self.cls = ui.GetClassName(self.main)
        need(self.me and self.pid and self.main and re.fullmatch(r"Qt\d+QWindowIcon", self.cls))
        need(self.linked(), "主窗口或账号不符")

    def linked(self):
        return (self.gui.main_hwnd == self.main and ui.IsWindow(self.main) and
                uid_of(self.main) == self.pid and ui.GetClassName(self.main) == self.cls and
                ui.GetWindowText(self.main) == "微信" and self.wx.groups.online())

    def front(self, w):
        need(not _locked() and self.linked() and uid_of(w) == self.pid, "主窗口或账号不符")
        need(ui.IsWindowVisible(w))
        if ui.IsIconic(w):
            ui.ShowWindow(w, key.SW_RESTORE)
        if ui.GetForegroundWindow() != w:
            try:
                ui.SetForegroundWindow(w)
            except Exception:
                pass
        time.sleep(.5)
        if ui.GetForegroundWindow() != w:
            need(not _locked() and self.linked())
            api.keybd_event(key.VK_MENU, 0, 0, 0)
            api.keybd_event(key.VK_MENU, 0, key.KEYEVENTF_KEYUP, 0)
            ui.SetForegroundWindow(w)
            time.sleep(.4)
        foreground(w)

    def account(self):
        self.front(self.main)
        need(self.linked(), "主窗口或账号不符")
        c = self.wx._db._contact_conn()
        try:
            alias = c.execute("SELECT alias FROM contact WHERE username=?", (self.me,)).fetchone()[0]
        finally:
            c.close()
        x, y = ui.ClientToScreen(self.main, (0, 0))
        x, y = max(0, x), max(0, y)
        view = grab(self.main, (x, y, x + 93, y + 169))
        avatars = [(x + a + w//2, y + b + h//2) for a, b, w, h in rectangles(view, 40, 80)
                   if abs(w-56) <= 4 and abs(h-56) <= 4 and abs(w-h) <= 2 and 10 <= a <= 25 and 50 <= b <= 78]
        need(len(avatars) == 1, "未确认主窗头像")
        move(self.main, avatars[0])
        press(self.main, avatars[0])
        time.sleep(.7)
        card = ui.GetForegroundWindow()
        need(card != self.main and uid_of(card) == self.pid and
             ui.GetClassName(card) == self.cls.replace("Icon", "ToolSaveBits"), "未确认本人资料窗")
        try:
            x, y, r, b = ui.GetWindowRect(card)
            need(r-x >= 452 and b-y >= 168, "未确认本人资料窗")
            im = grab(card, (x+157, y+63, x+452, y+168))
            need(matches(words(im, 1), alias, self.wx.nickname), "主窗口或账号不符")
        finally:
            if ui.GetForegroundWindow() == card and not _locked():
                api.keybd_event(key.VK_ESCAPE, 0, 0, 0)
                api.keybd_event(key.VK_ESCAPE, 0, key.KEYEVENTF_KEYUP, 0)
                time.sleep(.5)
        need(self.linked(), "主窗口或账号不符")

    def _dialogs(self, title):
        found = []

        def visit(w, _):
            if (w != self.main and ui.IsWindowVisible(w) and uid_of(w) == self.pid and
                    ui.GetClassName(w) == self.cls and ui.GetWindowText(w) == title):
                found.append(w)
        ui.EnumWindows(visit, None)
        return found

    def button(self, w, active=False):
        left, top, r, b = ui.GetWindowRect(w)
        need(r-left > 350 and b-top > 250)
        im = grab(w, (r-150, b-90, r, b-2))
        rects = [(x, y, a, h) for x, y, a, h in rectangles(im, 13, 25)
                 if 30 <= x <= 43 and 7 <= y <= 17 and 68 <= a <= 80 and 36 <= h <= 46]
        need(rects, "不能确认发送控件")
        x, y, a, h = rects[0]
        pixels = np.asarray(im, dtype=np.int16)[y+4:y+h-4, x+4:x+a-4, :3]
        green_pixels = ((pixels[:,:,1] > 115) & (pixels[:,:,1]-pixels[:,:,0] > 45)
                        & (pixels[:,:,1]-pixels[:,:,2] > 15)).sum()
        glyph = np.asarray(im.convert("L"), dtype=np.float32)[18:47, 49:96]
        if active:
            # 白字绿底时 OCR 可能读不出来。只接受刚在这个窗口识别过的同一对字。
            old_w, old_glyph = self.caption
            corr = cv2.matchTemplate(glyph, old_glyph, cv2.TM_CCOEFF_NORMED)[0,0]
            need(old_w == w and green_pixels > 35 and
                 (abs(corr) > .91 or any("发送" in words(im, 2, z) for z in (3, 4, 5))), "输入未就绪")
        else:
            need(green_pixels < 5, "不能确认发送控件")
            if not any("发送" in words(im, 2, z) for z in (3, 4, 5)):
                # 独立群窗重叠时，边框阴影会干扰整块识别。仅复核唯一按钮本身。
                need(len(rects) == 1, "不能确认发送控件")
                button = im.crop((x-6, y-6, x+a+6, y+h+6))
                need(sum(words(button, 2, z) == ["发送"] for z in (5, 6, 7)) >= 2, "不能确认发送控件")
            self.caption = w, glyph
        for i in (x+9, x+a-10):
            red, green, blue = im.getpixel((i, y+h//2))[:3]
            if not active:
                need(225 <= red <= 245 and red == green == blue, "已有草稿或输入未就绪")
        pos = (r-150+x+a//2, b-90+y+h//2)
        need(point(w, pos))
        return pos

    def input(self, w):
        self.front(w)
        button = self.button(w)
        x, y, r, b = ui.GetWindowRect(w)
        pos = (x+(r-x)//2, b-112)
        move(w, pos)
        need(ui.GetCursorInfo()[1] == ui.LoadCursor(0, key.IDC_IBEAM), "输入框不可用")
        return pos, button

    def hot(self, w, vk, ctrl=True):
        foreground(w)
        self.gui._input.key(vk, ctrl=ctrl)
        time.sleep(.18)

    def readback(self, w, value):
        import pyperclip
        seq = ctypes.windll.user32.GetClipboardSequenceNumber
        self.hot(w, ord("A"))
        number = seq()
        self.hot(w, ord("C"))
        copied = seq()
        need(copied and number != copied and pyperclip.paste().replace("\r\n", "\n") ==
             value.replace("\r\n", "\n") and seq() == copied, "正文复核失败")
        self.hot(w, key.VK_RIGHT, False)
        return copied

    def paste(self, w, kind, value, check):
        import pyperclip
        import win32clipboard as clip

        if kind == "text":
            need(self.gui.set_clipboard(value) and pyperclip.paste() == value, "文字未就绪")
        else:
            need(self.gui.copy_files_to_clipboard([value]), "文件未就绪")
            clip.OpenClipboard()
            try:
                paths = clip.GetClipboardData(key.CF_HDROP)
                need(len(paths) == 1 and Path(paths[0]).samefile(value), "文件未就绪")
            finally:
                clip.CloseClipboard()
        seq = ctypes.windll.user32.GetClipboardSequenceNumber
        number = seq()
        check()
        need(number and seq() == number, "剪贴板变动")
        self.hot(w, ord("V"))
        if kind == "text":
            return self.readback(w, value)
        time.sleep(.55)
        return number

    def send(self, sub, kind, value):
        """返回 True、False 或 None，分别表示有回执、未点击、点击结果未知。"""
        attempted = False
        try:
            groups, uid = self.wx.groups, sub.uid
            title = groups.title(uid, unique=True)
            need(groups.bound(sub, title) and self.linked())
            rhythm.gate("send" if kind == "text" else "send-file")
            with LOCK:
                need(groups.bound(sub, title))
                self.account()
                dialogs = self._dialogs(title)
                need(len(dialogs) == 1, "未找到唯一独立群窗口")
                w = dialogs[0]
                edit, button = self.input(w)
                rect = ui.GetWindowRect(w)
                seq = ctypes.windll.user32.GetClipboardSequenceNumber

                def check():
                    need(groups.bound(sub, title) and self.linked() and self._dialogs(title) == [w])
                    need(ui.GetWindowRect(w) == rect)
                    foreground(w)

                check()
                press(w, edit)
                time.sleep(.2)
                check()
                # 复制序号变化说明存在草稿。停在这里，不清空输入框。
                self.hot(w, ord("A"))
                number = seq()
                self.hot(w, ord("C"))
                need(number and seq() == number, "已有草稿或输入未就绪")
                self.hot(w, key.VK_RIGHT, False)
                check()
                need(self.button(w) == button)
                copied = self.paste(w, kind, value, check)
                check()
                pos = self.button(w, active=True)
                need(abs(pos[0]-button[0]) <= 3 and abs(pos[1]-button[1]) <= 3)
                before = self.wx._mine(uid)
                move(w, pos)
                check()
                need(copied and seq() == copied and self.button(w, active=True) == pos)
                if kind == "text":
                    copied = self.readback(w, value)
                check()
                need(seq() == copied and self.button(w, active=True) == pos)
                attempted = True
                press(w, pos)
            end = time.monotonic() + (12 if kind == "text" else 45)
            while time.monotonic() < end and self.linked() and groups.current(sub):
                rows = self.wx._db.get_messages(uid, limit=30)
                if receipt(rows, uid, self.me, before, kind, value):
                    return True
                time.sleep(.4)
            return None
        except Exception:
            return None if attempted else False
