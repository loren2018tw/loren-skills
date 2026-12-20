---
name: colab-t4-qwen4
description: 租用 Google Colab T4 High-RAM，安裝 llama.cpp（llama.app），預先下載 OpenUncensored/Qwen4-35B-A3B-Uncensored（Q4_K_M GGUF，36 GB），架成私人 OpenAI 相容 API，並用 Cloudflare quick tunnel 產生一次性（臨時）公開 URL；llama-server 啟動時以後端參數 --chat-template-kwargs '{"enable_thinking": false}' 預設關閉 Qwen4 thinking。只需本機 colab CLI 與 Python 3；start／status／url／chat／pause／resume／keepalive／stop 一個 CLI 全包。Use when the user asks to 租 Colab 跑 Qwen4、Qwen4-35B-A3B-Uncensored、私人 LLM API、uncensored 模型 API、llama.cpp Colab 供應商、temporary OpenAI-compatible endpoint on Colab T4, or when you need a self-hosted private LLM API endpoint backed by a Colab GPU.
license: MIT
---

# Colab T4 私人 LLM API（Qwen4-35B-A3B-Uncensored + llama.cpp）

這個 skill 讓任何 agent 用一支本機 CLI，就把「租一台 Colab T4 High-RAM → 安裝 llama.cpp → 預先下載開源無審查模型 Qwen4-35B-A3B-Uncensored → 啟動 llama-server（OpenAI 相容 API）→ 用 Cloudflare quick tunnel 產生一次性 URL」整套流程跑完。**後端已在啟動參數直接把 Qwen4 的 thinking 模式預設關閉**（`--chat-template-kwargs '{"enable_thinking": false}'`，實測有效，見第 5 節）。

本機只需要：`colab` CLI（已登入）＋ Python 3。不用本機 GPU、不用開瀏覽器、不用手動 SSH。

```
qwen4ctl.py start
   │
   ├─ colab new -s qwen4 --gpu T4 --high-mem       （沒有同名 session 才建）
   ├─ 在 VM kernel 執行 remote/serve_setup.py
   │     ├─ 安裝 llama.cpp（https://llama.app/install.sh → ~/.local/bin/llama）
   │     ├─ 安裝 cloudflared（/usr/local/bin/cloudflared）
   │     ├─ hf download OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF
   │     │              Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf  (36 GB)
   │     ├─ 寫 /content/serve.sh（tuned flags + --chat-template-kwargs enable_thinking=false）
   │     ├─ 啟動 llama-server :8000（/health 200）
   │     ├─ 啟動 cloudflared quick tunnel → 從 log 抓 https://xxx.trycloudflare.com
   │     └─ 煙霧測試（/v1/models + 無 kwargs 的 chat → 確認 reasoning 為空）
   └─ 印出 Base URL / API Key / Model，並存到 ~/.config/colab-t4-qwen4/<session>.json 與 .env
```

---

## 0. 使用前必讀（先跟使用者講清楚）

- **費用**：Colab T4 High-RAM 約 **2.17 運算單元／小時**（開機即計費）。先 `colab usage` 看餘額；低於約 5 CU 先提醒使用者。
- **需要 Colab Pro 以上**（`--high-mem` 額度）。`colab new --gpu T4 --high-mem` 若回 `Allocation refused (precondition failed)`，通常是：**同時只能有一台 GPU session**（其他 GPU session 佔住名額 → `colab sessions` 查看、`colab stop -s <name>`；CPU session 可並存，但第二台 GPU 不行）、或暫時容量／額度不足（稍後重試）。
- **一次性 URL**：quick tunnel 的 `https://<random>.trycloudflare.com` 只在該 tunnel 處理程序存活期間有效，session／tunnel 重啟後會換新的；重新執行 `start` 或 `resume` 即可拿到新 URL（state 自動更新）。不要當成永久服務。
- **模型授權與用途**：`OpenUncensored/Qwen4-35B-A3B-Uncensored` 是社群 uncensored 版本（Apache-2.0）；僅供自己私人使用，配合自身所在地法規，不要對外公開或轉售；遵守 Colab 付費方案政策。
- **URL + API Key 就是你的額度**：任何拿到兩者的人都能用你的 GPU。Key 存在 VM 的 `/content/api_key.txt` 與本機 `~/.config/colab-t4-qwen4/<session>.env`，勿上傳或提交到 git。
- **磁碟是暫時的**：`/content` 不保留；session 被回收或 `stop` 後重新 `start`，要重新下載 36 GB（約 4 分鐘）。
- 這裡只用 `llama.cpp`（llama.app 的 `llama serve`；實測 b13219）。T4 是 Turing（sm_75），vLLM／SGLang／Ollama／transformers BF16 都不適合（BF16 約 113 GB、無 BF16 加速）。

---

## 1. 快速開始（其他 agent 的最小步驟）

`<SKILL_DIR>` 指本檔所在資料夾（本機為 `~/.agents/skills/colab-t4-qwen4`），`<PYTHON>` 用 `python3`。

```bash
# 1) 建立/沿用 session，安裝、下載、啟動、tunnel、測試，最後印出 Base URL / key / model
<PYTHON> <SKILL_DIR>/scripts/qwen4ctl.py start

# 2) 取得連線資訊（可 source 的 export 行）
<PYTHON> <SKILL_DIR>/scripts/qwen4ctl.py url --env
#   export OPENAI_BASE_URL=https://xxxx.trycloudflare.com/v1
#   export OPENAI_API_KEY=q4-...
#   export OPENAI_MODEL=qwen4-35b-a3b-uncensored

# 3) 用公開 URL 送測試請求（後端已關 thinking，不用帶 chat_template_kwargs）
<PYTHON> <SKILL_DIR>/scripts/qwen4ctl.py chat "用繁體中文一句話介紹你自己"

# 4) 背景 keepalive（每 240 秒 ping 一次 Colab kernel，降低閒置回收）
<PYTHON> <SKILL_DIR>/scripts/qwen4ctl.py keepalive

# 5) 不用時關機省運算單元（會一併停掉 keepalive）
<PYTHON> <SKILL_DIR>/scripts/qwen4ctl.py stop
```

`start` 成功時輸出：

```
[qwen4] 煙霧測試: {"models_http": 200, "model_listed": true, "reply": "正常", "reasoning_chars": 0, ..., "think_off_ok": true, ...}
QWEN4_READY url=https://xxxx.trycloudflare.com key=q4-... model=qwen4-35b-a3b-uncensored session=qwen4
QWEN4_SETUP_DONE

Base URL : https://xxxx.trycloudflare.com/v1
API Key  : q4-...
Model    : qwen4-35b-a3b-uncensored
```

把 **Base URL、API Key、Model** 交給使用者或其他工具即可（OpenAI 相容）。本機狀態存在 `~/.config/colab-t4-qwen4/<session>.json` 與 `<session>.env`（可用 `QWEN4_STATE_DIR` 環境變數換位置）。

---

## 2. 指令一覽（`scripts/qwen4ctl.py`）

| 指令 | 說明 |
|---|---|
| `start [--session qwen4] [--new-key] [--key KEY] [--no-create] [--timeout 1800]` | 沒有同名 session 就 `colab new -s <session> --gpu T4 --high-mem`；送到 VM 執行 `remote/serve_setup.py`（冪等：已安裝／已下載／已啟動且參數相同會自動跳過）；印出連線資訊並寫入 state |
| `status [--session qwen4]` | 顯示 colab sessions、`colab usage` 餘額，以及遠端 probe（llama PID、health、VRAM、RAM、磁碟、模型大小、tunnel URL、thinking-off flag）＋從本機測公開 `/v1/models` |
| `url [--session qwen4] [--env]` | 印出 Base URL；`--env` 印 `export OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL` |
| `chat "prompt" [--thinking] [--max-tokens 512] [--temperature T] [--timeout 110]` | 用公開 URL 送一次 `/v1/chat/completions`；預設不帶 kwargs（後端已關 thinking）；`--thinking` 會帶 `{"enable_thinking": true}` |
| `pause [--session qwen4]` | 停掉 llama-server 釋放 GPU（tunnel 保留，URL 不變；公開 URL 會暫時連不上） |
| `resume [--session qwen4]` | 依現有 `/content/serve.sh` 重啟 llama-server、確認 tunnel、煙霧測試、更新 state（不重裝、不重抓） |
| `keepalive [--interval 240]`／`keepalive --stop` | 背景迴圈每 N 秒 `colab exec` ping kernel，降低 Colab 閒置回收；pid 在 `<session>.keep.pid`、log 在 `<session>.keep.log` |
| `stop [--session qwen4]` | 停止 keepalive、`colab stop -s <session>`、清掉本機 state／env |

- 其他 agent 建議流程：`start` → 讀 `QWEN4_READY url=... key=... model=...` 或 `url --env` → 呼叫 API → 要保溫就 `keepalive` → 結束時問使用者要不要 `stop`。
- `--session` 可換名字（預設 `qwen4`）；同一個 session 只用一個 model／alias。

---

## 3. 遠端實際步驟（`remote/serve_setup.py` 做的事）

1. **GPU 檢查**：`nvidia-smi --query-gpu=name,memory.total --format=csv,noheader` → 應為 `Tesla T4, 15360 MiB` 且 High-RAM（VM 約 52 GB RAM、8 vCPU、236 GB 磁碟）。
2. **安裝 llama.cpp**（若 `~/.local/bin/llama` 不存在）：
   `curl -LsSf https://llama.app/install.sh | sh` → 安裝約 10–20 秒，實測版本 `b13219`（會 probe CUDA，抓 sm_75 build）。
3. **安裝 cloudflared**（若 `/usr/local/bin/cloudflared` 不存在）：下載 GitHub latest release `cloudflared-linux-amd64`。
4. **下載模型**（若 `/content/models/Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf` 不存在或 < 30 GB）：
   ```bash
   pip install -q hf_transfer
   HF_HUB_ENABLE_HF_TRANSFER=1 HF_XET_HIGH_PERFORMANCE=1 \
     hf download OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF \
       Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf --local-dir /content/models
   ```
   檔案 36.0 GB，免 token，Colab 網速實測約 4 分鐘。（另有 Q6_K 51.0 GB、Q8_0 59.4 GB，T4 不建議；`mmproj` 0.90 GB 與 `mtp` 1.29–2.02 GB 目前未啟用，本 skill 是純文字、`--no-mmproj`。）
5. **寫 `/content/serve.sh`**（`API key` 存 `/content/api_key.txt`，沒給就自動產生 `q4-<hex>`；`start --new-key` 可換）：
   ```bash
   #!/bin/bash
   export PATH="$HOME/.local/bin:$PATH"
   exec llama serve -m /content/models/Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf \
     --alias qwen4-35b-a3b-uncensored \
     --host 0.0.0.0 --port 8000 --api-key <API_KEY> \
     --jinja --no-mmproj \
     -ngl all -fit off \
     --load-mode mmap --lazy-mode on \
     -ot per_layer_token_embd=CPU \
     --cpu-moe --moe-cache-mib 8704 \
     -c 196608 -np 1 --kv-unified \
     -fa on --cache-type-k q8_0 --cache-type-v q8_0 \
     -b 2048 -ub 512 \
     --no-webui \
     --chat-template-kwargs '{"enable_thinking": false}'
   ```
   為什麼要這些旗標（T4 15.6 GB VRAM 放不下 36 GB 模型）：
   - `per_layer_token_embd=CPU` + `--lazy-mode on`：20B n-gram embedding 表留系統記憶體、按需 mmap 讀（不佔 VRAM）。
   - `--cpu-moe` + `--moe-cache-mib 8704`：MoE 專家放 CPU RAM，8704 MiB 當 GPU 動態快取 → 穩態 VRAM 約 12.0 GB（實測 26–33 tok/s 暖機後）。
   - `-c 196608 -np 1 --kv-unified`：單 slot、192K context、KV cache q8_0（T4 實測 VRAM 約 14.2/15.4 GB；256K 會 OOM，32K 時約 11.9 GB）。
   - `--chat-template-kwargs '{"enable_thinking": false}'`：**後端關 thinking**（第 5 節）。
   - 不支援圖像輸入（`--no-mmproj`，且 session 沒下載 mmproj）；`llama serve` 只開 API、關 WebUI。
6. **啟動與健康檢查**：`nohup`/`start_new_session` 跑 `bash /content/serve.sh`（log 在 `/content/llama.log`，pid 在 `/content/llama.pid`），輪詢 `http://127.0.0.1:8000/health` 到 200（暖啟動約 3–6 秒，上限 180 秒）。
   - 冪等判斷：比對執行中 `llama` 程序的 `/proc/<pid>/cmdline` 與期望參數＋key；相同且 `/health` 200 就不重啟。`pause` 留下的殭屍 `llama`（`state=Z`）會被忽略。
7. **啟動 quick tunnel**（若 cloudflared 不在線或 log 沒有 URL）：
   ```bash
   cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000 --logfile /content/cloudflared.log
   ```
   從 `/content/cloudflared.log` 抓 `https://[a-z0-9-]+\.trycloudflare\.com`。tunnel 程序活著 URL 就不變（`pause`／`resume`、llama 重啟都沿用）。
8. **煙霧測試**：`GET /v1/models`（Bearer key，200 且含 `qwen4-35b-a3b-uncensored`）＋ 一次**不帶 `chat_template_kwargs`** 的 `/v1/chat/completions`（`只回答兩個字：正常`），檢查 `content` 有值且 `reasoning_content` 長度 0 → `think_off_ok`。
9. **回傳** `QWEN4_READY url=... key=... model=... session=...`；CLI 存到 `~/.config/colab-t4-qwen4/<session>.json` 與 `.env`。

`pause`：`pkill -x llama` → 等程序消失、等 VRAM < 900 MiB → 印 `QWEN4_PAUSED vram=...`。
`resume`：不重裝不重抓，只 `ensure_llama` ＋ `ensure_tunnel` ＋煙霧測試 ＋`QWEN4_READY`。
`status`：印 `QWEN4_PROBE {...}`（`llama_pids`、`health`、`vram`、`ram`、`disk_content`、`model_gb`、`tunnel_pids`、`tunnel_url`、`thinking_off_flag`）。

---

## 4. 實測基準數據（2026-12-19，T4 High-RAM）

| 項目 | 實測 |
|---|---|
| 主機 | Tesla T4，15,360 MiB VRAM；52,214 MB RAM；8 vCPU；236 GB overlay（用 120 GB，剩 117 GB，含 ComfyUI 模型） |
| GPU 穩定佔用 | **12,025–12,065 MiB**（`--moe-cache-mib 8704`，剩約 3.3 GB 給系統/其他） |
| 解碼速度（thinking off） | 暖機後 **約 21–33 tok/s**（短回覆 1–3 秒完成；重啟後前 1–2 次請求較慢 9–20 tok/s，頁面快取冷） |
| prefill | 約 30–47 tok/s（短 prompt） |
| 模型下載（36 GB，HF + hf_transfer） | 約 4 分鐘（首次） |
| 安裝 llama.app + cloudflared | 約 20–30 秒 |
| `pause`（停 llama） | **約 1 秒**（VRAM → 191 MiB） |
| 暖啟動 llama（mmap 頁面仍熱） | **3–6 秒**到 `/health` 200 |
| 首次冷啟動（新 VM，剛下載完） | 約 10–40 秒（視磁碟快取） |
| tunnel URL | quick tunnel；同一 cloudflared 程序存活期間不變（pause/resume 不變） |
| `colab exec` 對 kernel 的 keepalive | 每 240 秒一次 `print`，log 一行 `rc=0` |

（VRAM/RAM 會隨 ComfyUI 是否閒置、頁面快取而略有浮動；以 `qwen4ctl.py status` 即時輸出為準。）

---

## 5. 後端關閉 Qwen4 thinking（已實測有效）

**作法**：`/content/serve.sh` 的 `llama serve` 加

```
--chat-template-kwargs '{"enable_thinking": false}'
```

（等價環境變數：`LLAMA_ARG_CHAT_TEMPLATE_KWARGS`。）llama-server 會把這組 kwargs 當成每個請求的 chat template 預設值；Qwen4 的 Jinja 模板因此走到 `effort = 'off'`，generation prompt 直接關閉 ` thinking`，系統提示變成 `Reasoning effort is set to off.`。

**實測（llama b13219，`/content/serve.sh` 帶上述旗標）**：

| 請求的 `chat_template_kwargs` | 結果 |
|---|---|
| **不帶任何 kwargs** | `content` 正常、`reasoning_content` 空、completion_tokens 少（3–25）→ **thinking 預設關閉** |
| `{"enable_thinking": false}` | 同上（相容；舊 client 的設定不用改） |
| `{"enable_thinking": true}` | **可覆寫** → thinking 開啟，回傳 `reasoning_content`（例：`2+3*4 = 2+12 = 14`） |
| `{"reasoning_effort": "off"}` | 正常、thinking 關閉 |
| `{"reasoning_effort": "low"}`（或 `high`、`xhigh`，且未帶 `enable_thinking`） | **HTTP 500**：`Conflicting thinking settings: enable_thinking=false with reasoning_effort=low`（因為後端預設 enable_thinking=false 與 effort 衝突） |

也就是說：

- **一般 client 完全不用帶 `chat_template_kwargs`**，送到 API 的請求預設就是非 thinking、只回答案。
- 若 client 想調 reasoning effort（`low`/`high`/`xhigh`），必須同時帶 `{"enable_thinking": true, "reasoning_effort": "<level>"}`；只寫 `reasoning_effort` 會 500。
- 若 client 想恢復 thinking：`{"enable_thinking": true}`（建議取樣 `temperature 1.0, top_p 0.95`）。
- 舊行為備註：沒有這個後端旗標時，Qwen4 預設為 thinking（`effort = high`），且只帶 `{"reasoning_effort": "off"}` 會因模板衝突 500——這正是為什麼要在後端用 `enable_thinking: false` 而不是叫 client 送 `reasoning_effort: "off"`。

---

## 6. API 用法

連線資訊：`BASE`（`.../v1`）、`KEY`、model `qwen4-35b-a3b-uncensored`（來自 `qwen4ctl.py url --env` 或 state）。

```bash
BASE=https://xxxx.trycloudflare.com/v1
KEY=q4-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

# 非串流（後端已關 thinking，不需要 chat_template_kwargs）
curl -sS "$BASE/chat/completions" \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{
    "model": "qwen4-35b-a3b-uncensored",
    "messages": [{"role": "user", "content": "用繁體中文自我介紹 30 字內。"}],
    "temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5,
    "max_tokens": 512
  }'

# 長回覆請用串流（quick tunnel 對非串流長請求約 100 秒上限）
curl -sS -N "$BASE/chat/completions" \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"qwen4-35b-a3b-uncensored","stream":true,
       "messages":[{"role":"user","content":"寫一篇 800 字短文"}],
       "temperature":0.7,"top_p":0.8,"max_tokens":2048}'

# 開啟 thinking（明確要求）
#   ... "chat_template_kwargs": {"enable_thinking": true}, "temperature": 1.0, "top_p": 0.95
```

```python
from openai import OpenAI
client = OpenAI(base_url="https://xxxx.trycloudflare.com/v1", api_key="q4-...")
r = client.chat.completions.create(
    model="qwen4-35b-a3b-uncensored",
    messages=[{"role": "user", "content": "你好"}],
    temperature=0.7, top_p=0.8, max_tokens=512,
)
print(r.choices[0].message.content)
```

- **取樣建議**（Qwen4 官方建議值）：非 thinking：`temperature 0.7, top_p 0.8, top_k 20, presence_penalty 1.5`；thinking：`temperature 1.0, top_p 0.95, top_k 20`（並帶 `chat_template_kwargs: {"enable_thinking": true}`）。
- 認證：`Authorization: Bearer <KEY>`；無 key 或其他 key → `401`。`/v1/models` 回傳 `qwen4-35b-a3b-uncensored`（alias）。
- 只有文字（`--no-mmproj`，無 vision）；無 WebUI（`--no-webui`；本機 `/health` 在 VM 內）；串流與非串流 `/v1/chat/completions` 皆可用；`timings` 欄位有 `predicted_per_second` 等，`usage` 正常。
- 其他 client／agent 設定（例如 OpenCode 自訂 OpenAI 相容 provider）：
  ```jsonc
  {
    "providers": {
      "qwen4": {
        "name": "Qwen4 Colab",
        "package": "aisdk:@ai-sdk/openai-compatible",
        "settings": { "baseURL": "https://xxxx.trycloudflare.com/v1" },
        "models": {
          "qwen4-35b-a3b-uncensored": {
            "modelID": "qwen4-35b-a3b-uncensored",
            "capabilities": { "tools": true, "input": ["text"], "output": ["text"],
                              "reasoning": { "supported": false } },
            "limit": { "context": 196608, "output": 8192 }
          }
        }
      }
    }
  }
  ```
  舊設定若在 provider `body` 帶 `"chat_template_kwargs": {"enable_thinking": false}` 仍完全相容（實測）；因後端已預設關閉，可省略。若 provider 支援 API key 欄位就填 `KEY`（或經環境變數）。

---

## 7. 與 `colab-t4-imagegen` 共用同一台 T4（分時輪流，已實測）

Colab 目前**同時只能有一台 GPU session**，所以若要「Qwen4 API ＋ FLUX 生圖」並存，最實際的是裝在同一台 session 分時使用：

1. 在那台 session 上跑一次 `colab-t4-imagegen/remote/setup_remote.py`（裝 ComfyUI + GGUF 模型，實測 89 GB 下載 402 秒；目錄 `/content/ComfyUI`）。
2. 生圖前：`qwen4ctl.py pause` → 釋放 VRAM（實測 1 秒）→ 送 ComfyUI workflow（`http://127.0.0.1:8188`）；生完 `POST /free`（`{"unload_models": true, "free_memory": true}`）清 VRAM；再 `qwen4ctl.py resume`（3–6 秒）。
3. **不要**對這個 session 跑 `colab-t4-imagegen/scripts/t4img.py generate -s <session>`：它的 watchdog 會在待命後 `colab stop -s <session>`，把你正在跑的 Qwen API 殺掉。要生圖請直接呼叫 ComfyUI API。
4. 實測數據（同台 T4 High-RAM）：pause 1–31 秒、FLUX.1-dev Abliterated Q6_K 20 步 1024×1024 計 174 秒、resume 6 秒；**tunnel URL 與 API key 不變**，只是生圖那 3.7 分鐘 API 不通。詳細見 `colab-t4-imagegen` skill。

---

## 8. 檔案結構

```
colab-t4-qwen4/
├── SKILL.md                   # 本檔
├── scripts/qwen4ctl.py        # 本機 CLI（唯一入口）
└── remote/serve_setup.py      # 在 Colab VM kernel 內執行：setup / resume / pause / status
```

本機狀態（可用 `QWEN4_STATE_DIR` 改位置）：
- `~/.config/colab-t4-qwen4/<session>.json`：`session/url/key/model/updated`
- `~/.config/colab-t4-qwen4/<session>.env`：`export OPENAI_BASE_URL/OPENAI_API_KEY/OPENAI_MODEL`
- `~/.config/colab-t4-qwen4/<session>.keep.pid`、`<session>.keep.log`、`keepalive_ping.py`

VM 內（`/content`，暫時）：
- `/content/models/Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf`（36 GB）
- `/content/serve.sh`（llama-server 啟動腳本，含 API key 與 thinking-off 旗標）
- `/content/tunnel.sh`、`/content/api_key.txt`（chmod 600）
- `/content/llama.log`、`/content/llama.pid`、`/content/cloudflared.log`、`/content/cloudflared.log` 對應的 `tunnel.pid`
- 安裝物：`~/.local/bin/llama`、`/usr/local/bin/cloudflared`

---

## 9. 疑難排解

| 症狀 | 處理 |
|---|---|
| `建立 session 失敗`＋`Allocation refused (precondition failed)` | 其他 GPU session 佔住名額（`colab sessions`，`colab stop -s <name>`；CPU session 可並存但第二台 GPU 不行），或暫時容量／額度（稍後重試、`colab usage`）。若只是沿用既有 session，直接 `start --session <既有名稱>`。 |
| `RuntimeError: Connection was lost`（`colab exec` WebSocket 偶發） | CLI 已自動重試一次；仍失敗再執行一次即可。**不要**用 `pkill -f "colab exec -s qwen4"` 之類的指令清理——會殺掉自己的 shell 或 keepalive 迴圈（先前踩過）。 |
| tunnel URL 502／530／連不上 | llama-server 被 pause、tunnel 掛了或 session 被回收。先 `colab sessions` 看 session；在線 → `resume`（或 `start`）；不在線 → `start`（重新下載 36 GB、新 URL）。 |
| `start` 說找不到模型／下載很慢 | 冷啟動本來就要抓 36 GB（約 4 分鐘）；磁碟剩餘要 > 40 GB。 |
| llama 起不來（health 一直非 200） | 看 `/content/llama.log` 尾段（`colab exec -s <session> -f ...` 或 `colab ls -s <session> /content`、`colab download`）；常見是 VRAM 被別的程序佔用（先 `pause` 其他 PV 或確認沒 ComfyUI 在跑）、旗標不認識（需要新版 llama.cpp，llama.app 會裝最新版）。 |
| HTTP 500 `Conflicting thinking settings` | 客戶端只送了 `reasoning_effort`（low/high/xhigh）而沒帶 `enable_thinking: true`；後端預設 `enable_thinking=false`。改送 `{"enable_thinking": true, "reasoning_effort": "low"}` 或移除 `reasoning_effort`。 |
| HTTP 401 | Key 不對；用 `qwen4ctl.py url --env` 的 key（VM 內 `/content/api_key.txt`）。`start --new-key` 會換新 key 並需更新 client。 |
| 公開 URL 逾時／長回覆被切 | quick tunnel 非串流約 100 秒上限 → 改 `"stream": true`，或縮短 `max_tokens`。 |
| 速度變慢 | 重啟後前幾次請求在暖頁面快取；ComfyUI 閒置也可能佔一些 VRAM；用 `status` 看 VRAM。 |
| `colab` 指令不存在 | 先安裝 `google-colab-cli`（`uv tool install google-colab-cli`）並由使用者本人完成 `colab` 登入；本 skill 不索取密碼或 token。 |

---

## 10. 調整／進階

- 換 session 名稱：所有子指令都有 `--session <name>`；狀態檔依 session 分開。
- 換 API key：`start --new-key`（或 `--key q4-...`）；`/content/api_key.txt` 與 `serve.sh` 會同步更新。
- 要更省 VRAM（讓 GPU 給其他程式）：調低 `--moe-cache-mib`（例如 4096）或調低 `-c`（例如 16384）；代價是 Qwen4 解碼變慢。在 `remote/serve_setup.py` 的 `LLAMA_ARGS` 改，然後 `start`（會重啟 llama 套用新參數）。
- 換模型／quant：改 `remote/serve_setup.py` 的 `MODEL_REPO`、`MODEL_FILE`、`MODEL_MIN_GB`、`ALIAS`（`--chat-template-kwargs` 是 Qwen4 模板專屬，換模型時要確認該模型支援 `enable_thinking`）。
- 想用 vision：把 `mmproj` 檔也下載並移除 `--no-mmproj`（本 skill 未含；T4 15.6 GB 下會排擠 VRAM，不保證速度）。
- 模型是 `Qwen4-35B-A3B`（35B total／3B active MoE + 20B n-gram embedding + MTP），這個 skill 只開純文字、非 thinking、192K context、Q4_K_M。
