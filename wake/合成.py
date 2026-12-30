#!/usr/bin/env python3
"""合成喊声和容易混的话。用法：.venv/bin/python 合成.py 模型目录 [每个嗓音几遍] [最多几个嗓音]
结果：声音/喊/模型名/*.wav（小黑）、声音/混/模型名/*.wav（不是在叫它），都是 16000Hz。"""
import random, sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import numpy as np
HERE = Path(__file__).parent
CALLS = ["小黑", "小黑", "小黑", "小黑！", "小黑？", "你好小黑", "小黑小黑"]
# 只差一点的词最要紧，后面是办公桌边的平常话；都不能含“小黑”
NEAR = ["小飞", "小会", "小海", "小灰", "小胡", "小孩", "小鬼", "小贝", "小辉", "小伙", "小雷", "小梅", "小魏", "小惠", "晓慧", "小燕", "小米", "小黄", "小何", "小红",
        "销毁", "消费", "笑话", "校徽", "教会", "交会", "好黑", "太黑", "天黑", "很黑", "黑色", "要黑", "叫嘿", "你好", "你好小飞", "你好小米", "老黑", "了嘿", "效率", "下回", "消息", "小时"]
CHAT = ["这个表格你先发给我", "下午开会别忘了", "他说的是主题报告吗", "今天刚入职", "你把那个文件再传一遍", "开小会改到四点了", "小孩放学谁去接", "天黑之前能弄完吗", "这个字体太黑了", "要不要加个面板",
        "这个月的消费明细有吗", "销毁那批旧合同", "他下回再来", "你们几点上班", "先这样吧", "行，就这么定了", "我看小飞能不能自己动手", "晚上吃什么", "把灯关一下", "这个数不对吧"]
def load(d):
    import sherpa_onnx as so
    d = Path(d); onnx = next(p for p in sorted(d.glob("*.onnx")) if "int8" not in p.name); p = lambda n: str(d / n) if (d / n).exists() else ""
    fst = ",".join(str(f) for f in sorted(d.glob("*.fst")))
    if p("voices.bin"):
        m = so.OfflineTtsModelConfig(kokoro=so.OfflineTtsKokoroModelConfig(model=str(onnx), voices=p("voices.bin"), tokens=p("tokens.txt"), data_dir=p("espeak-ng-data"), dict_dir=p("dict"),
                                     lexicon=",".join(x for x in (p("lexicon-us-en.txt"), p("lexicon-zh.txt")) if x)), num_threads=1)
    else:
        m = so.OfflineTtsModelConfig(vits=so.OfflineTtsVitsModelConfig(model=str(onnx), lexicon=p("lexicon.txt"), tokens=p("tokens.txt"), dict_dir=p("dict"), noise_scale=0.8, noise_scale_w=0.9), num_threads=1)
    return so.OfflineTts(so.OfflineTtsConfig(model=m, rule_fsts=fst))
def work(a):
    d, sids, times, seed = a
    from scipy.signal import resample_poly
    import soundfile as sf
    t = load(d); r = random.Random(seed); name = Path(d).name; n = 0
    for sid in sids:
        jobs = [("喊", r.choice(CALLS)) for _ in range(times)] + [("混", w) for w in r.sample(NEAR, min(times, len(NEAR)))] + [("混", w) for w in r.sample(CHAT, max(1, times // 3))]
        for i, (kind, text) in enumerate(jobs):
            o = t.generate(text, sid=sid, speed=r.uniform(0.8, 1.45)); x = np.asarray(o.samples, dtype=np.float32)
            if len(x) < 1600 or not np.isfinite(x).all(): continue
            g = np.gcd(16000, o.sample_rate); x = resample_poly(x, 16000 // g, o.sample_rate // g)
            on = np.flatnonzero(np.abs(x) > 0.03 * np.abs(x).max()); x = x[max(0, on[0] - 800): on[-1] + 800]   # 两头的空白去掉
            f = HERE / "声音" / kind / name / f"{sid:03d}-{i:02d}-{text.strip('！？')}.wav"; f.parent.mkdir(parents=True, exist_ok=True)
            sf.write(f, 0.7 * x / np.abs(x).max(), 16000, subtype="PCM_16"); n += 1
    return n
if __name__ == "__main__":
    assert not any("小黑" in w for w in NEAR + CHAT)
    d = sys.argv[1]; times = int(sys.argv[2]) if len(sys.argv) > 2 else 12; t = load(d); k = t.num_speakers
    k = min(k, int(sys.argv[3])) if len(sys.argv) > 3 else k; print(Path(d).name, "嗓音", t.num_speakers, "采样率", t.sample_rate, flush=True)
    with ProcessPoolExecutor(4) as p: print("合成了", sum(p.map(work, [(d, list(range(j, k, 4)), times, j) for j in range(4)])), "句")
