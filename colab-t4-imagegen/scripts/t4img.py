#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
t4img.py — colab-t4-imagegen CLI

借用 Google Colab 的 T4 High-RAM GPU（ComfyUI + GGUF 量化的 FLUX.1 家族）產圖。
支援多模型、參考圖生成、成品自動下載，以及「用完待命 15 分鐘，沒有新工作就自動關機」的 watchdog。

常用指令:
  python3 t4img.py models
  python3 t4img.py setup   --model z-image-turbo [--session flux-t4] [--idle-minutes 15]
  python3 t4img.py generate "prompt" --model flux-dev [--ref IMG] [--seed N] [--size WxH] ...
  python3 t4img.py sessions
  python3 t4img.py keep   --session flux-t4 --minutes 60
  python3 t4img.py stop   --session flux-t4 | --all
  python3 t4img.py status [--session flux-t4]

setup 只會下載所選模型（--model，可多個）及其 LoRA 的配套檔案；不再預設下載全部模型（--all 才會全部下載）。
generate 若在線 session 缺少該模型／LoRA 檔案，會自動補下載後重試。

共用 T4 的手動切換（LLM 與生圖共用同一張卡時；預設 session=qwen4，不會動到待命 watchdog）:
  python3 t4img.py llm-off    # 停用 llama-server，釋放 VRAM 給生圖
  python3 t4img.py llm-on     # 先停用 ComfyUI，再啟用 llama-server 並確認 tunnel/API
  python3 t4img.py comfy-stop # 只停用 ComfyUI 伺服器

（`t4img.py "prompt" --model ...` 會自動視為 generate）
"""

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = SKILL_DIR / "workflows"
REMOTE_DIR = SKILL_DIR / "remote"

STATE_DIR = Path(os.environ.get("T4IMG_STATE_DIR", str(Path.home() / ".config" / "colab-t4-imagegen")))
KEEP_DIR = STATE_DIR / "keep"

DEFAULT_SESSION = "flux-t4"
DEFAULT_LLM_SESSION = "qwen4"   # 手動 llm-off / llm-on / comfy-stop 的預設 session（共用 T4 + colab-t4-qwen4 佈局）
DEFAULT_GPU = "T4"
DEFAULT_IDLE_MIN = 15          # 用完待命 15 分鐘，沒有新工作就自動關機
MAX_KEEP_MIN = 240             # keep 最多延長 4 小時，避免忘記關機
WATCHDOG_POLL = 30             # watchdog 每 30 秒檢查一次
BUSY_STALE_SEC = 180           # 使用中 heartbeat 超過 180 秒沒更新視為程序已死

# --------------------------------------------------------------------------- 模型註冊表
# 新增模型: 1) workflows/ 放 API 格式模板  2) 這裡加一筆  3) remote/setup_remote.py 的 MODEL_FILES 同步加下載來源
MODELS = {
    "flux-dev": {
        "label": "FLUX.1-dev",
        "kind": "text2img",
        "arch": "flux",
        "template": "flux_dev_api.json",
        "unet": "flux1-dev-Q5_K_S.gguf",
        "steps": 20,
        "guidance": 3.5,
        "has_guidance": True,
        "needs_ref": False,
        "size": (1024, 1024),
        "aliases": ["dev", "flux1-dev", "flux-dev", "flux1dev"],
        "speed": "約 2 分鐘 / 張",
        "desc": "FLUX.1 品質最佳、指令跟隨好，適合正式成品",
    },
    "flux-abliterated": {
        "label": "FLUX.1-dev Abliterated v2",
        "kind": "text2img",
        "arch": "flux",
        "template": "flux_abliterated_api.json",
        "unet": "T8-flux.1-dev-abliterated-V2-GGUF-Q6_K.gguf",
        "steps": 20,
        "guidance": 3.5,
        "has_guidance": True,
        "needs_ref": False,
        "size": (1024, 1024),
        "aliases": ["abliterated", "ablit", "flux-abliterated", "flux-abliterated-v2", "flux-uncensored", "uncensored"],
        "speed": "約 2–2.5 分鐘 / 張",
        "desc": "FLUX.1-dev 12B 去除拒絕機制（abliterated v2）Q6_K GGUF，無審查版；結構同 flux-dev",
    },
    "flux-schnell": {
        "label": "FLUX.1-schnell",
        "kind": "text2img",
        "arch": "flux",
        "template": "flux_schnell_api.json",
        "unet": "flux1-schnell-Q5_K_S.gguf",
        "steps": 4,
        "guidance": None,
        "has_guidance": False,
        "needs_ref": False,
        "size": (1024, 1024),
        "aliases": ["schnell", "flux1-schnell", "flux-schnell"],
        "speed": "約 40 秒 / 張",
        "desc": "FLUX.1 最快（4 步蒸餾），適合草稿、試構圖、大量出圖",
    },
    "flux-krea": {
        "label": "FLUX.1-Krea-dev",
        "kind": "text2img",
        "arch": "flux",
        "template": "flux_krea_api.json",
        "unet": "flux1-krea-dev-Q5_K_S.gguf",
        "steps": 28,
        "guidance": 4.5,
        "has_guidance": True,
        "needs_ref": False,
        "size": (1024, 1024),
        "aliases": ["krea", "flux1-krea", "flux-krea", "flux1-krea-dev"],
        "speed": "約 3 分鐘 / 張",
        "desc": "FLUX.1 Krea 調校的寫實攝影感／美學特化模型，人像、實物、質感",
    },
    "flux-kontext": {
        "label": "FLUX.1-Kontext-dev",
        "kind": "ref",
        "arch": "flux-kontext",
        "template": "flux_kontext_api.json",
        "unet": "flux1-kontext-dev-Q5_K_S.gguf",
        "steps": 20,
        "guidance": 2.5,
        "has_guidance": True,
        "needs_ref": True,
        "size": (1344, 768),
        "aliases": ["kontext", "flux1-kontext", "flux-kontext", "flux1-kontext-dev"],
        "speed": "約 4–4.5 分鐘 / 張",
        "desc": "FLUX.1 參考圖生成／改圖（角色一致性、換造型、換背景），需 --ref",
    },
    "realvisxl": {
        "label": "RealVisXL V5.0",
        "kind": "text2img",
        "arch": "sdxl",
        "template": "realvisxl_api.json",
        "unet": "RealVisXL_V5.0_fp16.safetensors",
        "steps": 30,
        "guidance": None,
        "has_guidance": False,
        "needs_ref": False,
        "cfg": 5.0,
        "sampler": "dpmpp_sde",
        "scheduler": "karras",
        "negative": "worst quality, low quality, illustration, 3d, 2d, painting, cartoons, sketch, watermark, text",
        "size": (1024, 1024),
        "aliases": ["realvis", "realvisxl", "realvis-xl", "rvxl"],
        "speed": "約 1–1.5 分鐘 / 張",
        "desc": "SDXL 寫實人像／顏值特化（臉、膚質、攝影感），SDXL LoRA 生態完整",
    },
    "juggernautxl": {
        "label": "Juggernaut XL v9",
        "kind": "text2img",
        "arch": "sdxl",
        "template": "juggernautxl_api.json",
        "unet": "Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors",
        "steps": 30,
        "guidance": None,
        "has_guidance": False,
        "needs_ref": False,
        "cfg": 5.0,
        "sampler": "dpmpp_2m",
        "scheduler": "karras",
        "negative": "",
        "size": (1024, 1024),
        "aliases": ["juggernaut", "juggernaut-xl", "jugg", "juggernautxl"],
        "speed": "約 1 分鐘 / 張",
        "desc": "SDXL 攝影／電影感全能寫實模型（人像、場景、風景、產品皆強）",
    },
    "animagine-xl": {
        "label": "Animagine XL 4.0",
        "kind": "text2img",
        "arch": "sdxl",
        "template": "animaginexl_api.json",
        "unet": "animagine-xl-4.0-opt.safetensors",
        "steps": 28,
        "guidance": None,
        "has_guidance": False,
        "needs_ref": False,
        "cfg": 5.0,
        "sampler": "euler_ancestral",
        "scheduler": "normal",
        "negative": "lowres, bad anatomy, bad hands, text, error, missing finger, extra digits, fewer digits, cropped, worst quality, low quality, low score, bad score, average score, signature, watermark, username, blurry",
        "size": (1024, 1024),
        "aliases": ["animagine", "anime", "animaginexl", "animagine-xl-4.0"],
        "speed": "約 1 分鐘 / 張",
        "desc": "SDXL 動漫／插畫風（Danbooru 標籤式提示詞；漫劇、立繪、二次元）",
    },
    "z-image-turbo": {
        "label": "Z-Image-Turbo 6B",
        "kind": "text2img",
        "arch": "zimage",
        "template": "zimage_turbo_api.json",
        "unet": "z-image-turbo-Q5_K_S.gguf",
        "steps": 8,
        "guidance": None,
        "has_guidance": False,
        "needs_ref": False,
        "cfg": 1.0,
        "sampler": "res_multistep",
        "scheduler": "simple",
        "negative": "",
        "size": (1024, 1024),
        "aliases": ["zimage", "z-image", "z-image-turbo", "zit"],
        "speed": "約 1.5 分鐘 / 張",
        "desc": "2026 熱門 6B 蒸餾模型：8 步出圖、指令跟隨與中英文字渲染強，寫實／插畫／設計全能",
    },
    "z-image-turbo-abliterated": {
        "label": "Z-Image-Turbo 6B 無審查",
        "kind": "text2img",
        "arch": "zimage",
        "template": "zimage_turbo_abliterated_api.json",
        "unet": "z-image-turbo-Q5_K_S.gguf",
        "steps": 8,
        "guidance": None,
        "has_guidance": False,
        "needs_ref": False,
        "cfg": 1.0,
        "sampler": "res_multistep",
        "scheduler": "simple",
        "negative": "",
        "size": (1024, 1024),
        "aliases": ["zimage-abliterated", "z-image-abliterated", "zimage-uncensored", "z-image-uncensored", "z-image-turbo-abliterated", "zimage-turbo-abliterated"],
        "speed": "約 1.5 分鐘 / 張",
        "desc": "Z-Image-Turbo + Qwen3-4B Abliterated V1 無審查文字編碼器（其餘設定同 z-image-turbo）",
    },
    "flux2-klein": {
        "label": "FLUX.2-klein 4B",
        "kind": "text2img",
        "arch": "flux2",
        "template": "flux2_klein_api.json",
        "unet": "flux-2-klein-4b-Q5_K_M.gguf",
        "steps": 4,
        "guidance": None,
        "has_guidance": False,
        "needs_ref": False,
        "cfg": 1.0,
        "sampler": "euler",
        "scheduler": "Flux2Scheduler",
        "negative": "",
        "size": (1024, 1024),
        "aliases": ["klein", "flux2", "flux-2", "flux2-klein", "flux-2-klein", "klein-4b"],
        "speed": "約 30–40 秒 / 張",
        "desc": "FLUX.2 klein 4B 蒸餾版：4 步出圖、寫實與世界知識佳、速度快（Apache 2.0）",
    },
    "flux2-klein-edit": {
        "label": "FLUX.2-klein Edit",
        "kind": "ref",
        "arch": "flux2",
        "template": "flux2_klein_edit_api.json",
        "unet": "flux-2-klein-4b-Q5_K_M.gguf",
        "steps": 4,
        "guidance": None,
        "has_guidance": False,
        "needs_ref": True,
        "cfg": 1.0,
        "sampler": "euler",
        "scheduler": "Flux2Scheduler",
        "negative": "",
        "size": (1024, 1024),
        "aliases": ["klein-edit", "flux2-edit", "flux2-klein-edit", "klein-edit-4b"],
        "speed": "約 35–45 秒 / 張",
        "desc": "FLUX.2 klein 4B 參考圖編輯：依指令改圖／換色／加減物件（輸出跟隨參考圖比例，約 1MP）",
    },
}

# --------------------------------------------------------------------------- LoRA 註冊表
# generate 的 --lora 可用這裡的 id 或別名（名稱不分大小寫、_ 可換 -），格式 NAME[:STRENGTH]；
# 也可直接填 models/loras/ 下的檔名（如 my_lora.safetensors:0.8）。下載來源在 MODEL_FILES。
# archs 要對應 MODELS 的 arch 才會被允許。
LORAS = {
    "krea-realism": {
        "file": "Flux_Krea_Real.safetensors",
        "archs": ["flux"],
        "strength": 0.8,
        "desc": "FLUX.1-Krea 專用寫實感 LoRA（0.6–0.9）；適合人像、皮膚、真實光影",
    },
    "antiblur": {
        "file": "FLUX-dev-lora-AntiBlur.safetensors",
        "archs": ["flux"],
        "strength": 0.8,
        "desc": "FLUX 去模糊／銳利化；常與 add-details 併用（各 0.6–0.8）",
    },
    "add-details": {
        "file": "FLUX-dev-lora-add_details.safetensors",
        "archs": ["flux"],
        "strength": 0.8,
        "desc": "FLUX 增加微細節與材質；常與 antiblur 併用（各 0.6–0.8）",
    },
    "detail-tweaker": {
        "file": "add-detail-xl.safetensors",
        "archs": ["sdxl"],
        "strength": 1.0,
        "desc": "SDXL 細節滑桿（-3~3；正值加細節，建議 0.8–1.5，也可負值減少細節）",
    },
    "lightning-4step": {
        "file": "sdxl_lightning_4step_lora.safetensors",
        "archs": ["sdxl"],
        "strength": 1.0,
        "desc": "SDXL 4 步加速：搭配 --steps 4 --cfg 1 --sampler euler --scheduler sgm_uniform",
    },
    "zimage-realism": {
        "file": "pytorch_lora_weights.safetensors",
        "archs": ["zimage"],
        "strength": 0.8,
        "desc": "Z-Image-Turbo 寫實感 LoRA（提示詞加觸發詞 Realism；建議 0.6–1.0）",
    },
    "dejpeg": {
        "file": "dejpeg_lite.safetensors",
        "archs": ["zimage"],
        "strength": 0.7,
        "desc": "Z-Image-Turbo 去 JPEG 壓縮感／加細節（0.5–1.0）",
    },
}

# 需與 remote/setup_remote.py 的 MODEL_FILES 保持同步（status 檢查與下載用）
# (HF repo, repo 內路徑, models 子資料夾, 最小 GB, 用途標籤[, 本機檔名]) — 本機檔名省略時取 repo 路徑的 basename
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

# 工作流模板中代表「模型檔案」的欄位（用來推導各模型需要下載哪些配套檔案）
_ASSET_INPUT_KEYS = (
    "unet_name", "ckpt_name", "clip_name", "clip_name1", "clip_name2", "clip_name3",
    "vae_name", "lora_name",
)


def _catalog_names():
    """MODEL_FILES 裡的本機檔名 → entry。"""
    out = {}
    for e in MODEL_FILES:
        name = e[5] if len(e) > 5 else os.path.basename(e[1])
        out[name] = e
    return out


def model_asset_files(mid):
    """從模型的工作流模板推導所需配套檔案（UNet／checkpoint、文字編碼器、VAE）。"""
    tpl = json.loads((WORKFLOWS_DIR / MODELS[mid]["template"]).read_text(encoding="utf-8"))
    catalog = _catalog_names()
    files = []
    for node in tpl.values():
        inputs = node.get("inputs", {})
        for key in _ASSET_INPUT_KEYS:
            v = inputs.get(key)
            if isinstance(v, str) and v and not v.startswith("__") and v not in files:
                files.append(v)
    unknown = [f for f in files if f not in catalog]
    if unknown:
        sys.exit(f"內部設定錯誤: 模型 {mid} 的模板需要 {unknown}，但 MODEL_FILES 沒有下載來源")
    return files


def lora_file_for(spec):
    """setup --lora 用：接受已註冊 LoRA id（可帶 :強度，忽略）或 MODEL_FILES 內的 loras 檔名。"""
    s = str(spec).split(":", 1)[0].strip()
    lid = resolve_lora_name(s)
    if lid:
        return LORAS[lid]["file"]
    fn = Path(s).name
    entry = _catalog_names().get(fn)
    if entry and entry[2] == "loras":
        return fn
    sys.exit(f"未知的 LoRA `{spec}`。已註冊: {', '.join(LORAS)}；或給 MODEL_FILES 內的 loras 檔名。")


def collect_wanted_files(model_ids, lora_specs=None):
    """回傳所選模型＋LoRA 需要下載的檔名（去重、保持順序）。"""
    wanted = []
    for mid in model_ids:
        for fn in model_asset_files(mid):
            if fn not in wanted:
                wanted.append(fn)
    for spec in lora_specs or []:
        fn = lora_file_for(spec)
        if fn not in wanted:
            wanted.append(fn)
    return wanted


# --------------------------------------------------------------------------- 遠端執行小程式
# 送出 workflow 到 VM 上的 ComfyUI API、等待完成、印出產出檔案路徑 (SAVED ...)
REMOTE_RUNNER = r'''
import json, os, sys, time, uuid, urllib.request, urllib.error

SERVER = "http://127.0.0.1:8188"
WORKFLOW = json.loads(__WORKFLOW_JSON__)
TIMEOUT = __TIMEOUT__

def _http(path, data=None, timeout=60):
    req = urllib.request.Request(SERVER + path)
    if data is not None:
        req.data = json.dumps(data).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))

try:
    _http("/system_stats", timeout=5)
except Exception as e:
    print("COMFY_NOT_RUNNING", repr(e), flush=True)
    sys.exit(11)

client_id = uuid.uuid4().hex
t0 = time.time()
try:
    resp = _http("/prompt", {"prompt": WORKFLOW, "client_id": client_id}, timeout=60)
except urllib.error.HTTPError as e:
    body = e.read().decode("utf-8", "replace")[:4000]
    print("SUBMIT_ERROR", e.code, body, flush=True)
    sys.exit(12)
except Exception as e:
    print("COMFY_NOT_RUNNING", repr(e), flush=True)
    sys.exit(11)

if resp.get("node_errors"):
    print("NODE_ERRORS", json.dumps(resp["node_errors"], ensure_ascii=False)[:4000], flush=True)
    sys.exit(13)

prompt_id = resp["prompt_id"]
print("PROMPT_ID", prompt_id, flush=True)

hist = None
while True:
    time.sleep(1.0)
    try:
        h = _http("/history/" + prompt_id, timeout=30)
    except Exception as e:
        print("POLL_ERROR", repr(e), flush=True)
        continue
    if prompt_id in h:
        hist = h[prompt_id]
        break
    if time.time() - t0 > TIMEOUT:
        print("GEN_TIMEOUT", int(time.time() - t0), "sec", flush=True)
        sys.exit(14)

elapsed = time.time() - t0
status = hist.get("status", {})
print("STATUS", status.get("status_str"), "elapsed_sec", round(elapsed, 2), flush=True)
if status.get("status_str") != "success":
    print("MESSAGES", json.dumps(status.get("messages", []), ensure_ascii=False)[:4000], flush=True)
    sys.exit(15)

files = []
for node_id, out in hist.get("outputs", {}).items():
    for img in out.get("images", []):
        p = os.path.join("/content/ComfyUI/output", img.get("subfolder", ""), img["filename"])
        files.append(p)
        print("SAVED", p, flush=True)

if not files:
    print("NO_OUTPUT", flush=True)
    sys.exit(16)
print("DONE", flush=True)
'''

# status 時在 VM 上執行的探測程式
REMOTE_PROBE = r'''
import json, os, shutil, urllib.request
out = {}
try:
    s = json.load(urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=5))
    d = s["devices"][0]
    out["comfyui"] = "running"
    out["gpu"] = "%s  vram_total=%.1fGB  vram_free=%.1fGB" % (d["name"], d["vram_total"] / 1e9, d["vram_free"] / 1e9)
except Exception as e:
    out["comfyui"] = "not running (%s)" % type(e).__name__
try:
    mi = {}
    with open("/proc/meminfo") as f:
        for line in f:
            if ":" in line:
                k, v = line.split(":", 1)
                mi[k] = v.strip().split()[0]
    out["ram"] = "total=%.1fGB  available=%.1fGB" % (int(mi["MemTotal"]) / 1e6, int(mi["MemAvailable"]) / 1e6)
except Exception:
    pass
try:
    u = shutil.disk_usage("/content")
    out["disk_content"] = "used=%.1fGB  total=%.1fGB" % (u.used / 1e9, u.total / 1e9)
except Exception:
    pass
models = {}
for sub, names in __MODEL_FILES__:
    for n in names:
        p = "/content/ComfyUI/models/%s/%s" % (sub, n)
        models[n] = round(os.path.getsize(p) / 1e9, 2) if os.path.exists(p) else None
out["models"] = models
print("PROBE_JSON " + json.dumps(out))
'''


# --------------------------------------------------------------------------- 小工具
def log(*parts):
    print(*parts, flush=True)


def colab_bin():
    exe = shutil.which("colab")
    if not exe:
        sys.exit("找不到 `colab` CLI（google-colab-cli）。請先安裝並登入 colab，再執行本技能。")
    return exe


def colab(*args, timeout=300, check=True):
    cmd = [colab_bin(), *args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess(cmd, 124, "", f"timeout after {timeout}s")
    if check and r.returncode != 0:
        msg = (r.stdout + "\n" + r.stderr).strip()
        sys.exit(f"colab 指令失敗 ({r.returncode}): colab {' '.join(args)}\n{msg[-1500:]}")
    return r


def resolve_model(name):
    if not name:
        return None
    n = name.strip().lower()
    for mid, meta in MODELS.items():
        if n == mid or n in meta["aliases"]:
            return mid
    return None


def resolve_model_choices(values):
    """把編號或模型 id（可逗號／空白分隔、可多個）轉成 model id 清單。"""
    ids = list(MODELS)
    out = []
    for raw in values or []:
        for part in re.split(r"[,\s]+", str(raw).strip()):
            if not part:
                continue
            if part.isdigit() and 1 <= int(part) <= len(ids):
                mid = ids[int(part) - 1]
            else:
                mid = resolve_model(part)
            if not mid:
                sys.exit(f"未知的模型 `{part}`。可用：{', '.join(ids)}")
            if mid not in out:
                out.append(mid)
    return out


def active_sessions():
    r = colab("sessions", timeout=120, check=False)
    text = (r.stdout + "\n" + r.stderr).strip()
    return re.findall(r"^\[([^\]]+)\]", text, flags=re.M), text


def session_rows(text):
    """解析 `colab sessions` 輸出成 [(名稱, 原始行)]。"""
    rows = []
    for line in (text or "").splitlines():
        s = line.strip()
        m = re.match(r"^\[([^\]]+)\]\s*(.*)$", s)
        if m:
            rows.append((m.group(1), s))
    return rows


def resolve_target_session(session):
    """指定 session 不在線時，若有現成的 T4 High-RAM session 就直接沿用，不另開新 session。
    回傳 (實際使用的 session, 是否沿用既有 session)。沒有現成 session 時原樣傳回，之後才嘗試建立。"""
    active, text = active_sessions()
    if session in active:
        return session, False
    for name, line in session_rows(text):
        low = line.lower()
        if re.search(r"hardware:\s*t4\b", low) and "high-ram" in low:
            log(f"[t4img] 指定的 session `{session}` 不在線；偵測到現有 T4 High-RAM session `{name}`，直接沿用（不另開新 session）")
            return name, True
    return session, False


def fill_template(obj, values):
    if isinstance(obj, dict):
        return {k: fill_template(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [fill_template(v, values) for v in obj]
    if isinstance(obj, str) and obj in values:
        return values[obj]
    return obj


def models_table():
    lines = []
    lines.append(f"{'模型 id':<28} {'名稱':<24} {'類型':<6} {'預設尺寸':<11} {'步數':<4} {'guidance/cfg':<12} {'速度 (T4)':<17} 說明")
    lines.append("-" * 160)
    for mid, m in MODELS.items():
        kind = "參考圖" if m["needs_ref"] else "文生圖"
        if m["has_guidance"]:
            g = "g=%g" % m["guidance"]
        elif "cfg" in m:
            g = "cfg=%g" % m["cfg"]
        else:
            g = "—"
        size = "%d×%d" % m["size"]
        lines.append(f"{mid:<28} {m['label']:<24} {kind:<6} {size:<11} {m['steps']:<4} {g:<12} {m['speed']:<17} {m['desc']}")
    return "\n".join(lines)


def loras_table():
    lines = []
    lines.append(f"{'LoRA id':<16} {'適用模型':<12} {'預設強度':<8} {'檔案':<42} 說明")
    lines.append("-" * 140)
    for lid, l in LORAS.items():
        lines.append(f"{lid:<16} {','.join(l['archs']):<12} {l['strength']:<8g} {l['file']:<42} {l['desc']}")
    return "\n".join(lines)


def resolve_lora_name(name):
    key = name.strip().lower().replace("_", "-")
    if key in LORAS:
        return key
    for lid in LORAS:
        if key == lid.replace("-", ""):
            return lid
    return None


def parse_lora_specs(specs, mid, arch):
    """把 --lora NAME[:STRENGTH] 解析成 [{name,file,strength}]，並檢查適用架構。"""
    out = []
    for raw in specs or []:
        s = raw.strip()
        if not s:
            continue
        strength = None
        if ":" in s:
            head, _, tail = s.rpartition(":")
            try:
                strength = float(tail)
                s = head.strip()
            except ValueError:
                pass
        lid = resolve_lora_name(s)
        if lid:
            meta = LORAS[lid]
            if arch not in meta["archs"]:
                sys.exit(
                    f"LoRA `{lid}` 不適用於模型 {mid}（架構 {arch}）；"
                    f"它適用於: {', '.join(meta['archs'])}。可用 `t4img.py models` 看各 LoRA 適用模型。"
                )
            fn = meta["file"]
            st = meta["strength"] if strength is None else strength
            name = lid
        else:
            fn = Path(s).name
            if not fn.lower().endswith((".safetensors", ".gguf", ".pt", ".bin")):
                sys.exit(
                    f"未知的 LoRA `{s}`。已註冊: {', '.join(LORAS)}；"
                    "也可直接給 models/loras/ 下的檔名（例如 my_lora.safetensors:0.8）。"
                )
            if fn.startswith(".") or "/" in fn or "\\" in fn:
                sys.exit(f"不合法的 LoRA 檔名: {s}")
            st = 1.0 if strength is None else strength
            name = fn
        if st < -3 or st > 3:
            log(f"[t4img] 注意: LoRA `{name}` 強度 {st:g} 超出常見範圍 -3~3，效果可能過頭")
        out.append({"name": name, "file": fn, "strength": float(st)})
    return out


def inject_loras(workflow, loras):
    """在模型載入器與所有下游之間插入 LoraLoaderModelOnly 鏈（適用所有架構）。"""
    if not loras:
        return workflow
    wf = json.loads(json.dumps(workflow))
    loader = None
    for nid, node in wf.items():
        if node.get("class_type") in ("UnetLoaderGGUF", "UNETLoader", "CheckpointLoaderSimple"):
            loader = nid
            break
    if loader is None:
        sys.exit("內部錯誤: 工作流找不到模型載入節點，無法插入 LoRA")
    refs = []
    for nid, node in wf.items():
        for k, v in node.get("inputs", {}).items():
            if isinstance(v, list) and len(v) == 2 and str(v[0]) == str(loader) and v[1] == 0:
                refs.append((nid, k))
    next_id = max([int(k) for k in wf if str(k).isdigit()] + [0]) + 1
    prev = loader
    for i, l in enumerate(loras):
        nid = str(next_id + i)
        wf[nid] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": [prev, 0], "lora_name": l["file"], "strength_model": l["strength"]},
        }
        prev = nid
    for nid, k in refs:
        wf[nid]["inputs"][k] = [prev, 0]
    return wf


def apply_sampler_overrides(workflow, sampler=None, scheduler=None):
    """--sampler / --scheduler 覆寫：只作用在 KSampler 節點（SDXL、Z-Image、FLUX.1）。"""
    if not sampler and not scheduler:
        return workflow, False
    wf = json.loads(json.dumps(workflow))
    hit = False
    for node in wf.values():
        if node.get("class_type") == "KSampler":
            if sampler:
                node["inputs"]["sampler_name"] = sampler
            if scheduler:
                node["inputs"]["scheduler"] = scheduler
            hit = True
    return wf, hit


# --------------------------------------------------------------------------- 待命 watchdog
def keep_file(session):
    return KEEP_DIR / f"{session}.json"


def read_keep(session):
    p = keep_file(session)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_keep(session, info):
    KEEP_DIR.mkdir(parents=True, exist_ok=True)
    p = keep_file(session)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(info), encoding="utf-8")
    os.replace(tmp, p)


def drop_keep(session):
    keep_file(session).unlink(missing_ok=True)


def pid_alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def start_watchdog(session):
    """啟動獨立於本行程／對話的本機 watchdog：待命時間到就把 Colab session 關掉。"""
    info = read_keep(session) or {"session": session}
    if pid_alive(info.get("watchdog_pid")):
        return
    KEEP_DIR.mkdir(parents=True, exist_ok=True)
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "_watchdog", "--session", session], **kw)
    info["watchdog_pid"] = p.pid
    write_keep(session, info)


def watchdog_main(session):
    log_path = KEEP_DIR / f"{session}.log"

    def say(msg):
        try:
            with log_path.open("a", encoding="utf-8") as f:
                f.write(time.strftime("%m-%d %H:%M:%S ") + msg + "\n")
        except Exception:
            pass

    say(f"watchdog started pid={os.getpid()}")
    while True:
        time.sleep(WATCHDOG_POLL)
        if not keep_file(session).exists():
            say("keep file removed (stopped by hand): exit")
            return
        info = read_keep(session) or {}
        now = time.time()
        expires = info.get("expires")
        if expires is None:
            # 使用中：只要 heartbeat 還新鮮就不動；heartbeat 停了太久 => 原程序已死，視同待命結束
            if now - float(info.get("heartbeat") or 0) <= BUSY_STALE_SEC:
                continue
            say("busy heartbeat stale (process died?) -> releasing GPU")
        elif now < expires:
            continue
        r = colab("stop", "-s", session, timeout=300, check=False)
        say(f"time is up: colab stop -s {session} rc={r.returncode} out={(r.stdout or '').strip()[-160:]}")
        drop_keep(session)
        say("released")
        return


@contextmanager
def busy(session):
    """標記為使用中（待命倒數暫停）並在背景更新 heartbeat，讓 watchdog 不會在生成途中關機。"""
    info = read_keep(session) or {"session": session}
    now = time.time()
    info.update(expires=None, heartbeat=now, updated=now)
    write_keep(session, info)
    start_watchdog(session)
    stop_evt = threading.Event()

    def beat():
        while not stop_evt.wait(20):
            i = read_keep(session)
            if i and i.get("expires") is None:
                i["heartbeat"] = time.time()
                write_keep(session, i)

    th = threading.Thread(target=beat, daemon=True)
    th.start()
    try:
        yield
    finally:
        stop_evt.set()


def arm_standby(session, idle_minutes, stop_after=False):
    """使用結束：進入待命 idle_minutes 分鐘，時間到由 watchdog 自動關機。"""
    if stop_after or idle_minutes <= 0:
        active, _ = active_sessions()
        if session in active:
            log(f"🛑 立即關機: {session}")
            colab("stop", "-s", session, timeout=300, check=False)
        drop_keep(session)
        return
    active, _ = active_sessions()
    if session not in active:
        drop_keep(session)
        return
    info = read_keep(session) or {"session": session}
    now = time.time()
    info.update(expires=now + idle_minutes * 60, heartbeat=now, idle_minutes=idle_minutes, updated=now)
    write_keep(session, info)
    start_watchdog(session)
    log(f"⏸️ {session} 進入待命：{idle_minutes:g} 分鐘內沒有新工作，watchdog 會自動關機（colab stop）")
    log(f"   延長待命: t4img.py keep --session {session} --minutes 60   ／   立即關機: t4img.py stop --session {session}")


# --------------------------------------------------------------------------- 遠端操作
def setup_session(session, create=True, wanted_files=None):
    """建立／修復遠端環境；只下載 wanted_files（None=全部 MODEL_FILES，僅供明確全下載時使用）。"""
    active, _ = active_sessions()
    if session not in active:
        if not create:
            sys.exit(f"Colab session `{session}` 不在線，請先執行 t4img.py setup --model <id> --session {session}")
        log(f"🚀 建立 Colab session `{session}`（{DEFAULT_GPU} High-RAM）...")
        r = colab("new", "-s", session, "--gpu", DEFAULT_GPU, "--high-mem", timeout=900, check=False)
        if r.returncode != 0:
            sys.stderr.write((r.stdout + r.stderr)[-2000:])
            sys.exit("建立 Colab session 失敗：目前沒有可沿用的 T4 High-RAM session，且 colab new 也失敗（確認 colab 已登入、帳號有 Colab Pro 額度，或沒有其他 session 佔用 GPU 配額）")
        active, _ = active_sessions()
        if session not in active:
            sys.exit(f"colab new 結束但 session `{session}` 不在線，請用 `colab sessions` 檢查")
        log("   session 已就緒")

    script_src = (REMOTE_DIR / "setup_remote.py").read_text(encoding="utf-8")
    marker = "WANTED_FILES = None  # __WANTED_FILES__"
    if marker not in script_src:
        sys.exit("內部錯誤: remote/setup_remote.py 缺少 WANTED_FILES 佔位標記")
    if wanted_files is None:
        replacement = "WANTED_FILES = None  # 全部 MODEL_FILES"
    else:
        ordered = list(dict.fromkeys(wanted_files))
        replacement = f"WANTED_FILES = {ordered!r}"
    script_src = script_src.replace(marker, replacement)

    fd, path = tempfile.mkstemp(prefix="t4img_setup_", suffix=".py")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(script_src)
        if wanted_files is not None:
            log(f"📦 遠端環境安裝／檢查（只處理所選配套檔案 {len(set(wanted_files))} 個；ComfyUI 已裝過會自動跳過）...")
        else:
            log("📦 遠端環境安裝／檢查（ComfyUI + 全部模型；第一次約 2–3 分鐘，已裝過會自動跳過）...")
        r = colab("exec", "-s", session, "-f", path, "--timeout", "1800", timeout=2000, check=False)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    out = r.stdout + "\n" + r.stderr
    if "SETUP_DONE" not in out:
        sys.stderr.write(out[-4000:])
        sys.exit("遠端環境安裝失敗，請看上方輸出。")
    for line in out.splitlines():
        s = line.strip()
        if re.match(r"^(\[download\]|\[setup\]|GPU:|可用 UNet|可用 checkpoints|總耗時)", s):
            log("   " + s)
    return out


def upload_ref(session, local_path):
    p = Path(local_path).expanduser()
    if not p.is_file():
        sys.exit(f"找不到參考圖: {p}")
    digest = hashlib.md5(p.read_bytes()).hexdigest()[:12]  # 只當內容識別碼，非安全用途
    remote_name = f"ref_{digest}{p.suffix.lower()}"
    remote_path = f"/content/ComfyUI/input/{remote_name}"
    r = colab("upload", "-s", session, str(p), remote_path, timeout=300, check=False)
    if r.returncode != 0:
        sys.stderr.write((r.stdout + r.stderr)[-1500:])
        sys.exit(f"上傳參考圖失敗: {p}")
    log(f"[t4img] 參考圖已上傳: {p.name} -> {remote_path}")
    return remote_name


def run_workflow_remote(session, workflow, timeout):
    src = REMOTE_RUNNER.replace("__WORKFLOW_JSON__", repr(json.dumps(workflow))).replace(
        "__TIMEOUT__", str(max(30, timeout - 30))
    )
    fd, path = tempfile.mkstemp(prefix="t4img_runner_", suffix=".py")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(src)
    r = colab("exec", "-s", session, "-f", path, "--timeout", str(timeout + 60), timeout=timeout + 180, check=False)
    return r.returncode, r.stdout + "\n" + r.stderr


# --------------------------------------------------------------------------- 手動切換 LLM／ComfyUI
def require_session(session):
    active, _ = active_sessions()
    if session not in active:
        sys.exit(f"Colab session `{session}` 不在線（用 `colab sessions` 查看，或加 -s 指定其他 session）")


def stop_comfy_remote(session):
    """在遠端停用 ComfyUI 伺服器並等待 VRAM 釋放。"""
    r = colab("exec", "-s", session, "-f", str(REMOTE_DIR / "stop_comfy.py"),
              "--timeout", "150", timeout=210, check=False)
    out = r.stdout + "\n" + r.stderr
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("COMFY_"):
            log("   " + s)
    if "COMFY_STOPPED" not in out and "COMFY_NOT_RUNNING" not in out:
        sys.stderr.write(out[-2500:])
        sys.exit("停用 ComfyUI 失敗，請看上方輸出。")
    return out


def run_llm_ctl_remote(session, mode):
    """把 remote/llm_ctl.py 的 __LLM_MODE__ 換成 stop/start 後在遠端執行。"""
    src = (REMOTE_DIR / "llm_ctl.py").read_text(encoding="utf-8").replace("__LLM_MODE__", mode)
    fd, path = tempfile.mkstemp(prefix="t4img_llmctl_", suffix=".py")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(src)
    try:
        r = colab("exec", "-s", session, "-f", path, "--timeout", "300", timeout=360, check=False)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    out = r.stdout + "\n" + r.stderr
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("LLM_"):
            log("   " + s)
    return out


def cmd_llm_off(args):
    """手動停用 llama-server（保留 tunnel；不設定待命 watchdog）。"""
    session = args.session
    require_session(session)
    log(f"⏹ 停用 llama-server（session={session}；保留 tunnel，釋放 VRAM 給生圖用）...")
    out = run_llm_ctl_remote(session, "stop")
    if "LLM_STOPPED" not in out and "LLM_NOT_RUNNING" not in out:
        sys.stderr.write(out[-2500:])
        sys.exit("停用 llama-server 失敗，請看上方輸出。")
    log("✅ llama-server 已停用；現在可用 generate 生圖（ComfyUI 會自動啟動）。")


def cmd_llm_on(args):
    """手動啟用 llama-server：先停用 ComfyUI 釋放 VRAM，再啟動 llama-server。"""
    session = args.session
    require_session(session)
    log(f"⏹ 先停用 ComfyUI 釋放 VRAM（session={session}）...")
    stop_comfy_remote(session)
    log(f"▶ 啟用 llama-server（session={session}）...")
    out = run_llm_ctl_remote(session, "start")
    if "LLM_READY" not in out:
        sys.stderr.write(out[-2500:])
        sys.exit("啟用 llama-server 失敗，請看上方輸出。")
    log("✅ llama-server 已啟用並通過 tunnel／API 檢查。")


def cmd_comfy_stop(args):
    """手動停用 ComfyUI 伺服器（不影響 llama-server）。"""
    session = args.session
    require_session(session)
    log(f"⏹ 停用 ComfyUI 伺服器（session={session}）...")
    stop_comfy_remote(session)
    log("✅ ComfyUI 已停用（或本來就沒在跑）。")


def probe_remote(session):
    mf = []
    for sub in ("unet", "clip", "vae", "checkpoints", "loras"):
        mf.append((sub, [(e[5] if len(e) > 5 else os.path.basename(e[1])) for e in MODEL_FILES if e[2] == sub]))
    code = REMOTE_PROBE.replace("__MODEL_FILES__", repr(mf))
    fd, path = tempfile.mkstemp(prefix="t4img_probe_", suffix=".py")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(code)
    r = colab("exec", "-s", session, "-f", path, "--timeout", "60", timeout=120, check=False)
    out = r.stdout + "\n" + r.stderr
    m = re.search(r"^PROBE_JSON (.+)$", out, flags=re.M)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


# --------------------------------------------------------------------------- 子指令
def cmd_models(args):
    log(models_table())
    log("")
    log("常用別名: dev / abliterated / schnell / krea / kontext / realvis / juggernaut / anime / zimage / zimage-abliterated / klein / klein-edit")
    log("")
    log("LoRA（generate 加 --lora 名稱[:強度]，可重複疊加）：")
    log(loras_table())
    log("")
    log("LoRA 例: --model flux-krea --lora krea-realism:0.8 --lora antiblur:0.6")
    log("提醒: 若使用者沒有指定模型，請先詢問使用者要選哪一個（不要自行預設）。")
    log("準備環境: python3 t4img.py setup --model <id>[,<id>]（只下載所選模型的配套檔案；--all 才會全部下載）")
    log("用法: python3 t4img.py generate \"prompt\" --model <id> [--ref 參考圖] [--lora NAME[:STR] ...] [--seed N] ...")


def _finish_session(session, args):
    """結束時決定是否進入待命自動關機；手動管理的共用 session（預設 qwen4）不自動關機。"""
    no_standby = getattr(args, "no_standby", False) or session == DEFAULT_LLM_SESSION
    if no_standby:
        drop_keep(session)
        why = "--no-standby" if getattr(args, "no_standby", False) else "共用／手動管理 session"
        log(f"ℹ️ {session} 不設定待命自動關機（{why}）；請自行用 llm-on / stop 管理。")
    else:
        arm_standby(session, args.idle_minutes, args.stop_after)


def cmd_setup(args):
    # ---- 先選模型，再只下載所選模型的配套檔案（不再預設下載全部）
    selected_loras = list(args.lora or [])
    if args.all:
        selected_models = list(MODELS)
        selected_loras = list(LORAS)
    elif args.model:
        selected_models = resolve_model_choices(args.model)
    elif sys.stdin.isatty():
        log(models_table())
        log("")
        log("請選擇要準備的模型（可多個，逗號分隔；只會下載所選模型的配套檔案）：")
        for i, mid in enumerate(MODELS, 1):
            log(f"  {i}. {mid:<28} {MODELS[mid]['label']}")
        try:
            ans = input("編號或模型 id（直接 Enter 取消）: ").strip()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if not ans:
            sys.exit("已取消（未選擇模型）")
        selected_models = resolve_model_choices([ans])
    else:
        sys.stderr.write(
            "缺少 --model：請先列出模型讓使用者選擇，再執行 `t4img.py setup --model <模型id>`"
            "（可多個、逗號分隔；只下載所選模型配套檔案；要全部下載請加 --all）。\n\n"
            + models_table() + "\n"
        )
        sys.exit(2)
    wanted = collect_wanted_files(selected_models, selected_loras)
    log("🎯 準備模型: " + ", ".join(selected_models)
        + (f"；LoRA: {', '.join(selected_loras)}" if selected_loras else "")
        + f"（配套檔案 {len(wanted)} 個: {', '.join(wanted)}）")

    session, reused = resolve_target_session(args.session)
    if reused:
        args.no_standby = True
    try:
        with busy(session):
            setup_session(session, create=True, wanted_files=wanted)
    finally:
        _finish_session(session, args)
    log("✅ 環境就緒。接著可執行: python3 t4img.py generate \"prompt\" --model " + selected_models[0])


def cmd_generate(args):
    # ---- 解析模型（必填；由呼叫的 agent 先請使用者選）
    if not args.model and sys.stdin.isatty():
        # 直接由人在終端執行時：印出模型表並提示選擇
        ids = list(MODELS)
        log(models_table())
        log("")
        for i, mid in enumerate(ids, 1):
            log(f"  {i}. {mid} — {MODELS[mid]['desc']}")
        try:
            ans = input("請選擇模型編號或 id（直接 Enter 取消）: ").strip()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if not ans:
            sys.exit("已取消（未選擇模型）")
        if ans.isdigit() and 1 <= int(ans) <= len(ids):
            args.model = ids[int(ans) - 1]
        else:
            args.model = ans
    mid = resolve_model(args.model)
    if not args.model:
        sys.stderr.write("缺少 --model。可用模型如下，請先詢問使用者要選哪一個：\n\n" + models_table() + "\n")
        sys.exit(2)
    if not mid:
        sys.stderr.write(f"未知的模型 `{args.model}`。可用模型：\n\n" + models_table() + "\n")
        sys.exit(2)
    meta = MODELS[mid]

    # ---- 提示詞
    prompt = args.prompt
    if args.prompt_file:
        prompt = Path(args.prompt_file).expanduser().read_text(encoding="utf-8").strip()
    if not prompt:
        sys.exit("請提供提示詞（positional prompt 或 --prompt-file）")

    # ---- 參考圖檢查
    if meta["needs_ref"] and not args.ref:
        sys.exit(f"模型 {mid} 需要參考圖：請加 --ref <參考圖路徑>")
    if args.ref and not meta["needs_ref"]:
        log(f"[t4img] 注意: {mid} 是文生圖模型，--ref 參考圖不會被使用（需要看圖請用 --model flux-kontext 或 flux2-klein-edit）")

    # ---- 尺寸 / 步數 / guidance / seed
    w, h = meta["size"]
    if args.size:
        m = re.match(r"^\s*(\d+)\s*[xX:×]\s*(\d+)\s*$", args.size)
        if not m:
            sys.exit("--size 格式請用 寬x高，例如 1344x768")
        w, h = int(m.group(1)), int(m.group(2))
    if args.width is not None:
        w = args.width
    if args.height is not None:
        h = args.height

    if w % 16 or h % 16:
        sys.exit("寬高必須是 16 的倍數")
    if not (256 <= w <= 2048 and 256 <= h <= 2048):
        sys.exit("寬高請在 256 ~ 2048 之間（T4 15GB 建議 1024x1024 或 1344x768，勿超過約 1.4MP）")
    if args.batch < 1:
        sys.exit("--batch 至少為 1")

    steps = args.steps if args.steps is not None else meta["steps"]
    guidance = None
    if meta["has_guidance"]:
        guidance = args.guidance if args.guidance is not None else meta["guidance"]
    cfg = None
    if not meta["has_guidance"]:
        cfg = float(args.cfg if args.cfg is not None else meta.get("cfg", 1.0))
    elif args.cfg is not None:
        log(f"[t4img] 注意: {mid} 使用 FluxGuidance（--guidance），--cfg 不適用，已忽略")
    negative = args.negative if args.negative is not None else meta.get("negative", "")
    arch = meta.get("arch", "flux")
    loras = parse_lora_specs(args.lora, mid, arch)
    wanted_files = collect_wanted_files([mid])
    catalog_names = _catalog_names()
    for l in loras:
        if l["file"] in catalog_names and l["file"] not in wanted_files:
            wanted_files.append(l["file"])
    sampler_ov, scheduler_ov = args.sampler, args.scheduler
    if (sampler_ov or scheduler_ov) and meta.get("scheduler") == "Flux2Scheduler":
        log(f"[t4img] 注意: {mid} 由 Flux2Scheduler／固定 euler 採樣，--sampler/--scheduler 不適用，已忽略")
        sampler_ov = scheduler_ov = None
    seed = args.seed if args.seed is not None else random.randint(0, 2 ** 31 - 1)

    tpl_path = WORKFLOWS_DIR / meta["template"]
    tpl = json.loads(tpl_path.read_text(encoding="utf-8"))
    if args.negative and "__NEGATIVE__" not in tpl_path.read_text(encoding="utf-8"):
        log(f"[t4img] 注意: {mid} 不使用自訂負向提示詞，--negative 已忽略")
    prefix = f"flux/{mid}_{seed}"
    values = {
        "__PROMPT__": prompt,
        "__NEGATIVE__": negative,
        "__WIDTH__": w,
        "__HEIGHT__": h,
        "__BATCH__": args.batch,
        "__SEED__": seed,
        "__STEPS__": steps,
        "__PREFIX__": prefix,
    }
    if meta["has_guidance"]:
        values["__GUIDANCE__"] = guidance
    if cfg is not None:
        values["__CFG__"] = cfg
    if meta["needs_ref"]:
        values["__IMAGE__"] = "REF_IMAGE_UPLOADED_AT_RUN" if args.dry_run else "__UPLOAD_LATER__"

    def build_wf():
        wf = fill_template(tpl, values)
        wf, _ = apply_sampler_overrides(wf, sampler_ov, scheduler_ov)
        return inject_loras(wf, loras)

    workflow = build_wf()

    if args.dry_run:
        log(json.dumps(workflow, ensure_ascii=False, indent=1))
        return

    session, reused = resolve_target_session(args.session)
    if reused:
        args.no_standby = True
    out_dir = Path(args.out).expanduser()
    idle_minutes = args.idle_minutes

    header = f"[t4img] model={mid} steps={steps}"
    if meta["has_guidance"]:
        header += f" guidance={guidance:g}"
    elif cfg is not None:
        header += f" cfg={cfg:g}"
    if meta.get("sampler") and meta.get("scheduler") != "Flux2Scheduler":
        header += f" sampler={sampler_ov or meta['sampler']}/{scheduler_ov or meta.get('scheduler')}"
    header += f" size={w}x{h} batch={args.batch} seed={seed}"
    if loras:
        header += " loras=" + ",".join(f"{l['name']}:{l['strength']:g}" for l in loras)
    if args.ref and meta["needs_ref"]:
        header += f" ref={args.ref}"
    log(header)

    local_files = []
    try:
        with busy(session):
            active, _ = active_sessions()
            if session not in active:
                setup_session(session, create=True, wanted_files=wanted_files)

            if meta["needs_ref"]:
                remote_image = upload_ref(session, args.ref)
                values["__IMAGE__"] = remote_image
                workflow = build_wf()

            out = ""
            parsed = False
            ensured_assets = False
            for attempt in range(1, 4):
                rc, out = run_workflow_remote(session, workflow, args.timeout)
                if "COMFY_NOT_RUNNING" in out or "COMFY_NOT_INSTALLED" in out:
                    log("[t4img] ComfyUI 未在線，嘗試啟動伺服器...")
                    sr = colab("exec", "-s", session, "-f", str(REMOTE_DIR / "start_comfy.py"),
                               "--timeout", "300", timeout=360, check=False)
                    sout = sr.stdout + "\n" + sr.stderr
                    if "SERVER_READY" in sout:
                        log("   " + [l for l in sout.splitlines() if "SERVER_READY" in l][0])
                        continue
                    if "COMFY_NOT_INSTALLED" in sout or attempt == 1:
                        setup_session(session, create=False, wanted_files=wanted_files)
                        continue
                    sys.stderr.write(sout[-2500:])
                    sys.exit("無法啟動遠端 ComfyUI")
                if not ensured_assets and (
                    "value_not_in_list" in out or any(n in out for n in wanted_files)
                ) and (rc != 0 or "SUBMIT_ERROR" in out or "NODE_ERRORS" in out):
                    log("[t4img] 遠端缺少所選模型／LoRA 的檔案，補下載配套檔案後重試...")
                    setup_session(session, create=False, wanted_files=wanted_files)
                    ensured_assets = True
                    continue
                parsed = True
                break
            if not parsed:
                sys.exit("無法連線到遠端 ComfyUI")

            saved = re.findall(r"^SAVED (.+)$", out, flags=re.M)
            m_status = re.search(r"^STATUS (\S+) elapsed_sec ([\d.]+)", out, flags=re.M)
            if rc != 0 or not saved:
                sys.stderr.write(out[-4000:])
                sys.exit("遠端生成失敗，請看上方訊息。")

            elapsed = float(m_status.group(2)) if m_status else None
            log(f"[t4img] 遠端生成完成: {len(saved)} 張" + (f"，耗時 {elapsed:g} 秒" if elapsed is not None else ""))

            out_dir.mkdir(parents=True, exist_ok=True)
            for remote in saved:
                local = out_dir / Path(remote).name
                ok = False
                for _ in range(2):
                    d = colab("download", "-s", session, remote, str(local), timeout=600, check=False)
                    if d.returncode == 0 and local.is_file():
                        ok = True
                        break
                if not ok:
                    log(f"[t4img] ⚠️ 下載失敗: {remote}")
                    continue
                local_files.append(str(local.resolve()))
                rec = {
                    "tool": "colab-t4-imagegen",
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "file": local.name,
                    "prompt": prompt,
                    "negative": negative,
                    "model": mid,
                    "model_label": meta["label"],
                    "seed": seed,
                    "steps": steps,
                    "width": w,
                    "height": h,
                    "batch": args.batch,
                    "session": session,
                    "elapsed_sec": elapsed,
                }
                if meta["has_guidance"]:
                    rec["guidance"] = guidance
                elif cfg is not None:
                    rec["cfg"] = cfg
                if meta.get("sampler") and meta.get("scheduler") != "Flux2Scheduler":
                    rec["sampler"] = sampler_ov or meta["sampler"]
                    rec["scheduler"] = scheduler_ov or meta.get("scheduler")
                if loras:
                    rec["loras"] = loras
                if meta["needs_ref"]:
                    rec["ref"] = str(Path(args.ref).expanduser().resolve())
                local.with_suffix(".json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")

            log(f"[t4img] 已下載 {len(local_files)} 張到 {out_dir.resolve()}:")
            for f in local_files:
                log("   " + f)
            if not local_files:
                sys.exit(1)
    finally:
        _finish_session(session, args)


def cmd_sessions(args):
    active, raw = active_sessions()
    log(raw if raw else "（目前沒有 Colab session 在線）")
    if not KEEP_DIR.exists():
        return
    now = time.time()
    for f in sorted(KEEP_DIR.glob("*.json")):
        try:
            info = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        s = info.get("session", f.stem)
        alive = pid_alive(info.get("watchdog_pid"))
        wd = "watchdog 運行中" if alive else "watchdog 未運行"
        exp = info.get("expires")
        if exp is None:
            log(f"⏸️ {s}: 使用中（heartbeat {now - float(info.get('heartbeat') or 0):.0f} 秒前；{wd}）")
        elif exp > now:
            log(f"⏸️ {s}: 待命中，約 {(exp - now) / 60:.1f} 分鐘後自動關機（{wd}）")
        else:
            log(f"⏳ {s}: 待命時間已到，watchdog 即將關機（{wd}）")


def cmd_keep(args):
    active, _ = active_sessions()
    if args.session not in active:
        sys.exit(f"後端 session `{args.session}` 不在線，無法延長待命。")
    minutes = max(0.5, min(float(args.minutes), MAX_KEEP_MIN))
    now = time.time()
    info = read_keep(args.session) or {"session": args.session}
    info.update(expires=now + minutes * 60, heartbeat=now, idle_minutes=minutes, updated=now)
    write_keep(args.session, info)
    start_watchdog(args.session)
    log(f"⏸️ {args.session} 再保留 {minutes:g} 分鐘；之後沒有新工作就自動關機（上限 {MAX_KEEP_MIN} 分鐘）")


def cmd_stop(args):
    active, _ = active_sessions()
    if args.all:
        targets = list(active)
    elif args.session:
        targets = [args.session]
    else:
        sys.exit("請指定 --session <名稱> 或 --all")
    for n in targets:
        if n in active:
            r = colab("stop", "-s", n, timeout=300, check=False)
            log(f"🛑 {n}: " + ((r.stdout or "").strip() or (r.stderr or "").strip())[-200:])
        elif args.session:
            log(f"（{n} 不在線，略過）")
        drop_keep(n)
    for f in list(KEEP_DIR.glob("*.json")) if KEEP_DIR.exists() else []:
        drop_keep(f.stem)


def cmd_status(args):
    session = args.session
    log("colab CLI:", colab_bin())
    token = Path.home() / ".config" / "colab-cli" / "token.json"
    log("登入 token:", "存在" if token.exists() else "找不到（請先登入 colab）")
    u = colab("usage", timeout=120, check=False)
    for line in (u.stdout + u.stderr).strip().splitlines()[:5]:
        log("usage:", line)
    active, raw = active_sessions()
    log("")
    log("Colab sessions:")
    log(raw if raw else "（沒有）")
    log("")
    if session not in active:
        reusable = next(
            (name for name, line in session_rows(raw)
             if re.search(r"hardware:\s*t4\b", line.lower()) and "high-ram" in line.lower()),
            None,
        )
        if reusable:
            log(f"skill session `{session}`: 不在線（但偵測到現有 T4 High-RAM session `{reusable}`，generate／setup 會直接沿用）")
        else:
            log(f"skill session `{session}`: 不在線")
        return
    info = read_keep(session) or {}
    exp = info.get("expires")
    if exp is None and info:
        log(f"skill 狀態: 使用中（heartbeat {time.time() - float(info.get('heartbeat') or 0):.0f} 秒前）")
    elif exp:
        log(f"skill 狀態: 待命中，約 {max(0, exp - time.time()) / 60:.1f} 分鐘後自動關機；watchdog {'運行中' if pid_alive(info.get('watchdog_pid')) else '未運行'}")
    else:
        log("skill 狀態: 尚未設定待命 watchdog")

    p = probe_remote(session)
    if not p:
        log("遠端探測失敗（colab exec 沒回應）")
        return
    log("遠端探測:")
    for k in ("comfyui", "gpu", "ram", "disk_content"):
        if k in p:
            log(f"  {k}: {p[k]}")
    model_sizes = p.get("models", {})
    ready, partial, absent = [], [], []
    for mid in MODELS:
        assets = model_asset_files(mid)
        missing = [a for a in assets if model_sizes.get(a) is None]
        if not missing:
            ready.append(mid)
        elif len(missing) == len(assets):
            absent.append(mid)
        else:
            partial.append((mid, missing))
    log("  模型已就緒:", ", ".join(ready) if ready else "（無）")
    for mid, miss in partial:
        log(f"  ⚠️ {mid}: 缺少 {', '.join(miss)}（setup --model {mid} 補齊）")
    if absent:
        log("  尚未下載的模型:", ", ".join(absent), "→ 用 `setup --model <id>` 只下載所選模型")


# --------------------------------------------------------------------------- CLI
def build_parser():
    ap = argparse.ArgumentParser(
        prog="t4img.py",
        description="Colab T4 High-RAM（ComfyUI + GGUF）多模型多 LoRA 產圖 CLI；用完待命 15 分鐘自動關機。",
        epilog='例: python3 t4img.py generate "a cat astronaut" --model z-image-turbo；python3 t4img.py generate "add glasses" --model flux-kontext --ref img.jpg；--model flux-krea --lora krea-realism:0.8 --lora antiblur:0.6',
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("models", help="列出可用模型與 LoRA（第一次使用／使用者沒指定模型時先看這個）")

    s = sub.add_parser("setup", help="建立／修復 Colab T4 High-RAM session、安裝 ComfyUI 並只下載所選模型的配套檔案")
    s.add_argument("-s", "--session", default=DEFAULT_SESSION, help=f"Colab session 名稱（預設 {DEFAULT_SESSION}）")
    s.add_argument("-m", "--model", action="append", default=None, metavar="ID[,ID...]",
                   help="要準備的模型 id（可多個、可重複或逗號分隔；只下載該模型的配套檔案）")
    s.add_argument("--lora", action="append", default=None, metavar="NAME[:STRENGTH]",
                   help="一併下載的 LoRA（可重複）")
    s.add_argument("--all", action="store_true", help="下載全部模型與 LoRA（約 90GB；通常不需要）")
    s.add_argument("--idle-minutes", type=float, default=DEFAULT_IDLE_MIN, help=f"結束後待命分鐘數，0=立即關（預設 {DEFAULT_IDLE_MIN}）")
    s.add_argument("--stop-after", action="store_true", help="做完馬上關機")
    s.add_argument("--no-standby", action="store_true", help="結束後不進入待命、不啟動自動關機 watchdog（共用 session 用）")

    g = sub.add_parser("generate", help="產圖（文生圖，或參考圖模型 flux-kontext / flux2-klein-edit）")
    g.add_argument("prompt", nargs="?", help="正向提示詞（英文最佳；動漫模型可用 Danbooru 標籤）")
    g.add_argument("--prompt-file", default=None, help="從文字檔讀取提示詞（取代 positional prompt）")
    g.add_argument("-m", "--model", default=None, help="模型 id（必填；完整清單見 models 指令，可用別名 dev/schnell/krea/kontext/realvis/juggernaut/anime/zimage/klein/klein-edit）")
    g.add_argument("--ref", default=None, help="參考圖路徑（flux-kontext / flux2-klein-edit 必填；會自動上傳到 VM）")
    g.add_argument("--lora", action="append", default=None, metavar="NAME[:STRENGTH]", help="疊加 LoRA（可重複）：已註冊 id 或 models/loras/ 檔名，如 krea-realism:0.8、antiblur:0.6、detail-tweaker:1.0")
    g.add_argument("--negative", default=None, help="負向提示詞（不指定就用模型預設：SDXL 有預設、Flux/Flux.2/Z-Image 通常留空）")
    g.add_argument("--size", default=None, help="尺寸 寬x高，如 1024x1024、1344x768、832x1216（16 的倍數；flux2-klein-edit 忽略並跟隨參考圖）")
    g.add_argument("-W", "--width", type=int, default=None, help="寬度（16 的倍數）")
    g.add_argument("-H", "--height", type=int, default=None, help="高度（16 的倍數）")
    g.add_argument("--steps", type=int, default=None, help="步數（各模型預設：schnell 4 / klein 4 / zimage 8 / dev 20 / kontext 20 / krea 28 / sdxl 28-30）")
    g.add_argument("--guidance", type=float, default=None, help="FluxGuidance（flux-dev 3.5 / krea 4.5 / kontext 2.5；schnell 無）")
    g.add_argument("--cfg", type=float, default=None, help="CFG（SDXL 5.0 / z-image 1.0 / flux2-klein 1.0；Flux 用 --guidance 不用這個）")
    g.add_argument("--sampler", default=None, help="覆寫 sampler（SDXL/Z-Image/FLUX.1 的 KSampler，如 dpmpp_2m、euler、res_multistep）")
    g.add_argument("--scheduler", default=None, help="覆寫 scheduler（如 karras、sgm_uniform、simple、normal）")
    g.add_argument("--seed", type=int, default=None, help="隨機種子（不指定則隨機；要重現／微調時指定）")
    g.add_argument("-n", "--batch", type=int, default=1, help="一次生成張數（預設 1）")
    g.add_argument("-s", "--session", default=DEFAULT_SESSION, help=f"Colab session 名稱（預設 {DEFAULT_SESSION}）")
    g.add_argument("-o", "--out", default="outputs", help="本機輸出資料夾（預設 ./outputs）")
    g.add_argument("--timeout", type=int, default=1200, help="遠端生成逾時秒數（預設 1200）")
    g.add_argument("--idle-minutes", type=float, default=DEFAULT_IDLE_MIN, help=f"完成後待命分鐘數；0=立即關（預設 {DEFAULT_IDLE_MIN}）")
    g.add_argument("--stop-after", action="store_true", help="完成後立即關機，不待命")
    g.add_argument("--no-standby", action="store_true", help="完成後不進入待命、不啟動自動關機 watchdog（共用 session 用）")
    g.add_argument("--dry-run", action="store_true", help="只印出將送出的 ComfyUI workflow，不執行")

    sub.add_parser("sessions", help="列出 Colab session 與待命倒數")

    k = sub.add_parser("keep", help="延長待命時間（最多 240 分鐘）")
    k.add_argument("--session", default=DEFAULT_SESSION)
    k.add_argument("--minutes", type=float, required=True)

    st = sub.add_parser("stop", help="立即關機（--session 指定或 --all 全部）")
    st.add_argument("--session", default=None)
    st.add_argument("--all", action="store_true")

    stt = sub.add_parser("status", help="檢查 colab 登入、餘額、session、遠端 GPU/模型狀態")
    stt.add_argument("--session", default=DEFAULT_SESSION)

    # 共用 T4 手動切換：llama-server ↔ ComfyUI（不動待命 watchdog，使用者自己決定何時開關）
    lo = sub.add_parser("llm-off", aliases=["llm-stop", "pause-llm"],
                        help="手動停用 llama-server（保留 tunnel，釋放 VRAM 給生圖用）")
    lo.add_argument("-s", "--session", default=DEFAULT_LLM_SESSION,
                    help=f"Colab session 名稱（預設 {DEFAULT_LLM_SESSION}）")
    ln = sub.add_parser("llm-on", aliases=["llm-start", "resume-llm"],
                        help="手動啟用 llama-server（先停用 ComfyUI 釋放 VRAM，再啟動並檢查 tunnel/API）")
    ln.add_argument("-s", "--session", default=DEFAULT_LLM_SESSION,
                    help=f"Colab session 名稱（預設 {DEFAULT_LLM_SESSION}）")
    cs = sub.add_parser("comfy-stop", aliases=["stop-comfy"],
                        help="手動停用 ComfyUI 伺服器（釋放 VRAM，不影響 llama-server）")
    cs.add_argument("-s", "--session", default=DEFAULT_LLM_SESSION,
                    help=f"Colab session 名稱（預設 {DEFAULT_LLM_SESSION}）")
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # 內部 watchdog 模式（不列入說明，由 start_watchdog 以分離程序啟動）
    if argv and argv[0] == "_watchdog":
        rest = argv[1:]
        session = rest[rest.index("--session") + 1] if "--session" in rest else DEFAULT_SESSION
        watchdog_main(session)
        return
    known = {
        "models", "setup", "generate", "sessions", "keep", "stop", "status",
        "llm-off", "llm-stop", "pause-llm", "llm-on", "llm-start", "resume-llm",
        "comfy-stop", "stop-comfy",
    }
    # 簡寫：t4img.py "prompt ..." 或 t4img.py --model x "prompt" 都當 generate
    if argv and argv[0] not in known and argv[0] not in ("-h", "--help"):
        argv.insert(0, "generate")
    args = build_parser().parse_args(argv)

    if args.cmd == "models":
        cmd_models(args)
    elif args.cmd == "setup":
        cmd_setup(args)
    elif args.cmd == "generate":
        cmd_generate(args)
    elif args.cmd == "sessions":
        cmd_sessions(args)
    elif args.cmd == "keep":
        cmd_keep(args)
    elif args.cmd == "stop":
        cmd_stop(args)
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd in ("llm-off", "llm-stop", "pause-llm"):
        cmd_llm_off(args)
    elif args.cmd in ("llm-on", "llm-start", "resume-llm"):
        cmd_llm_on(args)
    elif args.cmd in ("comfy-stop", "stop-comfy"):
        cmd_comfy_stop(args)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        # 例如 `t4img.py models | head`：安靜結束，不印 traceback
        try:
            sys.stdout.close()
        except Exception:
            pass
        os._exit(0)
