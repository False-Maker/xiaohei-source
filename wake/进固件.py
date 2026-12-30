#!/usr/bin/env python3
"""把练好的模型写成固件里的 ear_model.h。用法：python3 进固件.py 模型/五版-best.tflite"""
import hashlib, sys; from pathlib import Path
f = Path(sys.argv[1]); b = f.read_bytes(); out = Path(__file__).parent.parent / "firmware/xiaohei-bot/ear_model.h"
rows = "\n".join("    " + " ".join(f"0x{v:02x}," for v in b[i:i + 20]) for i in range(0, len(b), 20))
out.write_text(f"#pragma once\n\n// 由 wake/进固件.py 从 {f.name} 生成，md5 {hashlib.md5(b).hexdigest()}，别手改\nalignas(16) inline constexpr unsigned char kEarModel[] = {{\n{rows}\n}};\n", encoding="utf-8")
print(out.name, len(b), "字节")
