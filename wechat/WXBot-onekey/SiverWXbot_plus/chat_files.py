# -*- coding: utf-8 -*-
"""聊天里的文件（表格、文档、PDF、压缩包这些）：从微信的目录里原样复制一份，给干活的那个用。

对方刚发、还在传的时候，微信库里那条的类型是 74，传完才改写成 6，文件也才下到电脑上，所以没取到就隔几秒再看。
只管复制，不打开，里面写了什么不看、不记。
"""
import filecmp
import glob
import hashlib
import os
import re
import shutil
import tempfile
import time
import unicodedata
from itertools import count

from owner_media import NoMedia

MOST = 200 * 1024 * 1024     # 一个最大多少，再大两台电脑之间也传不了
EVERY = 3                    # 秒：还没下完的，隔多久再看一次
NAME, NAME_BYTES = 80, 230   # 名字最长多少字、多少字节，WSL 的盘最多 255 字节


class TooBig(ValueError):
    pass


def tidy(name):
    """名字要写进命令里：引号、看不见的字换成下划线。太长的去掉中间的，开头、版本号、后缀都还在。"""
    name = "".join("_" if c in "'\"`$\\/" or unicodedata.category(c)[0] == "C" else c for c in name)
    while len(name) > NAME or len(name.encode("utf-8", "replace")) > NAME_BYTES:
        half = len(name) // 2
        name = name[:half - 1] + name[half + 1:]
    return name


def _put(source, name, to):
    """放进 to，返回放好的路径。同名的后面加号，一模一样的不放第二份。"""
    os.makedirs(to, exist_ok=True)
    stem, ext = os.path.splitext(tidy(name))
    for n in count(1):
        path = os.path.join(to, stem + (f"({n})" if n > 1 else "") + ext)
        if not os.path.exists(path):
            shutil.copyfile(source, path)
            return path
        if filecmp.cmp(source, path, shallow=False):
            return path


def _small(size):
    if size > MOST:
        raise TooBig(f"超过 {MOST >> 20}MB")


def wait(get, end):
    """一直试到 get() 有东西，过了 end 还没有就算没取到。至少试一次。"""
    while not (got := get()):
        if time.monotonic() > end:
            raise NoMedia("文件没下到电脑上")
        time.sleep(EVERY)
    return got


def save(dl, user, m, to, end):
    """聊天里直接发的那个，复制到 to 里，返回路径。库里会核对大小和指纹，对不上的当没有。"""
    _small(m.get("size") or 0)
    with tempfile.TemporaryDirectory(prefix="xh_") as tmp:
        got = wait(lambda: dl.download_file(user, m["id"], save_dir=tmp, shard=m["shard"]), end)
        _small(os.path.getsize(got))
        return _put(got, os.path.basename(got).removeprefix(f"{user}_{m['id']}_"), to)


def find(dl, m):
    """微信自己存的那份在哪，只认大小和指纹，没有是空的。"""
    for path in glob.iglob(os.path.join(glob.escape(dl.db.account_dir), "msg", "file", "*", "*")) if m.get("md5") and m.get("size") else ():
        try:
            if os.path.getsize(path) != m["size"]:
                continue
            with open(path, "rb") as f:
                if hashlib.file_digest(f, "md5").hexdigest() == m["md5"]:
                    return path
        except OSError:              # 正写着的，当还没有
            continue
    return ""


def video(dl, user, m):
    """聊天里直接发的那条视频 → (视频在哪, 封面在哪)，没下到电脑上的是空的。封面来了就有，视频点开过才下。"""
    row = dl.db.get_message_row(user, m["id"], local_type=43, shard=m["shard"]) or {}
    name = re.search(rb"[0-9a-f]{32}", row.get("packed_info") or b"")
    at = lambda tail: next(glob.iglob(os.path.join(glob.escape(dl.db.account_dir), "msg", "video", "*", name[0].decode() + tail)), "") if name else ""
    path = at(".mp4")
    return path if path and os.path.getsize(path) >= (m.get("size") or 1) else "", at("_thumb.jpg")      # 小了的还没下完


def save_inside(dl, m, to):
    """转发的聊天记录里的那个。微信点开过才会下，没点开过就没有。"""
    _small(m.get("size") or 0)
    if not (path := find(dl, m)):
        raise NoMedia("转发的记录里这个没下到电脑上")
    return _put(path, os.path.basename(path), to)
