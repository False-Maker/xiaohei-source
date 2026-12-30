"""语音插件真收帧，听写和对话用假的；不连云端、不开麦。运行：.venv/bin/python test_asr.py"""
import asyncio
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS


class Base:
    # 与服务器的非流式入口相同：不够 600ms 的安静就一直累积，没有回调。
    async def receive_audio(self, c, frame, voice):
        c.asr_audio.append(frame)
        if c.client_listen_mode != 'manual' and c.client_voice_stop:
            if sum(map(len, c.asr_audio)) > 28800:
                await self.handle_voice_stop(c, [b''.join(c.asr_audio)])
            c.reset_audio_states()

    async def handle_voice_stop(self, c, audio):
        text, _ = await self.speech_to_text(audio, 'test', NS(pcm_bytes=b''.join(audio), file_path=None))
        if text:
            await chat(c, text)


async def chat(c, text):
    c.said.append((text, c._xiaohei_voice))
    c._xiaohei_called = False


os.environ['XIAOHEI_NO_LOCAL'] = '1'
log = NS(bind=lambda **_: log, info=lambda *_: None, warning=lambda *_: None)
sys.modules['config.logger'] = NS(setup_logging=lambda: log)
sys.modules['core.handle.receiveAudioHandle'] = NS(startToChat=chat)
sys.modules['core.providers.asr.base'] = NS(ASRProviderBase=Base)
sys.modules['core.providers.asr.dto.dto'] = NS(InterfaceType=NS(LOCAL=0))
spec = importlib.util.spec_from_file_location('asr', Path(__file__).resolve().parents[1] / 'server/xiaohei_asr/xiaohei_asr.py')
asr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(asr)


class Conn:
    client_listen_mode = 'auto'
    client_is_speaking = False
    _xiaohei_called = True

    def __init__(self):
        self.asr_audio, self.said, self.stop_event = [], [], asyncio.Event()
        self.reset_audio_states()

    def reset_audio_states(self):
        self.asr_audio.clear()
        self.client_have_voice = self.client_voice_stop = False


LOUD, QUIET = b'\x00\x06\x00\xfa' * 480, b'\x00\x01\x00\xff' * 480  # 每帧 60ms


async def check(home):
    asr.KEY_FILE, asr.VOICES, asr.RECORDING, asr.MEETING = [home / n for n in ('key', 'voices', 'record', 'meeting')]
    asr.KEY_FILE.write_text('test')
    asr.VOICES.write_text('[{"name":"v1", "who":"甲"}, {"name":"v2", "who":"乙"}]')
    provider = asr.ASRProvider({'output_dir': str(home)}, True)
    calls = []
    first = '声音调到百分之七十。'
    answer = first + '小黑。那个文件给我一下，再发我一下。说什么？小黑。'

    async def transcribe(pcm, key, voices):
        calls.append(len(pcm))
        if isinstance(answer, Exception):
            raise answer
        return answer, {'text': answer, 'utterances': [
            {'text': first, 'start_time': 10, 'end_time': 1510, 'additions': {'speaker_id': 'v1'}},
            {'text': '旁边人在聊其他事。', 'start_time': 1550, 'end_time': 4600, 'additions': {'speaker_id': 'v2'}}]}

    provider._doubao = transcribe

    async def feed(c, n, frame=LOUD, stop=False):
        for i in range(n):
            c.client_have_voice = True
            c.client_voice_stop = stop and i == n - 1
            await provider.receive_audio(c, frame, not c.client_voice_stop)
            await asyncio.sleep(0)

    c = Conn()
    await feed(c, 90)  # 5.4 秒全程没有一次停顿，旧版连听写都没开始
    assert c.said == [(first, {'who': '甲', 'ms': 1500})], ('持续人声下第一句没有及时、单独交出去', c.said, calls)
    assert len(calls) == 1 and calls[0] <= 5 * 32000
    await feed(c, 20, stop=True)
    await asyncio.sleep(.2)
    assert len(c.said) == len(calls) == 1, '同一声办了两遍'
    c._xiaohei_answering = 0  # 真机下一次 start（另见 test_ears.py）
    answer = '小黑，倒计时三分钟。'
    await feed(c, 24, stop=True)
    assert c.said[-1] == (answer, None) and len(c.said) == 2  # 不跟后面的人合并，也不能冒用第二个人的声纹

    # 安静时不提前听，原本说话慢、停顿后接下半句的行为不能退化。
    c = Conn(); calls.clear()
    answer = '把音量调到'
    await feed(c, 100, QUIET)
    assert not calls and not c.said
    await feed(c, 1, QUIET, stop=True)
    assert not c.said and c._xiaohei_held['text'] == answer
    answer = '把音量调到七十。'
    await feed(c, 20, QUIET, stop=True)
    await asyncio.sleep(.25)
    assert [s for s, _ in c.said] == [answer] and calls == [101 * 1920, 121 * 1920]

    # 同一句持续几十秒只触发一次提前判断；失败不丢原话，不拿前半句办事。
    for partial in ('把声音调到', '你帮我去群里带句话。', '提醒我明天', '这句话里有人说小黑，关灯睡觉。',
                    '声音调到七十。不对，改成五十。', '声音调到七十。算了。', '', asyncio.TimeoutError()):
        c = Conn(); calls.clear(); answer = partial
        await feed(c, 540)
        assert not c.said and len(calls) == 1 and len(c.asr_audio) == 540, (partial, c.said, calls)
        answer = '声音调到五十。'
        await feed(c, 1, stop=True)
        assert c.said == [(answer, None)] and calls[-1] == 541 * 1920

    # 只截开头确实给它的一句；交易、派活、确认、引用、半句、否定一概不能走快路。
    c = Conn(); c._xiaohei_called = False
    assert not asr.quick_request(c, first)
    for s in ['小黑，音量调到70%。', '小黑小黑，声音小一点。', '小黑，现在几点了？', '小黑，倒计时五分钟。']:
        assert asr.quick_request(c, s) == s, s
    c._xiaohei_called = True
    for s in ('发给他。', '对', '确认发送', '有人说小黑，关灯睡觉。', '别把声音调到70。', '小黑，音量调到',
              '调小声点再告诉我怎么做。', '音量调到百分之七十。然后报一下时间。', '声音调到七十。改成三十。',
              '声音调到70%。调到30%。', '音量调到70%。应该调到80%。', '音量调到七十。是五十。',
              '声音调到70%。小黑。你把它调小点。', '音量调到70%。明天早上八点叫我。'):
        assert not asr.quick_request(c, s), s

    calls.clear(); answer = first
    c = Conn(); c.client_listen_mode = 'manual'; await feed(c, 100)
    c = Conn(); c.client_is_speaking = True; await feed(c, 100)
    c = Conn(); c.stop_event.set(); await feed(c, 100)
    asr.RECORDING.write_text('{"until":9999999999}')
    await feed(Conn(), 100); asr.RECORDING.unlink()
    asr._meeting.update(look=asr.time.monotonic(), now={'at': 0, 'id': 'demo', 'tape': False})
    c = Conn(); await feed(c, 100); assert hasattr(c, '_xiaohei_tape_at')
    asr._meeting.update(look=0, now=None)
    provider.quick = False; await feed(Conn(), 100); provider.quick = True
    assert not calls, '手动、说话中、断线、登记、会议、关开关不应提前听'

    # 截在“七十”的中间，不能当七；改口、连着两件事也不许截掉后半段。
    c = Conn()
    for s in ('把音量调到百分之七', '把音量调到百分之七。', '倒计时三分钟。取消倒计时。',
              '音量调到七十。明天早上八点叫我。', '声音调到70%。小黑，倒计时两分钟。'):
        answer = s
        c = Conn(); await feed(c, 80)
        assert not c.said, ('截断或丢掉改口', s, c.said)

    # 第一段底噪低，但旁人接着说不停，不能一直挂在 _settle。安静时仍按原来等。
    c = Conn(); answer = first
    await feed(c, 25, QUIET, stop=True)
    assert not c.said and c._xiaohei_held
    await feed(c, 95)
    assert [x for x, _ in c.said] == [first] and not c._xiaohei_held
    await asyncio.sleep(.2)
    assert len(c.said) == 1

    # 豆包可能给截在数字上的录音补句号。没有后文时，最后 600ms 仍在说就不要抢答。
    c = Conn(); pcm = LOUD * 80
    for end in (0, 4690):
        assert not provider._quick(c, pcm, first, {'utterances': [{'text': first, 'end_time': end}]}, [], early=True)
    assert provider._quick(c, pcm, first, {'utterances': [{'text': first, 'end_time': 3000}]}, [], early=True) == first

    # 正在听写时收到新一轮开麦，旧录音不能串过去（两条路径都要验）。
    async def stale(*a):
        c.reset_audio_states(); c._xiaohei_listen = object()
        return first, {}
    provider._doubao = stale
    for n, stop in [(80, False), (22, True)]:
        c = Conn(); await feed(c, n, stop=stop); await asyncio.sleep(.2)
        assert not c.said and not c.asr_audio and not getattr(c, '_xiaohei_answering', 0)


with tempfile.TemporaryDirectory() as t:
    asyncio.run(check(Path(t)))
print('嘈杂时先办完整指令，测试通过')
