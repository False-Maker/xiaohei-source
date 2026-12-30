"""在语音服务的镜像里跑：听一遍合成的声音，写下听成了什么。由 听写验.sh 调用。"""
import glob, json, os, re, sys, time
import numpy as np, soundfile as sf
from funasr import AutoModel
m = AutoModel(model="/opt/xiaozhi-esp32-server/models/SenseVoiceSmall", disable_update=True, disable_pbar=True, disable_log=True)
top = int(sys.argv[1]); only = sys.argv[2:]; book = "/r/听写.json"; done = json.load(open(book)) if os.path.exists(book) else {}; end = time.time() + 3000
GOOD = re.compile("[小晓肖笑][黑嘿]")
for d in sorted(glob.glob("/r/*/*/")):
    key = d[3:-1]
    if only and not any(o in key for o in only): continue
    fs = sorted(glob.glob(d + "*.wav")); fs = [f for f in (fs if not top or len(fs) <= top else fs[:: max(1, len(fs) // top)][:top])]
    todo = [f for f in fs if f[3:] not in done]
    for i in range(0, len(todo), 32):
        b = todo[i:i + 32]; r = m.generate(input=[np.pad(sf.read(f, dtype="float32")[0], 6400) for f in b], cache={}, language="zh", use_itn=False, batch_size=32)
        for f, o in zip(b, r): done[f[3:]] = re.sub(r"<\|.*?\|>", "", o["text"]).strip()
        json.dump(done, open(book, "w"), ensure_ascii=False)
        if time.time() > end: break
    hit = [f for f in fs if GOOD.search(done.get(f[3:], ""))]
    miss = [done.get(f[3:], "?") for f in fs if f not in hit]
    print("RESULT", key, f"听成小黑 {len(hit)}/{len(fs)}", "" if key.startswith("混") else "其余：" + " ".join(miss[:14]), flush=True)
