# -*- coding: utf-8 -*-
"""证书放哪：工程在 WSL 盘里就放 Windows 本地盘，别的照旧放 config。"""
import ast
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
FUNC = next(n for n in ast.parse((ROOT / "web_server.py").read_text(encoding="utf-8")).body if getattr(n, "name", "") == "install_persistent_ca_bundle")


class Where(unittest.TestCase):
    def go(self, base, local):
        """只拿这一个函数出来跑：整份 web_server 一导入就会往 config 里写东西。"""
        said, certifi = [], NS(where=lambda: self.src)
        env = {"os": os, "shutil": shutil, "certifi": certifi, "base_dir": lambda: base, "log": lambda **k: said.append(k["message"])}
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": local} if local else {}):
            if not local:
                os.environ.pop("LOCALAPPDATA", None)
            exec(compile(ast.Module([FUNC], []), "web_server.py", "exec"), env)
            ok = env["install_persistent_ca_bundle"]()
            return ok, os.environ.get("SSL_CERT_FILE"), certifi.where(), said

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        self.src = os.path.join(self.dir, "源.pem")
        Path(self.src).write_text("证书", encoding="utf-8")
        os.makedirs(os.path.join(self.dir, "工程", "config"))

    def test_本地盘的工程照旧放config(self):
        ok, env, where, _ = self.go(os.path.join(self.dir, "工程"), os.path.join(self.dir, "本地"))
        want = os.path.join(self.dir, "工程", "config", "cacert.pem")
        self.assertEqual((ok, env, where, Path(want).read_text(encoding="utf-8")), (True, want, want, "证书"))

    def test_WSL盘里的放本地盘(self):
        ok, env, where, _ = self.go(r"\\wsl.localhost\Ubuntu\没有这个目录", os.path.join(self.dir, "本地"))
        want = os.path.join(self.dir, "本地", "siver_wxbot", "cacert.pem")
        self.assertEqual((ok, env, where, Path(want).read_text(encoding="utf-8")), (True, want, want, "证书"))


if __name__ == "__main__":
    unittest.main()
