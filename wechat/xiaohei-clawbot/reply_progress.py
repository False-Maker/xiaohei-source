"""正在输入和工具进度都是临时信号。没有补发、确认、正文、任务参数，也不占 Chat.sending。"""
import random
import threading
import time
import uuid
from contextlib import contextmanager

import ilink
from wx_common import progress_label

RENEW, SLOW = 5, 2.0             # 秒；如实报慢工具，不给每句普通回复编一个工具
_local = threading.local()


def current():
    return getattr(_local, "run", None)


def _background(target, name, *args):
    try:
        threading.Thread(target=target, args=args, name=name, daemon=True).start()
    except RuntimeError:
        pass  # 状态线程起不来也不能影响正文或派活


class Activity:
    """每个绑定独立缓存。输入的开始和取消串行，慢请求不能让上一轮的取消覆盖下一轮。"""
    def __init__(self, chat):
        self.chat = chat
        self.serial = threading.Lock()
        self.account, self.ticket, self.refresh, self.backoff = None, "", 0, 2
        self.latest = None

    @contextmanager
    def reply(self):
        run = Run(self)
        self.latest = run.id
        _local.run = run
        try:
            if run.context and run.login:
                _background(self._typing, "typing", run)
            yield run
        finally:
            run.done.set()
            _local.run = None

    def _failed(self):
        self.ticket = ""
        self.refresh = time.monotonic() + self.backoff
        self.backoff = min(3600, self.backoff * 2)

    def _typing(self, run):
        with self.serial:
            net, started = self.chat.hub.net, False
            try:
                if run.done.is_set() or not run.live():
                    return
                if self.account != run.login:
                    self.account, self.ticket, self.refresh, self.backoff = run.login, "", 0, 2
                if time.monotonic() >= self.refresh:
                    config = net.getconfig(run.login, run.context)
                    if not run.live():
                        return
                    self.ticket = config.get("typing_ticket") or ""
                    self.refresh, self.backoff = time.monotonic() + random.uniform(3600, 86400), 2
                ticket = self.ticket
                while ticket and not run.done.is_set() and run.live():
                    started = True
                    net.sendtyping(run.login, ticket, ilink.TYPING)
                    if run.done.wait(RENEW):
                        break
            except Exception:
                self._failed()
            finally:
                # sendtyping 不带 context。即使开始请求超时，也尽量给同一绑定取消一次。
                if started:
                    try:
                        if run.bound():
                            net.sendtyping(run.login, ticket, ilink.CANCEL)
                    except Exception:
                        self._failed()


class Run:
    def __init__(self, activity):
        self.activity, self.chat = activity, activity.chat
        self.id, self.done = str(uuid.uuid4()), threading.Event()
        with self.chat.lock:
            self.login = self.chat._session
            self.user, self.context = self.chat.d["user"], self.chat.signal_context
        self.visible, self.failures, self.serial = False, 0, threading.Lock()

    def bound(self):
        c = self.chat
        return (self.login and self.login["user"] == self.user == c.d["user"] and self.login["bot"] == c.d["bot"]
                and self.login["token"] != c.dead and c.hub.login(c.name) == self.login)

    def live(self):
        c = self.chat
        return (self.context and self.id == self.activity.latest and not c.hub.stop.is_set() and not c.d["closed"]
                and self.context == c.signal_context == c.d["context"] and self.bound())

    def enabled(self):
        return self.login and self.failures < 3


class Tool:
    """一次真实调用。11 成了才发 12；连续三次没发成就停报这一轮，下一轮重置。"""
    def __init__(self, action, run=None):
        self.run, self.name = run or current(), progress_label(action)
        self.id, self.end, self.status = uuid.uuid4().hex, threading.Event(), "completed"

    def __enter__(self):
        if self.run and self.run.enabled():
            self.start = time.time_ns() // 1_000_000
            _background(self._send, "tool-progress")
        return self

    def __exit__(self, exc, *_):
        if exc:
            self.status = "failed"
        self.finish = time.time_ns() // 1_000_000
        self.end.set()

    def _send(self):
        run = self.run
        if self.end.wait(SLOW):
            return
        # 只串行进度自身。遇到慢请求，后面已经做完的工具直接略过，不补报。
        with run.serial:
            try:
                if not run.enabled() or not run.live() or self.end.is_set():
                    return
                send = run.chat.hub.net.send
                send(run.login, run.context, ilink.tool_item(self.name, self.id, self.start), "xh-" + uuid.uuid4().hex, run.id)
                run.visible = True
                self.end.wait()
                if run.live():
                    item = ilink.tool_item(self.name, self.id, self.finish, self.status)
                    send(run.login, run.context, item, "xh-" + uuid.uuid4().hex, run.id)
                    run.failures = 0
            except ilink.Stale:
                run.context = ""   # 该上下文不再发状态；不改正文收发的登录、重试或回执
            except Exception:
                run.failures += 1
