#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
colab-t4-imagegen — 在 Colab VM 上停用 ComfyUI 伺服器並釋放 VRAM。

由本機 CLI 呼叫:
    colab exec -s <session> -f remote/stop_comfy.py --timeout 150
    （或 t4img.py comfy-stop / t4img.py llm-on 內部呼叫）

輸出:
  COMFY_NOT_RUNNING vram=...         ComfyUI 沒有在執行
  COMFY_STOPPED pids=... vram=...    已停止並確認 VRAM 釋放
"""
import os
import signal
import subprocess
import time


def sh(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 1, "ERR " + repr(e)


def gpu_line():
    rc, out = sh("nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader")
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    return lines[0] if lines else "n/a"


def comfy_pids():
    """找出正在執行的 ComfyUI python 程序（避免把含關鍵字的 shell 也算進去）。"""
    pids = []
    try:
        entries = os.listdir("/proc")
    except Exception:
        return pids
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == os.getpid():
            continue
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as f:
                parts = [p.decode("utf-8", "replace") for p in f.read().split(b"\0") if p]
        except Exception:
            continue
        if not parts:
            continue
        exe = os.path.basename(parts[0]).lower()
        if "python" not in exe:
            continue
        if not any(a == "ComfyUI/main.py" or a.endswith("/ComfyUI/main.py") for a in parts[1:]):
            continue
        try:
            with open("/proc/%d/stat" % pid, "r") as f:
                state = f.read().split(") ", 1)[1].split()[0]
            if state == "Z":
                continue
        except Exception:
            pass
        pids.append(pid)
    return pids


def wait_vram_free(limit_mib=1200, max_secs=45):
    t0 = time.time()
    while time.time() - t0 < max_secs:
        rc, out = sh("nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1")
        try:
            if int(out.strip()) < limit_mib:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def main():
    pids = comfy_pids()
    if not pids:
        print("COMFY_NOT_RUNNING vram=" + gpu_line(), flush=True)
        return
    t0 = time.time()
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    while time.time() - t0 < 20:
        time.sleep(1)
        if not comfy_pids():
            break
    for pid in comfy_pids():
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
    time.sleep(1)
    free = wait_vram_free()
    print(
        "COMFY_STOPPED pids=%s vram=%s free=%s took=%.1fs"
        % (pids, gpu_line(), free, time.time() - t0),
        flush=True,
    )


if __name__ == "__main__":
    main()
