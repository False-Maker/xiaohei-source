# -*- coding: utf-8 -*-
"""主人私聊里的图和语音：从微信本机库取出来，整理成脑子收得了的样子。

图：等微信把大图下好，缩到长边 1568 以内的 JPEG。语音：16k 单声道 wav。
都只在内存里交出去，落盘的临时文件用完就删。
"""
import base64
import io
import os
import struct
import tempfile
import time

LONG_SIDE = 1568             # 再大模型也会自己缩，白占线
IMAGE_MAX = 2 * 1024 * 1024  # 脑子那根线一条消息最多 4MB，转成 base64 还要涨三分之一
VOICE_MAX = 65               # 秒。微信语音最长 60 秒
OPUS_HEAD = b"#!OPUS_RAW_V1"


class NoMedia(RuntimeError):
    """没取到。"""


def _crc_table():
    table = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04c11db7) & 0xffffffff if r & 0x80000000 else (r << 1) & 0xffffffff
        table.append(r)
    return table


_CRC = _crc_table()


def _page(packets, granule, seq, flags):
    lacing = b"".join(b"\xff" * (len(p) // 255) + bytes([len(p) % 255]) for p in packets)
    head = struct.pack("<4sBBqIIIB", b"OggS", 0, flags, granule, 0x5848, seq, 0, len(lacing)) + lacing
    page = bytearray(head + b"".join(packets))
    crc = 0
    for b in page:
        crc = ((crc << 8) & 0xffffffff) ^ _CRC[(crc >> 24) ^ b]
    page[22:26] = struct.pack("<I", crc)
    return bytes(page)


def _samples(packet):
    """这一包有多长，按 48k 算（RFC 6716 3.1 节）。"""
    toc = packet[0]
    c = toc >> 3
    size = (480, 960, 1920, 2880)[c & 3] if c < 12 else (480, 960)[c & 1] if c < 16 else (120, 240, 480, 960)[c & 3]
    kind = toc & 3
    return size * (1 if kind == 0 else 2 if kind < 3 else (packet[1] & 63 if len(packet) > 1 else 0))


def opus_to_ogg(raw):
    """微信 4.x 的新语音：13 字节记号 + 3 字节参数，后面每包前两个字节是长度。套上标准的 Ogg 壳。"""
    if not raw.startswith(OPUS_HEAD):
        raise ValueError("不是微信的 Opus 语音")
    at, packets = len(OPUS_HEAD) + 3, []
    while at + 2 <= len(raw):
        n = int.from_bytes(raw[at:at + 2], "little")
        if not n or at + 2 + n > len(raw):
            break
        packets.append(raw[at + 2:at + 2 + n])
        at += 2 + n
    if not packets or at != len(raw):
        raise ValueError(f"语音的打包方式变了，读到 {at}/{len(raw)}")
    out = [_page([struct.pack("<8sBBHIhB", b"OpusHead", 1, 1, 0, 48000, 0, 0)], 0, 0, 2),
           _page([struct.pack("<8sI", b"OpusTags", 2) + b"wx" + struct.pack("<I", 0)], 0, 1, 0)]
    done = 0
    for i in range(0, len(packets), 50):
        part = packets[i:i + 50]
        done += sum(map(_samples, part))
        out.append(_page(part, done, len(out), 4 if i + 50 >= len(packets) else 0))
    return b"".join(out)


def _wav16k(ogg):
    import numpy as np
    import soundfile as sf
    pcm, rate = sf.read(io.BytesIO(ogg), dtype="float32", always_2d=True)
    pcm = pcm.mean(axis=1)[:rate * VOICE_MAX]
    if rate == 48000:            # 三个取一个，先低通，免得高频折下来变成杂音
        n = np.arange(-24, 25)
        low = np.sinc(n / 3) * np.hamming(49)
        pcm = np.convolve(pcm, low / low.sum(), mode="same")[::3]
    elif rate != 16000:
        raise ValueError(f"没料到的采样率 {rate}")
    out = io.BytesIO()
    sf.write(out, pcm, 16000, format="WAV", subtype="PCM_16")
    return out.getvalue()


def voice(dl, user, msg_id, shard=None, wait=8):
    """→ 16k 单声道 wav 的字节。消息先到、声音晚一点才落到电脑上，所以等一会儿。"""
    with tempfile.TemporaryDirectory(prefix="xh_") as tmp:
        end = time.monotonic() + wait
        while not (path := dl.download_voice(user, msg_id, save_dir=tmp, shard=shard)):
            if time.monotonic() > end:
                raise NoMedia("语音没下到电脑上")
            time.sleep(0.5)
        with open(path, "rb") as f:
            raw = f.read()
        if raw.startswith(OPUS_HEAD):
            return _wav16k(opus_to_ogg(raw))
        wav = dl.silk_to_wav(path, rate=16000)      # 老格式
        if not wav:
            raise NoMedia("这条语音的格式认不出来")
        with open(wav, "rb") as f:
            return f.read()


def jpeg(data, most=IMAGE_MAX):
    """微信里取出来的图 → 长边 1568 以内、most 以内的 JPEG。"""
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im)            # 动图只看第一帧
        if im.mode != "RGB":
            im = im.convert("RGBA")
            white = Image.new("RGB", im.size, "white")
            white.paste(im, mask=im.getchannel("A"))
            im = white
        for side, quality in ((LONG_SIDE, 88), (LONG_SIDE, 75), (LONG_SIDE, 60), (LONG_SIDE, 40), (1024, 50), (768, 40), (512, 40)):
            im.thumbnail((side, side))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=quality)
            if out.tell() <= most:
                break
        return out.getvalue()


def original(dl, user, msg_id, to, shard=None, show=None, wait=12):
    """→ (图放在 to 里的哪儿, 是不是大图)。微信平时只存一张小图，把会话打开它才去下大的：show() 就是去打开。"""
    get = lambda tier: dl.download_image(user, msg_id, save_dir=to, tier=tier, shard=shard)
    big = get("full")
    if not big and show and show():
        end = time.monotonic() + wait
        while not big and time.monotonic() < end:
            time.sleep(0.5)
            big = get("full")
    if path := big or get("thumb"):
        return path, bool(big)
    raise NoMedia("图没下到电脑上")


def image(dl, user, msg_id, shard=None, show=None, wait=12):
    """→ (JPEG 的字节, 是不是大图)。"""
    with tempfile.TemporaryDirectory(prefix="xh_") as tmp:
        path, big = original(dl, user, msg_id, tmp, shard, show, wait)
        with open(path, "rb") as f:
            return jpeg(f.read()), big


def image_part(jpeg):
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}


def voice_part(wav):
    return {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}}
