# -*- coding: utf-8 -*-
"""打开一个文件，看里面是什么：表格、文档、PDF、压缩包、图、视频、录音 → 字、图、声音。

文件是别人发来的，什么样的都有，所以另起一个进程去开（open_it）：开崩了、卡住了，机器人照样在。只读，不运行里面的任何东西。
那个进程就是直接跑这个文件：python -I read_file.py 路径，结果写成一行 JSON。
"""
import base64
import io
import json
import os
import re
import subprocess
import sys
import wave
import zipfile
import xml.etree.ElementTree as ET
from collections import namedtuple

SECONDS = 25                 # 开一个文件最多花多久
TEXT = 60_000                # 最多读多少字
FEW = 200                    # 字比这还少的文档，多半是扫描的、贴图的，把图也带上
SHOTS, FRAMES = 6, 8         # 文档里最多带几张图、几页；视频截几张
PDF_PAGES = 200
SIDE, FRAME_SIDE = 1400, 768
RATE, PIECE, PIECES = 16000, 60, 2      # 声音：采样率；一段多少秒，最多几段
UNZIPPED = 60 * 1024 * 1024  # 压缩包里一样东西解开最多多大，防着故意做的炸弹
IMAGES = {"png", "jpg", "jpeg", "webp", "bmp", "gif"}
VIDEOS = {"mp4", "mov", "m4v", "avi", "mkv", "webm"}
SOUNDS = {"mp3", "wav", "m4a", "aac", "amr", "ogg", "flac"}
OLD = {"doc": "docx", "xls": "xlsx", "ppt": "pptx"}

Seen = namedtuple("Seen", "text shots sounds")      # 字；[JPEG 的字节]；[16k 单声道 wav 的字节]，一段最多一分钟


class CantRead(ValueError):
    """读不了，原因能直接说给人听。"""


def open_it(path, seconds=SECONDS):
    """→ Seen。读不了抛 CantRead。"""
    try:
        got = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), str(path)], stdin=subprocess.DEVNULL, capture_output=True,
                             timeout=seconds, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        got = json.loads(got.splitlines()[-1])
    except subprocess.TimeoutExpired:
        raise CantRead("太大了，没读完") from None
    except (OSError, ValueError, IndexError):
        raise CantRead("打不开，可能是坏的") from None
    if got.get("why"):
        raise CantRead(got["why"])
    return Seen(got["text"], *([base64.b64decode(one) for one in got[k]] for k in ("shots", "sounds")))


# ---- 下面的都在那个进程里跑 ----
def _xml(z, name):
    if z.getinfo(name).file_size > UNZIPPED:
        raise CantRead("里面太大了，没读")
    data = z.read(name)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise CantRead("格式不对，没读")
    return ET.fromstring(data)


def _tag(node):
    return node.tag.rpartition("}")[2]


def _line(node):
    """一段里的字。"""
    return "".join(one.text or "" if _tag(one) == "t" else "\t" if _tag(one) == "tab" else "\n" if _tag(one) == "br" else "" for one in node.iter()).strip()


def _inside(z, folder):
    """文档里贴的图，大的在前：小的多半是图标。"""
    names = [i for i in z.infolist() if i.filename.startswith(folder) and i.filename.lower().rpartition(".")[2] in IMAGES and i.file_size <= UNZIPPED]
    return [z.read(i) for i in sorted(names, key=lambda i: -i.file_size)[:SHOTS]]


def word(path):
    with zipfile.ZipFile(path) as z:
        out = []
        for one in _xml(z, "word/document.xml").find("{*}body") or ():
            if _tag(one) == "p":
                out.append(_line(one))
            elif _tag(one) == "tbl":
                out += [" | ".join(" ".join(_line(cell).split()) for cell in row.iter() if _tag(cell) == "tc") for row in one.iter() if _tag(row) == "tr"]
        text = "\n".join(filter(None, out))
        return text, _inside(z, "word/media/") if len(text) < FEW else []


def slides(path):
    with zipfile.ZipFile(path) as z:
        names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.search(r"\d+", n)[0]))
        text = "\n".join(f"【第 {i} 页】\n" + "\n".join(filter(None, (_line(p) for p in _xml(z, n).iter() if _tag(p) == "p"))) for i, n in enumerate(names, 1))
        return text, _inside(z, "ppt/media/") if len(text) < FEW else []


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.10g}"
    return " ".join((f"{v:%Y-%m-%d %H:%M}".removesuffix(" 00:00") if hasattr(v, "year") and hasattr(v, "hour") else str(v)).split())


def sheets(path):
    import openpyxl
    book, out, size = openpyxl.load_workbook(path, read_only=True, data_only=True), [], 0
    for sheet in book.worksheets:
        sheet.reset_dimensions()             # 有的软件写的范围不对，照它的就只读到一格
        rows = 0
        out.append(f"【表：{sheet.title}】")
        for row in sheet.iter_rows(values_only=True):
            line = " | ".join(map(_cell, row)).rstrip(" |")
            if line and size <= TEXT:
                out.append(line)
                size += len(line) + 1
            rows += bool(line)
        out[out.index(f"【表：{sheet.title}】")] += f"一共 {rows} 行"
    return "\n".join(out), []


def pdf(path):
    import pypdfium2
    try:
        book = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as ex:
        raise CantRead("设了密码，打不开" if "password" in str(ex).lower() else "打不开，可能是坏的") from None
    n, out = len(book), []
    for i in range(min(n, PDF_PAGES)):
        out.append(book[i].get_textpage().get_text_bounded().strip())
        if sum(map(len, out)) > TEXT:
            break
    words, shots = sum(map(len, out)), []
    scan = words < min(FEW, 30 * n)
    if scan or n <= 2:                       # 扫描的没有字；一两页的多半是发票、单子，字拆散了对不上格子：把页画成图
        for i in range(min(n, SHOTS)):
            page = book[i]
            shots.append(page.render(scale=SIDE / max(page.get_size())).to_pil())
    head = f"一共 {n} 页" + ("，是扫描的" if scan else "") + (f"，只带了前 {len(shots)} 页的图" if 0 < len(shots) < n else "")
    return "\n".join([head, *(f"【第 {i} 页】\n{text}" for i, text in enumerate(out, 1) if text)]), shots


def pack(path):
    with zipfile.ZipFile(path) as z:
        def name(i):                         # 没标 UTF-8 的，国内的多半是 GBK
            try:
                return i.filename if i.flag_bits & 0x800 else i.filename.encode("cp437").decode("gbk")
            except UnicodeError:
                return i.filename
        files = [i for i in z.infolist() if not i.is_dir()]
        return f"压缩包，里面 {len(files)} 个文件（只看得到名字）：\n" + "\n".join(f"{name(i)}  {max(i.file_size >> 10, 1)}KB" for i in files), []


def plain(path):
    with open(path, "rb") as f:
        data = f.read(TEXT * 4)
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace"), []
    if b"\0" in data[:4096]:
        raise CantRead("这种文件读不了")
    for how in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(how), []
        except UnicodeDecodeError as ex:
            if len(data) == TEXT * 4 and ex.start > len(data) - 4:      # 没读完的，只是末尾断了半个字
                return data[:ex.start].decode(how), []
    return data.decode("utf-8", "replace"), []


def sound(path):
    """→ 一段一段的 wav。没有声音的是空的。"""
    import imageio_ffmpeg
    import numpy as np
    pcm = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-nostdin", "-i", path, "-vn", "-t", str(PIECE * PIECES), "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=SECONDS, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    out = []
    for at in range(0, len(pcm), PIECE * RATE * 2):
        part = pcm[at:at + PIECE * RATE * 2]
        if len(part) < RATE or abs(np.frombuffer(part[:len(part) // 2 * 2], "<i2").astype(int)).max() < 200:      # 半秒都不到的、没声的
            continue
        box = io.BytesIO()
        with wave.open(box, "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
            w.writeframes(part)
        out.append(box.getvalue())
    return out


def video(path):
    import cv2
    from PIL import Image
    film = cv2.VideoCapture(path)
    n, fps = int(film.get(cv2.CAP_PROP_FRAME_COUNT)), film.get(cv2.CAP_PROP_FPS)
    if n < 1 or not fps:
        raise CantRead("视频打不开")
    shots, times = [], []
    for i in range(min(FRAMES, n)):
        at = int(n * (i + .5) / min(FRAMES, n))
        film.set(cv2.CAP_PROP_POS_FRAMES, at)
        ok, frame = film.read()
        if ok:
            im = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            im.thumbnail((FRAME_SIDE, FRAME_SIDE))
            shots.append(im)
            times.append(f"{at / fps:.0f}")
    long = n / fps
    return (f"视频，{long:.0f} 秒，截了 {len(shots)} 张图，分别是第 {'、'.join(times)} 秒" + (f"；声音只听了前 {PIECE * PIECES} 秒" if long > PIECE * PIECES else "")), shots


def _jpeg(shot):
    import owner_media
    if isinstance(shot, bytes):
        return owner_media.jpeg(shot)
    out = io.BytesIO()
    shot.convert("RGB").save(out, "JPEG", quality=80)
    return out.getvalue()


def main(path):
    kind, sounds = os.path.splitext(path)[1][1:].lower(), []
    if kind in OLD:
        raise CantRead(f"是老格式（.{kind}），读不了，另存成 .{OLD[kind]} 就行")
    if kind in IMAGES:
        with open(path, "rb") as f:
            text, shots = "", [f.read()]
    elif kind in SOUNDS:
        text, shots, sounds = "", [], sound(path)
    else:
        if kind in VIDEOS:
            sounds = sound(path)
        text, shots = {"docx": word, "pptx": slides, "xlsx": sheets, "xlsm": sheets, "pdf": pdf, "zip": pack, **dict.fromkeys(VIDEOS, video)}.get(kind, plain)(path)
    text = text.replace("\r", "").strip()
    if len(text) > TEXT:
        text = text[:TEXT] + "\n（后面还有，太长没读）"
    b64 = lambda data: base64.b64encode(data).decode()
    return {"text": text, "shots": [b64(_jpeg(one)) for one in shots], "sounds": list(map(b64, sounds))}


if __name__ == "__main__":
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))      # -I 不带自己这个目录，owner_media 在这儿
    try:
        got = main(sys.argv[1])
    except CantRead as ex:
        got = {"why": str(ex)}
    except Exception:
        got = {"why": "打不开，可能是坏的"}
    print("\n" + json.dumps(got))
