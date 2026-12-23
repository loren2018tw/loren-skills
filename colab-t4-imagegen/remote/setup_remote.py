#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
colab-t4-imagegen — 遠端安裝腳本 (在 Colab VM 的 kernel 內執行)

由本機 CLI 呼叫:
    colab exec -s <session> -f remote/setup_remote.py --timeout 1800

工作內容 (可重複執行，已完成的會跳過):
  1. 檢查 GPU (需 T4 等 CUDA GPU)
  2. git clone ComfyUI + ComfyUI-GGUF 自訂節點到 /content/ComfyUI
  3. pip 安裝必要套件 (Torch 用 Colab 內建的，不重裝)
  4. 只從 HuggingFace 下載 WANTED_FILES 指定的模型檔案（由本機 CLI 依所選模型帶入；
     未指定時才下載全部 MODEL_FILES，全部免 token）
  5. (重新)啟動 ComfyUI 伺服器 http://127.0.0.1:8188 並等待就緒
成功時最後一行印出 SETUP_DONE。
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

COMFY_DIR = "/content/ComfyUI"
MODELS_DIR = COMFY_DIR + "/models"
LOG = "/content/comfyui.log"
SERVER = "http://127.0.0.1:8188"

# 與 scripts/t4img.py 的 MODEL_FILES 保持同步
# (HF repo, repo 內路徑, models 子資料夾, 最小檔案大小 GB, 用途標籤[, 本機檔名])；本機檔名省略時取 basename
MODEL_FILES = [
    # FLUX.1 家族
    ("city96/FLUX.1-dev-gguf", "flux1-dev-Q5_K_S.gguf", "unet", 8.0, "flux-dev"),
    ("t8star/flux.1-dev-abliterated-V2-GGUF", "T8-flux.1-dev-abliterated-V2-GGUF-Q6_K.gguf", "unet", 9.0, "flux-abliterated"),
    ("city96/FLUX.1-schnell-gguf", "flux1-schnell-Q5_K_S.gguf", "unet", 8.0, "flux-schnell"),
    ("QuantStack/FLUX.1-Krea-dev-GGUF", "flux1-krea-dev-Q5_K_S.gguf", "unet", 8.0, "flux-krea"),
    ("QuantStack/FLUX.1-Kontext-dev-GGUF", "flux1-kontext-dev-Q5_K_S.gguf", "unet", 8.0, "flux-kontext"),
    ("comfyanonymous/flux_text_encoders", "clip_l.safetensors", "clip", 0.2, "clip_l"),
    ("comfyanonymous/flux_text_encoders", "t5xxl_fp8_e4m3fn.safetensors", "clip", 4.5, "t5xxl_fp8_e4m3fn"),
    ("Kijai/flux-fp8", "flux-vae-bf16.safetensors", "vae", 0.15, "flux-vae-bf16"),
    # Z-Image-Turbo 6B
    ("unsloth/Z-Image-Turbo-GGUF", "z-image-turbo-Q5_K_S.gguf", "unet", 4.5, "z-image-turbo"),
    ("Comfy-Org/Z-Image", "split_files/text_encoders/qwen_3_4b.safetensors", "clip", 7.0, "qwen_3_4b (Z-Image/FLUX.2 共用)"),
    ("BennyDaBall/Qwen3-4b-Z-Image-Turbo-AbliteratedV1", "model.safetensors", "clip", 7.0, "qwen_3_4b_abliterated (Z-Image 無審查文字編碼器)", "qwen_3_4b_abliterated.safetensors"),
    ("Comfy-Org/Z-Image", "split_files/vae/ae.safetensors", "vae", 0.25, "ae (Z-Image VAE)"),
    # FLUX.2 klein 4B（與 Z-Image 共用 qwen_3_4b）
    ("unsloth/FLUX.2-klein-4B-GGUF", "flux-2-klein-4b-Q5_K_M.gguf", "unet", 2.5, "flux2-klein"),
    ("Comfy-Org/Flux-2-Klein-4B", "split_files/vae/flux2-vae.safetensors", "vae", 0.25, "flux2-vae"),
    # SDXL 系列 checkpoints
    ("SG161222/RealVisXL_V5.0", "RealVisXL_V5.0_fp16.safetensors", "checkpoints", 6.0, "realvisxl"),
    ("RunDiffusion/Juggernaut-XL-v9", "Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors", "checkpoints", 6.0, "juggernautxl"),
    ("cagliostrolab/animagine-xl-4.0", "animagine-xl-4.0-opt.safetensors", "checkpoints", 6.0, "animagine-xl"),
    # 精選 LoRA（models/loras/）
    ("gokaygokay/Flux-Krea-Realism-LoRA", "Flux_Krea_Real.safetensors", "loras", 0.05, "lora: krea-realism"),
    ("Shakker-Labs/FLUX.1-dev-LoRA-AntiBlur", "FLUX-dev-lora-AntiBlur.safetensors", "loras", 0.5, "lora: antiblur"),
    ("Shakker-Labs/FLUX.1-dev-LoRA-add-details", "FLUX-dev-lora-add_details.safetensors", "loras", 0.5, "lora: add-details"),
    ("AiWise/Detail-Tweaker-XL_v1", "add-detail-xl.safetensors", "loras", 0.15, "lora: detail-tweaker"),
    ("ByteDance/SDXL-Lightning", "sdxl_lightning_4step_lora.safetensors", "loras", 0.3, "lora: lightning-4step"),
    ("suayptalha/Z-Image-Turbo-Realism-LoRA", "pytorch_lora_weights.safetensors", "loras", 0.06, "lora: zimage-realism"),
    ("wcde/Z-Image-Turbo-DeJPEG-Lora", "dejpeg_lite.safetensors", "loras", 0.1, "lora: dejpeg"),
]

# 由 scripts/t4img.py 替換成所選模型／LoRA 的檔名清單；None 代表全部下載
WANTED_FILES = None  # __WANTED_FILES__


def sh(cmd, timeout=1200, check=True):
    print("$", cmd, flush=True)
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    tail = (r.stdout + r.stderr)[-2000:]
    if tail.strip():
        print(tail, flush=True)
    if check and r.returncode != 0:
        raise SystemExit(f"SETUP_FAILED rc={r.returncode}: {cmd}")
    return r


def server_stats(timeout=3):
    try:
        with urllib.request.urlopen(SERVER + "/system_stats", timeout=timeout) as r:
            return json.load(r)
    except Exception:
        return None


def main():
    t_start = time.time()

    # 1) GPU 檢查
    r = sh(
        "python -c \"import torch; print('TORCH', torch.__version__, 'CUDA', "
        "torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NO_GPU')\""
    )
    out = r.stdout + r.stderr
    if "NO_GPU" in out or "CUDA False" in out:
        raise SystemExit("SETUP_FAILED: 這個 session 沒有 CUDA GPU。請用 `colab new -s <name> --gpu T4 --high-mem` 建立 T4 session。")
    if "T4" not in out:
        print("[setup] 注意: 不是 T4 GPU，生成速度/記憶體需求可能不同", flush=True)

    # 2) ComfyUI + ComfyUI-GGUF
    if not os.path.isfile(COMFY_DIR + "/main.py"):
        sh(f"git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git {COMFY_DIR}", timeout=600)
    gguf_node = COMFY_DIR + "/custom_nodes/ComfyUI-GGUF"
    if not os.path.isfile(gguf_node + "/nodes.py"):
        sh("mkdir -p " + COMFY_DIR + "/custom_nodes")
        sh(f"git clone --depth 1 https://github.com/city96/ComfyUI-GGUF.git {gguf_node}", timeout=600)

    # 3) Python 套件
    sh("pip install -q hf_transfer gguf sentencepiece protobuf", timeout=900)
    sh(f"pip install -q -r {COMFY_DIR}/requirements.txt", timeout=1200)
    sh(f"pip install -q -r {gguf_node}/requirements.txt", timeout=600)

    # 4) 下載缺少的模型
    os.environ.setdefault("HF_XET_HIGH_PERFORMANCE", "1")
    from huggingface_hub import hf_hub_download

    total_new = 0
    selected_total = 0
    unselected = 0
    if WANTED_FILES is not None:
        known = {(e[5] if len(e) > 5 else os.path.basename(e[1])) for e in MODEL_FILES}
        unknown = [n for n in WANTED_FILES if n not in known]
        if unknown:
            raise SystemExit(f"SETUP_FAILED: WANTED_FILES 有不存在的檔名: {unknown}")
    for entry in MODEL_FILES:
        repo, filename, subdir, min_gb, label = entry[:5]
        local_name = entry[5] if len(entry) > 5 else os.path.basename(filename)
        if WANTED_FILES is not None and local_name not in WANTED_FILES:
            unselected += 1
            continue
        selected_total += 1
        base_dir = os.path.join(MODELS_DIR, subdir)
        target = os.path.join(base_dir, local_name)
        if os.path.isfile(target) and os.path.getsize(target) / 1e9 >= min_gb:
            print(f"[skip] {label}: {local_name} 已存在 ({os.path.getsize(target)/1e9:.2f} GB)", flush=True)
            continue
        os.makedirs(base_dir, exist_ok=True)
        t0 = time.time()
        print(f"[download] {label}: {repo} / {filename} ...", flush=True)
        p = hf_hub_download(repo_id=repo, filename=filename, local_dir=base_dir)
        if os.path.abspath(p) != os.path.abspath(target):
            # repo 內有子路徑（例如 split_files/...）→ 移到 models/<subdir>/<basename>
            shutil.move(p, target)
        sz = os.path.getsize(target) / 1e9
        total_new += 1
        print(f"[download] done {label}: {target} ({sz:.2f} GB, {time.time()-t0:.0f}s)", flush=True)
    if WANTED_FILES is not None:
        print(f"[setup] 所選模型配套檔案 {selected_total} 個（本次新下載 {total_new} 個；未選模型檔案 {unselected} 個不下載）", flush=True)
    elif total_new:
        print(f"[setup] 本次新下載 {total_new} 個檔案", flush=True)

    # 5) 啟動 ComfyUI
    if server_stats():
        print("ComfyUI 已在執行，略過啟動", flush=True)
    else:
        subprocess.run(
            "pkill -f 'ComfyUI/main.py' || true",
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        cmd = (
            f"cd {COMFY_DIR} && nohup python -u {COMFY_DIR}/main.py --listen 0.0.0.0 --port 8188 "
            f"> {LOG} 2>&1 &"
        )
        subprocess.Popen(cmd, shell=True, executable="/bin/bash")
        print("[setup] 等待 ComfyUI 啟動...", flush=True)
        ok = False
        for _ in range(150):
            time.sleep(2)
            if server_stats():
                ok = True
                break
        if not ok:
            print(subprocess.run(f"tail -50 {LOG}", shell=True, capture_output=True, text=True).stdout)
            raise SystemExit("SETUP_FAILED: ComfyUI 啟動逾時")

    stats = server_stats()
    dev = stats["devices"][0]
    # 確認節點與模型都載入得到
    oi = json.load(urllib.request.urlopen(SERVER + "/object_info", timeout=60))
    for node in (
        "UnetLoaderGGUF", "DualCLIPLoader", "CLIPLoader", "LoraLoaderModelOnly",
        "ReferenceLatent", "FluxKontextImageScale", "FluxGuidance",
        "ModelSamplingAuraFlow", "EmptyFlux2LatentImage", "Flux2Scheduler",
        "SamplerCustomAdvanced", "CFGGuider", "RandomNoise", "KSamplerSelect",
        "ConditioningZeroOut", "EmptyLatentImage", "CheckpointLoaderSimple",
        "ImageScaleToTotalPixels", "GetImageSize",
    ):
        if node not in oi:
            raise SystemExit(f"SETUP_FAILED: ComfyUI 缺少節點 {node}（ComfyUI 版本太舊或自訂節點問題，請重新 clone 最新版）")
    unets = oi["UnetLoaderGGUF"]["input"]["required"]["unet_name"][0]
    ckpts = oi["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
    print("GPU:", dev["name"], "VRAM=%.1fGB" % (dev["vram_total"] / 1e9), flush=True)
    print("可用 UNet:", unets, flush=True)
    print("可用 checkpoints:", ckpts, flush=True)
    print("總耗時 %.0f 秒" % (time.time() - t_start), flush=True)
    print("SETUP_DONE", flush=True)


if __name__ == "__main__":
    main()
