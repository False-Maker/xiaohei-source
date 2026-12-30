# -*- coding: utf-8 -*-
"""图和文件：收下来放好、打开看，要发的核一遍、抄一份、传上去。大小、能不能发、没成怎么说，都照微信机器人的规矩，数也用它那几份里的。

收到的放在 收到的/<编号>/ 里，留七天；放在工程目录里而不是点开头的目录，是因为派给 Mac 的活要用 xiaohei 要 拿过去，点开头的它不给。
要发的先抄一份到 要发的/，送到了或者不发了才删，重启不丢。
"""
import hashlib
import io
import os
import shutil
import subprocess
import tempfile
import wave
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import agent_tasks
import chat_files
import ilink
import job_files
import mac_delivery
import owner_media
import owner_send
import read_file
from wx_common import video_name, voice_text

HERE = Path(__file__).resolve().parent
SOON, WAIT = 20, 90          # 秒：要马上看的等多久（工具一分钟内要有结果）；别的等多久
AT_ONCE = 3                  # 一收到就先去取，同时最多取几样
KEEP = agent_tasks.PICTURE_DAYS * 86400
BANNED = (Path(job_files.HOME).resolve(), Path(job_files.HOME).resolve().parent.parent / "xiaohei", HERE)      # 小黑自己的几个目录，里面的不发
SIZE = f"{chat_files.MOST >> 20}MB"
SILKDEC = HERE.parent / "WXBot-onekey/python_portable/Lib/site-packages/wechatauto/bin/silkdec.exe"
SILK_SHA = "da0fbb2d09f72268034498e5ba80006d4acb9376a97ec88ad7d507ad27a283a6"  # 随包 bin/README.md
RATE, VOICE_BYTES = 16000, 2 * 1024 * 1024     # /v1/listen 只收 16 kHz、16 位、单声道，最多 61 秒


def _silk(path):
    """只调用已有的独立解码器，不导入个人号的库。输入、输出在同一个私有临时目录里。"""
    folder = subprocess.check_output(["/usr/bin/wslpath", "-w", str(path.parent)], text=True, timeout=3).strip()
    out = path.with_suffix(".pcm")
    # 包里的 exe 在 WSL 是 0644。不能改原件，也不能从含用户附件的目录加载程序。
    with tempfile.TemporaryDirectory(prefix="xh-dec-") as tmp:
        exe = Path(tmp) / "silkdec.exe"
        data = SILKDEC.read_bytes()
        if hashlib.sha256(data).hexdigest() != SILK_SHA:
            raise ValueError("本机解码器版本不同")
        exe.write_bytes(data)
        exe.chmod(0o700)
        subprocess.run([str(exe), folder + "\\" + path.name, folder + "\\" + out.name, str(RATE)],
                       cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=True)
    with out.open("rb") as f:
        return f.read(RATE * 2 * 61 + 1)


def _wave(path, voice):
    raw = path.read_bytes()
    if raw.startswith((b"\x02#!SILK_V3", b"#!SILK_V3")):
        pcm = _silk(path)
    elif raw.startswith(b"RIFF"):
        with wave.open(io.BytesIO(raw)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
                raise ValueError("语音格式不对")
            pcm = w.readframes(w.getnframes())
            if len(pcm) != w.getnframes() * 2:
                raise ValueError("语音没收全")
    elif (voice.get("encode_type"), voice.get("sample_rate"), voice.get("bits_per_sample")) == (1, RATE, 16):
        pcm = raw
    else:
        raise ValueError("语音格式不对")
    if not pcm or len(pcm) % 2 or len(pcm) > RATE * 2 * 61:
        raise ValueError("语音长度不对")
    wav = io.BytesIO()
    with wave.open(wav, "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        w.writeframes(pcm)
    return wav.getvalue()


def why_not(path, since=0, strict=True, known=False):
    """不能发的原因，能发是空的。规矩跟 job_files.why_not 一样，那份按 Windows 的路径写的，这儿是 WSL 里的。strict：发给甲号、乙号以外的人，查得更严。"""
    if not path.startswith("/") or path.startswith("/Users/"):
        return "不在这台电脑上，发不过来"
    real, name = os.path.realpath(path), os.path.basename(path)
    for p in {os.path.normpath(path), real}:
        if any(one.startswith(".") for one in p.split("/")) or "xwechat_files" in p.lower() or any(Path(p).is_relative_to(d) for d in (*BANNED, mac_delivery.BOX)):
            return "放在不能往外发的地方"
    if os.path.islink(path) or not os.path.isfile(path):
        return "没找到这个文件"
    info = os.stat(path)
    if info.st_nlink != 1:
        return "不是独立的普通文件"
    return _check(name, info, path, since, strict, known)


def _check(name, info, source, since, strict=True, known=False):
    """本地文件和已安全打开的 Mac 副本共用类型、大小、压缩包、敏感名、时间检查。"""
    if not video_name(name) and os.path.splitext(name)[1][1:].lower() not in job_files.KINDS:
        return "这种文件不发"
    size = info.st_size
    if not size or size > job_files.BYTES_MAX:
        return f"超过 {job_files.BYTES_MAX >> 20}MB，太大了" if size else "是空的"
    if video_name(name):
        if isinstance(source, str):
            with open(source, "rb") as f:
                head = f.read(4096)
        else:
            head = source.read(4096)
        if not ilink.mp4(head, size):
            return "不是可识别的 MP4 视频"
    if name.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(source) as z:
                if any(job_files.INSIDE.search(n) or strict and job_files.SECRET.search(n) for n in z.namelist()):
                    return "压缩包里有配置或者密钥"
        except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
            return "压缩包打不开"
    if strict and job_files.SECRET.search(name):
        return "名字像是装密码的，不发"
    if strict and not known and info.st_mtime < since - job_files.SLACK:
        return "不是这件活里做的，不发"
    return ""


class Media:
    def __init__(self, box, out, net, listen, log):
        """box、out：收到的、要发的各放哪。listen(wav)：把声音转成字。"""
        self.box, self.out, self.net, self.listen, self.log = Path(box), Path(out), net, listen, log
        for one in (self.box, self.out):
            one.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._locks, self._lock, self._early = {}, threading.Lock(), threading.BoundedSemaphore(AT_ONCE)

    # ---- 收 ----
    def _have(self, id):
        return next((p for p in (self.box / id).glob("*") if p.is_file()), None) if id else None

    def get(self, item, wait=WAIT):
        """这一样在盘上的哪儿，没有就去取。取不到抛异常；太大的抛 chat_files.TooBig，原因能直接说给人听。"""
        id, end = ilink.thing(item), time.monotonic() + wait
        if not id:
            raise owner_media.NoMedia("没说在哪儿取")
        with self._lock:
            turn = self._locks.setdefault(id, threading.Lock())
        if not turn.acquire(timeout=wait):
            raise owner_media.NoMedia("还没收完")
        try:
            if got := self._have(id):
                return got
            half = self.box / f"收着-{uuid.uuid4().hex}"
            try:
                self.net.fetch(item, half, chat_files.MOST, end)
                return self._put(half, id, self.name(item))
            except ilink.TooBig:
                raise chat_files.TooBig(f"超过 {SIZE}") from None
            finally:
                half.unlink(missing_ok=True)
        finally:
            turn.release()

    def _put(self, source, id, name):
        to = self.box / id / name
        to.parent.mkdir(exist_ok=True, mode=0o700)
        os.replace(source, to)
        return to

    @staticmethod
    def name(item):
        """存下来叫什么。名字是对方起的，斜杠、引号、开头的点都去掉。"""
        if item["type"] == ilink.FILE:
            return chat_files.tidy(str((item.get("file_item") or {}).get("file_name") or "")).strip(". ") or "文件"
        return "图片.jpg" if item["type"] == ilink.IMAGE else "视频.mp4"

    def early(self, items):
        """一收到就先取下来：等要看的时候再取，那头可能已经过期了。没取成的，用到时再取一回。"""
        def go(item):
            with self._early:
                try:
                    self.get(item)
                except Exception as ex:
                    self.log(f"先取一样没成，用到时再取：[{type(ex).__name__}] {str(ex)[:100]}")
        for item in items:
            threading.Thread(target=go, args=(item,), daemon=True, name="early").start()

    def voice(self, item):
        """有字不取声音；临时文件在送听写前就清掉。"""
        voice = item.get("voice_item")
        if not isinstance(voice, dict):
            return ""

        def hear():
            source = voice.get("media") or {}
            if not (source.get("encrypt_query_param") or source.get("full_url")):
                return ""
            with tempfile.TemporaryDirectory(prefix="xh-voice-") as folder:
                path = Path(folder) / "voice.silk"
                self.net.fetch(item, path, VOICE_BYTES, time.monotonic() + SOON)
                wav = _wave(path, voice)
            return self.listen(wav)

        return voice_text(voice.get("text"), hear)

    # ---- 看 ----
    def jpeg(self, item, wait=WAIT):
        return owner_media.jpeg(self.get(item, wait).read_bytes())

    def open(self, item, wait=SOON):
        """→ (里面的字, [JPEG])。看不成抛异常，read_file.CantRead 的原因能直接说。"""
        if item["type"] == ilink.IMAGE:
            return "", [self.jpeg(item, wait)]
        try:
            return self._read(self.get(item, wait))
        except chat_files.TooBig as ex:
            raise read_file.CantRead(f"{ex}，没取") from None

    def _read(self, path):
        """一个文件里的字和图，里面的声音转成字接在后面。"""
        def hear(wav):
            try:
                return self.listen(wav)
            except Exception as ex:
                self.log(f"文件、视频里的声音没转成字，{type(ex).__name__}")
        seen = read_file.open_it(path)
        with ThreadPoolExecutor(2) as pool:                  # 小助手同时最多听两条
            heard = " ".join(filter(None, pool.map(hear, seen.sounds)))
        return "\n".join(filter(None, (seen.text, heard and f"里面说的话（转的字，可能有错）：{heard}"))) or "（里面没有字，也没听见说话）" * (not seen.shots), seen.shots

    # ---- 发 ----
    def _part(self, source, name, kind, lost):
        """抄一份放好，等着发。source：字节，或者文件在哪。lost：到底没发成时说什么。"""
        to = self.out / uuid.uuid4().hex / name
        to.parent.mkdir(mode=0o700)
        if isinstance(source, bytes):
            to.write_bytes(source)
        else:
            shutil.copyfile(source, to)
        label = {"image": "[图片]", "video": "[视频]"}.get(kind, f"[文件] {name}")
        return {"path": str(to), "kind": kind, "label": label, "lost": lost}

    def attached(self, media):
        """脑子带回来的图和语音。验一遍、重新存过再发；语音那头没有能发的语音条，发成音频文件。"""
        out, sorry = [], []
        for item in media[:owner_send.ITEMS_MAX]:
            kind, said = item.get("type"), str(item.get("text") or "").strip()
            lost = f"（语音没发出去，说的是：{said}）" if kind == "voice" and said else f"（有{owner_send.WORD.get(kind, '东西')}没发出去）"
            try:
                if kind not in ("image", "voice"):
                    raise owner_send.Bad("不认识这一种")
                raw = owner_send.content(item)
                data, ext = owner_send.picture(raw) if kind == "image" else (owner_send.mp3(*owner_send.sound(raw)), "mp3")
                out.append(self._part(data, f"小黑的{owner_send.WORD[kind]}_{datetime.now():%m%d_%H%M%S_%f}.{ext}", "image" if kind == "image" else "file", lost))
            except Exception as ex:
                self.log(f"有样东西不能发，[{type(ex).__name__}] {str(ex)[:100]}")
                sorry.append(lost)
        if len(media) > owner_send.ITEMS_MAX:
            sorry.append(f"（还有 {len(media) - owner_send.ITEMS_MAX} 样没发，一次最多 {owner_send.ITEMS_MAX} 样）")
        return out + [{"text": "\n".join(sorry)}] * bool(sorry)

    def file(self, path, lost, data=None):
        """核过的文件。Mac 交件只用刚读出来的字节，不能再开一次原路径。"""
        small = os.path.splitext(path)[1][1:].lower() in job_files.IMAGE and (len(data) if data is not None else os.path.getsize(path)) <= owner_send.BYTES_MAX
        kind = "video" if video_name(path) else "image" if small else "file"
        if kind == "video" and data is None:
            data = ilink.video_bytes(path, job_files.BYTES_MAX)
        return self._part(path if data is None else data, os.path.basename(path), kind, lost)

    def mac_files(self, job, codes, since):
        """只收这个编号的成品。错的只说原因，不报中转路径、交件码。"""
        out, sorry = [], []
        for n, code in enumerate(codes[:job_files.MOST], 1):
            try:
                if not mac_delivery.CODE.fullmatch(code) or code[:6] != job:
                    raise mac_delivery.Invalid("跟这件活对不上")
                name, data = mac_delivery.receive(code, since, _check, self.out.parent / "交件回执")
                out.append(self.file(name, f"「{name}」没发成：微信没发出去。", data))
                continue
            except FileNotFoundError:
                why = "没收到文件"
            except mac_delivery.Invalid as ex:
                why = str(ex)
            except (OSError, ValueError):
                why = "没法安全取到文件"
            self.log(f"有个 Mac 交件没发，{why}")
            sorry.append(f"第 {n} 个文件没发成：{why}。")
        if len(codes) > job_files.MOST:
            sorry.append(f"还有 {len(codes) - job_files.MOST} 个没发，一次最多 {job_files.MOST} 个。")
        return out + [{"text": "\n".join(sorry)}] * bool(sorry)

    def files(self, paths, since, strict, results):
        """派的活做好的文件。没发成的说一声是哪个、放在哪。results：早先跟他说过的结果，里头说过的旧文件也发。"""
        out, sorry = [], []
        for path in paths[:job_files.MOST]:
            here = agent_tasks.linux(path)
            if mac_delivery.reserved(here):
                sorry.append("文件没发成：放在不能往外发的地方。")
                continue
            lost = lambda why: f"「{os.path.basename(here)}」没发成：{why}。文件在 {path}"
            try:
                if not (why := why_not(here, since, strict, job_files.said_before(here, results))):
                    out.append(self.file(here, lost("微信没发出去")))
            except OSError:
                why = "没发出去"
            if why:
                self.log(f"有个文件没发，{why}")
                sorry.append(lost(why))
        if len(paths) > job_files.MOST:
            sorry.append(f"还有 {len(paths) - job_files.MOST} 个没发，一次最多 {job_files.MOST} 个。")
        return out + [{"text": "\n".join(sorry)}] * bool(sorry)

    def for_him(self, path):
        """随主动说的话来的文件，只认说好的那个目录里的。"""
        here = agent_tasks.linux(path)
        try:
            root = os.path.abspath(job_files.FOR_HIM)
            inside = os.path.abspath(here).startswith(root + "/") and os.path.realpath(here) == os.path.abspath(here)
            why = why_not(here, strict=False) if inside else "没放在说好的目录里"
            return {"text": f"文件没发成：{why}"} if why else self.file(here, "文件没发成：微信没发出去")
        except OSError:
            return {"text": "文件没发成：没发出去"}

    def item(self, login, part):
        """传上去，写成那头认的一样。path 里是什么就传什么，不重新编码。没传成抛 ilink.NotSent。"""
        try:
            if part["kind"] in ("image", "sticker"):
                return ilink.image_item(*self.net.upload(login, part["path"], ilink.IMAGE))
            if part["kind"] == "video":
                path = Path(part["path"])
                if not video_name(path) or not path.is_relative_to(self.out) or path.resolve() != path:
                    raise ilink.NotSent("不是核过的视频副本")
                return ilink.video_item(*self.net.upload(login, path, ilink.VIDEO))
            return ilink.file_item(*self.net.upload(login, part["path"], ilink.FILE), os.path.basename(part["path"]))
        except OSError as ex:
            raise ilink.NotSent(f"要发的那份没了，{type(ex).__name__}") from None

    def sent(self, item, part):
        """发出去了：自己抄的那份挪到“收到的”里，他引用着说“这版再改改”时还打得开（自己传上去的，那头不让再取回来）。表情包另抄一份过去，原来那张不动。"""
        path = Path(part["path"])
        try:
            if path.is_relative_to(self.out):
                self._put(path, ilink.thing(item), path.name)
                path.parent.rmdir()
            elif part["kind"] == "sticker":
                self._put(shutil.copyfile(path, self.box / f"收着-{uuid.uuid4().hex}"), ilink.thing(item), path.name)
        except OSError as ex:
            self.log(f"发过的那份没留下，{type(ex).__name__}")

    def drop(self, part):
        """到底没发成，抄的那份不要了。"""
        if part.get("path") and Path(part["path"]).is_relative_to(self.out):
            shutil.rmtree(Path(part["path"]).parent, ignore_errors=True)

    def folder(self):
        """给一件活的图和文件起个目录，用到了再建。"""
        return self.box / f"活-{datetime.now():%m%d-%H%M%S-%f}"

    def tidy(self, waiting):
        """收到的留七天；要发的里没人等着的删掉。waiting：还等着发的那些路径。"""
        mac_delivery.tidy(self.out.parent / "交件回执", KEEP)
        used, now = {Path(p).parent for p in waiting}, time.time()
        for top, keep in ((self.box, KEEP), (self.out, 3600)):
            for old in top.iterdir():
                if old not in used and now - old.stat().st_mtime > keep:
                    shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
