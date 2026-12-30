#!/usr/bin/env python3
"""把声音变成训练用的特征。喊声只收听写听成“小黑”的，混的只收没听成“小黑”的；验证和考试用没训练过的嗓音。
用法：.venv/bin/python 特征.py 名字(喊|混|底噪|闲聊) [每句变几遍]     结果在 特征/名字/"""
import json, os, random, re, shutil, sys, warnings
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
warnings.filterwarnings("ignore")
import numpy as np, soundfile as sf
H = Path(__file__).parent; GOOD = re.compile("[小晓肖笑][黑嘿]"); SETS = ("training", "validation", "testing")
def voice(f):  # 同一个嗓音只进一个集合
    who = f.parent.name + (re.match(r"\d+", f.name) or re.match(r".*?(?=-\d\d-)", f.name)).group(0)
    k = random.Random(who).random(); return SETS[0] if k < 0.84 else SETS[1] if k < 0.92 else SETS[2]

SOFT = {"小飞", "小会", "小灰", "小辉", "小惠", "晓慧", "小魏", "小梅", "小雷", "小贝", "你好小飞", "叫嘿", "了嘿", "要黑"}
def pick(kind):
    heard = json.load(open(H / "声音" / "听写.json")); out = {s: [] for s in SETS}
    for f in sorted((H / "声音" / kind).glob("*/*.wav")):
        t = heard.get(str(f.relative_to(H / "声音")))
        if t is None or bool(GOOD.search(t)) != (kind == "喊"): continue
        if kind == "混" and voice(f) == SETS[0] and f.stem.split("-")[-1] in SOFT: continue
        out[voice(f)].append(f)
    return out
def noise():
    """小黑自己麦克风的底噪和键盘声：只使用独立标记的环境样本。"""
    d = H / "底噪"; d.mkdir(exist_ok=True); from scipy.signal import butter, lfilter; b, a = butter(2, 120 / 8000, "high"); exam = {p.stem for p in (H / "考题").glob("*.wav")}
    for r in (H / "录音").glob("*.raw"):
        if r.stem in exam or not r.stem.startswith("noise-"): continue   # 晚上那批是真喊了的，混进来就把“小黑”教成背景声了
        x = np.frombuffer(r.read_bytes(), dtype="<i4") / 4096; sf.write(d / f"{r.stem}.wav", np.clip(lfilter(b, a, x - x.mean())[1600:], -32767, 32767).astype(np.int16), 16000)
    return d
AUG = FAST = None
BACK = os.environ.get("XH_BACK", "底噪")   # 叠哪种背景声：底噪，或者 人声底（旁边有人说话）
BEFORE = [str(p) for d in ("混/真人", "喊/kokoro", "喊/微软") for p in sorted((H / "声音" / d).glob("*.wav"))[:1200]]
def dull(x):
    """小黑的麦克风发闷：随机压 0 到 6 分贝。"""
    if random.random() < 0.1: return x
    X = np.fft.rfft(x); f = np.fft.rfftfreq(len(x), 1 / 16000); y = np.fft.irfft(X * 10 ** (-random.uniform(0.5, 6) * np.log2(np.maximum(f, 350) / 350) / 20), len(x)).astype(np.float32)
    return y * np.abs(x).max() / max(1e-6, np.abs(y).max())
LABELS = H / "labels.json"
TEACH = json.loads(LABELS.read_text())["train"] if LABELS.exists() else {}
SLOW = None
def real(a):
    """真人录音，不再压高频，只稍微变快变慢，一半带上录音里前面那一秒。"""
    global SLOW
    k, s, e, seed = a; random.seed(seed); np.random.seed(seed); augment(None)
    from microwakeword.audio.audio_utils import generate_features_for_clip
    from scipy.signal import butter, lfilter
    if SLOW is None:
        import audiomentations; SLOW = audiomentations.TimeStretch(min_rate=0.85, max_rate=1.2, leave_length_unchanged=False, p=0.6)
    x = np.frombuffer((H / "录音" / f"{k}.raw").read_bytes(), dtype="<i4") / 4096; b, c = butter(2, 120 / 8000, "high"); x = np.clip(lfilter(b, c, x - x.mean()) / 32768, -1, 1).astype(np.float32)
    x = SLOW(x[max(1600, int((s - (random.uniform(0.3, 1.2) if random.random() < 0.5 else 0.08)) * 16000)): int((e + random.uniform(0.05, 0.2)) * 16000)], sample_rate=16000)
    if random.random() < 0.3:
        b = sf.read(random.choice(BEFORE), dtype="float32")[0][-24000:]; x = np.concatenate([b * random.uniform(0.05, 0.4), np.zeros(int(random.uniform(0.2, 1.0) * 16000), np.float32), x])
    x = AUG.augment_clip(x); return generate_features_for_clip(np.clip(x * 32767, -32768, 32767).astype(np.int16), step_ms=10)
def augment(a):
    global AUG, FAST
    from microwakeword.audio.augmentation import Augmentation
    from microwakeword.audio.audio_utils import generate_features_for_clip
    if AUG is None:
        import audiomentations; FAST = audiomentations.TimeStretch(min_rate=1.0, max_rate=1.7, leave_length_unchanged=False, p=0.7)
        AUG = Augmentation(augmentation_duration_s=3.0, impulse_paths=[str(H / "dl/rir")], background_paths=[str(H / BACK)], background_min_snr_db=-3 if BACK == "底噪" else 0, background_max_snr_db=25, min_gain_db=-30, max_gain_db=0, min_jitter_s=0.0, max_jitter_s=0.25,
                           augmentation_probabilities={"SevenBandParametricEQ": 0.4, "TanhDistortion": 0.1, "PitchShift": 0.3, "BandStopFilter": 0.1, "AddColorNoise": 0.3, "AddBackgroundNoise": 1.0, "Gain": 1.0, "GainTransition": 0.15, "RIR": 0.6})
    if a is None: return   # 只要把工具备好
    f, seed, call = a; random.seed(seed); np.random.seed(seed)
    x = sf.read(f, dtype="float32")[0]
    if len(x) > 7200: x = FAST(x, sample_rate=16000)
    if call and random.random() < 0.4:   # 前面刚有人说过话，或者刚喊过一声没应
        b = sf.read(random.choice(BEFORE), dtype="float32")[0][-24000:]; x = np.concatenate([b * random.uniform(0.3, 1), np.zeros(int(random.uniform(0.2, 1.3) * 16000), np.float32), x])
    x = AUG.augment_clip(dull(x)); return generate_features_for_clip(np.clip(x * 32767, -32768, 32767).astype(np.int16), step_ms=10)
def talkers(split):
    """旁边有人说话的背景声：一到三个人的朗读叠在一起，带屋里的回声，10 秒一段。教的和考的用不同的录音。"""
    from scipy.signal import fftconvolve
    fs = sorted((H / "dl" / "fleurs").rglob("*.wav")); random.Random(0).shuffle(fs); n = len(fs); fs, many, d = (fs[: n * 7 // 10], 240, H / "人声底") if split == "教" else (fs[n * 85 // 100:], 60, H / "人声底考")
    d.mkdir(exist_ok=True); r = random.Random(7); random.seed(7); rirs = sorted((H / "dl" / "rir").glob("*.wav"))
    for k in range(many):
        y = np.zeros(160000, np.float32)
        for _ in range(r.randint(1, 3)):
            x = sf.read(r.choice(fs), dtype="float32")[0]; h = sf.read(r.choice(rirs), dtype="float32")[0]; h = h[:, 0] if h.ndim > 1 else h
            x = np.resize(dull(fftconvolve(x, h[:16000])[: len(x)].astype(np.float32)), 160000); y += np.roll(x, r.randrange(160000)) / max(1e-6, x.std()) * r.uniform(0.3, 1)
        sf.write(d / f"{k:03d}.wav", np.clip(y / y.std() * 1500, -32767, 32767).astype(np.int16), 16000)
def mine():
    """它自己存下的真喊声（攒的/真）：一半教，一半考。分好就写死在 分班.json，免得以后又混了。"""
    book = H / "攒的" / "分班.json"
    if not book.exists():
        fs = sorted((p.stem for p in (H / "攒的" / "真").glob("*.pcm")), key=lambda s: ("hit" in s, s)); book.write_text(json.dumps({"教": fs[::2], "考": fs[1::2]}, ensure_ascii=False, indent=0))
    return json.loads(book.read_text())
def wrong():
    """电视、旁人说话把它叫醒的，和有点像的（攒的/乱应）：早的一半教，晚的一半考，分好写死在 分班.json。"""
    book = H / "攒的" / "分班.json"; b = mine()
    if "乱应教" not in b:
        fs = sorted(p.stem for p in (H / "攒的" / "乱应").glob("*.pcm")); b |= {"乱应教": fs[: len(fs) // 2], "乱应考": fs[len(fs) // 2:]}; book.write_text(json.dumps(b, ensure_ascii=False, indent=0))
    return b
def mistaken(a):
    """乱应的那两秒：结尾就是它认错的地方，随机少留一点尾巴，稍微变快变慢，不压高频（本来就是它自己麦克风录的）。"""
    global SLOW
    k, seed = a; random.seed(seed); np.random.seed(seed); augment(None)
    from microwakeword.audio.audio_utils import generate_features_for_clip
    if SLOW is None:
        import audiomentations; SLOW = audiomentations.TimeStretch(min_rate=0.85, max_rate=1.2, leave_length_unchanged=False, p=0.6)
    x = np.fromfile(H / "攒的" / "乱应" / f"{k}.pcm", dtype="<i2").astype(np.float32) / 32768
    if random.random() < 0.5: x = x[: len(x) - int(random.uniform(0, 0.5) * 16000)]
    x = AUG.augment_clip(SLOW(x, sample_rate=16000)); return generate_features_for_clip(np.clip(x * 32767, -32768, 32767).astype(np.int16), step_ms=10)
def rooms():
    """攒的里听不清的那些：不知道喊没喊，不当喊声也不当反例，只当屋里的真杂音垫在底下。一半教一半考，每五段接成 10 秒。"""
    fs = sorted((H / "攒的" / "不准").glob("*.pcm")); r = random.Random(3); out = []
    for half, many in ((fs[::2], 120), (fs[1::2], 40)):
        xs = [np.fromfile(f, dtype="<i2").astype(np.float32) for f in half]; out.append([np.concatenate([x / max(1, x.std()) * 1500 for x in r.sample(xs, 5)]) for _ in range(many)])
    return out
def word(x):
    """两秒里“小黑”从第几秒到第几秒：响的连成段，取最后一段够长的。"""
    e = np.array([np.sqrt((x[i:i + 480].astype(float) ** 2).mean()) for i in range(0, len(x) - 479, 480)]); on = np.flatnonzero(e > max(3 * np.percentile(e, 20), e.max() * 0.15)); parts = np.split(on, np.flatnonzero(np.diff(on) > 4) + 1)
    p = [p for p in parts if p[-1] - p[0] >= 6 and p[-1] < len(e) + 1][-1]; end = (p[-1] + 1) * 0.03; return max(p[0] * 0.03, end - 0.9), end
def saved(a):
    """攒的真喊声：同 real()，只是已经滤过低频了。"""
    global SLOW
    k, seed = a; random.seed(seed); np.random.seed(seed); augment(None)
    from microwakeword.audio.audio_utils import generate_features_for_clip
    if SLOW is None:
        import audiomentations; SLOW = audiomentations.TimeStretch(min_rate=0.85, max_rate=1.2, leave_length_unchanged=False, p=0.6)
    x = np.fromfile(H / "攒的" / "真" / f"{k}.pcm", dtype="<i2"); s, e = word(x); x = x.astype(np.float32) / 32768
    x = SLOW(x[max(0, int((s - (random.uniform(0.3, 1.2) if random.random() < 0.5 else 0.08)) * 16000)): int((e + random.uniform(0.05, 0.2)) * 16000)], sample_rate=16000)
    x = AUG.augment_clip(x); return generate_features_for_clip(np.clip(x * 32767, -32768, 32767).astype(np.int16), step_ms=10)
def save(kind, mode, gen, name="a_mmap"):
    from mmap_ninja.ragged import RaggedMmap
    d = H / "特征" / kind / mode; shutil.rmtree(d, ignore_errors=True); d.mkdir(parents=True); RaggedMmap.from_generator(out_dir=str(d / name), sample_generator=gen, batch_size=200, verbose=False)
def slide(gen, n):  # 往回错开几帧，像流式那样每个位置都见过
    for s in gen:
        for i in range(n): yield s[: len(s) - i] if i else s
def long(files, both=False):  # 长录音原样变特征
    from microwakeword.audio.audio_utils import generate_features_for_clip
    for f in files:
        x, sr = sf.read(f, dtype="int16")
        if sr == 16000 and len(x) > 32000:
            yield generate_features_for_clip(x, step_ms=10)
            if both: yield generate_features_for_clip((dull(x.astype(np.float32) / 32768) * 32767).astype(np.int16), step_ms=10)
if __name__ == "__main__":
    kind = sys.argv[1]; times = int(sys.argv[2]) if len(sys.argv) > 2 else 2; noise()
    if kind in ("喊", "混"):
        sets = pick(kind); print(kind, {k: len(v) for k, v in sets.items()}, flush=True)
        with ProcessPoolExecutor(4) as p:
            for mode, fs in sets.items():
                jobs = [(str(f), hash((f.name, i)) & 0x7FFFFFFF, kind == "喊") for i in range(times if mode == "training" else 1) for f in fs]; random.Random(0).shuffle(jobs)
                save(kind, mode, slide(p.map(augment, jobs, chunksize=16), 5 if mode != "testing" and kind == "喊" else 1))
    elif kind == "真":
        jobs = [(k, a, b, i * 1000 + int(a * 100)) for i in range(times) for k, v in TEACH.items() for a, b in v]; assert not {p.stem for p in (H / "考题").glob("*.wav")} & set(TEACH); random.Random(0).shuffle(jobs); print(kind, len(jobs), flush=True)
        with ProcessPoolExecutor(4) as p: save(kind, "training", slide(p.map(real, jobs, chunksize=8), 5))
    elif kind == "真二":
        jobs = [(k, i * 1000 + j) for i in range(times) for j, k in enumerate(mine()["教"])]; random.Random(0).shuffle(jobs); print(kind, len(jobs), flush=True)
        with ProcessPoolExecutor(3) as p: save(kind, "training", slide(p.map(saved, jobs, chunksize=8), 5))
    elif kind == "乱应":
        jobs = [(k, i * 1000 + j) for i in range(times) for j, k in enumerate(wrong()["乱应教"])]; random.Random(0).shuffle(jobs); print(kind, len(jobs), flush=True)
        with ProcessPoolExecutor(3) as p: save(kind, "training", slide(p.map(mistaken, jobs, chunksize=8), 3))
    elif kind in ("喊吵", "混吵"):   # 旁边有人说话时的喊声和别的话，抽一部分就够；要设 XH_BACK=人声底
        assert BACK == "人声底"; sets = pick(kind[0])
        with ProcessPoolExecutor(3) as p:
            for mode, most in (("training", 6000), ("validation", 300)):
                fs = random.Random(1).sample(sets[mode], min(most, len(sets[mode]))); print(kind, mode, len(fs), flush=True)
                save(kind, mode, slide(p.map(augment, [(str(f), hash((f.name, i, 9)) & 0x7FFFFFFF, kind[0] == "喊") for i in range(times if mode == "training" else 1) for f in fs], chunksize=16), 5 if kind[0] == "喊" else 1))
    elif kind == "人声底":
        talkers("教"); talkers("考")
        for k, x in enumerate(rooms()[0]): sf.write(H / kind / f"屋里-{k:03d}.wav", np.clip(x, -32767, 32767).astype(np.int16), 16000)
        fs = sorted((H / kind).glob("[0-9]*.wav")); save(kind, "training", long(fs[:-20])); save(kind, "validation", long(fs[-20:]))
    elif kind == "底噪":
        fs = sorted((H / "底噪").glob("*.wav")); save(kind, "training", long(fs[:-2])); save(kind, "validation", long(fs[-2:]))
    elif kind == "闲聊":
        fs = sorted((H / "dl" / "fleurs").rglob("*.wav")); random.Random(0).shuffle(fs); n = len(fs); print(kind, n)
        save(kind, "training", long(fs[: n * 7 // 10], True)); save(kind, "validation_ambient", long(fs[n * 7 // 10: n * 85 // 100])); save(kind, "testing_ambient", long(fs[n * 85 // 100:]))
    print("好了", kind)
