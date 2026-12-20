#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
qwen4ctl.py — colab-t4-qwen4 的本機 CLI（單一入口）。

流程：租用 Google Colab T4 High-RAM → 安裝 llama.cpp（llama.app）→ 預先下載
OpenUncensored/Qwen4-35B-A3B-Uncensored（Q4_K_M，36 GB）→ 以 llama-server 提供
OpenAI 相容 API（後端預設關閉 thinking）→ 用 Cloudflare quick tunnel 產生一次性 URL。

指令:
  qwen4ctl.py start   [--session qwen4] [--new-key] [--key KEY] [--no-create]
  qwen4ctl.py status  [--session qwen4]
  qwen4ctl.py url     [--session qwen4] [--env]
  qwen4ctl.py chat    "你好" [--thinking] [--max-tokens 512]
  qwen4ctl.py pause | resume
  qwen4ctl.py keepalive [--interval 240] | keepalive --stop
  qwen4ctl.py stop    [--session qwen4]
"""

import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
REMOTE_SCRIPT = SKILL_DIR / "remote" / "serve_setup.py"
STATE_DIR = Path(os.environ.get("QWEN4_STATE_DIR", str(Path.home() / ".config" / "colab-t4-qwen4")))
DEFAULT_SESSION = "qwen4"
DEFAULT_TIMEOUT = 1800
DEFAULT_INTERVAL = 240


# --------------------------------------------------------------------------- 小工具
def colab(args, timeout=120, check=True):
    cmd = ["colab"] + args
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        sys.exit("找不到 colab CLI；請先安裝 google-colab-cli 並完成登入（見 SKILL.md）")
    except subprocess.TimeoutExpired:
        sys.exit("colab 指令逾時: " + " ".join(cmd))
    if check and r.returncode != 0:
        sys.stderr.write(((r.stdout or "") + (r.stderr or ""))[-1500:])
        sys.exit("colab 指令失敗: " + " ".join(cmd))
    return r


def active_sessions():
    r = colab(["sessions"], timeout=120, check=False)
    txt = (r.stdout or "") + (r.stderr or "")
    return re.findall(r"^\[([^\]]+)\]", txt, flags=re.M), txt.strip()


def state_file(session):
    return STATE_DIR / (session + ".json")


def env_file(session):
    return STATE_DIR / (session + ".env")


def keep_pid_file(session):
    return STATE_DIR / (session + ".keep.pid")


def load_state(session):
    p = state_file(session)
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(session, st):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_file(session).write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [
        "export OPENAI_BASE_URL=%s/v1" % st["url"],
        "export OPENAI_API_KEY=%s" % st["key"],
        "export OPENAI_MODEL=%s" % st["model"],
    ]
    env_file(session).write_text(chr(10).join(lines) + chr(10), encoding="utf-8")


def print_summary(st):
    print("Base URL : %s/v1" % st["url"])
    print("API Key  : %s" % st["key"])
    print("Model    : %s" % st["model"])
    print("State    : %s" % state_file(st["session"]))
    print("Env file : %s  (source 後可用 OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL)" % env_file(st["session"]))


def relevant_lines(out):
    keep = []
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith("[qwen4]") or s.startswith("QWEN4_"):
            keep.append(s)
    return keep


def parse_ready(out):
    m = re.search(r"^QWEN4_READY url=(\S+) key=(\S+) model=(\S+)", out, flags=re.M)
    if not m:
        return None
    return {"url": m.group(1), "key": m.group(2), "model": m.group(3)}


def public_request(url, key, data=None, timeout=30):
    headers = {"Authorization": "Bearer " + key}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, repr(e)


def run_remote(session, mode="setup", key="", timeout=DEFAULT_TIMEOUT):
    """把 remote/serve_setup.py 的佔位符替換後送到 VM kernel 執行；遇 WebSocket 斷線自動重試一次。"""
    src = REMOTE_SCRIPT.read_text(encoding="utf-8")
    src = src.replace("__QWEN4_MODE__", mode).replace("__QWEN4_API_KEY__", key or "").replace("__QWEN4_SESSION__", session)
    fd, path = tempfile.mkstemp(prefix="qwen4_remote_", suffix=".py")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(src)
    out = ""
    try:
        for attempt in (1, 2):
            r = colab(["exec", "-s", session, "-f", path, "--timeout", str(timeout)], timeout=timeout + 240, check=False)
            out = (r.stdout or "") + chr(10) + (r.stderr or "")
            if any(m in out for m in ("QWEN4_READY", "QWEN4_PROBE", "QWEN4_PAUSED", "QWEN4_SETUP_FAILED")):
                return out
            if attempt == 1:
                time.sleep(2)
        return out
    finally:
        try:
            os.unlink(path)
        except Exception:
            pass


# --------------------------------------------------------------------------- 子指令
def cmd_start(args):
    session = args.session
    active, raw = active_sessions()
    if session not in active:
        if args.no_create:
            sys.exit("session '%s' 不在線（--no-create）" % session)
        print("[qwen4ctl] 建立 Colab session '%s'（T4 High-RAM）..." % session, flush=True)
        r = colab(["new", "-s", session, "--gpu", "T4", "--high-mem"], timeout=900, check=False)
        active2, _ = active_sessions()
        if r.returncode != 0 or session not in active2:
            sys.stderr.write(((r.stdout or "") + (r.stderr or ""))[-1200:])
            sys.exit(
                "建立 session 失敗：可能已有其他 GPU session 佔用名額（colab sessions 檢查，必要時 colab stop -s <name>）、"
                "容量不足（稍後重試）或額度不足（colab usage）"
            )
    st = load_state(session)
    if args.new_key:
        key = "q4-" + secrets.token_hex(16)
    elif args.key:
        key = args.key
    elif st.get("key"):
        key = st["key"]
    else:
        key = ""  # 遠端沿用 /content/api_key.txt，沒有就自動產生
    print("[qwen4ctl] 遠端安裝／檢查（第一次約 5–8 分鐘：llama.cpp + 36 GB 模型 + tunnel）...", flush=True)
    out = run_remote(session, "setup", key, timeout=args.timeout)
    ready = parse_ready(out)
    for ln in relevant_lines(out):
        print(ln)
    if not ready:
        sys.stderr.write(out[-2500:])
        sys.exit("遠端 setup 失敗（完整日誌在 VM 的 /content/llama.log）")
    st.update(
        session=session,
        url=ready["url"],
        key=ready["key"],
        model=ready["model"],
        updated=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    )
    save_state(session, st)
    print("")
    print_summary(st)
    print("")
    print("提示: 背景 keepalive 可降低 Colab 閒置回收: python3 %s keepalive" % Path(__file__).as_posix())


def cmd_status(args):
    session = args.session
    st = load_state(session)
    active, raw = active_sessions()
    print("colab sessions:")
    print(raw if raw.strip() else "（無）")
    u = colab(["usage"], timeout=120, check=False)
    for ln in ((u.stdout or "").splitlines())[:4]:
        print(ln)
    if session not in active:
        print("skill session '%s' 不在線" % session)
        return
    out = run_remote(session, "status", "", timeout=120)
    m = re.search(r"^QWEN4_PROBE (.+)$", out, flags=re.M)
    if not m:
        sys.stderr.write(out[-1500:])
        sys.exit("遠端探測失敗")
    print("遠端狀態:")
    print(json.dumps(json.loads(m.group(1)), ensure_ascii=False, indent=1))
    if st.get("url"):
        code, body = public_request(st["url"] + "/v1/models", st.get("key", ""), timeout=20)
        print("公開 URL /v1/models（本機實測）: HTTP %s | model listed: %s" % (code, st.get("model", "") in body))


def cmd_url(args):
    st = load_state(args.session)
    if not st.get("url"):
        sys.exit("尚無 URL；先執行 start")
    if args.env:
        print("export OPENAI_BASE_URL=%s/v1" % st["url"])
        print("export OPENAI_API_KEY=%s" % st["key"])
        print("export OPENAI_MODEL=%s" % st["model"])
    else:
        print(st["url"] + "/v1")


def cmd_chat(args):
    st = load_state(args.session)
    if not st.get("url"):
        sys.exit("尚無 URL；先執行 start")
    temp = args.temperature if args.temperature is not None else (1.0 if args.thinking else 0.7)
    body = {
        "model": st["model"],
        "messages": [{"role": "user", "content": args.prompt}],
        "max_tokens": args.max_tokens,
        "temperature": temp,
        "top_p": 0.8 if not args.thinking else 0.95,
    }
    if args.thinking:
        body["chat_template_kwargs"] = {"enable_thinking": True}
    t0 = time.time()
    code, text = public_request(st["url"] + "/v1/chat/completions", st["key"], data=body, timeout=args.timeout)
    if code != 200:
        sys.stderr.write(text[:1500])
        sys.exit("API 請求失敗 HTTP %s" % code)
    d = json.loads(text)
    m = d["choices"][0]["message"]
    tm = d.get("timings", {})
    print("content  :", (m.get("content") or "").strip())
    print("reasoning:", (m.get("reasoning_content") or "").strip()[:400])
    print(
        "elapsed  : %.2fs | predicted: %s tok @ %.1f tok/s | prompt: %s tok @ %.1f tok/s"
        % (
            time.time() - t0,
            tm.get("predicted_n"),
            tm.get("predicted_per_second") or 0,
            tm.get("prompt_n"),
            tm.get("prompt_per_second") or 0,
        )
    )


def cmd_pause(args):
    out = run_remote(args.session, "pause", "", timeout=240)
    for ln in relevant_lines(out):
        print(ln)
    if "QWEN4_PAUSED" not in out:
        sys.stderr.write(out[-1500:])
        sys.exit("pause 失敗")


def cmd_resume(args):
    out = run_remote(args.session, "resume", "", timeout=600)
    ready = parse_ready(out)
    for ln in relevant_lines(out):
        print(ln)
    if not ready:
        sys.stderr.write(out[-2000:])
        sys.exit("resume 失敗")
    st = load_state(args.session)
    st.update(
        session=args.session,
        url=ready["url"],
        key=ready["key"],
        model=ready["model"],
        updated=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    )
    save_state(args.session, st)
    print("")
    print_summary(st)


def cmd_keepalive(args):
    session = args.session
    kp = keep_pid_file(session)
    if args.stop:
        stopped = False
        if kp.is_file():
            txt = kp.read_text(encoding="utf-8").strip()
            if txt.isdigit():
                try:
                    os.killpg(int(txt), signal.SIGTERM)
                    stopped = True
                except Exception:
                    try:
                        os.kill(int(txt), signal.SIGTERM)
                        stopped = True
                    except Exception:
                        pass
            try:
                kp.unlink()
            except Exception:
                pass
        print("keepalive stopped" if stopped else "keepalive 未在執行")
        return
    if kp.is_file():
        txt = kp.read_text(encoding="utf-8").strip()
        if txt.isdigit():
            try:
                os.kill(int(txt), 0)
                print("keepalive 已在執行（pid %s）" % txt)
                return
            except Exception:
                pass
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    logp = STATE_DIR / (session + ".keep.log")
    subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "_keepalive",
            "--session",
            session,
            "--interval",
            str(args.interval),
            "--log",
            str(logp),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    time.sleep(1)
    print("keepalive 已啟動（每 %gs ping 一次；log: %s）" % (args.interval, logp))


def cmd_stop(args):
    session = args.session
    kp = keep_pid_file(session)
    if kp.is_file():
        txt = kp.read_text(encoding="utf-8").strip()
        if txt.isdigit():
            try:
                os.killpg(int(txt), signal.SIGTERM)
            except Exception:
                pass
        try:
            kp.unlink()
        except Exception:
            pass
    r = colab(["stop", "-s", session], timeout=300, check=False)
    print(((r.stdout or "") + (r.stderr or "")).strip()[-300:])
    for p in (state_file(session), env_file(session), STATE_DIR / (session + ".keep.log")):
        try:
            p.unlink()
        except Exception:
            pass


def hidden_keepalive(argv):
    ap = argparse.ArgumentParser(prog="_keepalive")
    ap.add_argument("--session", default=DEFAULT_SESSION)
    ap.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    ap.add_argument("--log", default="")
    a = ap.parse_args(argv)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    ping = STATE_DIR / "keepalive_ping.py"
    ping.write_text('print("keepalive", __import__("time").strftime("%H:%M:%S"))' + chr(10), encoding="utf-8")
    keep_pid_file(a.session).write_text(str(os.getpid()), encoding="utf-8")
    logp = a.log or str(STATE_DIR / (a.session + ".keep.log"))
    while True:
        t0 = time.time()
        r = colab(["exec", "-s", a.session, "-f", str(ping), "--timeout", "30"], timeout=90, check=False)
        try:
            with open(logp, "a", encoding="utf-8") as f:
                f.write(time.strftime("%m-%d %H:%M:%S ") + "rc=%s" % r.returncode + chr(10))
        except Exception:
            pass
        time.sleep(max(10.0, a.interval - (time.time() - t0)))


# --------------------------------------------------------------------------- CLI
def build_parser():
    ap = argparse.ArgumentParser(
        prog="qwen4ctl.py",
        description="Colab T4 High-RAM 私人 LLM API：Qwen4-35B-A3B-Uncensored + llama.cpp + Cloudflare quick tunnel（後端預設關閉 thinking）",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("start", help="建立/沿用 session，安裝 llama.cpp、下載模型、啟動 llama-server 與 tunnel、印出 URL/key")
    s.add_argument("--session", default=DEFAULT_SESSION)
    s.add_argument("--new-key", action="store_true", help="產生全新的 API key")
    s.add_argument("--key", default="", help="指定 API key")
    s.add_argument("--no-create", action="store_true", help="session 不在線時不要自動建立")
    s.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="遠端 setup 逾時秒數（預設 1800）")

    s = sub.add_parser("status", help="檢查 colab 餘額、sessions、遠端 VRAM/RAM/tunnel 與公開 URL")
    s.add_argument("--session", default=DEFAULT_SESSION)

    s = sub.add_parser("url", help="印出 Base URL（--env 印出 export 行）")
    s.add_argument("--session", default=DEFAULT_SESSION)
    s.add_argument("--env", action="store_true")

    s = sub.add_parser("chat", help="用公開 URL 送一個測試請求")
    s.add_argument("prompt")
    s.add_argument("--session", default=DEFAULT_SESSION)
    s.add_argument("--thinking", action="store_true", help="本次請求開啟 thinking（enable_thinking=true）")
    s.add_argument("--max-tokens", type=int, default=512)
    s.add_argument("--temperature", type=float, default=None)
    s.add_argument("--timeout", type=int, default=110, help="請求逾時秒數（quick tunnel 非串流約 100 秒上限；長輸出請直接呼叫 API 並設 stream=true）")

    s = sub.add_parser("pause", help="停止 llama-server 釋放 GPU（tunnel 保留，生圖前用）")
    s.add_argument("--session", default=DEFAULT_SESSION)

    s = sub.add_parser("resume", help="重新啟動 llama-server 並確認 tunnel（pause 之後用）")
    s.add_argument("--session", default=DEFAULT_SESSION)

    s = sub.add_parser("keepalive", help="背景每 N 秒 ping session（降低 Colab 閒置回收）")
    s.add_argument("--session", default=DEFAULT_SESSION)
    s.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    s.add_argument("--stop", action="store_true")

    s = sub.add_parser("stop", help="停止 keepalive 並 colab stop 此 session")
    s.add_argument("--session", default=DEFAULT_SESSION)
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "_keepalive":
        hidden_keepalive(argv[1:])
        return
    args = build_parser().parse_args(argv)
    if args.cmd == "start":
        cmd_start(args)
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "url":
        cmd_url(args)
    elif args.cmd == "chat":
        cmd_chat(args)
    elif args.cmd == "pause":
        cmd_pause(args)
    elif args.cmd == "resume":
        cmd_resume(args)
    elif args.cmd == "keepalive":
        cmd_keepalive(args)
    elif args.cmd == "stop":
        cmd_stop(args)


if __name__ == "__main__":
    main()
