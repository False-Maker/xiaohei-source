# -*- coding: utf-8 -*-
"""主人私聊里小黑要发出去的图和语音：验一遍，重新存一份，落成临时文件交给微信。

脑子给的只能是内容本身（base64），这里不认路径也不认网址，所以谁也没法借它点名电脑里的文件；
图和声音都要真解得开、再重新编码，别的文件改个名字混不过去，图里带的拍摄地点之类也不会跟着出去。
"""
import base64
import binascii
import io
import os
import re
import tempfile
import time
from datetime import datetime

WORD = {"image": "图", "voice": "语音", "sticker": "表情包"}
ITEMS_MAX = 4                    # 一次回话最多带几样，免得刷屏
BYTES_MAX = 10 * 1024 * 1024
PIXELS_MAX = 50_000_000
SOUND_MAX = 300                  # 秒。再长就别当语音说了
KEEP_SECONDS = 3600              # 临时文件留多久：微信可能边传边读，不能发完马上删
MP3_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)


class Bad(ValueError):
    """这份东西不能发。"""


class Silent(Bad):
    """一点声音都没有。"""


def content(item):
    """→ 字节。"""
    data = item.get("data")
    if not isinstance(data, str) or not data:
        raise Bad("没带内容")
    if len(data) > BYTES_MAX * 4 // 3 + 4:
        raise Bad("太大了")
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise Bad("内容不是 base64") from None


def picture(data):
    """→ (重新存过的图, 后缀)。PNG 还是 PNG，字和线条不糊；别的一律 JPEG。"""
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP", "GIF", "BMP")) as im:
            if im.width * im.height > PIXELS_MAX:
                raise Bad(f"图太大：{im.width}x{im.height}")
            png = im.format == "PNG"
            im = ImageOps.exif_transpose(im)
            im = im.convert("RGBA" if png and ("A" in im.mode or "transparency" in im.info) else "RGB")
    except Bad:
        raise
    except Exception as ex:
        raise Bad(f"不是能发的图：{type(ex).__name__}") from None
    out = io.BytesIO()
    im.save(out, **({"format": "PNG"} if png else {"format": "JPEG", "quality": 92}))
    return out.getvalue(), "png" if png else "jpg"


def sound(data):
    """→ (单声道采样, 采样率)。wav、mp3、ogg、flac 都行。"""
    import soundfile as sf
    try:
        with sf.SoundFile(io.BytesIO(data)) as f:
            if f.samplerate not in MP3_RATES:
                raise Bad(f"采样率 {f.samplerate} 用不了")
            pcm = f.read(f.samplerate * SOUND_MAX + 1, dtype="float32", always_2d=True).mean(axis=1)
            rate = f.samplerate
    except Bad:
        raise
    except Exception as ex:
        raise Bad(f"不是能发的声音：{type(ex).__name__}") from None
    if len(pcm) > rate * SOUND_MAX:
        raise Bad(f"声音超过 {SOUND_MAX} 秒")
    if not len(pcm) or float(abs(pcm).max()) < 0.01:
        raise Silent("声音是空的")
    return pcm, rate


def mp3(pcm, rate):
    import soundfile as sf
    out = io.BytesIO()
    sf.write(out, pcm, rate, format="MP3", subtype="MPEG_LAYER_III")
    return out.getvalue()


def put(data, kind, ext):
    """→ 临时文件的路径。文件名对方看得到，由这里起。顺手清掉一小时前的。"""
    folder = os.path.join(tempfile.gettempdir(), "xiaohei_out")
    os.makedirs(folder, exist_ok=True)
    for name in os.listdir(folder):
        old = os.path.join(folder, name)
        try:
            if re.fullmatch(r"小黑的.+\.(png|jpg|gif|mp3)", name) and time.time() - os.path.getmtime(old) > KEEP_SECONDS:
                os.remove(old)
        except OSError:
            pass                     # 还被占着，下次再说
    path = os.path.join(folder, f"小黑的{WORD[kind]}_{datetime.now():%m%d_%H%M%S_%f}.{ext}")
    with open(path, "wb") as f:
        f.write(data)
    return path
