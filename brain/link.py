"""大脑这头：电脑助手连进来的门，一台电脑一扇。没连着，就是电脑不在。"""
import hmac
import ipaddress
import logging
import secrets

from aiohttp import web

from wire import Gone, Wire

log = logging.getLogger("link")


def token(file):
    """连线的口令，第一次用时自己生成。"""
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch(mode=0o600)
        file.write_text(secrets.token_urlsafe(32) + "\n", encoding="utf-8")
    return file.read_text(encoding="utf-8").strip()


def knows(req, word):
    """来的人报没报对口令。"""
    said = req.headers.get("Authorization", "").encode("utf-8", "surrogateescape")
    return bool(word) and hmac.compare_digest(said, f"Bearer {word}".encode())


def same_network(a, b):
    """两个来路是不是同一个 Wi-Fi：大脑在家里时，都是内网地址；大脑在云上时，看到的是同一个出口。"""
    if not a or not b:
        return False
    try:
        return a == b or (ipaddress.ip_address(a).is_private and ipaddress.ip_address(b).is_private)
    except ValueError:
        return False


class Link:
    def __init__(self, token, does=None, came=None, name="电脑助手"):
        """does：助手能叫大脑做的事。came：助手连上时要做的事。"""
        self.token, self.does, self.came, self.name = token, does or {}, came, name
        self.wire, self.ip = None, ""

    @property
    def online(self):
        return self.wire is not None

    def near(self, ip):
        """电脑是不是就在机器人旁边。只是开着、人在外地，不算。"""
        return self.online and same_network(self.ip, ip)

    async def call(self, do, timeout=20, /, **args):
        if not self.wire:
            raise Gone("电脑不在")
        return await self.wire.call(do, timeout, **args)

    async def handle(self, req, ip):
        if not knows(req, self.token):
            log.warning("口令不对，不让连：%s", ip or "没说从哪来")
            return web.Response(status=403)
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=2 ** 22)
        await ws.prepare(req)
        old, wire = self.wire, Wire(ws, self.does)
        self.wire, self.ip = wire, ip
        if old:
            await old.ws.close()
        log.info("%s连上了", self.name)
        if self.came:
            self.came()
        try:
            await wire.run()
        finally:
            if self.wire is wire:
                self.wire = None
                log.info("%s断开了", self.name)
        return ws
