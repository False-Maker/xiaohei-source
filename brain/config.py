"""读设置：config.json 是平时用的；XIAOHEI_CONFIG 指着另一个文件时，把它盖在上面，云上那台和测试时用。"""
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load():
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    over = os.environ.get("XIAOHEI_CONFIG")
    return cfg | (json.loads(Path(over).read_text(encoding="utf-8")) if over else {})
