"""豆包语音 3.0，不行就退回微软。多句同时合成、按顺序播放：句子之间不再停顿。

密钥放在 data/doubao.key；配置里没写 doubao_voice 或没有密钥时只用微软。

只读挂进容器的 core/providers/tts/xiaohei_tts.py。
"""
import asyncio
import base64
import io
import json
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from pydub import AudioSegment
from pydub.silence import detect_leading_silence

from config.logger import setup_logging
from core.providers.tts.dto.dto import SentenceType
from core.providers.tts.edge import TTSProvider as EdgeProvider
from core.utils.tts import MarkdownCleaner
from core.utils.util import audio_bytes_to_data_stream

TAG = __name__
logger = setup_logging()
KEY_FILE = Path("data/doubao.key")
URL = "https://voice.cn-beijing.volces.com/api/v3/text-to-speech/{}/streaming"
GREETINGS = ("在呢", "我在")  # 被叫醒时应的话，提前合成好，一喊就能出声
_ready = {}


def _trim(mp3):
    """去掉头尾的空白，应完声马上就能听人说话。"""
    a = AudioSegment.from_file(io.BytesIO(mp3), format="mp3")
    a = a[max(0, detect_leading_silence(a) - 30):]
    a = a[:len(a) - max(0, detect_leading_silence(a.reverse()) - 80)]
    out = io.BytesIO()
    a.export(out, format="mp3", bitrate="48k")
    return out.getvalue()


def doubao(text, voice, key):
    """返回 mp3。国内直连，不走代理。"""
    out = b""
    with httpx.stream("POST", URL.format(voice), headers={"X-Api-Key": key}, trust_env=False,
                      timeout=httpx.Timeout(6, connect=3),
                      json={"text": text, "model_id": "doubao-seed-tts-3.0",
                            "output_format": {"format": "mp3", "sample_rate": 24000}}) as r:
        for line in r.iter_lines():
            if not line.strip():
                continue
            e = json.loads(line)
            if e.get("error"):
                raise RuntimeError(str(e["error"].get("message"))[:200])
            if e.get("audio"):
                out += base64.b64decode(e["audio"])
    if not out:
        raise RuntimeError("没有返回声音")
    return out


class TTSProvider(EdgeProvider):
    def __init__(self, config, delete_audio_file):
        super().__init__(config, delete_audio_file)
        self.doubao_voice = config.get("doubao_voice")
        self._pool = ThreadPoolExecutor(4, thread_name_prefix="xiaohei-tts")
        self._ordered = queue.Queue()
        for g in GREETINGS:
            if g not in _ready:
                self._pool.submit(self._synth, g)
        threading.Thread(target=self._emit_loop, daemon=True).start()

    def _current(self, sentence_id):
        """这句话所属的那一轮还在进行，没有被打断或换成新的一轮。"""
        return not self.conn.client_abort and sentence_id == self.conn.sentence_id

    def _try_doubao(self, text):
        key = KEY_FILE.read_text().strip() if self.doubao_voice and KEY_FILE.exists() else ""
        if not key:
            return None
        start = time.monotonic()
        try:
            audio = doubao(text, self.doubao_voice, key)
            logger.bind(tag=TAG).info(f"豆包合成 {time.monotonic() - start:.2f} 秒，{len(text)} 字")
            return audio
        except Exception as e:
            logger.bind(tag=TAG).warning(f"豆包合成没成，改用微软：{type(e).__name__} {str(e)[:200]}")
            return None

    def _synth(self, text):
        key = re.sub(r"\W", "", text)
        if key in _ready:
            return _ready[key]
        for attempt in range(3):
            try:
                audio = self._try_doubao(text) if attempt == 0 else None
                audio = audio or asyncio.run(self.text_to_speak(text, None))
                if audio:
                    if key in GREETINGS:
                        audio = _ready[key] = _trim(audio)
                    return audio
            except Exception as e:
                logger.bind(tag=TAG).warning(f"语音合成第 {attempt + 1} 次失败: {e}")
        return None

    def to_tts_stream(self, text, opus_handler=None):
        self.ensure_encoder()
        job = self._pool.submit(self._synth, MarkdownCleaner.clean_markdown(text))
        self._ordered.put((self.current_sentence_id, text, job))

    def _emit_loop(self):
        while True:
            item = self._ordered.get()
            try:
                if item is None:
                    return
                sentence_id, text, job = item
                if not self._current(sentence_id):
                    job.cancel()
                    continue
                audio = job.result(timeout=40)
                if not self._current(sentence_id):
                    continue
                if not audio:
                    logger.bind(tag=TAG).error(f"语音合成失败: {text}")
                    continue

                def deliver(frame, sentence_id=sentence_id):
                    if self._current(sentence_id):
                        self.tts_audio_queue.put((SentenceType.MIDDLE, frame, None, sentence_id))

                self.tts_audio_queue.put((SentenceType.FIRST, None, text, sentence_id))
                audio_bytes_to_data_stream(
                    audio, file_type=self.audio_file_type, is_opus=self.output_is_opus(),
                    callback=deliver, sample_rate=self.conn.sample_rate, opus_encoder=None)
            except Exception as e:
                logger.bind(tag=TAG).error(f"语音排队出错: {type(e).__name__} {e}")
            finally:
                self._ordered.task_done()

    def _process_remaining_text_stream(self, opus_handler=None):
        done = super()._process_remaining_text_stream(opus_handler=opus_handler)
        self._ordered.join()  # 等前面的句子都送出去，结束标记才不会抢先
        return done

    async def close(self):
        self._ordered.put(None)
        self._pool.shutdown(wait=False, cancel_futures=True)
        await super().close()
