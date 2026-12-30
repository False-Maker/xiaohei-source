#!/usr/bin/env python3
"""把考卷（考题/ 里测试集里的真喊）灌进小黑，看它自己认出几声。考的时候喊它不应，三分钟左右。
用法：python3 真机考.py 新|旧 [门槛]      考完恢复成原来用的那个，云上的考卷也删掉
      python3 真机考.py 夜里              只灌最多两段，不碰耳朵的设置，一分钟，最后打印一行 JSON（brain/night.py 每晚叫它）
现场环境会影响结果，请按实际设备复测。"""
import array, hashlib, json, re, signal, subprocess, sys, tempfile, time
from pathlib import Path
H = Path(__file__).parent; sys.path.insert(0, str(H)); import 录我 as r
labels = json.loads((H / "labels.json").read_text())
WANT = labels["test"] | labels.get("extra", {})
def last():
    m = r.robot().get("mic"); return m[-1] if m else {"at": "", "wakes": "-1", "heard": ""}   # 没问到就是 -1，别当成 0 声
def play(name):
    """放一段，返回（醒了几次，这期间最响多少，最近一次几成）。它报到时顺手取指令，下载完才报下一次，报完就在放了。"""
    seen = {}; base = max(0, int(last()["wakes"]))
    def next_report(wait=60):
        old = last()["at"]; end = time.time() + wait
        while last()["at"] == old and time.time() < end: time.sleep(0.5)
    r.cmd("mic.inject", file=name); next_report(); next_report(); end = time.time() + 16
    while time.time() < end:
        for m in r.robot().get("mic") or []: seen[m["at"]] = m
        time.sleep(1.5)
    now = last(); fresh = sorted(seen)[-5:]
    if not fresh or int(now["wakes"]) < base: sys.exit("数到一半断了线，或者它重启过，这回不算")
    return int(now["wakes"]) - base, max(int(seen[a]["swing"]) for a in fresh), now["heard"]
def clean(names): r.ssh("cd /opt/xiaohei/data/audio && rm -f " + " ".join(names.values()))
NIGHT = tuple(WANT)[:2]
def main(new, bar, pick=tuple(WANT), touch=True):
    """touch：换耳朵、调门槛再考；夜里那回不碰，考的就是正用着的。返回（应了几声，真放出来几声）。"""
    r.say = lambda text: None; t0 = time.time(); right = total = 0; was = r.robot().get("health", {}).get("ear", "0-90-1-0-0").split("-")
    for g in (signal.SIGHUP, signal.SIGTERM): signal.signal(g, lambda *_: sys.exit(1))
    with tempfile.TemporaryDirectory() as d:
        names = {}; swing = {}
        for k in pick:
            x = array.array("i", (H / "录音" / f"{k}.raw").read_bytes()); m = sum(x) / len(x); b = array.array("h", (max(-32767, min(32767, int((v - m) / 4096))) for v in x)).tobytes()
            swing[k] = min(65534, max(b_) - min(b_)) if (b_ := array.array('h', b)) else 0; names[k] = hashlib.md5(b).hexdigest() + ".pcm"; (Path(d) / names[k]).write_bytes(b)
        try: subprocess.run(["scp", "-q", "-o", "ConnectTimeout=10", *map(str, Path(d).glob("*.pcm")), f"{r.HOST}:/opt/xiaohei/data/audio/"], check=True, timeout=60)
        except BaseException: clean(names); raise
    try:
        r.cmd("wake.bench", on=1)
        if touch and (new or was[0] == "1"): r.cmd("wake.ear", on=int(new), percent=bar)
        time.sleep(7)
        for k in pick:
            want = WANT[k]; total += len(want)
            for again in range(3):
                n, loud, heard = play(names[k])
                if loud >= swing[k] * 0.6: break
                print(f"     {k} 没放出来（响度 {loud}，该有 {swing[k]}），重放", flush=True)
            else:
                if not touch: total -= len(want); continue   # 三回都没放出来，不是没听见，不算
            right += min(n, len(want)); print(f"{time.time() - t0:4.0f} 秒 {k} 真喊 {len(want)} 声，醒 {n} 次，最近一次 {heard}，{r.robot().get('health', {}).get('ear', '')}", flush=True)
    finally:
        clean(names)
        if touch and (new or was[0] == "1"): r.cmd("wake.ear", on=int(was[0]), percent=int(was[1]))
        r.cmd("wake.bench", on=0)   # 没送到也不怕，大脑看它五分钟没在考了会自己关（brain.py 的 h_poll）
        print(f"{'新' if new else '旧'}耳朵认出 {right}/{total}，已恢复原样")
    return right, total
if __name__ == "__main__" and sys.argv[1] == "夜里":
    right, total = main(True, 0, NIGHT, touch=False) if r.robot().get("last_poll_seconds_ago") in range(30) else (0, 0)
    print(json.dumps({"right": right, "total": total}))
elif __name__ == "__main__": main(sys.argv[1] == "新", int(sys.argv[2]) if len(sys.argv) > 2 else 90)
