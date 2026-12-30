"""群里的语音转成字，小助手这头：看一眼收不收，压小了再送上云。听是云上听（ears.py），转出来的字只还给来问的，不记、不写日志。"""
import array
import base64
import io
import wave

RATE = 16000
LONGEST = 60         # 秒
LIVE, WHOLE = 2, 15  # 同时最多听几条；一条从收到起最多花几秒
QUEUE = 4            # 秒。正忙时最多等这么久
_TABLE = bytearray()


def _short(s):
    """一个 16 位的点压成 8 位（电话里用的 μ-law），听写分不出差别。"""
    sign, s = (0x80, -s) if s < 0 else (0, s)
    s = min(s, 32635) + 132
    e = s.bit_length() - 8
    return ~(sign | e << 4 | s >> (e + 3) & 15) & 255


def thin(wav):
    """16k 单声道的 wav（base64）-> μ-law（base64），小一半：60 秒的原样要传 2.6 MB，网慢时光传就十来秒。收不了的抛 ValueError，写着为什么。"""
    try:
        with wave.open(io.BytesIO(base64.b64decode(wav, validate=True))) as w:
            shape, n = (w.getframerate(), w.getnchannels(), w.getsampwidth()), w.getnframes()
            points = array.array("H", w.readframes(min(n, (LONGEST + 2) * RATE)) if shape == (RATE, 1, 2) else b"")
    except (EOFError, wave.Error, TypeError, ValueError):
        raise ValueError("这段声音打不开") from None
    if shape != (RATE, 1, 2):
        raise ValueError("声音要 16k 单声道 16 位的 wav")
    if n > (LONGEST + 1) * RATE:   # 微信说是 60 秒的，转出来会多零点几秒
        raise ValueError(f"这条太长了，最多听 {LONGEST} 秒")
    if not points:
        raise ValueError("这条语音是空的")
    if not _TABLE:
        _TABLE.extend(_short(i - 65536 if i > 32767 else i) for i in range(65536))
    return base64.b64encode(bytes(map(_TABLE.__getitem__, points))).decode()
