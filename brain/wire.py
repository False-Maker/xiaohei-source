"""大脑和电脑助手之间那根线。两头用同一套：任何一头都能叫对方做一件事，等它回话。

一条消息是一个 JSON：{"call": 编号, "do": 名字, "args": {}}，回话是 {"back": 编号, "ok": 结果} 或 {"back": 编号, "bad": "原因"}。
"""
import asyncio
import json
import logging

from aiohttp import WSMsgType

log = logging.getLogger("wire")


class Gone(Exception):
    """线断了，或者对方没回话。"""


class Wire:
    def __init__(self, ws, does):
        """ws：aiohttp 的 WebSocket，哪一头的都行。does：{名字: async 函数}，对方能叫我做的事。"""
        self.ws, self.does = ws, does
        self.waiting, self.count, self.tasks = {}, 0, set()

    async def call(self, do, timeout=20, /, **args):
        self.count += 1
        n, done = self.count, asyncio.get_running_loop().create_future()
        self.waiting[n] = done
        try:
            await self.ws.send_str(json.dumps({"call": n, "do": do, "args": args}, ensure_ascii=False))
            return await asyncio.wait_for(done, timeout)
        except (asyncio.TimeoutError, ConnectionError, RuntimeError) as ex:
            raise ex if isinstance(ex, Refused) else Gone(f"{do}：{type(ex).__name__}") from ex
        finally:
            self.waiting.pop(n, None)

    async def run(self):
        """一直收，直到线断。"""
        try:
            async for m in self.ws:
                if m.type != WSMsgType.TEXT:
                    continue
                m = json.loads(m.data)
                if "do" in m:  # 不排队：选选项要等好几秒，不能把别的挡住
                    t = asyncio.create_task(self._do(m))
                    self.tasks.add(t)
                    t.add_done_callback(self.tasks.discard)
                elif (done := self.waiting.get(m.get("back"))) and not done.done():
                    done.set_exception(Refused(m["bad"])) if "bad" in m else done.set_result(m.get("ok"))
        finally:
            for done in self.waiting.values():
                if not done.done():
                    done.set_exception(Gone("线断了"))

    async def _do(self, m):
        try:
            if m["do"] not in self.does:
                raise KeyError(f"不会做 {m['do']}")
            back = {"ok": await self.does[m["do"]](**m.get("args") or {})}
        except Exception as ex:
            log.warning("%s 没做成：%s %s", m["do"], type(ex).__name__, ex)
            back = {"bad": str(ex)[:300] or type(ex).__name__}
        try:
            await self.ws.send_str(json.dumps({"back": m["call"], **back}, ensure_ascii=False))
        except (ConnectionError, RuntimeError):
            pass


class Refused(RuntimeError):
    """对方收到了，但没做成。"""
