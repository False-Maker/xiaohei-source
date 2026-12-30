# -*- coding: utf-8 -*-
"""微信官方接口（ClawBot）接小黑：每位已配置成员独立扫码，各自私聊。不碰微信窗口，跟面板上的机器人各跑各的。

  clawbot 出码 名字 [--不传]     出一张码给这个人扫，图自动传到 Mac 的“下载”；--不传 就只放在这台电脑上
  clawbot 填 名字 数字           手机上要是显示一串数字，填到这儿
  clawbot 看                     在不在跑，每个人各是什么样
  clawbot 退 名字                这个人不接了，登录删掉；正等着扫的码也作废
  clawbot 开 / 停                开起来（电脑重启也会自己起） / 停下，不再自己起
"""
import json
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

os.umask(0o077)                          # 存下来的都只有本人能读
sys.dont_write_bytecode = True           # 别往微信机器人的目录里写缓存
HERE = Path(__file__).resolve().parent
BOT = HERE.parent / "WXBot-onekey" / "SiverWXbot_plus"
sys.path.append(str(BOT))                # 放最后：同名的用自己这边的
HOME = Path.home() / ".xiaohei-clawbot"
UNIT = "xiaohei-clawbot"


def names():
    """{怎么叫: 编号}，照 agent.json 的 people。"""
    import agent_core
    people = json.loads((BOT / "config/agent.json").read_text(encoding="utf-8"))["people"]
    return {agent_core.called(p.get("who")) or p["name"]: w for w, p in people.items()}


def who(said):
    """他说的是哪一个。大小写不分，“主角色”“DemoA”也认。"""
    import agent_core
    all_ = names()
    said = "甲号" if said.lower() in (*agent_core.ALSO, "甲号", agent_core.OWNER) else "乙号" if said in ("示例别称乙", "示例全名乙") else said
    if got := next((n for n in all_ if n.lower() == said.lower()), None):
        return got
    sys.exit(f"没有“{said}”这个人，只有：{'、'.join(all_)}")


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def alive(pid):
    try:
        return b"clawbot.py" in Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except (OSError, ValueError, TypeError):
        return False


def show(name, more=()):
    sheet = HOME / "出码" / f"{name}.json"
    if alive(read(sheet).get("pid")) and not read(sheet).get("done"):
        sys.exit(f"{name}的码正等着扫呢：{read(sheet).get('say')}")
    sheet.unlink(missing_ok=True)
    p = subprocess.Popen([sys.executable, str(HERE / "clawbot.py"), "_出码", name, *more], cwd="/", start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(300):                 # 等到图出来、传完
        now = read(sheet)
        if now.get("done") or now.get("png") and now.get("mac") != "正在传":
            break
        if p.poll() is not None and not now:
            sys.exit("没出成，看 " + str(HOME / "log.txt"))
        time.sleep(0.5)
    if now.get("done") or not now:
        sys.exit(now.get("say") or "两分多钟还没出来，看 clawbot 看")
    print(f"给{name}的码：{now['png']}\n传到 Mac：{now['mac']}\n只给{name}本人扫：谁扫了，谁在小黑这儿就是{name}。\n"
          f"过期了会自己换新的再传，一共等九分钟。扫没扫上：clawbot 看\n手机上要是显示一串数字：clawbot 填 {name} 数字")


def service(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def look():
    on = service("is-active", UNIT).stdout.strip() == "active"
    now, clock = read(HOME / "状态/现在.json"), lambda t: f"{datetime.fromtimestamp(t):%m-%d %H:%M}"
    print("在跑" if on else "没在跑", "" if service("is-enabled", UNIT).stdout.strip() == "enabled" else "（电脑重启后不会自己起）", sep="")
    for name in names():
        login, c, sheet = read(HOME / "登录" / f"{name}.json"), (now.get("chats") or {}).get(name) or {}, read(HOME / "出码" / f"{name}.json")
        line = f"{clock(datetime.fromisoformat(login['at']).timestamp())} 绑的，{c.get('state') if on else '停着'}" if login else "没绑"
        if login and on:
            line += "" if c.get("talked") else "，TA 还没说过话，我主动找不了 TA"
            line += f"，有 {c['wait']} 份话没送到，等 TA 下回开口补" if c.get("wait") else ""
        if sheet and not sheet.get("done") and alive(sheet.get("pid")):
            line += f"；出码：{sheet['say']}" + (f"（{sheet['png']}）" if sheet.get("png") else "")
        elif sheet and not sheet.get("ok"):
            line += f"；上回出码：{sheet.get('say')}"
        print(f"  {name}：{line}")


def quit_(name):
    file, sheet = HOME / "登录" / f"{name}.json", read(HOME / "出码" / f"{name}.json")
    if not sheet.get("done", True) and alive(sheet.get("pid")):
        os.kill(sheet["pid"], signal.SIGTERM)
        print(f"{name}那张等着扫的码作废了")
    if not file.exists():
        sys.exit(f"{name}没绑")
    file.unlink()
    print(f"{name}退了，登录删了。聊过的还在 {HOME}/状态/{name}.json。TA 微信里那个机器人要 TA 自己删。")


def logs():
    HOME.mkdir(mode=0o700, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(HOME / "log.txt", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%m-%d %H:%M:%S"))
    log = logging.getLogger("clawbot")
    log.setLevel(logging.INFO)
    log.addHandler(h)
    return log


def run():
    import fcntl
    log = logs()
    from hub import Hub
    from ilink import Net
    lock = open(HOME / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("已经有一个在跑了")
    hub = Hub(HOME, Net())
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: hub.stop.set())
    hub.start()
    log.info("起来了")
    while not hub.stop.wait(1):
        if dead := [t.name for t in hub.threads if not t.is_alive()]:      # 哪条线程意外没了，整个退掉，让系统重新拉起来
            log.error("“%s”停了，重新起", "、".join(dead))
            hub.close(20)
            os._exit(1)
    hub.close()
    log.info("停了")


def main(args):
    do, rest = (args[0] if args else ""), args[1:]
    if do == "跑":
        run()
    elif do == "_出码":
        logs()
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))      # 半路叫停也把码的图删掉
        from ilink import Net
        from scan import Scan, to_mac
        sys.exit(not Scan(HOME, Net(), rest[0], None if "--不传" in rest else to_mac).run())
    elif do == "出码" and rest:
        show(who(rest[0]), rest[1:])
    elif do == "填" and len(rest) == 2:
        name = who(rest[0])
        file = HOME / "出码" / f"{name}.数字"
        if read(HOME / "出码" / f"{name}.json").get("done", True):
            sys.exit(f"{name}这会儿没在扫码")
        file.write_text(rest[1].strip(), encoding="utf-8")
        print("填上了，过几秒 clawbot 看")
    elif do == "看":
        look()
    elif do == "退" and rest:
        quit_(who(rest[0]))
    elif do in ("开", "停"):
        r = service(*(("enable", "--now") if do == "开" else ("disable", "--now")), UNIT)
        print(r.stderr.strip() if r.returncode else "开起来了" if do == "开" else "停了，电脑重启也不会自己起")
        sys.exit(r.returncode)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
