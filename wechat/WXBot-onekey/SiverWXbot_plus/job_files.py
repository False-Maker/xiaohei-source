# -*- coding: utf-8 -*-
"""派出去的活做好了文件，跟着结果一起发到微信。

干活的 Claude 在结果里单独写一行“发文件：完整路径”，这儿把那几行挑出来、核一遍，抄一份到临时目录再交给微信。
文件里写了什么抹不了，所以只认做出来给人看的那几种；往群里发的还得是这件活里做的，或者早先的结果里跟这个群说过的。
"""
import ntpath
import os
import re
import shutil
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

import agent_tasks

MOST = 5                          # 一件活最多发几个
BYTES_MAX = 30 * 1024 * 1024
SLACK = 120                       # 秒：WSL 和 Windows 的钟差一点、派活那会儿差一点，都算这件活里做的
KEEP_SECONDS = 86400              # 抄出来的那份留多久，微信可能还在传
KINDS = {"xlsx", "xls", "csv", "docx", "doc", "pptx", "ppt", "pdf", "txt", "md", "png", "jpg", "jpeg", "zip"}
IMAGE = {"png", "jpg", "jpeg"}
LINE = re.compile(r"^[ \t>*\-]*发文件[:：][ \t]*[`\"“]?(.+?)[`\"”]?[ \t]*$\n?", re.M)
SECRET = re.compile(r"密码|密钥|口令|私钥|钥匙|secret|passw|credential|token|id_rsa", re.I)
INSIDE = re.compile(r"(?:^|/)\.[^/]+|\.(?:pem|key|p12|pfx|ppk|kdbx|env)$", re.I)      # 压缩包里有这些的不发
HOME = Path(__file__).resolve().parent.parent      # 小黑自己的工程：聊天记录、名单、配置都在里面
FOR_HIM = (Path.home() / "xiaohei-misc" / "发他").as_posix() + "/"  # WSL 官方私聊通知目录
ASK = ("（做好了要交给{to}的文件，在结果里单独写一行“发文件：完整路径”，放在第一句结论后面，一个文件一行，最多 " + str(MOST) + " 个，小黑会发过去。"
       "只写这件活里做的表格、文档、PDF、图片、zip；密码、密钥别写进文件。没有要交的就别写。）")


def take(result):
    """→ (去掉那几行的结果, [路径])。"""
    return LINE.sub("", result or "").strip(), list(dict.fromkeys(m[1].strip() for m in LINE.finditer(result or "")))


def local(path, disk=r"\\wsl.localhost\Ubuntu"):
    """干活的在 WSL 里，机器人是 Windows 程序：同一个文件，这边怎么写。认不出的返回空。disk：WSL 的盘在这边叫什么。"""
    if m := re.match(r"/mnt/([a-z])/(.+)", path):
        return ntpath.normpath(f"{m[1].upper()}:\\{m[2]}")
    if re.match(r"[A-Za-z]:[\\/]", path):
        return ntpath.normpath(path)
    return ntpath.normpath(disk + path) if path.startswith("/") and not path.startswith(("/mnt/", "/Users/")) else ""


def disk(here):
    """从机器人自己的位置认 WSL 的盘叫什么。"""
    m = re.match(r"\\\\wsl(?:\.localhost|\$)\\[^\\]+", str(here), re.I)
    return m[0] if m else r"\\wsl.localhost\Ubuntu"


def said_before(path, results):
    """这个文件是不是早先的结果里就说过。"""
    return bool(path) and any(form in r for r in results for form in {path, agent_tasks.linux(path)})


def why_not(path, since, group=True, known=False):
    """不能发的原因，能发是空的。since：这件活几点派的。group：往群里发的查得更严。known：早先跟这个群说过的，旧的也发。"""
    if not path:
        return "不在这台电脑上，发不过来"
    parts, low = path.split("\\"), path.lower()
    if any(p.startswith(".") for p in parts) or "xwechat_files" in low or low.startswith((str(HOME).lower() + "\\", str(HOME.parent.parent / "xiaohei").lower() + "\\")):
        return "放在不能往外发的地方"
    if os.path.splitext(low)[1][1:] not in KINDS:
        return "这种文件不发"
    if os.path.islink(path) or not os.path.isfile(path):
        return "没找到这个文件"
    size = os.path.getsize(path)
    if not size or size > BYTES_MAX:
        return f"超过 {BYTES_MAX >> 20}MB，太大了" if size else "是空的"
    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(path) as z:
                if any(INSIDE.search(n) or group and SECRET.search(n) for n in z.namelist()):
                    return "压缩包里有配置或者密钥"
        except (zipfile.BadZipFile, OSError):
            return "压缩包打不开"
    if group and SECRET.search(parts[-1]):
        return "名字像是装密码的，不往群里发"
    if group and not known and os.path.getmtime(path) < since - SLACK:
        return "不是这件活里做的，不往群里发"
    return ""


def for_him(path):
    """随主动私聊来的文件 → (这边怎么写, 不能发的原因)。"""
    box, here = local(FOR_HIM, disk(HOME)), local(path, disk(HOME))
    if not here.startswith(box + "\\"):
        return "", "没放在说好的目录里"
    return here, why_not(here, 0, False)


def copy(path, *, data=None):
    """→ (临时那份的路径, 是哪种，见 wxauto_compat.FILE_TYPES)。原名不变，顺手清掉一天前的。"""
    top = os.path.join(tempfile.gettempdir(), "xiaohei_files")
    os.makedirs(top, exist_ok=True)
    for name in os.listdir(top):
        old = os.path.join(top, name)
        if re.fullmatch(r"\d{4}_\d{6}_\d{6}", name) and time.time() - os.path.getmtime(old) > KEEP_SECONDS:
            shutil.rmtree(old, ignore_errors=True)
    folder = os.path.join(top, f"{datetime.now():%m%d_%H%M%S_%f}")
    os.makedirs(folder)
    to = os.path.join(folder, os.path.basename(path))
    if data is None:
        shutil.copyfile(path, to)
    else:
        with open(to, 'xb') as f:
            f.write(data)
    return to, {**dict.fromkeys(IMAGE, "image"), "gif": "sticker", "mp4": "video"}.get(os.path.splitext(to)[1][1:].lower(), "file")
