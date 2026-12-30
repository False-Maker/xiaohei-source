"""把Win小黑的小助手打成一包并签名。部署.sh 和 Win安装包.sh 都用它。
  python3 -I 打包.py 目录          在目录里放 pc-bundle.zip 和 pc-bundle.sig
签名用的 certs/ca.key 只在这台 Mac 上，Win小黑只认它签的。
"""
import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = [*(ROOT / "brain" / f"{n}.py" for n in ("pc", "side", "wire", "link", "cli", "workspace", "agents", "store", "lookup", "parcel", "mirror", "worker", "pen", "codex_home", "codex_bridge", "codex_relay", "guard", "ownership", "deletion", "delete_hook", "update", "names", "enroll", "hooks", "again", "notices", "think", "live", "photos", "listen")),
         ROOT / "brain/others.json", ROOT / "xiaohei", *(ROOT / "pc" / n for n in ("run.sh", "install.sh", "boot.ps1", "README.md", "INSTALL.md")), ROOT / "cloud/certs/ca.crt"]


def add(z, name, data):
    """时间写死，内容没变打出来就一模一样，Win小黑不会白更新。"""
    i = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
    i.compress_type = zipfile.ZIP_DEFLATED
    i.external_attr = (0o755 if name in ("run.sh", "install.sh", "xiaohei") else 0o644) << 16
    z.writestr(i, data)


def main(to):
    out = Path(to) / "pc-bundle.zip"
    with zipfile.ZipFile(out, "w") as z:
        for f in FILES:
            add(z, f.name, f.read_bytes())
        add(z, "built.json", json.dumps({"at": int(max(f.stat().st_mtime for f in FILES)), "files": z.namelist() + ["built.json"]}))
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(ROOT / "cloud/certs/ca.key"), "-out", str(out.with_suffix(".sig")), str(out)], check=True)


if __name__ == "__main__":
    main(sys.argv[1])
