# -*- coding: utf-8 -*-
"""微信官方机器人接口（ClawBot，ilink 协议）：出码、收、发。只管跟那头说话，不认识谁是谁。

请求头和字段照 Mac 上跑通的《官方接口-扫码试通.py》，别的照 npm 包 @tencent-weixin/openclaw-weixin 2.4.10 的 src。
一个人扫一次码就有一个机器人（bot_token），只跟这个人说话。主动说话要带上他最近一句里的 context_token。

图和文件另放在一处（CDN），进出都用 AES-128-ECB 加密，一样一把钥匙，钥匙跟着消息走。

出错只分这几种：Offline 没连上，过会儿再来；Refused 那头不收，等他下回开口；Stale 登录过期，得重新扫码；NotSent 这一样没传上去，跟别的话没关系。
"""
import base64
import hashlib
import io
import os
import stat
import re
import secrets
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import requests
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

HOME, VER = "https://ilinkai.weixin.qq.com", "2.4.10"
CDN = "https://novac2c.cdn.weixin.qq.com/c2c"
BASE = {"channel_version": VER, "bot_agent": "bot/1.0"}
CLIENT = "".join(f"{int(n):02x}" for n in VER.split("."))
STALE = -14                  # 那头说登录过期了
POLL, WAIT = 40, 15          # 秒：收消息那头最多挂 35 秒；别的请求等多久
REG = "/mnt/c/Windows/System32/reg.exe"
KEY = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings"
TEXT, IMAGE, VOICE, FILE, VIDEO = 1, 2, 3, 4, 5
TOOL_CALL_START, TOOL_CALL_RESULT = 11, 12
TYPING, CANCEL = 1, 2
LIGHT = 3                    # 秒：输入状态、进度不走正文的超时和补发
WHERE = {IMAGE: "image_item", VOICE: "voice_item", FILE: "file_item", VIDEO: "video_item"}
UP = {IMAGE: 1, VIDEO: 2, FILE: 3}     # 上传时那头的叫法，跟消息里的号不一样
TRIES, UP_WAIT, DOWN_WAIT, PIECE = 3, 120, 20, 256 * 1024      # 图和文件：断了一共来几回；秒，传完等它回话多久、收的时候多久没动静算断；一口收多少


class Offline(Exception):
    """没连上，说不准到没到。"""


class Refused(Exception):
    """那头回了，不收。"""


class Stale(Refused):
    """登录过期。"""


class NotSent(Exception):
    """图或者文件没传上去。"""


class TooBig(Refused):
    """比说好的大，没取。"""


def _aes(key):
    return Cipher(algorithms.AES(key), modes.ECB())


def seal(data, key):
    pad, box = PKCS7(128).padder(), _aes(key).encryptor()
    return box.update(pad.update(data) + pad.finalize()) + box.finalize()


def mp4(head, size):
    """检查 ISO BMFF 文件头和视频品牌，不把改过后缀的文件当视频。不是播放校验。"""
    n = int.from_bytes(head[:4], "big")
    return (16 <= n <= min(size - 8, len(head), 4096) and n % 4 == 0 and head[4:8] == b"ftyp"
            and (head[8:12] in (b"isom", b"mp41", b"mp42", b"avc1", b"M4V ", b"dash") or re.fullmatch(rb"iso[2-9]", head[8:12]) is not None))


def video_bytes(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise OSError("视频大小或文件类型不对")
        raw = f.read(info.st_size + 1)
        if len(raw) != info.st_size or not mp4(raw, len(raw)):
            raise OSError("视频没读完或格式不对")
        return raw


def _inner(item):
    value = item.get(WHERE.get(item.get("type"), ""))
    return value if isinstance(value, dict) else {}


def thing(item):
    """这一样的编号，同一样走到哪儿都是一个。取不了的是空的。"""
    if not isinstance(item, dict) or item.get("type") not in (IMAGE, FILE, VIDEO):  # 语音只临时取来听，不入图文附件库
        return ""
    inner = _inner(item)
    media = inner.get("media")
    if not isinstance(media, dict):
        return ""
    at = media.get("encrypt_query_param") or media.get("full_url")
    if not isinstance(at, str) or not at:
        return ""
    if scope := item.get("_scope"):    # 老记录仍用老编号，新附件不跨人、跨类型或凭地址误取
        at = f"{scope}\0{item['type']}\0{inner.get('aeskey') or media.get('aes_key') or ''}\0{at}"
    return hashlib.sha256(at.encode()).hexdigest()[:20]


def key_of(item):
    """解密的钥匙，十六个字节。两种写法都有人用：字节直接转 base64，或者先写成 32 个十六进制的字再转。图没带钥匙的是没加密，返回空的。"""
    inner = _inner(item)
    try:
        raw = bytes.fromhex(inner.get("aeskey") or "") or base64.b64decode((inner.get("media") or {}).get("aes_key") or "", validate=True)
        raw = bytes.fromhex(raw.decode("ascii")) if len(raw) == 32 else raw
    except ValueError:
        raw = b"?"
    if len(raw) != 16 and (raw or item["type"] != IMAGE):
        raise Refused("钥匙不对")
    return raw


def windows_proxy():
    """Windows 现在设的系统代理：没开是空的，看不出来是 None。常驻服务拿不到终端里那几个代理变量，所以现读。"""
    try:
        out = subprocess.run([REG, "query", KEY], cwd="/", stdin=subprocess.DEVNULL, capture_output=True, timeout=10).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return None
    if not (on := re.search(r"ProxyEnable\s+REG_DWORD\s+0x(\w+)", out)):
        return None
    server = re.search(r"ProxyServer\s+REG_SZ\s+(\S+)", out)
    if not int(on[1], 16) or not server:
        return ""
    one = re.search(r"https=([^;]+)", server[1]) or re.search(r"^([^;=]+)$", server[1])
    return "http://" + one[1].split("://")[-1] if one else ""


class Net:
    """跟那头说话。走系统代理；断了重新看一眼代理设的是什么。"""

    def __init__(self, home=HOME, proxy=windows_proxy, cdn=CDN):
        self.cdn = cdn
        self.home, self._read, self._proxy, self._at, self._lock = home, proxy, None, 0, threading.Lock()

    def proxy(self):
        with self._lock:
            if not self._at or self._proxy is None and time.monotonic() - self._at > 20:
                got, self._at = self._read(), time.monotonic()
                self._proxy = self._proxy if got is None else got
            return self._proxy or ""

    def _again(self):
        """断了：过一会儿重看代理，别每回都去看。"""
        with self._lock:
            if time.monotonic() - self._at > 20:
                self._at = 0

    @contextmanager
    def _ask(self, method, url, wait, *, signal=False, **more):
        """问一次。没连上、读到一半断了都是 Offline；等回话等久了是 ReadTimeout。"""
        # 临时信号只借用现成线路，不等注册表、不触发重读、不让失效的代理影响正文。
        if url.startswith("http://127.0.0.1"):
            proxy = ""
        elif signal:
            if not self._at or self._proxy is None:
                raise Offline("线路还没就绪")
            proxy = self._proxy
        else:
            proxy = self.proxy()
        try:
            with requests.Session() as s:
                s.trust_env = False
                with s.request(method, url, proxies={"http": proxy, "https": proxy} if proxy else {}, timeout=(min(8, wait), wait), **more) as r:
                    yield r
        except requests.ReadTimeout:
            raise
        except requests.RequestException as ex:
            if not signal:
                self._again()
            raise Offline(type(ex).__name__) from None            # 原话里带着网址，网址里可能有凭证

    def call(self, base, path, body=None, token="", wait=WAIT):
        head = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(int(CLIENT, 16))}
        if body is not None:
            head |= {"Content-Type": "application/json", "AuthorizationType": "ilink_bot_token",
                     "X-WECHAT-UIN": base64.b64encode(str(secrets.randbits(32)).encode()).decode()}
        if token:
            head["Authorization"] = "Bearer " + token
        signal = path in ("ilink/bot/getconfig", "ilink/bot/sendtyping") or (path == "ilink/bot/sendmessage" and wait == LIGHT)
        with self._ask("GET" if body is None else "POST", f"{base.rstrip('/')}/{path}", wait, signal=signal, json=body, headers=head) as r:
            if r.status_code >= 500:
                raise Offline(f"HTTP {r.status_code}")
            if not r.ok:
                raise Refused(f"HTTP {r.status_code}")
            if path == "ilink/bot/sendtyping" and not r.content:
                return {}
            try:
                got = r.json()
            except ValueError:
                raise Offline("回的不是 JSON") from None
        code = got.get("ret") or got.get("errcode") or 0
        if STALE in (got.get("ret"), got.get("errcode")):
            raise Stale("登录过期")
        if code:
            raise Refused(f"ret={code} {str(got.get('errmsg') or '')[:80]}")
        return got

    # ---- 扫码 ----
    def code(self):
        """→ (查状态用的, 码里的内容)"""
        got = self._sure(self.home, "ilink/bot/get_bot_qrcode?bot_type=3", {"local_token_list": []})
        return got["qrcode"], got["qrcode_img_content"]

    def scanned(self, base, code, number=""):
        """问一次扫了没有，那头会挂着等。没动静是 {"status": "wait"}。"""
        try:
            return self.call(base, f"ilink/bot/get_qrcode_status?qrcode={quote(code, safe='')}" + (f"&verify_code={quote(number, safe='')}" if number else ""), wait=38)
        except requests.ReadTimeout:
            return {"status": "wait"}

    # ---- 收发。login：扫完码存下的那份 ----
    def _sure(self, base, path, body, token="", wait=WAIT):
        try:
            return self.call(base, path, body, token, wait)
        except requests.ReadTimeout:
            raise Offline("等回话超时") from None

    def post(self, login, path, body, wait=WAIT):
        return self._sure(login["base"], path, {**body, "base_info": BASE}, login["token"], wait)

    def updates(self, login, buf):
        try:
            return self.call(login["base"], "ilink/bot/getupdates", {"get_updates_buf": buf, "base_info": BASE}, login["token"], POLL)
        except requests.ReadTimeout:
            return {}

    def getconfig(self, login, context):
        return self.post(login, "ilink/bot/getconfig", {"ilink_user_id": login["user"], "context_token": context}, LIGHT)

    def sendtyping(self, login, ticket, status):
        self.post(login, "ilink/bot/sendtyping", {"ilink_user_id": login["user"], "typing_ticket": ticket, "status": status}, LIGHT)

    def send(self, login, context, item, id, run_id=""):
        """发一样。id 重发不换；同一次回复的进度和正文共用 run_id。"""
        msg = {"from_user_id": "", "to_user_id": login["user"], "client_id": id, "message_type": 2, "message_state": 2,
               "item_list": [item], "context_token": context}
        if run_id:
            msg["run_id"] = run_id
        wait = LIGHT if item["type"] in (TOOL_CALL_START, TOOL_CALL_RESULT) else WAIT
        got = self.post(login, "ilink/bot/sendmessage", {"msg": msg}, wait)
        return str(got.get("message_id") or "")

    # ---- 图和文件 ----
    def fetch(self, item, to, most, end):
        """取一样下来，边收边解，写进 to。most：最大多少字节。end：最晚收到什么时候，monotonic 的。断了从头再来，一共三回。"""
        key, media = key_of(item), _inner(item).get("media") or {}
        url = media.get("full_url") or ""
        if not url.startswith(("https://", self.cdn)):
            url = f"{self.cdn}/download?encrypted_query_param={quote(media.get('encrypt_query_param') or '', safe='')}"
        for n in range(1, TRIES + 1):
            try:
                return self._fetch(url, key, to, most, end)
            except (Offline, requests.ReadTimeout) as ex:
                if n == TRIES or time.monotonic() + n > end:
                    raise ex if isinstance(ex, Offline) else Offline("等回话超时") from None
                time.sleep(n)

    def _fetch(self, url, key, to, most, end):
        size = 0
        with self._ask("GET", url, DOWN_WAIT, stream=True, headers={"Accept-Encoding": "identity"}) as r, open(to, "wb") as f:
            if 400 <= r.status_code < 500:
                raise Refused(f"HTTP {r.status_code}")
            if r.status_code != 200:
                raise Offline(f"HTTP {r.status_code}")
            if int(r.headers.get("Content-Length") or 0) > most + 16:
                raise TooBig("太大")
            box, pad = _aes(key).decryptor() if key else None, PKCS7(128).unpadder()
            for part in r.iter_content(PIECE):
                size += len(part)
                if size > most + 16:
                    raise TooBig("太大")
                if time.monotonic() > end:
                    raise Offline("太慢，没收完")
                f.write(pad.update(box.update(part)) if key else part)
            try:
                f.write(pad.update(box.finalize()) + pad.finalize() if key else b"")
            except ValueError:
                raise Offline("没收全，解不开") from None

    def upload(self, login, path, kind):
        """加密了传上去，返回 (消息里 media 那一份, 原来多大, 加密后多大)。每传一回换一把钥匙。"""
        raw = video_bytes(path, 30 << 20) if kind == VIDEO else Path(path).read_bytes()
        key, name = secrets.token_bytes(16), secrets.token_hex(16)
        data = seal(raw, key)
        try:
            got = self.post(login, "ilink/bot/getuploadurl", {
                "filekey": name, "media_type": UP[kind], "to_user_id": login["user"], "rawsize": len(raw), "rawfilemd5": hashlib.md5(raw).hexdigest(),
                "filesize": len(data), "no_need_thumb": True, "aeskey": key.hex()})
        except Stale:
            raise
        except Refused as ex:
            raise NotSent(f"没给上传的地方，{ex}") from None
        url = (got.get("upload_full_url") or "").strip()
        if not url and got.get("upload_param"):
            url = f"{self.cdn}/upload?encrypted_query_param={quote(got['upload_param'], safe='')}&filekey={name}"
        if not url.startswith(("https://", self.cdn)):
            raise NotSent("没给上传的地方")
        why = ""
        for n in range(1, TRIES + 1):
            try:
                with self._ask("POST", url, UP_WAIT, data=io.BytesIO(data), headers={"Content-Type": "application/octet-stream"}) as r:
                    if r.status_code == 200 and (at := r.headers.get("x-encrypted-param")):
                        return {"encrypt_query_param": at, "aes_key": base64.b64encode(key.hex().encode()).decode(), "encrypt_type": 1}, len(raw), len(data)
                    why = f"HTTP {r.status_code}"
                    if 400 <= r.status_code < 500:               # 那头不要，再传也一样
                        break
            except (Offline, requests.ReadTimeout) as ex:
                why = str(ex) if isinstance(ex, Offline) else "等回话超时"
            if n < TRIES:
                time.sleep(n)
        raise NotSent(why)


def text_item(text):
    return {"type": TEXT, "text_item": {"text": text}}


def image_item(media, raw, sealed):
    return {"type": IMAGE, "image_item": {"media": media, "mid_size": sealed}}


def video_item(media, raw, sealed):
    return {"type": VIDEO, "video_item": {"media": media, "video_size": sealed}}


def tool_item(name, call_id, at_ms, status=None):
    """只有固定的展示名、随机编号和状态。不要把工具参数、结果、模型给的 ID 放进来。"""
    data = {"tool_name": name, "tool_call_id": call_id}
    if status is None:
        return {"type": TOOL_CALL_START, "create_time_ms": at_ms, "is_completed": False, "tool_call_start_item": data}
    data["status"] = status if status in ("completed", "blocked", "failed") else "unknown"
    return {"type": TOOL_CALL_RESULT, "create_time_ms": at_ms, "is_completed": True, "tool_call_result_item": data}


def file_item(media, raw, sealed, name):
    return {"type": FILE, "file_item": {"media": media, "file_name": name, "len": str(raw)}}
