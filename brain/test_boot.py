"""Windows 开了机还没人登录时，小助手先顶着；有人登录了，手上没活就让位给登录后起来的那个。
  .venv/bin/python test_boot.py        Mac 上没有 flock，run.sh 那半只在 Linux 上考（WSL，或者 docker run --rm -v "$PWD/..":/x -w /x/brain python:3.12-slim python test_boot.py sh）
"""
import asyncio
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RUN = Path(__file__).resolve().parent.parent / "pc/run.sh"
RUN = RUN if RUN.exists() else Path(__file__).resolve().parent / "run.sh"   # 装好的那份跟程序放在一起


def install(t):
    """在临时家目录里跑安装和导入检查。自启、联网、口令都用假的。"""
    pack = RUN.parents[1] / "cloud/打包.py"
    source, to = t / "解开的包", t / "xiaohei"
    source.mkdir(parents=True)
    stub = "#!/bin/sh\nexit 0\n"
    for f in runpy.run_path(str(pack))["FILES"]:
        if f.suffix == ".py" or f.name == "install.sh":
            shutil.copyfile(f, source / f.name)
        else:
            (source / f.name).write_text("{}" if f.name == "others.json" else stub)
    (source / "setup.json").write_text('{"port":0}')
    (source / "built.json").write_text('{"at":1}')
    (source / "version").write_text("测试版")
    (to / "data").mkdir(parents=True)
    (to / "data/微信钥匙.txt").write_text("模拟")
    bin_ = to / "venv/bin"
    bin_.mkdir(parents=True)
    for f in (bin_ / "python", bin_ / "setsid"):
        f.write_text(stub)
        f.chmod(0o755)
    env = {"HOME": str(t), "PATH": f"{bin_}:{Path(sys.executable).parent}:{os.environ['PATH']}"}
    subprocess.run(["bash", str(source / "install.sh")], cwd=t, env=env, capture_output=True, check=True, timeout=15)
    subprocess.run([sys.executable, str(to / "pc.py"), "check"], cwd=to, env=env, check=True, timeout=15)
    for f in source.iterdir():
        assert (to / f.name).read_bytes() == f.read_bytes(), f.name
    print("异目录安装包文件齐全，助手导入通过")


async def way(t):
    """手上有活就等，干完了才让。"""
    import pc
    p = pc.PC({"brain_url": "ws://127.0.0.1:9/helper", "word": "x", "port": 0, "projects": {}}, t / "data", t / "对话", dict); (t / "data").mkdir(exist_ok=True)
    naps, real = [], asyncio.sleep
    async def nap(s): naps.append(s); await real(0)
    asyncio.sleep, job = nap, asyncio.create_task(p.give_way())
    try:
        for _ in range(5): await real(0)
        assert naps and not p.stop.is_set(), "没人登录就让了"
        (t / "data/让位").touch(); p.worker.running["a"] = None
        for _ in range(5): await real(0)
        assert not p.stop.is_set(), "手上有活也让了"
        p.worker.running.clear(); await asyncio.wait_for(job, 2); assert p.stop.is_set()
    finally:
        asyncio.sleep = real; job.cancel()
    print("有活先干完再让位测试通过")


def script(t):
    """让位时只记下交给计划任务的参数，不能叫起 Windows 上真正的助手。"""
    home = t / "xiaohei"; (home / "venv/bin").mkdir(parents=True); fake = home / "venv/bin/python"
    task = home / "接手"
    task.write_text('#!/bin/bash\necho "$*" >> data/接手记录\n')
    task.chmod(0o755)
    script_text = RUN.read_text().replace("/mnt/c/Windows/System32/schtasks.exe", "./接手")
    if "schtasks" in script_text.lower() or "./接手" not in script_text:
        raise RuntimeError("没隔开 Windows 计划任务，停止测试")
    (home / "run.sh").write_text(script_text)
    fake.write_text('#!/bin/bash\necho "起来了 $PPID" >> data/起过.txt\ntrap "exit 0" TERM\nwhile [ ! -f data/让位 ]; do sleep .05; done\n'); fake.chmod(0o755)
    data, ups = home / "data", lambda: (home / "data/起过.txt").read_text().splitlines() if (home / "data/起过.txt").exists() else []
    def start(*a): return subprocess.Popen(["bash", str(home / "run.sh"), *a], env=os.environ | {"https_proxy": "http://x:1"})
    def until(ok, sec=5):
        end = time.time() + sec
        while not ok():
            assert time.time() < end, ("等太久", ups(), sorted(os.listdir(data)))
            time.sleep(.02)
    boot = start("boot"); until(lambda: len(ups()) == 1); assert (data / "没登录").exists() and (data / "boot.txt").exists() and "还没人登录，先顶着，代理 http://x:1" in (data / "log.txt").read_text()
    assert start("boot").wait(5) == 0 and not (data / "让位").exists() and boot.poll() is None, "计划任务隔几分钟又来一回，不算有人登录"
    assert start().wait(5) == 0; until(lambda: boot.poll() is not None); assert boot.returncode == 0 and not (data / "让位").exists() and not (data / "没登录").exists()   # 登录后的来了：让开，不自己再起
    assert (data / "接手记录").read_text().splitlines() == ["/Run /TN xiaohei"]
    mine = start(); until(lambda: len(ups()) == 2); assert not (data / "没登录").exists()
    for a in ((), ("boot",)): assert start(*a).wait(5) == 0
    time.sleep(.3); assert mine.poll() is None and not (data / "让位").exists() and len(ups()) == 2, "登录后起来的那个，谁来都不让"
    assert subprocess.run(["bash", str(home / "run.sh"), "stop"], capture_output=True, text=True).stdout == "停了\n" and mine.wait(5) == 0
    (data / "没登录").touch(); (data / "让位").touch(); last = start(); until(lambda: len(ups()) == 3); assert not (data / "让位").exists() and not (data / "没登录").exists(); last.terminate(); last.wait(5)   # 上回断电留下的记号不作数
    print("没登录时顶着、登录了就换测试通过")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        if sys.argv[1:] != ["sh"]:
            if (RUN.parents[1] / "cloud/打包.py").exists():
                install(Path(d).resolve() / "测试安装")
            else:
                print("缺打包脚本，没考异目录安装")
            asyncio.run(way(Path(d).resolve()))
        else:
            print("sh 模式只考启动脚本，没考异目录安装和进程让位")
        if shutil.which("flock"):
            script(Path(d).resolve())
        else:
            print("这台没有 flock，run.sh 那半没考")
