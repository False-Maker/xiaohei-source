"""小黑自己做的、要发到微信上的东西：画的图、说的话。微信上的附件只有这两个来路。

这儿不认路径，也不认网址：图是画图接口当场给的内容，声音是豆包刚合成的。电脑里的文件走不到这条路上，不靠提示词拦。
"""
import asyncio
import base64
import io
import json
import logging
import re

import aiohttp
from PIL import Image

from picture import jpeg

MODEL = "gpt-image-2.6-sunburst"
SIZES = {"方": "1024x1024", "横": "1536x1024", "竖": "1024x1536"}
TIMEOUT = 150
ROOM = 600_000     # 一张最多这么大：云上往外两三兆带宽，再大要传好几秒
LOAD = 1_500_000   # 一趟最多带多少（base64 以后）：两兆带宽要传六秒，再多那根线的心跳会超时，整根线都断
PIECE, PIECES = 280, 3   # 一条语音最多多少字、一次最多几条。微信的语音条最长 60 秒，豆包一秒念六个字
log = logging.getLogger("made")


class NotMade(Exception):
    """没做成，里面是能告诉他的原因。"""


async def _ask(cfg, prompt, shape):
    # 画质和思考都要最高的。现在这家中转不看这两个参数（乱填也照画），留着，等它认了就生效
    body = {"model": MODEL, "prompt": prompt, "n": 1, "size": SIZES.get(shape, SIZES["方"]), "quality": "max", "complexity": "high", "response_format": "b64_json"}
    async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=TIMEOUT, connect=10)) as s:
        async with s.post(cfg["url"].rstrip("/") + "/v1/images/generations", headers={"Authorization": f"Bearer {cfg['key']}"}, json=body) as r:
            got = await r.read()
            if r.status != 200:
                log.warning("画图接口报错 %s：%s", r.status, got[:200].decode("utf-8", "replace").replace(cfg["key"], "***"))
                raise NotMade("接口这会儿忙或者出错了" if r.status == 429 or r.status >= 500 else f"接口没收，报 {r.status}，可能是钥匙、额度或者画的内容不让画")
    try:
        return base64.b64decode(json.loads(got)["data"][0]["b64_json"], validate=True)
    except (ValueError, KeyError, IndexError, TypeError) as ex:
        log.warning("画图接口回的不是图：%s", type(ex).__name__)
        raise NotMade("接口回了话，但没给图") from None


def _slim(raw):
    img = Image.open(io.BytesIO(raw))
    if img.width * img.height > 40_000_000:
        raise ValueError("图太大")
    img = img.convert("RGBA")   # 透明的地方垫白，不然转成 JPEG 是黑的
    return base64.b64encode(jpeg(Image.alpha_composite(Image.new("RGBA", img.size, "white"), img).convert("RGB"), 1536, ROOM)).decode()


async def picture(prompt, shape, cfg):
    """画一张，返回能发的附件。接口忙就再试一次；没画成抛 NotMade。"""
    for last in (False, True):
        try:
            return {"type": "image", "data": await asyncio.to_thread(_slim, await _ask(cfg, prompt, shape))}
        except NotMade as ex:
            if last or "忙" not in str(ex):
                raise
            await asyncio.sleep(3)
        except asyncio.TimeoutError:
            raise NotMade("等了两分半还没画出来") from None
        except aiohttp.ClientError as ex:
            log.warning("画图接口连不上：%s", type(ex).__name__)
            if last:
                raise NotMade("画图的接口连不上") from None
            await asyncio.sleep(3)
        except (OSError, ValueError, Image.DecompressionBombError) as ex:
            log.warning("画回来的图打不开：%s", type(ex).__name__)
            raise NotMade("接口给的图打不开") from None


def pieces(text):
    """按句子拆成一条一条的，每条都够念完。"""
    out, now = [], ""
    for s in re.findall(r"[^。！？!?；;\n]+[。！？!?；;\n]*", re.sub(r"[*#`|]", "", text or "").strip()):
        if now and len(now) + len(s) > PIECE:
            out, now = out + [now], ""
        now += s
        while len(now) > PIECE:   # 一句就超了，硬拆
            out, now = out + [now[:PIECE]], now[PIECE:]
    return [p.strip() for p in out + [now] if re.search(r"\w", p)]


async def voice(parts, say):
    """say 是合成声音的函数，给字、还 mp3。有一条没成就都不发，免得他只听到半截。"""
    sounds = await asyncio.gather(*(say(p) for p in parts))
    if not all(sounds):
        raise NotMade("声音没合成出来")
    return [{"type": "voice", "data": base64.b64encode(b).decode(), "text": p} for p, b in zip(parts, sounds)]


def fit(items, count=4, room=LOAD):
    """一回最多带几样、多大。返回 (这回带的, 留下的)。"""
    take, size = [], 0
    for a in items:
        if len(take) == count or size + len(a["data"]) > room:
            break
        take.append(a)
        size += len(a["data"])
    return take, items[len(take):]
