"""用云上那个版本的 Python 把程序过一遍语法。电脑上的 Python 新，有的写法这儿认、云上不认。
  python3 -I 查语法.py 目录 amd64    部署.sh 传程序之前叫它，不过就不传
"""
import subprocess
import sys

LOOK = """
import glob, sys
bad = 0
for f in sorted(glob.glob("/b/*.py")):
    try:
        compile(open(f, encoding="utf-8").read(), f, "exec")
    except SyntaxError as ex:
        bad = 1
        print("云上的 Python %s 不认：%s 第 %s 行，%s" % (sys.version.split()[0], f[3:], ex.lineno, ex.msg))
sys.exit(bad)
"""

if __name__ == "__main__":
    sys.exit(subprocess.run(["docker", "run", "--rm", "--platform", f"linux/{sys.argv[2]}", "--entrypoint", "/venv/bin/python", "-v", f"{sys.argv[1]}:/b:ro", f"xiaohei-brain:{sys.argv[2]}", "-c", LOOK]).returncode)
