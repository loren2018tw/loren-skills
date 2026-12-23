---
name: colab-t4-imagegen
description: 用 Google Colab 的 T4 High-RAM GPU（ComfyUI + GGUF + SDXL）多模型多 LoRA 產圖：FLUX.1（dev／schnell／krea／kontext）、Z-Image-Turbo（含無審查 abliterated 版）、FLUX.2 klein（文生圖／參考圖編輯）、SDXL 寫實與動漫（RealVisXL、Juggernaut XL、Animagine XL），可用 --lora 疊加精選 LoRA。只需本機一支 CLI；自動建立 session、先列模型給使用者選再只下載所選模型的配套檔案、出圖回傳，用完待命 15 分鐘，沒有新工作就自動關機。Use when the user asks to 用 Colab/T4 生圖、產圖、文生圖、參考圖生圖、改圖、換造型、角色一致性、加 LoRA、借用 GPU 出圖, or when you need image generation and the local machine has no usable GPU.
license: MIT
---

# Colab T4 多模型＋LoRA 產圖

借用 Google Colab 的 **T4 High-RAM** GPU（15GB VRAM / ~51GB RAM，約 1.3–1.5 CU/小時；實際以 Colab「View resources」即時速率為準，費率會浮動），跑 **ComfyUI + GGUF 量化的 FLUX.1／Z-Image／FLUX.2 klein + SDXL checkpoints + LoRA**。
本機只需要 `colab` CLI 與 Python 3（不用本機 GPU、不用開網頁、不用懂 ComfyUI）。`scripts/t4img.py` 會全自動處理：

1. 沒有 session → `colab new --gpu T4 --high-mem` 開一台
2. 沒有環境 → clone ComfyUI + ComfyUI-GGUF、安裝套件，再**只下載所選模型的配套檔案**（該模型的 UNet／checkpoint + 文字編碼器 + VAE，全部免 token；不再預設下載全部模型）
3. 送出 ComfyUI 工作流 → 等生成 → 下載 PNG 與 `.json` 紀錄到本機
4. **結束後進入待命 15 分鐘**；期間沒有新工作，背景 watchdog 自動 `colab stop` 關機（對話結束也照樣關）。有新工作就重新倒數 15 分鐘

> 下文 `<SKILL_DIR>` 指本 `SKILL.md` 所在資料夾（本機為 `~/.agents/skills/colab-t4-imagegen`）；`<PYTHON>` 用 `python3`。

---

## 0. 第一次使用：先講花費，再問模型（必做）

先跟使用者說清楚：這個技能會用他的 Google Colab 額度開一台 **T4 High-RAM**（需要 Colab Pro 以上的 `--high-mem` 額度，約 **1.3–1.5 CU／小時**，實際以 Colab「View resources」即時速率為準、費率會浮動；開機就計費），**最後一次使用後待命 15 分鐘會自動關機**。冷啟動只下載所選模型的配套檔案（約 7–14GB，約 1–2 分鐘；若加 `--all` 才下載全部模型約 89GB）。

1. **檢查登入／餘額／現況**：

   ```bash
   <PYTHON> <SKILL_DIR>/scripts/t4img.py status
   ```

   - 找不到 `colab` CLI：請使用者先安裝 `google-colab-cli`（`uv tool install google-colab-cli` 或 `pip install google-colab-cli`），並由使用者本人完成 Google 登入；**不要向使用者索取密碼、token 或驗證碼**。
   - 餘額低於約 5 運算單元：先提醒使用者，不要開機。
   - 若 session 不在線、ComfyUI 沒跑：不用處理，`generate` 會自動開機與安裝。

2. **列出模型並請使用者選擇**（除非使用者已在訊息中明確指定模型；若使用者已在本次對話指定過「以後都用某模型」，後續可直接沿用不必再問）：

   ```bash
   <PYTHON> <SKILL_DIR>/scripts/t4img.py models
   ```

   - 用提問工具（如 `question`）把選項給使用者選，**不要自己預設**。
   - **需要參考圖的模型（`flux-kontext`、`flux2-klein-edit`）**：順便問「要拿哪張圖當參考？」，並確認檔案路徑存在。
   - 想要更銳利／更細節／更快或特定風格，可順便問要不要加 LoRA（見下方 LoRA 表）。
   - **選完再跑 `setup --model <模型id>`**（見下一節）：只會下載所選模型的配套檔案；若只要直接生圖，`generate --model <id>` 也會自動下載該模型配套檔案，不需要先手動 `setup`。
   - ⚠️ **不要**用 `setup --all` 當預設（那會下載全部模型約 89GB）；只有使用者明確要求全部下載才用。

   | 模型 id | 類型 | 架構 | 預設尺寸 | 預設步數／設定 | T4 速度 | 什麼時候選 |
   |---|---|---|---|---|---|---|
   | `flux-schnell` | 文生圖 | FLUX.1 | 1024×1024 | 4 步 | 約 35–60 秒 | 最快草稿、試構圖、大量出圖 |
   | `flux-dev` | 文生圖 | FLUX.1 | 1024×1024 | 20 步、guidance 3.5 | 約 2–2.5 分鐘 | FLUX.1 品質最佳、指令跟隨好，正式成品 |
   | `flux-abliterated` | 文生圖 | FLUX.1 | 1024×1024 | 20 步、guidance 3.5 | 約 2–2.5 分鐘 | FLUX.1-dev 去除拒絕機制的無審查版（Abliterated v2，Q6_K GGUF 9.86GB）；結構同 flux-dev，可搭 FLUX LoRA |
   | `flux-krea` | 文生圖 | FLUX.1 | 1024×1024 | 28 步、guidance 4.5 | 約 3 分鐘 | 寫實攝影感、人像、產品質感、光影層次 |
   | `flux-kontext` | 參考圖 | FLUX.1 | 1344×768 | 20 步、guidance 2.5 | 約 4–4.5 分鐘 | 參考圖生成／改圖（角色一致性、換造型換景） |
   | `realvisxl` | 文生圖 | SDXL | 1024×1024 | 30 步、cfg 5、dpmpp_sde/karras | 約 1–1.5 分鐘 | 寫實人像／顏值／膚質；SDXL LoRA 生態完整 |
   | `juggernautxl` | 文生圖 | SDXL | 1024×1024 | 30 步、cfg 5、dpmpp_2m/karras | 約 1 分鐘 | 攝影／電影感全能（人像、場景、風景、產品） |
   | `animagine-xl` | 文生圖 | SDXL | 1024×1024 | 28 步、cfg 5、euler_ancestral | 約 1 分鐘 | 動漫／插畫（Danbooru 標籤提示詞；漫劇、立繪） |
   | `z-image-turbo` | 文生圖 | Z-Image 6B | 1024×1024 | 8 步、cfg 1、res_multistep | 約 1.5 分鐘 | 2026 熱門蒸餾模型：8 步、指令跟隨強、中英文字渲染佳，寫實／插畫／設計全能 |
   | `z-image-turbo-abliterated` | 文生圖 | Z-Image 6B | 1024×1024 | 8 步、cfg 1、res_multistep | 約 1.5 分鐘 | Z-Image-Turbo ＋ Qwen3-4B Abliterated V1 無審查文字編碼器；其餘設定同 z-image-turbo，想放寬文字編碼器限制時選 |
   | `flux2-klein` | 文生圖 | FLUX.2 klein 4B | 1024×1024 | 4 步、cfg 1、euler | 約 30–40 秒 | 新一代 FLUX.2 klein 蒸餾版：4 步快出、寫實與世界知識佳（Apache 2.0） |
   | `flux2-klein-edit` | 參考圖 | FLUX.2 klein 4B | 跟隨參考圖（約 1MP） | 4 步、cfg 1、euler | 約 35–45 秒 | 參考圖編輯：依指令改圖／改色／加減物件，快又聽話 |

   別名可用（常用）：`schnell`、`dev`、`abliterated`、`krea`、`kontext`、`realvis`、`juggernaut`、`anime`、`zimage`、`zimage-abliterated`（無審查）／`zimage-uncensored`、`klein`、`klein-edit` 或完整模型名稱。

3. **下載所選模型的配套檔案（setup）**：

   ```bash
   # 只準備使用者選的模型（可多個，逗號分隔；只下載 UNet/checkpoint + 文字編碼器 + VAE）
   <PYTHON> <SKILL_DIR>/scripts/t4img.py setup --model z-image-turbo-abliterated

   # 需要 LoRA 時一併下載指定 LoRA（可重複）
   <PYTHON> <SKILL_DIR>/scripts/t4img.py setup --model flux-krea --lora krea-realism --lora antiblur
   ```

   - 也可以直接執行 `generate --model <id>`：沒有 session 時會自動建立並只下載該模型配套檔案；在線 session 缺檔時會自動補下載後重試。
   - 若在終端機直接跑 `setup` 且沒給 `--model`，CLI 會列出模型清單讓你選；由 agent 呼叫時請先問過使用者，再帶 `--model`。

---

## 1. 產圖

```bash
# 文生圖（首次或自動關機後會先建環境，約 4–8 分鐘）
<PYTHON> <SKILL_DIR>/scripts/t4img.py generate "a cinematic photo of ..." --model flux-dev

# 參考圖生成／改圖（FLUX.1 kontext 或 FLUX.2 klein edit）
<PYTHON> <SKILL_DIR>/scripts/t4img.py generate "Keep the character's identity, face and fur pattern; make the cat wear a small red scarf" \
  --model flux-kontext --ref "/path/to/reference.jpg"

# 加 LoRA（可重複 --lora，多個會串接疊加）
<PYTHON> <SKILL_DIR>/scripts/t4img.py generate "editorial portrait of a woman in soft window light" \
  --model flux-krea --lora krea-realism:0.8 --lora antiblur:0.6 --seed 42

# SDXL 寫實 + 細節 LoRA
<PYTHON> <SKILL_DIR>/scripts/t4img.py generate "close-up beauty portrait, soft natural light, 85mm" \
  --model realvisxl --lora detail-tweaker:1.0 -o outputs

# 常用選項：尺寸、種子、張數、提示詞檔、輸出資料夾
<PYTHON> <SKILL_DIR>/scripts/t4img.py generate "prompt..." --model flux-krea \
  --size 1344x768 --seed 42 -n 2 -o outputs
<PYTHON> <SKILL_DIR>/scripts/t4img.py generate --prompt-file prompts/my.txt --model zimage
```

- 成品存到 `-o` 資料夾（預設 `./outputs`），命名 `<模型>_<seed>_<編號>_.png`；旁邊有同名 `.json`（提示詞、負向、seed、尺寸、步數、cfg／guidance、sampler、LoRA 清單與強度、模型、耗時、參考圖路徑），可用來重現。
- 完成後把**檔案路徑**告訴使用者（情況允許就附圖）；要調整就改提示詞／seed／LoRA 再跑。
- 提示詞用**英文**最準（`animagine-xl` 用 Danbooru 標籤、可混英文與少量中文）；各模型寫法、配方與 LoRA 組合見 [references/prompting.md](references/prompting.md)。
- 尺寸須為 16 的倍數、256–2048；T4 15.6GB 建議 ≤ 約 140 萬像素（1024×1024、1344×768、896×1152、832×1216…）。
- 完整參數：`<PYTHON> <SKILL_DIR>/scripts/t4img.py generate --help`。

### 參考圖模型重點

- **`flux-kontext`**：預設 1344×768、20 步、guidance 2.5（可加 `--guidance 3.0`）。提示詞寫成**編輯指令**：「保留什麼（身分、臉、花色、背景）＋改變什麼」比堆形容詞有效。視圖／角色朝向常被參考圖帶走（例如原圖有左向 3/4，模型就一直畫左向）；把參考圖**水平翻轉**另存後當 `--ref`，通常立刻改善。一次只改一件事；要精確 16:9 可在輸出後把 1344×768 置中裁成 1344×756。
- **`flux2-klein-edit`**：4 步、cfg 1；**輸出尺寸直接跟隨參考圖比例**（內部先縮到約 1MP，`--size` 無效）。直接寫「把什麼改成什麼」的指令，例如 `Change the bag color to blue, keep everything else identical.`；要保留主體就明講 `keep the same person, pose, composition and background`。

### LoRA 怎麼用

- `--lora NAME[:STRENGTH]`：`NAME` 可用下表的 id（`_`／`-` 不分、大小寫不分），或直接填 `models/loras/` 下的檔名（如 `my_lora.safetensors:0.8`）。可重複多個，會依序串接 `LoraLoaderModelOnly`。
- 不寫 `:STRENGTH` 就用該 LoRA 預設強度；強度可負（`detail-tweaker:-1` 降低細節）。
- 只允許用在對應架構（見表）；用錯架構 CLI 會直接報錯。
- 新增的模型或 LoRA 第一次使用前，用 `setup --model <模型id>`（或 `--lora <LoRA id>`）補下載；`generate` 若發現遠端缺檔也會自動補下載所選模型／LoRA 的檔案（已下載的會跳過）。

| LoRA id | 適用模型 | 預設強度 | 用途／說明 |
|---|---|---|---|
| `krea-realism` | flux-dev／abliterated／krea／schnell | 0.8 | FLUX.1-Krea 專用寫實感（0.6–0.9）：皮膚、真實光影 |
| `antiblur` | flux-dev／abliterated／krea／schnell | 0.8 | 去模糊、銳利化（0.6–0.9） |
| `add-details` | flux-dev／abliterated／krea／schnell | 0.8 | 增加微細節、材質（0.6–0.9） |
| `detail-tweaker` | realvisxl／juggernautxl／animagine-xl | 1.0 | SDXL 細節滑桿 -3~3（正值加細節 0.8–1.5） |
| `lightning-4step` | SDXL 三款 | 1.0 | SDXL 4 步加速：搭配 `--steps 4 --cfg 1 --sampler euler --scheduler sgm_uniform` |
| `zimage-realism` | z-image-turbo／z-image-turbo-abliterated | 0.8 | Z-Image 寫實感（0.6–1.0）；提示詞加觸發詞 `Realism` |
| `dejpeg` | z-image-turbo／z-image-turbo-abliterated | 0.7 | Z-Image 去 JPEG 感、加細節（0.5–1.0） |

**熱門組合（實測配方）**

- FLUX.1 Krea 寫實升級：`--model flux-krea --lora krea-realism:0.8 --lora antiblur:0.6`（或 `antiblur:0.6 --lora add-details:0.6` 走通用細節流）
- FLUX.1 dev 細節流：`--model flux-dev --lora antiblur:0.7 --lora add-details:0.7`
- Z-Image 寫實＋去壓縮：`--model zimage-turbo --lora zimage-realism:0.8 --lora dejpeg:0.5`（提示詞記得含 `Realism`）
- SDXL 人像細節：`--model realvisxl --lora detail-tweaker:1.0`（Juggernaut 亦可）
- SDXL 快速草稿：`--model realvisxl --lora detail-tweaker:1.0 --lora lightning-4step:1.0 --steps 4 --cfg 1 --sampler euler --scheduler sgm_uniform`（約省 4–6 倍時間；細節略降，定稿再關掉 lightning）

---

## 2. 待命與自動關機（全自動，不必使用者操作）

- 每次 `setup`／`generate` 結束，CLI 會把該 session 設為**待命 15 分鐘**，並啟動獨立於本機終端與本對話的 **watchdog 背景程序**；到期沒有新工作就自動執行 `colab stop -s <session>`。
- 待命期間只要有新的 `generate`／`setup`，就會標記「使用中」、暫停倒數；結束後重新給 15 分鐘。
- 生成途中程式意外中斷時，heartbeat 停止超過 3 分鐘，watchdog 也會自動關機，不會讓機器一直開著燒額度。
- 想改待命時間：`--idle-minutes N`；`--stop-after` 做完立刻關；`keep` 延長；`stop` 立刻關。
- 狀態檔在 `~/.config/colab-t4-imagegen/keep/`（可用環境變數 `T4IMG_STATE_DIR` 改位置），內含 `<session>.json` 與 watchdog 日誌 `<session>.log`。
- **共用 T4（同一 session 也跑 `colab-t4-qwen4` 的 llama-server）**：預設 session `qwen4` 不套用待命自動關機（`_finish_session` 會略過 arm_standby），也可在任何指令加 `--no-standby` 停用 watchdog，由使用者自己決定何時關機。
- **沿用現有 T4 High-RAM session**：`generate`／`setup` 時若指定的 session（預設 `flux-t4`）不在線，會先找 `colab sessions` 裡現成的 T4 High-RAM session（例如 `qwen4`）直接沿用，**不另開新 session**（並自動不設待命自動關機）；只有完全沒有現成 T4 High-RAM session 時才會嘗試 `colab new`，建立失敗才報錯。

### 手動切換 LLM ↔ ComfyUI（`llm-off` / `llm-on` / `comfy-stop`）

LLM 與 ComfyUI 共用同一張 T4 的 15 GB VRAM，需要手動切換時（預設 session `qwen4`，可用 `-s` 改）：

```bash
# 1) 生圖前：手動停用 llama-server（保留 cloudflare tunnel，等待 VRAM 釋放；不設定待命 watchdog）
<PYTHON> <SKILL_DIR>/scripts/t4img.py llm-off

# 2) 生圖（ComfyUI 沒跑時 generate 會自動啟動它；qwen4 不會被自動關機）
<PYTHON> <SKILL_DIR>/scripts/t4img.py generate "prompt" --model flux-krea -s qwen4

# 3) 生圖後：手動啟用 llama-server（會先停用 ComfyUI 釋放 VRAM，再啟動 /content/serve.sh，
#    確認 tunnel 與 /v1/models；mmap 延遲載入約 2–8 秒）
<PYTHON> <SKILL_DIR>/scripts/t4img.py llm-on

# 只停用 ComfyUI（不開回 LLM）
<PYTHON> <SKILL_DIR>/scripts/t4img.py comfy-stop
```

遠端邏輯在 `remote/llm_ctl.py`（`__LLM_MODE__` 由本機替換為 `stop`／`start`）與 `remote/stop_comfy.py`；使用 `/content/serve.sh`、`/content/tunnel.sh`、`/content/api_key.txt` 的 qwen4 佈局。

---

## 3. 指令一覽

| 指令 | 說明 |
|---|---|
| `models` | 列出模型、LoRA、速度、預設值與別名 |
| `status [--session flux-t4]` | 檢查 colab CLI／登入、餘額、sessions、遠端 GPU/RAM/ComfyUI 狀態、各模型與 LoRA 配套檔案是否齊全 |
| `setup --model <id> [--model <id2>] [--lora <lora>] [--session flux-t4] [--idle-minutes 15]` | 建立／修復 session 與環境，**只下載所選模型（及指定 LoRA）的配套檔案**；`--all` 才會下載全部模型（約 89GB）；結束後待命 |
| `generate ...` | 產圖（session 不在線自動 setup 並下載所選模型配套檔案；在線 session 缺該模型／LoRA 檔案會自動補下載重試） |
| `sessions` | 列出 Colab session 與本技能的待命倒數 |
| `keep --session flux-t4 --minutes 60` | 延長待命（上限 240 分鐘） |
| `stop --session flux-t4` 或 `stop --all` | 立即關機 |
| `llm-off [-s qwen4]`（別名 `llm-stop`／`pause-llm`） | 手動停用 llama-server（保留 tunnel、釋放 VRAM；不碰 watchdog） |
| `llm-on [-s qwen4]`（別名 `llm-start`／`resume-llm`） | 手動啟用 llama-server：先停用 ComfyUI，再啟動並檢查 tunnel／`/v1/models` |
| `comfy-stop [-s qwen4]`（別名 `stop-comfy`） | 手動停用 ComfyUI 伺服器釋放 VRAM（不影響 llama-server） |
| `_watchdog` | 內部用，不要直接呼叫 |

`generate` 參數：

| 參數 | 說明 | 預設 |
|---|---|---|
| `--model`, `-m` | 模型 id（**必填**）：見上表 12 個模型 | — |
| `--ref` | 參考圖路徑（`flux-kontext`／`flux2-klein-edit` 必填；會自動上傳到遠端 `ComfyUI/input/ref_<md5前12碼>.<副檔名>`） | — |
| `--lora` | 疊加 LoRA `NAME[:STRENGTH]`，可重複（已註冊 id 或 `models/loras/` 檔名） | — |
| `--prompt-file` | 從文字檔讀提示詞（取代 positional prompt） | — |
| `--negative` | 負向提示詞（不指定＝用模型預設：SDXL 有預設、Flux／Flux.2／Z-Image 留空） | 模型預設 |
| `--size` / `-W` / `-H` | 尺寸，如 `1344x768`（16 的倍數；`flux2-klein-edit` 忽略） | 見各模型 |
| `--seed` | 種子；不指定就隨機 | 隨機 |
| `-n`, `--batch` | 一次生成張數 | 1 |
| `--steps` | 採樣步數 | schnell 4／klein 4／zimage 8／dev 20／kontext 20／krea 28／SDXL 28–30 |
| `--guidance` | FluxGuidance（FLUX.1 用） | dev 3.5／krea 4.5／kontext 2.5 |
| `--cfg` | CFG（SDXL、Z-Image、FLUX.2 用；FLUX.1 用 `--guidance`） | SDXL 5.0／zimage 1.0／klein 1.0 |
| `--sampler` / `--scheduler` | 覆寫 KSampler 的 sampler／scheduler（SDXL、Z-Image、FLUX.1；FLUX.2 無效） | 各模型預設（SDXL dpmpp_sde／dpmpp_2m／euler_ancestral+Karras／normal 等） |
| `-s`, `--session` | Colab session 名稱 | `flux-t4` |
| `-o`, `--out` | 本機輸出資料夾 | `outputs` |
| `--timeout` | 遠端生成逾時秒數 | 1200 |
| `--idle-minutes` | 完成後待命分鐘數；0 = 立即關 | 15 |
| `--stop-after` | 完成後立即關機，不待命 | — |
| `--no-standby` | 完成後不進入待命、不啟動自動關機 watchdog（共用 session 用） | — |
| `--dry-run` | 只印出會送出的 ComfyUI workflow，不執行 | — |

---

## 4. 疑難排解

- **登入失敗（401/403）**：請使用者本人重新登入 `colab` CLI；不要自行處理憑證。
- **`colab new` 失敗（capacity／額度不足）**：稍等再試；或 `colab sessions` 看是否有別的 session 佔用配額。除了本技能的 `flux-t4`，不要擅自停掉其他 session。
- **ComfyUI 沒回應**：CLI 會自動嘗試 `remote/start_comfy.py`，必要時重跑安裝；仍失敗就執行 `status` 看遠端狀態與日誌。
- **生成失敗（NODE_ERRORS／OOM）**：降尺寸（1024×1024、896×896、832×1216）、`-n 1`、減少步數或拿掉 LoRA；Z-Image／FLUX.2 的 Qwen3-4B 文字編碼器佔 8GB，若 OOM 可把 `models/clip/qwen_3_4b.safetensors` 換成 `qwen_3_4b_fp8_mixed.safetensors`（5.6GB，詳見 setup_remote.py 的 MODEL_FILES 註解）。
- **找不到參考圖**：確認本機路徑；支援 jpg/png/webp 等圖片。
- **冷啟動慢是正常的**：Colab VM 的 `/content` 不保留，每次重新開機都會重新下載所選模型的配套檔案（約 7–14GB，Colab 網路快，實測約 1–2 分鐘；全部模型約 89GB，需 `setup --all`）。
- **模型／LoRA 缺檔**：`status` 會列出各模型是否就緒與缺哪些檔；執行 `setup --model <id>` 補下載該模型配套檔案（已下載的會跳過），或在 `generate` 時自動補下載。
- **LoRA 報「不適用於模型」**：看 `models` 的適用架構欄；FLUX LoRA 只給 flux-dev／flux-abliterated／krea／schnell，SDXL LoRA 只給 SDXL 三款，Z-Image LoRA 只給 z-image-turbo／z-image-turbo-abliterated。
- **用了 LoRA 但效果不明顯／過頭**：強度先試 0.5–0.8；FLUX dev/krea 的 LoRA 有時 0.6 左右最自然；SDXL 的 `detail-tweaker` 可到 1.5，負值可減細節。

---

## 5. 檔案結構與新增模型／LoRA

```
colab-t4-imagegen/
├── SKILL.md
├── scripts/t4img.py            # 本機 CLI（唯一入口）
├── remote/setup_remote.py      # 遠端安裝：ComfyUI + GGUF + 只下載 WANTED_FILES 指定的模型檔案（MODEL_FILES 目錄）
├── remote/start_comfy.py       # 遠端啟動 ComfyUI
├── workflows/                  # ComfyUI API 工作流模板（含 __PROMPT__ 等佔位符）
│   ├── flux_dev_api.json / flux_schnell_api.json / flux_krea_api.json / flux_kontext_api.json
│   ├── realvisxl_api.json / juggernautxl_api.json / animaginexl_api.json
│   ├── zimage_turbo_api.json / zimage_turbo_abliterated_api.json
│   ├── flux2_klein_api.json / flux2_klein_edit_api.json
└── references/prompting.md     # 提示詞訣竅、LoRA 組合與各模型範例
```

新增模型三步驟：

1. 在 `workflows/` 放一個 ComfyUI API 格式的工作流模板（佔位符：`__PROMPT__`、`__NEGATIVE__`、`__WIDTH__`、`__HEIGHT__`、`__BATCH__`、`__SEED__`、`__STEPS__`、`__CFG__`、`__GUIDANCE__`、`__PREFIX__`，參考圖用 `__IMAGE__`）。模板裡載入器節點的模型檔名（`unet_name`／`ckpt_name`／`clip_name*`／`vae_name`）就是這個模型的「配套檔案」，CLI 會自動從模板推導下載清單，不需另寫對照表。
2. 在 `scripts/t4img.py` 的 `MODELS` 加一筆：`label`、`kind`、`arch`、`template`、`unet`、`steps`、`guidance`／`cfg`、`has_guidance`、`needs_ref`、`size`、`aliases`、`speed`、`desc`；SDXL 類可加 `sampler`、`scheduler`、`negative`。`arch` 決定可用哪些 LoRA（`flux`／`sdxl`／`zimage`／`flux2`／`flux-kontext`）。
3. 在 `scripts/t4img.py` 與 `remote/setup_remote.py` 的 `MODEL_FILES` 同步加上下載來源：`(HF repo, repo 內路徑, models 子資料夾, 最小 GB, 用途標籤[, 本機檔名])`（本機檔名省略時取 basename；repo 內子路徑如 `split_files/...` 會自動搬到子資料夾根）。之後 `setup --model <id>` 只會處理該模板用到的檔案。

新增 LoRA：在 `scripts/t4img.py` 的 `LORAS` 加一筆（`file`、`archs`、`strength`、`desc`），並在兩邊的 `MODEL_FILES` 加下載來源（`models` 子資料夾用 `loras`）。之後 `models`、`status`、`generate --lora`、`setup --lora` 就會自動包含。
