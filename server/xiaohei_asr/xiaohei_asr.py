"""听写：先用豆包（火山引擎流式语音识别 2.0），连不上或太慢就退回本地 SenseVoice。

只读挂进容器的 core/providers/asr/xiaohei_asr.py。密钥放在 data/doubao.key，只有一行；删掉它就只用本地。
云上那台内存小，设了 XIAOHEI_NO_LOCAL=1，不装本地模型：豆包没听成就再试一次，还不行就在屏幕上请人再说一遍。
认声音：data/声音.json 里登记了人，就换一条能认人的线路；没登记就还走原来那条。登记和删除用 brain/声音.py。
"""
import array
import asyncio
import contextvars
import gzip
import json
import math
import os
import re
import time
import uuid
import wave
from pathlib import Path

import websockets

from config.logger import setup_logging
from core.handle.receiveAudioHandle import startToChat

LOCAL = os.environ.get("XIAOHEI_NO_LOCAL") != "1"
if LOCAL:
    from core.providers.asr.fun_local import ASRProvider as LocalProvider
else:  # 那个文件一导入就要占一两个 G
    from core.providers.asr.base import ASRProviderBase as LocalProvider
    from core.providers.asr.dto.dto import InterfaceType

TAG = __name__
logger = setup_logging()
URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"  # 说完整段发过去，比边说边发断句更准
URL_WHO = URL.replace("bigmodel_nostream", "bigmodel_async")  # 这条才能认人，字和速度实测跟上面一样
KEY_FILE = Path("data/doubao.key")
VOICES = Path("data/声音.json")         # 登记过的人：[{"who", "name", "id"}]
RECORDING = Path("data/正在录音.json")  # 大脑放在这儿，表示接下来的话是录来登记的
NEW_VOICE = Path("data/新录音.wav")
MEETING = Path("data/正在开会.json")    # 大脑放在这儿，表示正在记会议：{"id", "at", "tape"}
TAPES = Path("data/会议")               # 会议录音，16000Hz 16 位单声道，位置就是时间，断线那段空着
LONGEST = 25                            # 秒。会上有人一口气说很久，到这么长就先听写一段
ENOUGH, MOST = 20, 29  # 秒。豆包只收 5 到 30 秒
_conn = contextvars.ContextVar("xiaohei_conn", default=None)
CHUNK = 6400  # 0.2 秒，16000Hz 16 位单声道
# 服务器听到停顿 0.6 秒就当说完了，说话慢一点就被截成两半。所以听写完先不急着答：
# 又开口了就并成一句重新听；句尾没有标点多半是没说完（实测说一半的 24 句有 23 句没有），多等一会儿。
MORE_DONE, MORE_HALF = 0.15, 0.7  # 秒
MOST_JOINS = 3

FIRST_LOOK = 4.8  # 连续人声到这儿，吵的时候先听一次；半句话仍然等下文
NOISY = 800       # 安静时底噪通常二三百，这次拖过半分钟的几段在九百上下


def _frame(kind, last, body):
    body = gzip.compress(body)
    head = bytes([0x11, kind << 4 | (2 if last else 0), 0x11 if kind == 1 else 0x01, 0])
    return head + len(body).to_bytes(4, "big") + body


def _parse(msg):
    """返回 (内容, 是不是最后一包)；对方报错就抛出来。"""
    kind, flags, p = msg[1] >> 4, msg[1] & 15, msg[4:]
    unzip = lambda b: gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b
    if kind == 15:
        raise RuntimeError(f"{int.from_bytes(p[:4], 'big')} {unzip(p[8:]).decode('utf-8', 'replace')[:200]}")
    if flags & 1:  # 带 4 字节序号
        p = p[4:]
    body = unzip(p[4:4 + int.from_bytes(p[:4], "big")])
    return (json.loads(body) if body else {}), flags in (2, 3)


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_meeting = {"look": 0.0, "now": None}
_last = {}  # 哪场会最近一次收到声音是什么时候，断线重接时算漏了多久


def meeting():
    """正在记会议就返回那场会。一秒最多看一次文件。"""
    if time.monotonic() - _meeting["look"] > 1:
        _meeting["look"], _meeting["now"] = time.monotonic(), _load(MEETING)
    return _meeting["now"]


def who_spoke(result, voices):
    """从豆包的结果里找出是谁说的、说了多少毫秒。几个人都出声就算说得最久的那个，没登记过的是空。"""
    spoke = {}
    for u in result.get("utterances") or []:
        name = (u.get("additions") or {}).get("speaker_id") or ""
        spoke[name] = spoke.get(name, 0) + max(0, u.get("end_time", 0) - u.get("start_time", 0))
    if not spoke:
        return "", 0
    name = max(spoke, key=spoke.get)
    return next((v["who"] for v in voices if v["name"] == name), ""), spoke[name]


def levels(pcm):
    """按 60ms 一帧取人声和底噪，和日志用同一把尺。"""
    a = array.array("h", pcm[:len(pcm) // 2 * 2])
    parts = sorted((sum(x * x for x in a[i:i + 960:4]) / 240) ** 0.5 for i in range(0, len(a) - 959, 960))
    return (parts[len(parts) * 9 // 10], parts[len(parts) // 10]) if parts else (0, 0)


def loudness(pcm, measured=None):
    voice, floor = measured or levels(pcm)
    return f"{len(pcm) / 32000:.1f} 秒，人声 {voice:.0f}，底噪 {floor:.0f}" if len(pcm) >= 1920 else "没声音"


# 只提前交出能独立成句的短吩咐。不是在这里执行，仍交给原来的对话入口判断、办事。
_LEVEL = r"(?:[1-9]\d|100|一百|[一二三四五六七八九]?十[一二三四五六七八九]?)"  # 音量只收 10 到 100
_NUMBER = r"(?:[1-9]\d{0,2}|[一二两三四五六七八九十百]{1,4})"
_SHORT = re.compile(
    r"(?:请|麻烦你)?(?:帮我|给我)?(?:把)?(?:你的)?(?:"
    rf"(?:声音|音量)(?:调节?|设置?|开|降|改)?(?:到|成|为)?(?:百分之)?{_LEVEL}[%％]?|"
    r"(?:声音|音量)?(?:调|再)?[大小高低轻响](?:一点儿?|点儿?|声(?:一点|点)?)|"
    rf"(?:开始)?倒计时{_NUMBER}(?:秒钟?|分钟|小时)|{_NUMBER}(?:秒钟?|分钟|小时)倒计时|"
    r"(?:现在|今天|明天)?(?:几点了?|几号了?|星期几|周几|天气怎么样|会下雨吗|有什么提醒|有什么待办)|"
    r"睡吧|关灯睡觉|别亮着了|别说了|停下|停一下|再说一遍|重复一遍|在吗|听得见吗|听到没|干到哪了)(?:吧|呀|啊|呢)?[。？！!?]"
)


def quick_request(conn, text):
    """只认开头，不从旁人的长话里找口令。没叫醒、没点名，或后面有纠正，都按原来整句听。"""
    text = text.strip()
    name = re.match(r"(?:你好[，, ]*)?(?:小黑[，,。！! ]*){1,2}", text)
    if not name and not getattr(conn, "_xiaohei_called", False):
        return ""
    command = text[name.end():] if name else text
    first = re.match(r"[^。？！!?\n]+[。？！!?]?", command)
    if not first or not _SHORT.fullmatch(re.sub(r"\s", "", first[0])):
        return ""
    tail = command[first.end():].strip()
    if tail and re.search(r"取消|撤销|不要|不对|说错|先别|算了|等一下|还是|改成|换成|调[节到为成高低大小]|音量|百分之|"
                          r"然后|还有|提醒|倒计时|叫我|小黑[，,]|(?:^|[，。])\s*(?:不|别|再(?:调|说|来|帮)|是?[零一二三四五六七八九十\d])", tail):
        return ""
    return text[:len(text) - len(command) + first.end()].strip()


def first_utterance(result, text):
    """只取命令对应的一句。分不清时不拿整段里声音最多的人顶替。"""
    rows = result.get("utterances") or []
    if rows and (rows[0].get("text") or "").strip().rstrip("。！？!?") == text.rstrip("。！？!?"):
        return rows[0]


class ASRProvider(LocalProvider):
    def __init__(self, config, delete_audio_file):
        if LOCAL:
            super().__init__(config, delete_audio_file)  # 本地模型一直备着
        else:
            super().__init__()
            self.interface_type, self.output_dir, self.delete_audio_file = InterfaceType.LOCAL, config["output_dir"], delete_audio_file
            os.makedirs(self.output_dir, exist_ok=True)
        self.timeout = float(config.get("timeout", 4))
        self.quick = config.get("noisy_commands", True)
        self._tasks = set()
        self.compare = LOCAL and bool(config.get("compare"))
        self._tape = (None, None)  # 正在写的会议录音：(哪场, 文件)
        self.hotwords = [{"word": str(w)} for w in config.get("hotwords") or []]

    async def receive_audio(self, conn, pcm_frame, audio_have_voice):
        m = meeting()
        if m:
            self._record_meeting(conn, m, pcm_frame)
        elif self._tape[1]:
            self._tape[1].close()
            self._tape = (None, None)
        if not m and conn.client_listen_mode == "auto" and getattr(conn, "_xiaohei_answering", 0) > time.monotonic():
            conn.reset_audio_states()  # 提前交出去后，丢掉这轮没说完的背景音，等设备重新开麦
            return
        await super().receive_audio(conn, pcm_frame, audio_have_voice)
        if m and len(conn.asr_audio) * len(pcm_frame) > LONGEST * 32000:
            audio = conn.asr_audio.copy()
            conn.reset_audio_states()
            await self.handle_voice_stop(conn, audio)
        elif (not m and self.quick and conn.client_listen_mode == "auto" and conn.client_have_voice
              and not conn.client_is_speaking):
            # 只在跨过这条线的那一帧看一次，帧长不固定。首 600ms 可能是开口前的录音。
            size = sum(map(len, conn.asr_audio))
            if size - len(pcm_frame) < FIRST_LOOK * 32000 <= size:
                pcm = b"".join(conn.asr_audio)
                held = getattr(conn, "_xiaohei_held", None)
                if levels(pcm[19200:])[1] >= NOISY and (not held or held.get("quick")):
                    await self._early(conn, pcm, held)

    async def _early(self, conn, pcm, held):
        """旁边一直有人说话，别等全屋安静。没听准不切原录音，等正常断句。"""
        if not KEY_FILE.is_file() or RECORDING.exists() or conn.stop_event.is_set():
            return
        turn = getattr(conn, "_xiaohei_listen", None)
        # 若刚有自然停顿，连上暂存那句一起判断，不能漏掉后面一句“取消”。
        audio = held["pcm"] + pcm if held else pcm
        try:
            voices = _load(VOICES) or []
            text, result = await asyncio.wait_for(self._doubao(audio, KEY_FILE.read_text().strip(), voices), self.timeout)
        except Exception as e:
            logger.bind(tag=TAG).warning(f"提前听没听成，照常等断句：{type(e).__name__}")
            return
        if (conn.client_voice_stop or turn is not getattr(conn, "_xiaohei_listen", None)
                or held is not getattr(conn, "_xiaohei_held", None) or b"".join(conn.asr_audio) != pcm):
            return
        if held and quick_request(conn, text) != held["quick"]:
            return
        if command := self._quick(conn, audio, text, result, voices, early=True):
            conn._xiaohei_held = None
            conn.reset_audio_states()  # 先消费完，迟到的 stop 不能再交一遍
            await startToChat(conn, command)

    def _quick(self, conn, pcm, text, result, voices, early=False):
        if (not self.quick or conn is None or conn.client_listen_mode != "auto" or conn.client_is_speaking
                or conn.stop_event.is_set() or meeting() or RECORDING.exists()):
            return ""
        command = quick_request(conn, text)
        if not command:
            return ""
        row = first_utterance(result, command)
        if early:
            # 整段送去听写会自动补句号。末尾恰好截在数字上不算完整；要有后文或真实的句尾余量。
            if text.strip() == command and not (row and 0 < (row.get("end_time") or 0) <= len(pcm) / 32 - 600):
                return ""
        conn._xiaohei_voice = None
        if row and voices:
            who, ms = who_spoke({"utterances": [row]}, voices)
            conn._xiaohei_voice = {"who": who, "ms": ms}
        conn._xiaohei_answering = time.monotonic() + 8  # 正常在下一次 start 清掉，漏了也不一直等
        logger.bind(tag=TAG).info(f"吵时先办：{len(pcm) / 32000:.1f} 秒，{len(command)} 字")
        return command

    def _record_meeting(self, conn, m, pcm):
        now = time.time()
        if getattr(conn, "_xiaohei_asked", False) and now - getattr(conn, "_xiaohei_tape_at", now) > 1.5:
            conn._xiaohei_open, conn._xiaohei_asked = (now - 0.3, now + 8, False), False  # 它刚答完，八秒内开口的多半还在跟它说
        if not hasattr(conn, "_xiaohei_tape_at") and getattr(conn, "_xiaohei_born", 0) > m["at"]:  # 会开到一半重新接上的
            from core.providers.llm.xiaohei.xiaohei import tell_brain  # 开头就导入会互相等
            self._keep(asyncio.create_task(tell_brain("meeting", {"age": 0, "since": _last.get(m["id"], 0)}, tries=3)))
        conn._xiaohei_tape_at = _last[m["id"]] = now
        conn.last_activity_time = now * 1000  # 会上冷场也不收线
        if not m.get("tape", True):
            return
        try:
            if self._tape[0] != m["id"]:
                if self._tape[1]:
                    self._tape[1].close()
                TAPES.mkdir(exist_ok=True)
                f = open(TAPES / f"{m['id']}.pcm", "ab", buffering=0)
                f.close()
                self._tape = (m["id"], open(TAPES / f"{m['id']}.pcm", "r+b", buffering=0))
                self._tape[1].seek(0, 2)
            f = self._tape[1]
            late = int((now - m["at"]) * 16000) * 2 - f.tell()
            if late > 64000:
                f.seek(late, 1)
            f.write(pcm)
        except OSError as e:
            logger.bind(tag=TAG).error(f"会议录音没写进去：{e}")

    async def _note(self, conn, m, pcm, at):
        """会上的一句：听写完，喊了小黑的、像是接着跟它说的交给它，别的直接记下，不打断收音。"""
        from core.providers.llm.xiaohei.xiaohei import tell_brain  # 开头就导入会互相等

        key, voices, text, voice = KEY_FILE.read_text().strip() if KEY_FILE.exists() else "", _load(VOICES) or [], "", None
        for _ in range(3):
            try:
                text, result = await asyncio.wait_for(self._doubao(pcm, key, voices), 25)
                if voices:
                    who, ms = who_spoke(result, voices)
                    voice = {"who": who, "ms": ms}
                break
            except Exception as e:
                logger.bind(tag=TAG).warning(f"会上这句没听写成，再试：{type(e).__name__} {str(e)[:200]}")
                await asyncio.sleep(1)
        else:
            text = f"（这里有 {len(pcm) // 32000} 秒没听写成）"
        if not re.search(r"\w", text):
            return
        logger.bind(tag=TAG).info(f"会上听到，{(voice or {}).get('who') or '没认出是谁'}，{loudness(pcm)}：{text}")
        since, until, named = getattr(conn, "_xiaohei_open", (0, 0, False))
        near = since <= at < until
        if ("小黑" in text or near) and not conn.stop_event.is_set():
            conn._xiaohei_voice, conn._xiaohei_asked, conn._xiaohei_open = voice, True, (0, 0, False)
            await startToChat(conn, f"小黑，{text}" if near and named and "小黑" not in text else text)
            return
        await tell_brain("heard", {"id": m["id"], "text": text, "who": (voice or {}).get("who", ""), "at": at}, tries=5)

    async def handle_voice_stop(self, conn, asr_audio_task):
        m = meeting()
        if m:
            pcm = b"".join(asr_audio_task)
            self._keep(asyncio.create_task(self._note(conn, m, pcm, time.time() - len(pcm) / 32000)))
            return
        _conn.set((conn, getattr(conn, "_xiaohei_listen", None)))
        conn._xiaohei_voice = None
        held, conn._xiaohei_held = getattr(conn, "_xiaohei_held", None), None
        conn._xiaohei_joins = held["joins"] + 1 if held else 0
        if held:  # 接着上半句说的，连起来重新听
            asr_audio_task = [held["pcm"], *asr_audio_task]
        await super().handle_voice_stop(conn, asr_audio_task)

    def _hold(self, conn, pcm, text):
        """听写完先留着，看他是不是还要接着说。留住了返回 True。"""
        if conn is None or not re.search(r"\w", text) or conn._xiaohei_joins >= MOST_JOINS or len(pcm) > 30 * 32000:
            return False
        conn._xiaohei_held = held = {"pcm": pcm, "text": text, "joins": conn._xiaohei_joins, "voice": conn._xiaohei_voice,
                                     "quick": quick_request(conn, text) if self.quick else ""}
        self._keep(asyncio.create_task(self._settle(conn, held, MORE_DONE if text[-1] in "。？！?!" else MORE_HALF)))
        return True

    async def _settle(self, conn, held, wait):
        """没再开口就把留着的那句交给小黑；又开口了就不管了，等他说完由 handle_voice_stop 并起来。"""
        end = time.monotonic() + wait
        while time.monotonic() < end:
            await asyncio.sleep(0.03)
            if conn._xiaohei_held is not held or conn.stop_event.is_set():
                return
            if conn.client_have_voice:  # 开口了；要是只响了一下、不够一句话，安静一秒后照样交出去
                end = time.monotonic() + 1
        conn._xiaohei_held, conn._xiaohei_voice = None, held["voice"]
        logger.bind(tag=TAG).info(f"识别文本: {held['text']}")
        await startToChat(conn, held["text"])

    async def speech_to_text(self, opus_data, session_id, artifacts=None):
        if artifacts is None:
            return "", None
        conn, turn = _conn.get() or (None, None)
        rec = _load(RECORDING)
        if conn is not None and rec and time.time() < rec["until"]:
            if getattr(conn, "_xiaohei_rec_until", 0) != rec["until"]:  # 新的一次，上次没录完的不要
                conn._xiaohei_rec, conn._xiaohei_rec_until = b"", rec["until"]
            text = await self._record(conn, artifacts.pcm_bytes)
            if text is not None:
                return text, artifacts.file_path
        key = KEY_FILE.read_text().strip() if KEY_FILE.exists() else ""
        for _ in range(1 if LOCAL else 2) if key else ():
            start = time.monotonic()
            try:
                voices = _load(VOICES) or []
                text, result = await asyncio.wait_for(self._doubao(artifacts.pcm_bytes, key, voices), self.timeout)
                if conn is not None and (conn.stop_event.is_set() or turn is not getattr(conn, "_xiaohei_listen", None)):
                    return "", None
                heard = ""
                if voices:
                    who, ms = who_spoke(result, voices)
                    heard = f"，{who or '没认出是谁'}，说了 {ms / 1000:.1f} 秒"
                    if conn is not None:
                        conn._xiaohei_voice = {"who": who, "ms": ms}
                pcm = artifacts.pcm_bytes
                measured = levels(pcm)
                logger.bind(tag=TAG).info(f"豆包听写 {time.monotonic() - start:.2f} 秒{heard}，{loudness(pcm, measured)}：{text}")
                if self.compare:  # 本地也听一遍，只写进日志，用来比哪个准
                    self._keep(asyncio.create_task(self._also_local(opus_data, session_id, artifacts)))
                # 已经自然断句时也要管：后排一开口，_hold 会把两个人的话接成一句。
                if measured[1] >= NOISY and (command := self._quick(conn, pcm, text, result, voices)):
                    return command, artifacts.file_path
                if self._hold(conn, pcm, text):
                    return "", artifacts.file_path
                return text, artifacts.file_path
            except Exception as e:
                logger.bind(tag=TAG).warning(f"豆包听写没成，{'改用本地' if LOCAL else '再试一次'}：{type(e).__name__} {str(e)[:200]}")
        if not LOCAL:
            if conn is not None:
                from core.providers.llm.xiaohei.xiaohei import _subtitle  # 开头就导入会互相等
                self._keep(asyncio.create_task(_subtitle(conn, "没听清，再说一遍")))
            return "", None
        return await super().speech_to_text(opus_data, session_id, artifacts)

    async def _record(self, conn, pcm):
        """录来登记的话先攒着，不拿去聊天。没攒够返回空，它会接着听；说了不录就返回 None，照常当一句话处理。"""
        from core.providers.llm.xiaohei.xiaohei import _subtitle  # 开头就导入会互相等

        key = KEY_FILE.read_text().strip() if KEY_FILE.exists() else ""
        try:
            text = (await asyncio.wait_for(self._doubao(pcm, key, []), self.timeout))[0]
        except Exception:
            text = "?"
        if not text:
            return ""  # 只是杂音
        if len(text) < 12 and re.search("不录|别录|算了", text):
            RECORDING.unlink(missing_ok=True)
            conn._xiaohei_rec = b""
            return None
        conn._xiaohei_rec += pcm
        seconds = len(conn._xiaohei_rec) / 32000
        logger.bind(tag=TAG).info(f"录声音：攒了 {seconds:.0f} 秒")
        if seconds < ENOUGH:
            self._keep(asyncio.create_task(_subtitle(conn, f"接着说，还差{math.ceil(ENOUGH - seconds)}秒")))
            return ""
        with wave.open(str(NEW_VOICE), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", ""))
            f.writeframes(conn._xiaohei_rec[:MOST * 32000])
        RECORDING.unlink(missing_ok=True)
        conn._xiaohei_rec = b""
        conn._xiaohei_rec_done = True
        return "录音录够了"

    def _keep(self, task):
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _also_local(self, *args):
        text, _ = await super().speech_to_text(*args)
        logger.bind(tag=TAG).info(f"本地听写：{text.get('content') if isinstance(text, dict) else text}")

    async def _doubao(self, pcm, key, voices):
        """返回 (文字, 完整结果)。"""
        headers = {"X-Api-Key": key, "X-Api-Resource-Id": "volc.seedasr.sauc.duration",
                   "X-Api-Request-Id": str(uuid.uuid4()), "X-Api-Sequence": "-1"}
        request = {"model_name": "bigmodel", "enable_itn": True, "enable_punc": True}
        if voices:
            request.update(enable_nonstream=True, enable_speaker_info=True, show_utterances=True,
                           voiceprints=[{"id": v["id"]} for v in voices])
        if self.hotwords:
            request["corpus"] = {"context": json.dumps({"hotwords": self.hotwords}, ensure_ascii=False)}
        first = {"user": {"uid": "speech"}, "request": request,
                 "audio": {"format": "pcm", "rate": 16000, "bits": 16, "channel": 1}}
        async with websockets.connect(URL_WHO if voices else URL, additional_headers=headers, close_timeout=1) as ws:
            await ws.send(_frame(1, False, json.dumps(first).encode()))
            _parse(await ws.recv())
            for i in range(0, len(pcm), CHUNK):
                await ws.send(_frame(2, i + CHUNK >= len(pcm), pcm[i:i + CHUNK]))
            result = {}
            while True:
                data, last = _parse(await ws.recv())
                new = data.get("result") or {}
                result = new if new.get("text") else result
                if last:
                    return result.get("text", ""), result
