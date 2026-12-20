#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
colab-t4-imagegen — 在 Colab VM 上手動停用／啟用本機 llama-server（與 colab-t4-qwen4 相同佈局）。

由本機 CLI 呼叫（t4img.py 會把 __LLM_MODE__ 換成 stop 或 start 再執行）:
    colab exec -s <session> -f <temp.py> --timeout 300

MODE:
  stop   停止 llama-server（保留 cloudflared tunnel），等待 VRAM 釋放
  start  啟動 /content/serve.sh 的 llama-server，確認 tunnel 並檢查 /v1/models

輸出:
  LLM_NOT_RUNNING vram=...
  LLM_STOPPED vram=...
  LLM_STARTED secs=... vram=...
  LLM_TUNNEL url=... (...)
  LLM_API http=... model_listed=...
  LLM_READY url=... model=... port=...
  LLM_FAILED ...
"""
import json
import os
import re
import shlex
import subprocess
import time
import urllib.error
import urllib.request

MODE = "__LLM_MODE__"

SERVE_SH = "/content/serve.sh"
TUNNEL_SH = "/content/tunnel.sh"
LLAMA_LOG = "/content/llama.log"
LLAMA_PID = "/content/llama.pid"
KEY_FILE = "/content/api_key.txt"
TUNNEL_LOG = "/content/cloudflared.log"
TUNNEL_OUT = "/content/tunnel_run.log"
TUNNEL_PID = "/content/tunnel.pid"
CLOUDFLARED = "/usr/local/bin/cloudflared"
DEFAULT_PORT = 8000
DEFAULT_ALIAS = "qwen4-35b-a3b-uncensored"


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


def serve_info():
    port, alias = DEFAULT_PORT, DEFAULT_ALIAS
    try:
        txt = open(SERVE_SH, "r", encoding="utf-8", errors="replace").read()
        toks = shlex.split(txt.replace("\\\n", " "))
        for i, t in enumerate(toks):
            if t == "--port" and i + 1 < len(toks) and toks[i + 1].isdigit():
                port = int(toks[i + 1])
            elif t == "--alias" and i + 1 < len(toks):
                alias = toks[i + 1]
    except Exception:
        pass
    return port, alias


def llama_pids():
    rc, out = sh("pgrep -x llama")
    pids = []
    for x in out.split():
        if not x.isdigit():
            continue
        pid = int(x)
        try:
            with open("/proc/%d/stat" % pid, "r") as f:
                state = f.read().split(") ", 1)[1].split()[0]
            if state != "Z":
                pids.append(pid)
        except Exception:
            pass
    return pids


def health(port, timeout=3):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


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


def stop_llama():
    if not llama_pids():
        print("LLM_NOT_RUNNING vram=" + gpu_line(), flush=True)
        return True
    t0 = time.time()
    sh("pkill -x llama")
    while time.time() - t0 < 60:
        time.sleep(1)
        if not llama_pids():
            break
    still = llama_pids()
    if still:
        sh("pkill -9 -x llama")
        time.sleep(1)
    wait_vram_free()
    print("LLM_STOPPED vram=%s took=%.1fs" % (gpu_line(), time.time() - t0), flush=True)
    return not llama_pids()


def start_llama(port):
    if not os.path.isfile(SERVE_SH):
        print("LLM_FAILED no-serve-sh: 找不到 %s" % SERVE_SH, flush=True)
        return False
    logf = open(LLAMA_LOG, "a")
    p = subprocess.Popen(
        ["bash", SERVE_SH],
        stdin=subprocess.DEVNULL,
        stdout=logf,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    with open(LLAMA_PID, "w") as f:
        f.write(str(p.pid))
    t0 = time.time()
    while time.time() - t0 < 180:
        time.sleep(1)
        if health(port):
            print("LLM_STARTED secs=%.1f vram=%s" % (time.time() - t0, gpu_line()), flush=True)
            return True
        if p.poll() is not None:
            print("LLM_FAILED llama-server 提前結束 rc=%s" % p.returncode, flush=True)
            return False
    print("LLM_FAILED llama-server 啟動逾時（180s）", flush=True)
    return False


def tunnel_pids():
    rc, out = sh("pgrep -x cloudflared")
    return [int(x) for x in out.split() if x.isdigit()]


def tunnel_url():
    try:
        txt = open(TUNNEL_LOG, "r", errors="replace").read()
    except Exception:
        return None
    ms = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", txt)
    return ms[-1] if ms else None


def ensure_tunnel():
    pids = tunnel_pids()
    url = tunnel_url()
    if pids and url:
        return url, "已在執行"
    if pids:
        sh("pkill -x cloudflared")
        time.sleep(1)
    if not os.path.isfile(TUNNEL_SH):
        return None, "找不到 %s" % TUNNEL_SH
    try:
        os.remove(TUNNEL_LOG)
    except Exception:
        pass
    out = open(TUNNEL_OUT, "w")
    p = subprocess.Popen(
        ["bash", TUNNEL_SH],
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    with open(TUNNEL_PID, "w") as f:
        f.write(str(p.pid))
    t0 = time.time()
    while time.time() - t0 < 60:
        time.sleep(1)
        url = tunnel_url()
        if url:
            return url, "已啟動"
    return None, "失敗（看 %s）" % TUNNEL_LOG


def check_api(port, alias):
    key = ""
    try:
        if os.path.isfile(KEY_FILE):
            key = open(KEY_FILE, "r").read().strip()
    except Exception:
        pass
    info = {"models_http": None, "model_listed": None, "auth": bool(key)}
    try:
        req = urllib.request.Request("http://127.0.0.1:%d/v1/models" % port)
        if key:
            req.add_header("Authorization", "Bearer " + key)
        with urllib.request.urlopen(req, timeout=15) as r:
            body = r.read().decode("utf-8", "replace")
        info["models_http"] = r.status
        info["model_listed"] = alias in body
    except urllib.error.HTTPError as e:
        info["models_http"] = e.code
    except Exception as e:
        info["models_http"] = repr(e)
    print("LLM_API " + json.dumps(info, ensure_ascii=False), flush=True)
    return info


def main():
    port, alias = serve_info()
    if MODE == "stop":
        ok = stop_llama()
        if not ok:
            raise SystemExit(1)
        return
    if MODE != "start":
        print("LLM_FAILED unknown mode %r" % MODE, flush=True)
        raise SystemExit(2)

    if llama_pids() and health(port):
        print("LLM_ALREADY_RUNNING vram=" + gpu_line(), flush=True)
    else:
        if llama_pids():
            stop_llama()
        if not start_llama(port):
            raise SystemExit(1)

    url, tw = ensure_tunnel()
    if not url:
        print("LLM_FAILED tunnel: " + tw, flush=True)
        raise SystemExit(1)
    print("LLM_TUNNEL %s (%s)" % (url, tw), flush=True)

    info = check_api(port, alias)
    if info.get("models_http") != 200:
        print("LLM_FAILED api check: %s" % info, flush=True)
        raise SystemExit(1)
    print("LLM_READY url=%s model=%s port=%d key_file=%s" % (url, alias, port, KEY_FILE), flush=True)


if __name__ == "__main__":
    main()
