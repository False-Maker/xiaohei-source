#!/usr/bin/env python3
"""考试。用法：.venv/bin/python 考.py 模型.tflite
喊声：测试集里的真声音（考题/）+ 没训练过的嗓音；乱应：真人闲聊、小黑自己的底噪、容易混的词。"""
import sys; from pathlib import Path
import numpy as np, soundfile as sf
from microwakeword.inference import Model
H = Path(__file__).parent; m = Model(sys.argv[1], stride=3); W = 5   # 连着 5 次（0.15 秒）的平均数
import json
labels = json.loads((H / "labels.json").read_text())
SHOUTS, NIGHT = labels["test"], labels.get("extra", {})
QUIET = np.concatenate([sf.read(f, dtype="int16")[0] for f in sorted((H / "底噪").glob("*.wav"))])
def pad(x, a, b): return np.concatenate([QUIET[:a], x, QUIET[-b:]])
def run(x):
    for d in m.model.get_input_details()[:0]: pass
    m.model.reset_all_variables(); p = np.array(m.predict_clip(np.asarray(x, dtype=np.int16), step_ms=10)); return np.convolve(p, np.ones(W) / W, "valid") if len(p) >= W else np.zeros(1)
def times(p, th):  # 过线的时刻，1 秒内只算一次
    out = []
    for i in np.flatnonzero(p > th):
        t = (i + W) * 0.03
        if not out or t - out[-1] > 1.0: out.append(t)
    return out
def hits(p, th):
    ts = np.flatnonzero(p > th) * 0.03 + W * 0.03; return sum(any(s <= t <= s + 1.1 for t in ts) for s in want)
TH = [0.5, 0.7, 0.8, 0.9, 0.95, 0.98]; print("门槛            ", *(f"{t:>6}" for t in TH))
def real(title, book):
    global want
    n = {t: 0 for t in TH}; peaks = []
    for k, w in book.items():
        x = sf.read(H / "考题" / f"{k}.wav", dtype="int16")[0]; p = run(pad(x, 16000, 8000)); want = [s + 1 for s in w]; t = np.arange(len(p)) * 0.03 + W * 0.03
        peaks.append([round(float(p[(t >= s) & (t <= s + 1.1)].max()), 2) for s in want])
        for th in TH: n[th] += hits(p, th)
    print(f"{title} /{sum(map(len, book.values()))}", *(f"{n[t]:>6}" for t in TH), "  每声最高", peaks)
real("真声，傍晚", SHOUTS); real("真声，夜里", NIGHT)
def bench(title, files, call):
    n = {t: 0 for t in TH}; sec = 0
    for f in files:
        x = sf.read(f, dtype="int16")[0]; sec += len(x) / 16000; p = run(pad(x, 24000, 8000))
        for th in TH: n[th] += bool((p > th).any()) if call is not None else len(times(p, th))
    if call is None: print(f"{title}（{sec / 60:.0f} 分钟，次）", *(f"{n[t]:>6}" for t in TH))
    else: print(f"{title} /{len(files)}", *(f"{n[t]:>6}" for t in TH))
if __name__ == "__main__":
    import random; from 特征 import pick
    r = random.Random(3); a = pick("喊")["testing"]; b = pick("混")["testing"]; bench("新嗓音喊", r.sample(a, min(200, len(a))), True); bench("容易混的词", r.sample(b, min(300, len(b))), False)
    fs = sorted((H / "dl/fleurs").rglob("*.wav")); random.Random(0).shuffle(fs); bench("真人闲聊", fs[len(fs) * 85 // 100:][:60], None); bench("小黑的底噪", sorted((H / "底噪").glob("*.wav")), None)
    from mmap_ninja.ragged import RaggedMmap   # 没训练过的英文饭桌聊天，抽 1 小时
    r = RaggedMmap(str(H / "neg/dinner_party_eval/testing_ambient/dipco_u01_ch1_mmap")); n = {t: 0 for t in TH}; sec = 0
    for i in range(len(r)):
        m.model.reset_all_variables(); q = np.array(m.predict_spectrogram(r[i][:36000])); sec += len(q) * 0.03; q = np.convolve(q, np.ones(W) / W, "valid")
        for th in TH: n[th] += len(times(q, th))
    print(f"饭桌聊天（{sec / 60:.0f} 分钟，次）", *(f"{n[t]:>6}" for t in TH))
