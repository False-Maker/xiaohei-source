#!/usr/bin/env python3
"""用小黑自己的麦克风录主角色喊名字。每段 10 秒（固件最多录 10 秒），录完取回 Mac，云上那份马上删。
用法：python3 录我.py [段数]    听到“叮”开始喊，听到“噗”就停。

小黑传录音时顾不上报到，网慢的时候一段要传五十多秒；超过 30 秒没报到，大脑就当它不在线，发指令回 409。
所以每一步都等它传完，指令被顶回来就过两秒再发。"""
import array, json, math, signal, subprocess, sys, time, urllib.error, urllib.request as u
import os
from pathlib import Path
HERE = Path(__file__).parent / "录音"; ROBOT = os.environ.get("XIAOHEI_DEVICE", ""); HOST = os.environ.get("XIAOHEI_SSH", ""); URL = "http://127.0.0.1:8010"
if not ROBOT or not HOST: sys.exit("请先设置 XIAOHEI_DEVICE 和 XIAOHEI_SSH")
RAW = "/opt/xiaohei/data/麦克风录音.raw"; SIZE = 640000
ARRIVED = f"for i in $(seq 100); do [ \"$(stat -c %s '{RAW}' 2>/dev/null)\" = {SIZE} ] && break; sleep 1; done"
op = u.build_opener(u.ProxyHandler({}))
WHERE = ["坐在平时的位子，正常喊", "站远两三步，正常喊", "背过身或侧着头喊", "平时的位子，懒洋洋小声喊"]
def say(text):
    try: print(text, flush=True)
    except OSError: pass   # 窗口已经关了，收尾照做
def cmd(name, wait=120, **args):
    """发一条指令。小黑正忙着传录音、或者大脑正好在重启，就等一会儿再发。"""
    end = time.time() + wait; told = False
    while True:
        try: return op.open(u.Request(URL + "/command", json.dumps({"name": name, "args": args}).encode(), {"Content-Type": "application/json"}), timeout=35).read()
        except OSError as ex:   # HTTPError、连不上、超时都算
            if getattr(ex, "code", 0) == 400 or time.time() > end: raise
        if not told: told = True; say("  小黑还没腾出手，等它一下……")
        time.sleep(2)
def robot():
    """它现在的样子；一时问不到就回空的。"""
    try: return json.load(op.open(URL + "/status", timeout=35))["devices"].get(ROBOT) or {}
    except (OSError, ValueError, KeyError): return {}
def ding(name):
    subprocess.Popen(["afplay", f"/System/Library/Sounds/{name}.aiff"])
def ssh(line, timeout=40):
    try: return subprocess.run(["ssh", "-o", "ConnectTimeout=10", "-o", "ControlMaster=auto", "-o", "ControlPath=/tmp/xh-%C", "-o", "ControlPersist=120", HOST, line], capture_output=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired: return b""
def shouts(raw):
    """数一段里有几声喊：滤掉低频杂音，比底噪响 3 倍、连着 0.3 秒以上才算（敲键盘只有 0.1 秒）。返回每声在第几秒。"""
    a = array.array("i", raw); w = 2 * math.pi * 120 / 16000; al = math.sin(w) / 1.414; c = math.cos(w); A = 1 + al
    b0, b1, a1, a2 = (1 + c) / 2 / A, -(1 + c) / A, -2 * c / A, (1 - al) / A
    m = sum(a) / len(a) / 4096; z1 = z2 = s = 0.0; e = []
    for i, v in enumerate(a):
        x = v / 4096 - m; y = b0 * x + z1; z1 = b1 * x - a1 * y + z2; z2 = b0 * x - a2 * y; s += y * y
        if i % 1600 == 1599: e.append(math.sqrt(s / 1600)); s = 0.0
    floor = sorted(e)[len(e) // 5]; out = []; run = 0
    for i, v in enumerate(e + [0]):
        if v > floor * 3: run += 1
        else:
            if run >= 3: out.append(round((i - run) / 10, 1))
            run = 0
    return out
def volume(level=None, muted=None):
    """不带参数是看现在的音量；Mac 静音时“叮”放不出来，录之前打开，录完调回去。"""
    if level is None:
        o = subprocess.run(["osascript", "-e", "set v to (get volume settings)", "-e", "return ((output volume of v) as text) & \",\" & ((output muted of v) as text)"], capture_output=True, text=True).stdout.strip().split(",")
        return (int(o[0]), o[1] == "true") if len(o) == 2 and o[0].isdigit() else (40, False)
    subprocess.run(["osascript", "-e", f"set volume output volume {level}", "-e", f"set volume output muted {str(muted).lower()}"])
def record(where, k, n):
    """录一段，返回声音；没录成返回空的。"""
    global coming
    ssh(f"rm -f '{RAW}'"); say(f"\n第 {k}/{n} 段，{where}。等“叮”……"); time.sleep(2)
    at = lambda: ((robot().get("mic") or [{}])[-1]).get("at")
    cmd("mic.record", seconds=10); coming = True; t = time.time(); before = at()
    while at() in (before, None):   # 它几秒来报到一次，报到时顺手取走指令，那一刻才开录
        if time.time() - t > 60: return b""
        time.sleep(0.3)
    ding("Glass"); say("  >>> 喊！五声“小黑”，每声隔一秒多")
    time.sleep(9); ding("Pop"); say("  停。歇会儿，它在往回传，网慢时要一分钟")
    raw = ssh(f"{ARRIVED}; cat '{RAW}'", 140); coming = len(raw) != SIZE
    return b"" if coming else raw
coming = False   # 有一段录了还没取回来
def main(n):
    global coming
    for g in (signal.SIGHUP, signal.SIGTERM): signal.signal(g, lambda *_: sys.exit(1))   # 直接关窗口也要走到最后收尾，不然小黑一直只听不应
    was = volume(); volume(max(was[0], 40), False); say("“叮”是这台 Mac 放的，不是小黑。现在放一声给你听。"); ding("Glass")
    HERE.mkdir(exist_ok=True); total = 0
    try:
        cmd("wake.bench", on=1); time.sleep(5)   # 只听不应，免得一喊它就聊起来
        for i in range(n):
            where = WHERE[i * len(WHERE) // n]
            for again in range(3):
                raw = record(where, i + 1, n); got = shouts(raw) if raw else []
                if got: break
                if again < 2: say("  没听到喊声，重来这一段" if raw else "  这段没录到，重来")
            if not raw: continue
            f = HERE / f"{time.strftime('%m%d-%H%M%S')}.raw"; f.write_bytes(raw); total += len(got); say(f"  收到，听到 {len(got)} 声，一共 {total} 声")
            time.sleep(5); wakes = (robot().get("mic") or [{}])[-1].get("wakes")   # 顺便记下老办法认出几声，以后好比
            with open(HERE / "记录.txt", "a", encoding="utf-8") as o: o.write(f"{f.stem}\t{where}\t听到 {len(got)}\t老办法累计认出 {wakes}\n")
    finally:
        for g in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT): signal.signal(g, signal.SIG_IGN)
        volume(*was); say("\n收尾，别关窗口……")
        try: cmd("wake.bench", on=0); say("小黑恢复正常了。")
        except OSError as ex: say(f"没能把小黑调回正常（{ex}），告诉 Mac小黑一声。")
        if coming: ssh(ARRIVED, 140)
        ssh(f"rm -f '{RAW}'"); say(f"云上的录音已删。这次一共 {total} 声。")
if __name__ == "__main__": main(int(sys.argv[1]) if len(sys.argv) > 1 else 8)
