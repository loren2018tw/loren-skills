#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
colab-t4-imagegen — 在 Colab VM 上啟動 (或確認) ComfyUI 伺服器。

由本機 CLI 呼叫 (t4img.py generate 偵測到 ComfyUI 不在線時會自動執行):
    colab exec -s <session> -f remote/start_comfy.py --timeout 300

輸出:
  SERVER_READY (...)    成功（已在執行或剛啟動）
  COMFY_NOT_INSTALLED   /content/ComfyUI 不存在，需先執行 setup_remote.py
  SERVER_FAILED         啟動逾時或失敗（附 log 尾段）
"""
import json
import os
import subprocess
import time
import urllib.request

COMFY_DIR = "/content/ComfyUI"
LOG = "/content/comfyui.log"
SERVER = "http://127.0.0.1:8188"


def server_stats(timeout=3):
    try:
        with urllib.request.urlopen(SERVER + "/system_stats", timeout=timeout) as r:
            return json.load(r)
    except Exception:
        return None


def main():
    stats = server_stats()
    if stats:
        dev = stats["devices"][0]
        print("SERVER_READY (already running) gpu=%s vram=%.1fGB" % (dev["name"], dev["vram_total"] / 1e9))
        return

    if not os.path.isfile(COMFY_DIR + "/main.py"):
        print("COMFY_NOT_INSTALLED")
        raise SystemExit(2)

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

    for _ in range(120):
        time.sleep(2)
        stats = server_stats()
        if stats:
            break
    if not stats:
        print("SERVER_FAILED")
        print(subprocess.run(f"tail -40 {LOG}", shell=True, capture_output=True, text=True).stdout)
        raise SystemExit(1)

    dev = stats["devices"][0]
    print("SERVER_READY gpu=%s vram=%.1fGB" % (dev["name"], dev["vram_total"] / 1e9))


if __name__ == "__main__":
    main()
