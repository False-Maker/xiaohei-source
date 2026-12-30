"""Win小黑的小助手自己更新：连上大脑时报一声自己是哪版，大脑那儿有新的就取回来换上。

包要有主人 Mac 上那把私钥签的名才认（私钥不上云），所以就算云上的服务器被人拿走，也塞不进别的程序。
"""
import base64
import hashlib
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
log = logging.getLogger("update")


def bundle(folder):
    """大脑这头：部署时放在旁边的安装包和签名。没有就返回空。"""
    z, s = folder / "pc-bundle.zip", folder / "pc-bundle.sig"
    return (z.read_bytes(), s.read_bytes()) if z.exists() and s.exists() else (b"", b"")


def newer(folder, have):
    data, sig = bundle(folder)
    if not data or hashlib.sha256(data).hexdigest() == have:
        return None
    return {"zip": base64.b64encode(data).decode(), "sig": base64.b64encode(sig).decode()}


def target():
    """云上这次能发的包。没放包时，不能把 newer 返回空当作已经一致。"""
    data, sig = bundle(HERE)
    return hashlib.sha256(data).hexdigest() if data and sig else ""


def version(here=HERE):
    f = here / "version"
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def signed(data, sig, ca, tmp):
    (tmp / "包").write_bytes(data)
    (tmp / "签名").write_bytes(sig)
    key = subprocess.run(["openssl", "x509", "-in", str(ca), "-pubkey", "-noout"], capture_output=True, check=True, timeout=20).stdout
    (tmp / "公钥").write_bytes(key)
    r = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(tmp / "公钥"), "-signature", str(tmp / "签名"), str(tmp / "包")], capture_output=True, timeout=20)
    return r.returncode == 0


def apply(got, here=HERE):
    """换上了返回真，这时该退出让 run.sh 重新拉起来。换之前的留在 old/。"""
    data, sig = base64.b64decode(got["zip"]), base64.b64decode(got["sig"])
    new, old = here / "new", here / "old"
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(mode=0o700)
    try:
        if not signed(data, sig, here / "ca.crt", new):
            log.error("新程序的签名不对，没换")
            return False
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = {n: z.read(n) for n in z.namelist()}
        before, after = _built(here), json.loads(files["built.json"])
        previous = before.get("files", [])    # 老包只记了打包时间
        if (not isinstance(previous, list) or after.get("files", list(files)) != list(files)
                or any(not isinstance(n, str) or not n or n == "version" or n != Path(n).name or n.startswith(".") for n in (*previous, *files))
                or after["at"] < before["at"]):
            log.error("新程序的包不对，或者比现在的还旧，没换")
            return False
        for n in ("包", "签名", "公钥"):
            (new / n).unlink()
        for n, b in files.items():
            (new / n).write_bytes(b)
            (new / n).chmod(0o700 if n in ("run.sh", "install.sh", "xiaohei") else 0o600)
        r = subprocess.run([sys.executable, str(new / "pc.py"), "check"], capture_output=True, text=True, timeout=60)
        if r.returncode:
            log.error("新程序跑不起来，没换：%s", r.stderr[-300:])
            return False
        (new / "version").write_text(hashlib.sha256(data).hexdigest() + "\n", encoding="utf-8")
        # 版本号最后移出旧包、最后移进新包。只在 old 里有，说明上次没换完，重试别拿半包盖它。
        if (here / "version").exists() or not (old / "version").exists():
            shutil.rmtree(old, ignore_errors=True)
            old.mkdir(mode=0o700)
            # 下一次重连可能已经换了包，旧版有、这次没带的程序也要能恢复。
            for n in files.keys() | set(previous):
                if (here / n).exists():
                    shutil.copy2(here / n, old / n)
            if (here / "version").exists():
                os.replace(here / "version", old / "version")
            else:
                (old / "version").touch()
        for n in (*files, "version"):
            os.replace(new / n, here / n)
        log.info("换上新程序了，之前的在 old/")
        return True
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError) as ex:
        log.error("没更新成：%s %s", type(ex).__name__, ex)
        return False
    finally:
        shutil.rmtree(new, ignore_errors=True)


def _built(here):
    f = here / "built.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"at": 0}
