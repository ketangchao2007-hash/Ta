"""Ta 语音模型训练脚本：调用 GPT-SoVITS 的完整训练流程。

用法示例：
    python voice_train.py --gpt-dir D:\\path\\to\\GPT-SoVITS \\
        --python D:\\path\\to\\GPT-SoVITS\\.venv\\Scripts\\python.exe \\
        --name myvoice --list D:\\data\\my.list --wav-dir D:\\data\\wav \\
        --epochs-sovits 8 --epochs-gpt 10 --batch-size 1
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def log(message):
    print(message, flush=True)


def run(cmd, cwd, env):
    log("[RUN] " + " ".join(str(item) for item in cmd))
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for line in proc.stdout:
        print(line, end="", flush=True)
    code = proc.wait()
    if code != 0:
        raise RuntimeError(f"命令失败（退出码 {code}）")


def merge_text_parts(opt_dir):
    parts = sorted(opt_dir.glob("2-name2text-*.txt"))
    lines = []
    for part in parts:
        lines.extend(part.read_text(encoding="utf-8").strip("\n").split("\n"))
        part.unlink()
    (opt_dir / "2-name2text.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def merge_semantic_parts(opt_dir):
    parts = sorted(opt_dir.glob("6-name2semantic-*.tsv"))
    out = ["item_name\tsemantic_audio"]
    for part in parts:
        text = part.read_text(encoding="utf-8").strip("\n")
        if text:
            out.append(text)
        part.unlink()
    (opt_dir / "6-name2semantic.tsv").write_text("\n".join(out) + "\n", encoding="utf-8")


def make_s2_config(gpt_dir, opt_dir, name, epochs, batch_size, fp16=True, grad_ckpt=False):
    with open(gpt_dir / "GPT_SoVITS/configs/s2v2ProPlus.json", "r", encoding="utf-8") as f:
        data = json.load(f)
    data["train"]["batch_size"] = batch_size
    data["train"]["epochs"] = epochs
    data["train"]["fp16_run"] = bool(fp16)
    data["train"]["grad_ckpt"] = bool(grad_ckpt)
    data["train"]["save_every_epoch"] = epochs
    data["train"]["if_save_latest"] = True
    data["train"]["if_save_every_weights"] = True
    data["train"]["pretrained_s2G"] = "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth"
    data["train"]["pretrained_s2D"] = "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth"
    data["train"]["gpu_numbers"] = "0"
    data["model"]["version"] = "v2ProPlus"
    data["data"]["exp_dir"] = f"logs/{name}"
    data["s2_ckpt_dir"] = f"logs/{name}"
    data["save_weight_dir"] = "SoVITS_weights_v2ProPlus"
    data["name"] = name
    data["version"] = "v2ProPlus"
    path = opt_dir / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def make_s1_config(gpt_dir, opt_dir, name, epochs, batch_size, fp16=True):
    with open(gpt_dir / "GPT_SoVITS/configs/s1longer-v2.yaml", "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    data["train"]["batch_size"] = batch_size
    data["train"]["epochs"] = epochs
    data["train"]["precision"] = "16-mixed" if fp16 else "32"
    data["train"]["save_every_n_epoch"] = epochs
    data["train"]["if_save_latest"] = True
    data["train"]["if_save_every_weights"] = True
    data["train"]["if_dpo"] = False
    data["train"]["half_weights_save_dir"] = "GPT_weights_v2ProPlus"
    data["train"]["exp_name"] = name
    data["pretrained_s1"] = "GPT_SoVITS/pretrained_models/s1v3.ckpt"
    data["train_semantic_path"] = f"logs/{name}/6-name2semantic.tsv"
    data["train_phoneme_path"] = f"logs/{name}/2-name2text.txt"
    data["output_dir"] = f"logs/{name}/logs_s1_v2ProPlus"
    path = opt_dir / "s1_config.yaml"
    path.write_text(yaml.dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gpt-dir", required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--list", required=True)
    parser.add_argument("--wav-dir", required=True)
    parser.add_argument("--epochs-sovits", type=int, default=8)
    parser.add_argument("--epochs-gpt", type=int, default=10)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--fp16", type=int, default=1, help="1=半精度（省显存），0=全精度")
    parser.add_argument("--grad-ckpt", type=int, default=0, help="1=梯度检查点（更省显存，更慢）")
    args = parser.parse_args()

    gpt_dir = Path(args.gpt_dir).resolve()
    python = args.python
    name = args.name
    list_path = Path(args.list).resolve()
    wav_dir = Path(args.wav_dir).resolve()
    opt_dir = gpt_dir / "logs" / name
    opt_dir.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env.update(
        {
            "inp_text": str(list_path),
            "inp_wav_dir": str(wav_dir),
            "exp_name": name,
            "opt_dir": str(opt_dir),
            "i_part": "0",
            "all_parts": "1",
            "_CUDA_VISIBLE_DEVICES": "0",
            "CUDA_VISIBLE_DEVICES": "0",
            "is_half": "True",
            "PYTHONIOENCODING": "utf-8",
            "bert_pretrained_dir": str(
                gpt_dir / "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large"
            ),
            "cnhubert_base_dir": str(
                gpt_dir / "GPT_SoVITS/pretrained_models/chinese-hubert-base"
            ),
            "sv_path": str(
                gpt_dir / "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt"
            ),
            "pretrained_s2G": str(
                gpt_dir / "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth"
            ),
            "s2config_path": str(gpt_dir / "GPT_SoVITS/configs/s2v2ProPlus.json"),
        }
    )

    log(f"[INFO] 实验名：{name}")
    log(f"[INFO] 标注文件：{list_path}")
    log(f"[INFO] 语音目录：{wav_dir}")
    log(f"[INFO] 输出目录：{opt_dir}")
    log(f"[INFO] 显存设置：batch_size={args.batch_size}, fp16={bool(args.fp16)}, grad_ckpt={bool(args.grad_ckpt)}")

    log("[STEP] 1/6 文本处理")
    run([python, "-s", "GPT_SoVITS/prepare_datasets/1-get-text.py"], gpt_dir, env)
    merge_text_parts(opt_dir)

    log("[STEP] 2/6 cnhubert 与 32k 音频")
    run([python, "-s", "GPT_SoVITS/prepare_datasets/2-get-hubert-wav32k.py"], gpt_dir, env)

    log("[STEP] 3/6 音色特征")
    run([python, "-s", "GPT_SoVITS/prepare_datasets/2-get-sv.py"], gpt_dir, env)

    log("[STEP] 4/6 语义 token")
    run([python, "-s", "GPT_SoVITS/prepare_datasets/3-get-semantic.py"], gpt_dir, env)
    merge_semantic_parts(opt_dir)

    log("[STEP] 5/6 SoVITS 训练")
    s2_path = make_s2_config(
        gpt_dir,
        opt_dir,
        name,
        args.epochs_sovits,
        args.batch_size,
        bool(args.fp16),
        bool(args.grad_ckpt),
    )
    run([python, "-u", "-s", "GPT_SoVITS/s2_train.py", "--config", str(s2_path)], gpt_dir, env)

    log("[STEP] 6/6 GPT 训练")
    s1_path = make_s1_config(
        gpt_dir, opt_dir, name, args.epochs_gpt, args.batch_size, bool(args.fp16)
    )
    run(
        [python, "-u", "-s", "GPT_SoVITS/s1_train.py", "--config_file", str(s1_path)],
        gpt_dir,
        env,
    )

    log("[DONE] 训练完成，模型已保存到 SoVITS_weights_v2ProPlus 和 GPT_weights_v2ProPlus")


if __name__ == "__main__":
    main()
