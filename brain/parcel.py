"""两台电脑之间传文件：`xiaohei 传`、`xiaohei 要`。

一头看、一头收，命令行在中间一块块催（xiaohei 的 parcel），云上只过一下手，不留。一块一块来，不几块一起，免得抢了桌面小黑说话的网。
密钥、聊天和会话记录，不给看也不让收，跟查文件一个规矩（lookup.py）。有同名的不盖，另起一个名字。
"""
import asyncio
import base64
import hashlib
import os
import re
import shutil
import time
from itertools import count
from pathlib import Path

from lookup import HIDDEN, PRIVATE, SECRETS, homes
from wire import Gone

MOST = 200 * 2 ** 20    # 最大多少字节。云上那台往外慢，再大就太久了
PIECE = 256 * 1024      # 一次送多少，跟派活带的图一样
HALF = 86400            # 秒。传到一半没人要的留多久
OUT = Path.home() / "xiaohei-misc" / "发他"   # 发他微信的文件先放这儿（xiaohei 微信），留七天


async def far(call, what, **args):
    """请另一台做一步。线断了等一会儿再来，回回都没成才算没连上。"""
    for delay in (1, 3, 6, 0):
        try:
            r = await call("parcel", 55, what=what, args=args)
            if r is not None:
                return r["ok"]
        except Gone:
            pass
        if not delay:
            raise Gone("电脑没连上")
        await asyncio.sleep(delay)


async def fetch(do, path, to, most):
    """把一个文件整个拿过来，放进 to 这个目录，返回放在哪。do(what, **args)：在有文件的那台上做一步。拿不成抛 ValueError。"""
    got, whole = await do("look", path=path), hashlib.sha256()
    if got["size"] > most:
        raise ValueError(f"有 {got['size'] / 2 ** 20:.0f}MB，最多 {most >> 20}MB")
    name = re.sub(r'[\x00-\x1f<>:"|?*/\\]', "_", got["name"]).lstrip(".") or "没名字"
    f = next(f for f in (Path(to) / (f"{n}-{name}" if n else name) for n in count()) if not f.exists())
    with open(f, "xb") as out:
        for at in range(0, got["size"], PIECE):
            b = base64.b64decode(await do("read", path=got["path"], at=at))
            whole.update(b)
            out.write(b)
    if whole.hexdigest() != got["sum"]:
        f.unlink()
        raise ValueError("传的时候文件变了，或者少了一块")
    return str(f)


def _sum(f):
    h = hashlib.sha256()
    while b := f.read(2 ** 20):
        h.update(b)
    return h.hexdigest()


class Parcel:
    def __init__(self, root, private=()):
        """root：收到一半的放这儿。private：另外不许碰的目录。"""
        self.root, self.private = root, [os.path.realpath(p).casefold() for p in (*PRIVATE, *private)]
        self.does = {"look": self.look, "read": self.read, "spot": self.spot, "write": self.write, "end": self.end}

    async def do(self, what, args, near=False):
        """near：这台自己的命令要的，家目录外面（临时目录）的也行；另一台来要的只给家目录里看得见的。"""
        if what not in self.does:
            raise ValueError("不会做这个")
        try:
            return await asyncio.to_thread(self.does[what], near=near, **args)
        except OSError as ex:
            raise ValueError(f"没弄成：{ex.strerror or ex}") from None

    def _real(self, path, near):
        """真路径；不许碰的抛 ValueError。"""
        if win := re.match(r"([A-Za-z]):[\\/]", path):   # C:\Users\… 在 WSL 里的样子
            path = f"/mnt/{win[1].lower()}/" + path[3:].replace("\\", "/")
        path = os.path.expanduser(path)
        if not os.path.isabs(path):
            raise ValueError(f"路径要写全：{path}")
        real = os.path.realpath(path)
        low = real.casefold()   # Mac 和 Windows 的盘不分大小写
        home = next((h for h in (os.path.realpath(h).casefold() + "/" for h in homes()) if (low + "/").startswith(h)), "")
        parts = low[len(home):].strip("/").split("/")
        if not (home or near):
            raise ValueError(f"只能是家目录里的：{path}")
        if any(p.startswith(".") for p in parts) or parts[0] in {h.casefold() for h in HIDDEN} or {"xwechat_files", "wechat files"} & set(parts) or re.search(SECRETS, low) or any((low + "/").startswith(p + "/") for p in self.private):
            raise ValueError(f"这个不传：{path}（密钥、点开头的、微信自己的目录都不传）")
        return real

    def look(self, path, near=False):
        p = self._real(path, near)
        if os.path.isdir(p):
            raise ValueError(f"这是个目录，先打成一个包再传：{path}")
        if not os.path.isfile(p):
            raise ValueError(f"没有这个文件：{path}")
        if (size := os.path.getsize(p)) > MOST:
            raise ValueError(f"有 {size / 2 ** 20:.0f}MB，最多 {MOST >> 20}MB，用网盘或者 U 盘吧")
        with open(p, "rb") as f:
            return {"path": p, "name": os.path.basename(p), "size": size, "step": PIECE, "sum": _sum(f)}

    def read(self, path, at, near=False):
        with open(self._real(path, near), "rb") as f:
            f.seek(at)
            return base64.b64encode(f.read(PIECE)).decode()

    def spot(self, name, to="", near=False):
        """放在哪，开传前先定好。to 空着放“下载”里，是目录（或者 / 结尾）就放进去，不然就是新名字。"""
        name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", re.split(r"[\\/]", name)[-1])
        down = [str(h / "Downloads") for h in homes()]
        to = to or next(filter(os.path.isdir, reversed(down)), down[0]) + "/"   # WSL 里先放 Windows 那边的，好找
        if to[-1] in "\\/" or os.path.isdir(self._real(to, near)):
            to = f"{to}/{name}"
        return self._real(to, near)

    def _half(self, id):
        if not re.fullmatch(r"[0-9a-f]{32}", id):
            raise ValueError("编号不对")
        return self.root / id

    def write(self, id, at, data, near=False):
        """收一块，写到它该在的位置上，重传的不要紧。"""
        half, b = self._half(id), base64.b64decode(data, validate=True)
        if not 0 <= at <= at + len(b) <= MOST:
            raise ValueError("这一块不对")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if at == 0:
            for d, keep in ((self.root, HALF), (OUT, 7 * 86400)):
                for old in d.iterdir() if d.is_dir() else ():
                    if time.time() - old.stat().st_mtime > keep:
                        old.unlink()
        f = os.open(half, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.pwrite(f, b, at)
        finally:
            os.close(f)

    def end(self, id, sum, to, near=False):
        """都到了：对得上就放到 to，返回放在哪；对不上就扔掉。"""
        half, to = self._half(id), self._real(to, near)
        try:
            with open(half, "rb") as f:
                if _sum(f) != sum:
                    raise ValueError("传的时候文件变了，或者少了一块，再传一遍")
            os.makedirs(os.path.dirname(to), exist_ok=True)
            (stem, ext), n = os.path.splitext(to), count(2)
            while True:
                try:
                    with open(half, "rb") as f, open(to, "xb") as new:   # x：有同名的就不写
                        shutil.copyfileobj(f, new)
                    return to
                except FileExistsError:
                    to = f"{stem} ({next(n)}){ext}"
        finally:
            half.unlink(missing_ok=True)
