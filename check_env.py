"""Ta 环境自检脚本：检查 Python、GPT-SoVITS 路径与模型是否就绪。"""

import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def main():
    print("=" * 60)
    print("Ta 环境自检")
    print("=" * 60)

    version = sys.version_info
    ok_python = version >= (3, 10)
    print(f"[{'OK' if ok_python else '!!'}] Python {version.major}.{version.minor}.{version.micro}")
    if not ok_python:
        print("     Ta 需要 Python 3.10 或更高版本。")

    base = Path(__file__).resolve().parent
    settings_file = base / "settings.json"
    defaults = json.loads((base / "settings.example.json").read_text(encoding="utf-8"))
    settings = dict(defaults)
    if settings_file.exists():
        settings.update(json.loads(settings_file.read_text(encoding="utf-8")))
        print(f"[OK] 已读取配置：{settings_file}")
    else:
        print(f"[--] 还没有 settings.json，将使用默认配置")

    engine = str(settings.get("voice_engine") or "short_clone")
    engine_names = {"short_clone": "短音频克隆", "gpt_sovits": "GPT-SoVITS 训练模型", "cloud": "云端接口"}
    print(f"[--] 语音引擎：{engine_names.get(engine, engine)}")

    if engine == "cloud":
        required = {
            "接口地址": str(settings.get("cloud_tts_url") or "").strip(),
            "API Key": str(settings.get("cloud_tts_api_key") or "").strip(),
            "语音模型": str(settings.get("cloud_tts_model") or "").strip(),
            "音色 ID": str(settings.get("cloud_tts_voice") or "").strip(),
        }
        for label, value in required.items():
            print(f"[{'OK' if value else '--'}] 云端{label}：{'已配置' if value else '未配置'}")
        print("     云端模式不需要本机 GPU 或 GPT-SoVITS。")
        print()
        print("=" * 60)
        return

    raw_gpt_dir = str(settings.get("gpt_sovits_dir") or "").strip()
    gpt_dir = Path(raw_gpt_dir) if raw_gpt_dir else None
    gpt_ready = bool(gpt_dir and gpt_dir.is_dir())
    print(f"[{'OK' if gpt_ready else '--'}] GPT-SoVITS 目录：{raw_gpt_dir or '未配置'}")
    if not gpt_ready:
        print("     语音功能需要先安装 GPT-SoVITS（详见 README「语音模型」一节）。")

    if gpt_ready:
        python_exe = gpt_dir / ".venv" / "Scripts" / "python.exe"
        print(f"[{'OK' if python_exe.exists() else '!!'}] GPT-SoVITS Python：{python_exe}")

        if engine == "short_clone":
            base_models = [
                gpt_dir / "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth",
                gpt_dir / "GPT_SoVITS/pretrained_models/s1v3.ckpt",
            ]
            for path in base_models:
                print(f"[{'OK' if path.is_file() else '!!'}] 底模：{path.relative_to(gpt_dir)}")
        else:
            sovits = [p for d in sorted(gpt_dir.glob("SoVITS_weights*")) if d.is_dir() for p in d.glob("*.pth")]
            gpts = [p for d in sorted(gpt_dir.glob("GPT_weights*")) if d.is_dir() for p in d.glob("*.ckpt")]
            print(f"[{'OK' if sovits else '--'}] SoVITS 模型数量：{len(sovits)}")
            print(f"[{'OK' if gpts else '--'}] GPT 模型数量：{len(gpts)}")
            for item in sovits[:5]:
                print(f"     - {item.relative_to(gpt_dir)}")
            for item in gpts[:5]:
                print(f"     - {item.relative_to(gpt_dir)}")

        ref = str(settings.get("voice_ref_audio") or "").strip()
        if not ref:
            print("[--] 参考音频：未配置")
        else:
            ref_path = Path(ref)
            if not ref_path.is_absolute():
                for candidate_base in (gpt_dir, gpt_dir.parent):
                    candidate = candidate_base / ref_path
                    if candidate.exists():
                        ref_path = candidate
                        break
            print(f"[{'OK' if ref_path.exists() else '!!'}] 参考音频：{ref_path}")

    print()
    print("提示：聊天功能不需要 GPT-SoVITS；短音频克隆和高级训练需要本机 GPT-SoVITS，云端模式不需要。")
    print("=" * 60)


if __name__ == "__main__":
    main()
