#!/usr/bin/env python3
"""把某次训练的权重转成板子用的格式。用法：.venv/bin/python 转.py 名字 [last|best]  →  模型/名字-last.tflite"""
import os, shutil, subprocess, sys
from pathlib import Path
H = Path(__file__).parent; name, which = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "last")
subprocess.run([sys.executable, "-m", "microwakeword.model_train_eval", "--training_config", str(H / "模型" / f"{name}.yaml"), "--train", "0", "--test_tf_nonstreaming", "0", "--test_tflite_nonstreaming", "0", "--test_tflite_nonstreaming_quantized", "0",
    "--test_tflite_streaming", "0", "--test_tflite_streaming_quantized", "1", "--use_weights", f"{which}_weights", "mixednet", "--pointwise_filters", "64,64,64,64", "--repeat_in_block", "1,1,1,1", "--mixconv_kernel_sizes", "[5],[7,11],[9,15],[23]",
    "--residual_connection", "0,0,0,0", "--first_conv_filters", "32", "--first_conv_kernel_size", "5", "--stride", "3"], cwd=H, env=dict(os.environ, TF_CPP_MIN_LOG_LEVEL="2"), stdout=subprocess.DEVNULL, stderr=open(H / "模型" / "转.log", "w"), check=True)
shutil.copy(H / "模型" / name / "tflite_stream_state_internal_quant/stream_state_internal_quant.tflite", H / "模型" / f"{name}-{which}.tflite"); print("好了", f"{name}-{which}.tflite")
