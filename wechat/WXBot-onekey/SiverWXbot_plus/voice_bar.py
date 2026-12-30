# -*- coding: utf-8 -*-
"""发点一下就播的语音条。

微信电脑版只肯现场录麦克风（输入框右边的“发语音 ( 按住右 Alt )”），塞不了文件。所以借一块虚拟声卡 VB-CABLE：
按住右 Alt，把合成好的声音放进 CABLE Input，微信从 CABLE Output 那头当麦克风录下来，放完松手就发出去。
默认录音设备必须已经是 CABLE Output 才动手，不然录到的是屋里的声音。这里不去改系统的默认设备，由主人自己设。
"""
import contextlib
import ctypes
import time

BUTTON, KEY = "发语音", "右Alt"
PLAY, LISTEN = "CABLE Input", "CABLE Output"
BAR_MAX = 55                     # 秒。微信一条最长 60 秒，前后留点空
LEAD, TAIL = 0.6, 0.4            # 秒。按下后等它开录、放完等它收尾，免得掐头去尾


class NoBar(RuntimeError):
    """这会儿发不了语音条。"""


def device(sd):
    """→ 往哪个设备放。没装虚拟声卡、默认麦克风不对都报出来。"""
    sd._terminate()              # 设备名单只在启动时读一次，重读才看得到后来装的、改的
    sd._initialize()
    play = [i for i, d in enumerate(sd.query_devices()) if PLAY in d["name"] and d["max_output_channels"]]
    if not play:
        raise NoBar("没装虚拟声卡 VB-CABLE")
    mic = sd.query_devices(kind="input")["name"]
    if LISTEN not in mic:
        raise NoBar(f"默认麦克风是「{mic}」，不是 {LISTEN}")
    return play[0]               # 排最前的是 MME，什么采样率都收


def button(win):
    """输入框旁边那颗按钮。快捷键被改过就不按，免得按出别的来。"""
    todo = [win]
    while todo:
        c = todo.pop()
        name = c.Name or ""
        if c.ControlTypeName == "ButtonControl" and name.startswith(BUTTON):
            if KEY not in name.replace(" ", ""):
                raise NoBar(f"发语音的快捷键不是右 Alt：{name}")
            return c
        if "List" not in c.ControlTypeName:       # 聊天记录和会话列表不用翻
            todo += c.GetChildren()
    raise NoBar("微信里没找到“发语音”的按钮")


class _Key(ctypes.Structure):
    _fields_ = [("vk", ctypes.c_ushort), ("scan", ctypes.c_ushort), ("flags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("extra", ctypes.c_size_t)]


class _Input(ctypes.Structure):
    # 联合体按最大的 MOUSEINPUT 算，64 位下整个要 40 字节，短了系统不认
    _fields_ = [("type", ctypes.c_ulong), ("key", _Key), ("pad", ctypes.c_ubyte * 8)]


def _alt(up):
    """右 Alt = 左 Alt 的扫描码加“扩展键”标记。"""
    one = _Input(type=1, key=_Key(vk=0xA5, scan=0x38, flags=0x1 | (0x2 if up else 0)))
    if ctypes.windll.user32.SendInput(1, ctypes.byref(one), ctypes.sizeof(one)) != 1:
        raise NoBar("按键没送进去")


@contextlib.contextmanager
def held(alt=_alt):
    """按住，出了什么事都要松开。"""
    try:
        alt(False)
        yield
    finally:
        alt(True)


def in_front(win):
    """右 Alt 是按给最前面那个窗口的，得是微信才行。"""
    return ctypes.windll.user32.GetForegroundWindow() & 0xffffffff == win.NativeWindowHandle & 0xffffffff


def record(pcm, rate, where, sd):
    """按住说话，放完松手。调用前要确认微信在最前面、开着的就是那个人。"""
    with held():
        time.sleep(LEAD)
        sd.play(pcm, rate, device=where)
        sd.wait()
        time.sleep(TAIL)
