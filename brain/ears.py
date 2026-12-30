"""听微信上的语音：整段交给豆包转成字，跟桌面小黑用的是同一个识别。

桌上那边边收边听，在 server/xiaohei_asr/，跑在另一个容器里，借不过来，所以收发的格式这里另写一份。声音只在手上过一遍，不存。
"""
import asyncio
import base64
import gzip
import io
import json
import logging
import re
import time
import uuid
import wave

import aiohttp

URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
TIMEOUT = 20   # 秒。实测 68 秒的录音要 10 秒
CHUNK = 4000   # 压过以后大约一秒
log = logging.getLogger("ears")


def _frame(kind, last, body):
    body = gzip.compress(body)
    return bytes([0x11, kind << 4 | (2 if last else 0), 0x11 if kind == 1 else 0x01, 0]) + len(body).to_bytes(4, "big") + body


def _parse(msg):
    """返回 (内容, 是不是最后一包)；对方报错就抛出来。"""
    if msg.type != aiohttp.WSMsgType.BINARY:
        raise RuntimeError(f"豆包断开了：{msg.type.name}")
    kind, flags, p = msg.data[1] >> 4, msg.data[1] & 15, msg.data[4:]
    unzip = lambda b: gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b
    if kind == 15:
        raise RuntimeError(f"{int.from_bytes(p[:4], 'big')} {unzip(p[8:]).decode('utf-8', 'replace')[:200]}")
    if flags & 1:  # 带 4 字节序号
        p = p[4:]
    body = unzip(p[4:4 + int.from_bytes(p[:4], "big")])
    return (json.loads(body) if body else {}), flags in (2, 3)


async def squeeze(wav):
    """压成 opus 再传：原样一分钟近 2 MB，云上往外只有两三兆带宽，光传就要六七秒。"""
    with wave.open(io.BytesIO(wav)) as w:   # 不是 wav 的在这儿就拦下，不交给 ffmpeg 去猜
        seconds = w.getnframes() / w.getframerate()
    return await _opus(wav, "-f", "wav"), seconds


async def _opus(sound, *shape):
    p = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", *shape, "-i", "pipe:0", "-t", "90", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "pipe:1",
                                             stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await p.communicate(sound)
    finally:
        if p.returncode is None:   # 到点不等了
            p.kill()
    if p.returncode or not out:
        raise RuntimeError("声音没压成")
    return out


async def ask_doubao(ogg, key, words, url=URL):
    headers = {"X-Api-Key": key, "X-Api-Resource-Id": "volc.seedasr.sauc.duration", "X-Api-Request-Id": str(uuid.uuid4()), "X-Api-Sequence": "-1"}
    request = {"model_name": "bigmodel", "enable_itn": True, "enable_punc": True}
    if words:
        request["corpus"] = {"context": json.dumps({"hotwords": [{"word": w} for w in words]}, ensure_ascii=False)}
    first = {"user": {"uid": "wechat"}, "request": request, "audio": {"format": "ogg", "codec": "opus", "rate": 16000, "bits": 16, "channel": 1}}
    async with aiohttp.ClientSession(trust_env=False) as s, s.ws_connect(url, headers=headers, max_msg_size=0) as ws:
        await ws.send_bytes(_frame(1, False, json.dumps(first).encode()))
        _parse(await ws.receive())
        for i in range(0, len(ogg), CHUNK):
            await ws.send_bytes(_frame(2, i + CHUNK >= len(ogg), ogg[i:i + CHUNK]))
        text = ""
        while True:
            data, last = _parse(await ws.receive())
            text = (data.get("result") or {}).get("text") or text
            if last:
                return text.strip()


async def hear(wav, key, words=()):
    """wav（base64）-> 字。没听出内容、没听成，都返回空。words：容易听错的名字。"""
    start = time.time()
    try:
        ogg, seconds = await squeeze(base64.b64decode(wav, validate=True))
        text = await asyncio.wait_for(ask_doubao(ogg, key, words), TIMEOUT)
        log.info("微信语音 %.0f 秒，听了 %.1f 秒，%d 个字", seconds, time.time() - start, len(text))
        return text
    except Exception as ex:
        log.warning("微信语音没听成，用了 %.1f 秒：%s %s", time.time() - start, type(ex).__name__, str(ex)[:200])
        return ""


async def lend(data, key, words=(), seconds=14):
    """只借它转字，给微信群里用：data 是 16k 单声道的 μ-law（base64，见 listen.py）。返回 (字, 没成的原因)。是群里客户说的话，字和出错的细节都不写日志。"""
    start = time.time()

    async def go():
        return await ask_doubao(await _opus(base64.b64decode(data, validate=True), "-f", "mulaw", "-ar", "16000", "-ac", "1"), key, words)
    try:
        text = await asyncio.wait_for(go(), seconds)
    except asyncio.TimeoutError:
        text, why = "", "转得太慢，没等到"
    except Exception as ex:
        text, why = "", "听写那头这会儿不通"
        log.warning("群里的语音没转成：%s", type(ex).__name__)
    else:
        text, why = (text, "") if re.search(r"\w", text) else ("", "没听清说的什么")
    log.info("群里的语音：%s，用了 %.1f 秒", why or "转好了", time.time() - start)
    return text, why
