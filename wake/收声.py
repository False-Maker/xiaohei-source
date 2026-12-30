#!/usr/bin/env python3
"""把小黑自己存下的喊声从云上取回来，听写一遍，分好类。不训练。
用法：python3 收声.py          取回、听写、分类，报一句现在攒了多少
      python3 收声.py 看       只看攒了多少
      python3 收声.py 每天     同第一种，“真”又多了 30 段就在 Mac 上弹一条通知
分到 攒的/ 下面三个目录：
  真/    听写确认是“小黑”的，以后拿来教
  乱应/  叫醒了它、听写是别的话、后头也没人跟它说话的，以后当反例
  不准/  拿不准的，不教。小声喊的常被听成“小飞”“小孩”“可以”；电视响着时喊的，听写出来是电视台词。当反例会把它教歪
         请逐条复核标注和识别内容。
录音里可能有家里别人的声音：只放云上和这台 Mac，练完就删。"""
import json, re, subprocess, sys, time
import os
from pathlib import Path
H = Path(__file__).parent; BOX = H / "攒的"; HOST = os.environ.get("XIAOHEI_SSH", ""); FAR = "/opt/xiaohei/data/喊声"
NAME = re.compile(r"\d{4}-\d{6}-(hit|near|missed)-\d{1,3}\.pcm"); GOOD = re.compile("[小晓肖笑][黑嘿]")
LIKE = re.compile("[小晓肖笑]")   # 小声喊的“小黑”常被听成“小飞”“小孩”“可以”，沾边的、只有一两个字的都不敢当反例
def ssh(line, **k): return subprocess.run(["ssh", "-o", "ConnectTimeout=10", HOST, line], capture_output=True, timeout=300, **k)
def fetch():
    if not HOST: sys.exit("请先设置 XIAOHEI_SSH")
    """取回来，核对过大小才删云上的。"""
    new = BOX / "新"; new.mkdir(parents=True, exist_ok=True); r = ssh(f"cd '{FAR}' 2>/dev/null && stat -c '%s %n' *.pcm 2>/dev/null"); far = {}
    if r.returncode == 255: sys.exit("连不上云上那台")
    for line in r.stdout.decode().splitlines():
        size, name = line.split(" ", 1)
        if NAME.fullmatch(name): far[name] = int(size)
    if not far: return 0
    names = " ".join(sorted(far)); got = subprocess.run(["tar", "xf", "-", "-C", str(new)], input=ssh(f"cd '{FAR}' && tar cf - {names}").stdout, capture_output=True)
    same = [n for n, size in far.items() if (new / n).exists() and (new / n).stat().st_size == size]
    if same: ssh(f"cd '{FAR}' && rm -f {' '.join(same)}")
    return len(same)
def after():
    """每次叫醒它是什么时候、后头听见了什么：[(时刻, 听见的)]。文件名上的时刻是聊完才传上来的，叫醒在它前头。"""
    out = []; r = ssh("cd /opt/xiaohei/cloud && docker compose logs --since 96h speech 2>&1 | grep -E '\"state\":\"detect\"|豆包听写'")
    for line in r.stdout.decode(errors="replace").splitlines():
        m = re.search(r"\d\d(\d{4}) (\d\d):(\d\d):(\d\d)", line)
        if not m: continue
        if "detect" in line: out.append((f"{m[1]}-{m[2]}{m[3]}{m[4]}", []))
        elif out and "：" in line: out[-1][1].append(line.split("：", 1)[1].strip())
    return [(at, " ".join(x for x in xs if x)) for at, xs in out]
def sort():
    """听写，再看叫醒以后有没有人跟它说话，分开。"""
    import array, wave
    todo = sorted((BOX / "新").glob("*.pcm")); clips = H / "声音" / "攒的" / "新"
    if not todo: return
    clips.mkdir(parents=True, exist_ok=True)
    for f in todo:
        x = array.array("h", f.read_bytes()); top = max(1, max(abs(v) for v in x)); g = min(20, 12000 / top)   # 小声的放大了再听写
        with wave.open(str(clips / f"{f.stem}.wav"), "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(array.array("h", (int(v * g) for v in x)).tobytes())
    subprocess.run([str(H / "听写验.sh"), "0", "攒的/新"], check=True, stdout=subprocess.DEVNULL); book = H / "声音" / "听写.json"; heard = json.loads(book.read_text()); woke = after(); sec = lambda k: time.mktime(time.strptime("2026" + k[:11], "%Y%m%d-%H%M%S"))
    for f in todo:
        key = f"攒的/新/{f.stem}.wav"; t = heard.pop(key, None)
        if t is None: continue
        words = re.sub(r"\W", "", t); kind = f.stem.split("-")[2]
        then = next((x for at, x in reversed(woke) if at <= f.stem[:11]), None) if kind == "hit" else "又喊了一声" if any(0 <= sec(at) - sec(f.stem) < 20 for at, _ in woke) else ""
        to = "真" if GOOD.search(t) else "乱应" if kind != "missed" and then == "" and len(words) >= 4 and not LIKE.search(words) else "不准"
        (BOX / to).mkdir(exist_ok=True); f.rename(BOX / to / f.name); (clips / f"{f.stem}.wav").unlink()
        with open(BOX / "记录.txt", "a", encoding="utf-8") as o: o.write(f"{f.stem}\t{to}\t{t}\t{(then or '')[:60]}\n")
    book.write_text(json.dumps(heard, ensure_ascii=False))
if __name__ == "__main__":
    if sys.argv[1:] != ["看"]: print(time.strftime("%m-%d %H:%M"), "取回", fetch(), "段"); sort()
    print("攒着的：" + "，".join(f"{k} {len(list((BOX / k).glob('*.pcm')))} 段" for k in ("真", "乱应", "不准")))
    if sys.argv[1:] == ["每天"]:
        n = len(list((BOX / "真").glob("*.pcm"))); told = BOX / "上次提醒.txt"; last = int(told.read_text()) if told.exists() else 0
        if n < last: last = 0   # 练过、清掉了，重新数
        if n - last >= 30:
            subprocess.run(["osascript", "-e", f'display notification "又攒了 {n} 声“小黑”，跟 Mac小黑说一声“练”，练完给你看分数" with title "小黑的耳朵"']); told.write_text(str(n))
