#!/usr/bin/env python3
"""训练。用法：.venv/bin/python 练.py 名字 [步数] [接着哪版] [乱应的分量]     结果在 模型/名字/，同名再跑会从头来
接着哪版：不从零练，拿那一版小步子再练几千步，只补一课，别的本事丢得少"""
import os, shutil, subprocess, sys
from pathlib import Path
import yaml
H = Path(__file__).parent; name = sys.argv[1]; steps = int(sys.argv[2]) if len(sys.argv) > 2 else 6000; out = H / "模型" / name; old = sys.argv[3] if len(sys.argv) > 3 else ""; wrong = float(sys.argv[4]) if len(sys.argv) > 4 else 5
shutil.rmtree(out, ignore_errors=True); out.parent.mkdir(exist_ok=True)
def feat(d, sampling, truth=False, cut="random", penalty=1.0):
    p = H / d
    return [dict(features_dir=str(p), sampling_weight=sampling, penalty_weight=penalty, truth=truth, truncation_strategy=cut, type="mmap")] if p.exists() else []
cfg = dict(window_step_ms=10, train_dir=str(out), batch_size=128, clip_duration_ms=1320, eval_step_interval=500,
           training_steps=[steps * 2 // 3, steps // 3], learning_rates=[0.001, 0.0002], positive_class_weight=[1, 1], negative_class_weight=[12, 20],
           time_mask_max_size=[5, 0], time_mask_count=[1, 0], freq_mask_max_size=[4, 0], freq_mask_count=[1, 0],
           target_minimization=2.0, minimization_metric="ambient_false_positives_per_hour", maximization_metric="average_viable_recall",
           features=feat("特征/喊", 3, True, "truncate_start") + feat("特征/真", 2, True, "truncate_start") + feat("特征/真二", 2, True, "truncate_start") + feat("特征/喊吵", 2, True, "truncate_start") + feat("特征/混吵", 3, cut="truncate_start") + feat("特征/乱应", wrong, cut="truncate_start") + feat("特征/人声底", 4) + feat("特征/混", 8, cut="truncate_start") + feat("特征/闲聊", 6) + feat("特征/底噪", 5)
           + feat("neg/speech", 6) + feat("neg/dinner_party", 14) + feat("neg/no_speech", 3) + feat("neg/dinner_party_eval", 0, cut="split"))
if old:
    assert old != name; shutil.copytree(H / "模型" / old / "restore", out / "restore")
    cfg |= dict(training_steps=[steps // 2, steps - steps // 2], learning_rates=[0.0001, 0.00003], negative_class_weight=[20, 20], time_mask_max_size=[0, 0], time_mask_count=[0, 0], freq_mask_max_size=[0, 0], freq_mask_count=[0, 0])
f = out.parent / f"{name}.yaml"; yaml.safe_dump(cfg, open(f, "w"), allow_unicode=True)
print("用的数据：", [Path(x["features_dir"]).name for x in cfg["features"]], flush=True)
env = dict(os.environ, TF_CPP_MIN_LOG_LEVEL="2", TF_NUM_INTRAOP_THREADS="5", TF_NUM_INTEROP_THREADS="1", OMP_NUM_THREADS="5")
sys.exit(subprocess.run(["nice", "-n", "10", sys.executable, "-m", "microwakeword.model_train_eval", "--training_config", str(f), "--train", "1", "--restore_checkpoint", str(int(bool(old))), "--test_tf_nonstreaming", "0", "--test_tflite_nonstreaming", "0",
    "--test_tflite_nonstreaming_quantized", "0", "--test_tflite_streaming", "0", "--test_tflite_streaming_quantized", "1", "--use_weights", "best_weights", "mixednet", "--pointwise_filters", "64,64,64,64", "--repeat_in_block", "1,1,1,1",
    "--mixconv_kernel_sizes", "[5],[7,11],[9,15],[23]", "--residual_connection", "0,0,0,0", "--first_conv_filters", "32", "--first_conv_kernel_size", "5", "--stride", "3"], env=env, cwd=H).returncode)
