#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
colab-t4-qwen4 — 遠端（Colab VM kernel 內）安裝／啟動／暫停腳本。

由 scripts/qwen4ctl.py 呼叫：把 __QWEN4_MODE__ / __QWEN4_API_KEY__ / __QWEN4_SESSION__
替換後，用 `colab exec -s <session> -f <temp.py> --timeout 1800` 執行。

MODE:
  setup   安裝 llama.cpp（llama.app）＋ cloudflared、下載 Qwen4-35B-A3B-Uncensored Q4_K_M（約 36 GB）、
          寫入 serve.sh / tunnel.sh、啟動 llama-server（後端預設關閉 thinking）與 Cloudflare quick tunnel、
          做一次煙霧測試，最後印出 QWEN4_READY url=... key=... model=... session=...
  resume  不重裝不重抓，只確保 llama-server（依現有 serve.sh）與 tunnel 在線，印出 QWEN4_READY。
  pause   停止 llama-server 釋放 GPU（tunnel 保留），印出 QWEN4_PAUSED。
  status  收集狀態印出 QWEN4_PROBE {...json...}。
"""

import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request

MODE = "__QWEN4_MODE__"
API_KEY_IN = "__QWEN4_API_KEY__"
SESSION = "__QWEN4_SESSION__"

MODEL_REPO = "OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF"
MODEL_FILE = "Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf"
MODEL_MIN_GB = 30.0
MODEL_DIR = "/content/models"
ALIAS = "qwen4-35b-a3b-uncensored"
PORT = 8000
KEY_FILE = "/content/api_key.txt"
SERVE_SH = "/content/serve.sh"
TUNNEL_SH = "/content/tunnel.sh"
LLAMA_LOG = "/content/llama.log"
LLAMA_PID = "/content/llama.pid"
TUNNEL_LOG = "/content/cloudflared.log"
TUNNEL_OUT = "/content/tunnel_run.log"
TUNNEL_PID = "/content/tunnel.pid"
LLAMA_BIN = os.path.expanduser("~/.local/bin/llama")
CLOUDFLARED = "/usr/local/bin/cloudflared"

# 後端關閉 thinking：llama-server 啟動時把 chat template 的 enable_thinking 預設為 false。
# 未帶 chat_template_kwargs 的請求都會是 Reasoning effort = off，不會產生 reasoning_content。
THINK_OFF_KWARGS = '{"enable_thinking": false}'

# T4 High-RAM（15.6 GB VRAM / 逾 50 GB RAM / 8 vCPU）實測調校過的 llama-server 參數
LLAMA_ARGS = [
    "serve",
    "-m", MODEL_DIR + "/" + MODEL_FILE,
    "--alias", ALIAS,
    "--host", "0.0.0.0",
    "--port", str(PORT),
    "--jinja",
    "--no-mmproj",
    "-ngl", "all",
    "-fit", "off",
    "--load-mode", "mmap",
    "--lazy-mode", "on",
    "-ot", "per_layer_token_embd=CPU",
    "--cpu-moe",
    "--moe-cache-mib", "8704",
    "-c", "196608",
    "-np", "1",
    "--kv-unified",
    "-fa", "on",
    "--cache-type-k", "q8_0",
    "--cache-type-v", "q8_0",
    "-b", "2048",
    "-ub", "512",
    "--no-webui",
    "--chat-template-kwargs", THINK_OFF_KWARGS,
]

SERVE_TEMPLATE = '''#!/bin/bash
export PATH="$HOME/.local/bin:$PATH"
exec llama {args}
'''

TUNNEL_TEMPLATE = '''#!/bin/bash
exec /usr/local/bin/cloudflared tunnel --no-autoupdate --url http://127.0.0.1:{port} --logfile {log}
'''


def sh(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 1, "ERR " + repr(e)


def log(*a):
    print("[qwen4]", *a, flush=True)


def gpu_line():
    rc, out = sh("nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader")
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    return lines[0] if lines else "n/a"


def resolve_key():
    raw = (API_KEY_IN or "").strip()
    if raw and not raw.startswith("__QWEN4"):
        key = raw
    elif os.path.isfile(KEY_FILE) and open(KEY_FILE).read().strip():
        key = open(KEY_FILE).read().strip()
    else:
        key = "q4-" + secrets.token_hex(16)
    with open(KEY_FILE, "w") as f:
        f.write(key)
    try:
        os.chmod(KEY_FILE, 0o600)
    except Exception:
        pass
    return key


# ------------------------------------------------------------------ llama-server
def llama_pids():
    """回傳仍在執行的 llama 程序 PID（忽略已結束但尚未被 kernel 回收的殭屍程序）。"""
    rc, out = sh("pgrep -x llama")
    pids = []
    if rc == 0 and out.strip():
        for x in out.split():
            try:
                pid = int(x)
                # /proc/<pid>/stat 格式: "pid (comm) state ..."；state == Z 代表 zombie
                with open("/proc/%d/stat" % pid, "r") as f:
                    state = f.read().split(") ", 1)[1].split()[0]
                if state != "Z":
                    pids.append(pid)
            except Exception:
                pass
    return pids


def llama_argv(pid):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            parts = [p.decode("utf-8", "replace") for p in f.read().split(b"\0") if p]
        if parts:
            parts[0] = os.path.basename(parts[0])
        return parts
    except Exception:
        return []


def desired_argv(key):
    return ["llama"] + LLAMA_ARGS + ["--api-key", key]


def llama_matches(key):
    want = desired_argv(key)
    for pid in llama_pids():
        if llama_argv(pid) == want:
            return True
    return False


def health(timeout=3):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % PORT, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def wait_vram_free(limit=900, max_secs=40):
    t0 = time.time()
    while time.time() - t0 < max_secs:
        rc, out = sh("nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1")
        try:
            if int(out.strip()) < limit:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def stop_llama(max_wait=60):
    if not llama_pids():
        log("llama-server 未在執行")
        return
    t0 = time.time()
    sh("pkill -x llama")
    while time.time() - t0 < max_wait:
        time.sleep(1)
        if not llama_pids():
            break
    wait_vram_free()
    log("llama-server 已停止（%.1fs，VRAM %s）" % (time.time() - t0, gpu_line()))


def start_llama():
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
        if health():
            return True, time.time() - t0
        if p.poll() is not None:
            log("llama-server 提前結束 rc=%s" % p.returncode)
            return False, time.time() - t0
    return False, time.time() - t0


def ensure_llama(key):
    if llama_matches(key) and health():
        return True, 0.0, "已在執行且參數相同"
    if llama_pids():
        stop_llama()
    ok, secs = start_llama()
    return ok, secs, "已啟動"


# ------------------------------------------------------------------ cloudflared quick tunnel
def tunnel_pids():
    rc, out = sh("pgrep -x cloudflared")
    if rc == 0 and out.strip():
        return [int(x) for x in out.split()]
    return []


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


# ------------------------------------------------------------------ 安裝 / 下載
def ensure_llama_bin():
    if os.path.isfile(LLAMA_BIN):
        return
    log("安裝 llama.cpp（llama.app）...")
    rc, out = sh("curl -LsSf https://llama.app/install.sh | sh", 900)
    if not os.path.isfile(LLAMA_BIN):
        log(out[-2000:])
        raise SystemExit("QWEN4_SETUP_FAILED llama-install")


def ensure_cloudflared():
    if os.path.isfile(CLOUDFLARED):
        return
    log("安裝 cloudflared ...")
    rc, out = sh(
        "curl -fsSL -o /usr/local/bin/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 && chmod +x /usr/local/bin/cloudflared",
        300,
    )
    if not os.path.isfile(CLOUDFLARED):
        log(out[-1000:])
        raise SystemExit("QWEN4_SETUP_FAILED cloudflared-install")


def ensure_model():
    path = MODEL_DIR + "/" + MODEL_FILE
    if os.path.isfile(path) and os.path.getsize(path) >= MODEL_MIN_GB * 1e9:
        log("模型已存在: %s (%.1f GB)" % (path, os.path.getsize(path) / 1e9))
        return path
    os.makedirs(MODEL_DIR, exist_ok=True)
    sh("python3 -m pip install -q hf_transfer", 300)
    log("下载模型 %s / %s（約 36 GB，約 4 分鐘）..." % (MODEL_REPO, MODEL_FILE))
    cmd = "HF_HUB_ENABLE_HF_TRANSFER=1 HF_XET_HIGH_PERFORMANCE=1 hf download %s %s --local-dir %s" % (
        MODEL_REPO,
        MODEL_FILE,
        MODEL_DIR,
    )
    rc, out = sh(cmd, 1800)
    if not (os.path.isfile(path) and os.path.getsize(path) >= MODEL_MIN_GB * 1e9):
        log(out[-1500:])
        raise SystemExit("QWEN4_SETUP_FAILED model-download")
    log("模型下載完成: %.1f GB" % (os.path.getsize(path) / 1e9))
    return path


def write_scripts(key):
    args = " ".join(shlex.quote(a) for a in (LLAMA_ARGS + ["--api-key", key]))
    serve = SERVE_TEMPLATE.replace("{args}", args)
    with open(SERVE_SH, "w") as f:
        f.write(serve)
    os.chmod(SERVE_SH, 0o755)
    tunnel = TUNNEL_TEMPLATE.replace("{port}", str(PORT)).replace("{log}", TUNNEL_LOG)
    with open(TUNNEL_SH, "w") as f:
        f.write(tunnel)
    os.chmod(TUNNEL_SH, 0o755)


# ------------------------------------------------------------------ 煙霧測試
def check_api(key):
    res = {}
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:%d/v1/models" % PORT,
            headers={"Authorization": "Bearer " + key},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            body = r.read().decode("utf-8", "replace")
        res["models_http"] = r.status
        res["model_listed"] = ALIAS in body
    except urllib.error.HTTPError as e:
        res["models_http"] = e.code
    except Exception as e:
        res["models_http"] = repr(e)
    # 不帶 chat_template_kwargs 的請求：驗證後端預設關閉 thinking（reasoning_content 應為空）
    body = {
        "model": ALIAS,
        "messages": [{"role": "user", "content": "只回答兩個字：正常"}],
        "max_tokens": 64,
        "temperature": 0.7,
        "top_p": 0.8,
    }
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:%d/v1/chat/completions" % PORT,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=180) as r:
            d = json.loads(r.read().decode())
        m = d["choices"][0]["message"]
        res["reply"] = (m.get("content") or "").strip()[:60]
        res["reasoning_chars"] = len(m.get("reasoning_content") or "")
        res["completion_tokens"] = d.get("usage", {}).get("completion_tokens")
        res["think_off_ok"] = res["reasoning_chars"] == 0 and bool(res["reply"])
        res["chat_secs"] = round(time.time() - t0, 2)
    except urllib.error.HTTPError as e:
        res["chat_error"] = "HTTP %s %s" % (e.code, e.read().decode("utf-8", "replace")[:300])
    except Exception as e:
        res["chat_error"] = repr(e)
    return res


def probe():
    p = {}
    pids = llama_pids()
    p["llama_pids"] = pids
    p["health"] = health()
    p["vram"] = gpu_line()
    p["ram"] = sh("free -m | sed -n '2p'")[1].strip()
    p["disk_content"] = sh("df -h /content | tail -1")[1].strip()
    path = MODEL_DIR + "/" + MODEL_FILE
    p["model_gb"] = round(os.path.getsize(path) / 1e9, 2) if os.path.isfile(path) else None
    p["tunnel_pids"] = tunnel_pids()
    p["tunnel_url"] = tunnel_url()
    try:
        sh_txt = open(SERVE_SH).read()
        p["thinking_off_flag"] = ("--chat-template-kwargs" in sh_txt and "enable_thinking" in sh_txt and "false" in sh_txt)
        p["serve_sh_has_chat_template_kwargs"] = "--chat-template-kwargs" in sh_txt
    except Exception:
        p["thinking_off_flag"] = None
    return p


# ------------------------------------------------------------------ 主流程
def main():
    mode = MODE if MODE in ("setup", "pause", "resume", "status") else "setup"
    key = resolve_key()

    if mode == "pause":
        stop_llama()
        print("QWEN4_PAUSED vram=" + gpu_line(), flush=True)
        return

    if mode == "status":
        print("QWEN4_PROBE " + json.dumps(probe(), ensure_ascii=False), flush=True)
        return

    if mode == "setup":
        rc, gpu = sh("nvidia-smi --query-gpu=name,memory.total --format=csv,noheader")
        if rc != 0 or not gpu.strip():
            raise SystemExit("QWEN4_SETUP_FAILED no-gpu")
        log("GPU:", gpu.strip().splitlines()[0])
        ensure_llama_bin()
        ensure_cloudflared()
        ensure_model()
        write_scripts(key)
        ok, secs, how = ensure_llama(key)
        if not ok:
            log(sh("tail -c 2000 " + LLAMA_LOG)[1])
            raise SystemExit("QWEN4_SETUP_FAILED llama-start")
        log("llama-server 就緒（%s，%.1fs，VRAM %s）" % (how, secs, gpu_line()))
    else:  # resume
        if not os.path.isfile(SERVE_SH):
            raise SystemExit("QWEN4_SETUP_FAILED no-serve-sh: 先執行 start")
        ok, secs, how = ensure_llama(key)
        if not ok:
            log(sh("tail -c 2000 " + LLAMA_LOG)[1])
            raise SystemExit("QWEN4_SETUP_FAILED llama-start")
        log("llama-server 就緒（%s，%.1fs，VRAM %s）" % (how, secs, gpu_line()))

    if not os.path.isfile(TUNNEL_SH):
        write_scripts(key)
    url, tw = ensure_tunnel()
    if not url:
        raise SystemExit("QWEN4_SETUP_FAILED tunnel: " + tw)
    log("quick tunnel:", url, "（%s）" % tw)

    res = check_api(key)
    log("煙霧測試:", json.dumps(res, ensure_ascii=False))
    if not res.get("think_off_ok"):
        log("警告: 後端 thinking 關閉驗證未通過（reasoning_chars=%s）" % res.get("reasoning_chars"))

    print("QWEN4_READY url=%s key=%s model=%s session=%s" % (url, key, ALIAS, SESSION), flush=True)
    print("QWEN4_SETUP_DONE", flush=True)


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        msg = str(e) if str(e) else "exit"
        if not msg.startswith("QWEN4_SETUP_FAILED"):
            print("QWEN4_SETUP_FAILED " + msg, flush=True)
        raise
    except Exception as e:
        import traceback

        traceback.print_exc()
        print("QWEN4_SETUP_FAILED " + repr(e), flush=True)
        sys.exit(1)
