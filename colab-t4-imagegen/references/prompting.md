# 提示詞訣竅與範例（多模型）

## 通用原則

- **用英文寫提示詞**（`animagine-xl` 用 Danbooru 標籤；其他模型英文最準）。模型對英文的理解與細節還原最好。
- 依序描述：**主體 → 動作／姿勢 → 外觀細節 → 構圖／視角 → 光線 → 背景 → 風格／鏡頭**。
- FLUX、Z-Image、FLUX.2 用自然語言句子即可，不需要 `masterpiece, best quality, 8k` 這類堆疊詞；`--negative` 通常留空。
- 明確講「只有什麼」與「不要什麼」：例如 `no text, no watermark, plain seamless background`。
- 一次只改一個變數（seed、提示詞、尺寸、LoRA），才知道是哪個改動生效；`.json` 紀錄可完整重現。

## 尺寸建議（T4 15GB）

| 用途 | 尺寸 | 備註 |
|---|---|---|
| 方形頭像／產品 | 1024×1024 | 各模型預設，最穩 |
| 橫幅 16:9 | 1344×768（或 1216×704） | kontext 預設；要精確 16:9 再置中裁成 1344×756 |
| 直幅 3:4 / 9:16 | 896×1152 / 768×1344 / 832×1216 | SDXL 直幅建議 832×1216；總像素 ≤ 約 140 萬最安全 |
| 快速草稿 | 768×768、1024×576 | schnell 4 步、klein 4 步、z-image 8 步可快速試 |

尺寸必須是 16 的倍數；OOM 或生成失敗時先降尺寸、把 `-n` 設為 1、拿掉 LoRA。

## 各模型提示詞風格

### flux-schnell（4 步、草稿）
短句、關鍵名詞清楚即可：
```
cozy reading nook by a rainy window, warm lamp light, photorealistic
```

### flux-dev（20 步、正式成品）
完整自然語言句子，會更聽從構圖與細節：
```
A weathered fisherman mending a net on a wooden dock at dawn, mist over calm water,
low golden sunlight from the left, medium shot, 35mm documentary photography
```

### flux-krea（28 步、寫實攝影感）
用攝影語言：機型、鏡頭、底片、光線品質、時間。
```
Cinematic photo of a vintage red sports car parked on a coastal road at golden hour,
film grain, 35mm lens, warm backlight, shallow depth of field, shot on Kodak Portra 400
```
```
Editorial portrait of an elderly craftsman in his workshop, soft window light,
85mm f/1.4, natural skin texture, muted earth tones
```

### flux-kontext（參考圖生成／改圖）
寫成**編輯指令**，明確說「保留」與「改變」：
```
Keep the cat's identity, face, greenish-yellow eyes and silver tabby fur pattern unchanged.
Make the cat wear a small matte black-framed pair of glasses.
Rest of the image, pose and plain light-grey studio background unchanged.
```
技巧：
- 參考圖的**朝向**會影響生成：參考圖左向 3/4，模型容易一直畫左向。要右向就先把參考圖水平翻轉（`PIL.Image.transpose(Image.FLIP_LEFT_RIGHT)`）另存，再當 `--ref`。
- 參考圖有多個視圖時，提示詞要指定「每個視圖各自要什麼姿勢」，並要求 `same identity, same tabby pattern across both views`。
- 換造型／加配件：指定配件在畫面的哪個位置、尺寸、材質（`small, matte black, transparent lenses`）。
- 一次一個改動；`--guidance 3.0` 通常比 2.5 更聽指令（太高會僵硬）。
- 距離精確 16:9：輸出 1344×768 置中裁切上下各 6px → 1344×756。

### realvisxl（SDXL、30 步、cfg 5、dpmpp_sde/karras）
SDXL 用自然語言＋攝影/品質詞；負向已有預設（可覆寫或清空）。擅長人臉、皮膚、半身／特寫。
```
Close-up beauty portrait of a young woman with natural freckles, soft golden hour
window light, 85mm f/1.8, shallow depth of field, natural skin texture, editorial
fashion photography, warm neutral background
```
- 提示詞結尾可加 `photorealistic, raw photo, 8k uhd, dslr, soft lighting, high quality` 之類的品質詞（SDXL 吃這套）。
- 直幅人像：`--size 832x1216`。
- 負向不指定時用預設 `worst quality, low quality, illustration, 3d, 2d, painting, cartoons, sketch, watermark, text`。

### juggernautxl（SDXL、30 步、cfg 5、dpmpp_2m/karras）
攝影／電影感全能，場景與人像都強；**負向預設留空**（模型卡建議先不用負向）。
```
Cinematic mid shot photo of a woman in a trench coat walking through a neon-lit
Tokyo alley at night, wet pavement reflections, 35mm lens, shallow depth of field,
film grain, moody cyan and amber lighting
```
- CFG 3–7（越低越自然）；`--cfg 4` 可更寫實。
- 直幅：`--size 832x1216`；橫幅：`--size 1216x832`。

### animagine-xl（SDXL 動漫、28 步、cfg 5、euler_ancestral）
用 Danbooru 標籤式英文提示詞；品質詞放最後：`masterpiece, high score, great score, absurdres`。
```
1girl, solo, long hair, looking at viewer, smile, school uniform, cherry blossoms,
outdoors, spring, upper body, masterpiece, high score, great score, absurdres
```
- 負向已有預設（模型卡標準）；可覆寫。
- 直幅 `--size 832x1216`。

### z-image-turbo（6B、8 步、cfg 1、res_multistep/simple）
自然語言、完整句子；8 步就出圖，指令跟隨強，**中英文字**也能正確渲染。
```
A cozy specialty coffee shop storefront on a rainy evening, warm light glowing through
the window, a wooden sign reading "SLOW MORNING", puddles reflecting neon, cinematic
photography, 35mm lens, film grain
```
- 不需要負向；`--steps 9` 可微調細節，`--cfg` 保持 1。`--size 1344x768` 橫幅或 `896x1152` 直幅都可以。
- 加 LoRA：`--lora zimage-realism:0.8 --lora dejpeg:0.5`，並在提示詞前加觸發詞 `Realism`，可提升寫實膚質、降低塑膠感。

### flux2-klein（4B 蒸餾、4 步、cfg 1、euler）
自然語言句子；寫實、海報、文字、世界知識都不錯。4 步即完成。
```
A ceramic pour-over coffee set on a walnut table beside a window, soft morning light,
minimal beige backdrop, product photography, 85mm, shallow depth of field
```
- 想要更細可 `--steps 6~8`（仍保持 `--cfg 1`）；提示詞越明確越好，無需負向。

### flux2-klein-edit（參考圖編輯、4 步、cfg 1、euler）
直接寫「改什麼」與「保留什麼」，輸出比例跟隨參考圖（約 1MP）：
```
Change the bag color to blue, keep everything else identical: same woman, same pose,
same lighting, same background.
```
```
Add a small matte black Santa hat on the cat's head; keep the cat's identity, fur
pattern, eyes and the plain background unchanged.
```
- 一次改一件事；要換背景就寫 `Replace the background with ... while keeping the subject identical`。
- 需要精修人物一致性時優先用 `flux-kontext`；要快、要聽指令改色加物就用 `flux2-klein-edit`。

## LoRA 組合與範例

| 情境 | 指令（重點） |
|---|---|
| Krea 寫實升級 | `--model flux-krea --lora krea-realism:0.8 --lora antiblur:0.6` |
| FLUX dev 細節流 | `--model flux-dev --lora antiblur:0.7 --lora add-details:0.7` |
| Z-Image 寫實去壓縮 | `--model zimage-turbo --lora zimage-realism:0.8 --lora dejpeg:0.5`（提示詞含 `Realism`） |
| SDXL 人像細節 | `--model realvisxl --lora detail-tweaker:1.0` |
| SDXL 4 步快試 | `--model realvisxl --lora detail-tweaker:1.0 --lora lightning-4step:1.0 --steps 4 --cfg 1 --sampler euler --scheduler sgm_uniform` |

- LoRA 強度由 0.5–0.8 起試；同時疊多個時每個先給 0.5–0.7，避免過度銳化或蠟感。FLUX.1-krea 疊兩個 LoRA 會比原版多約 1–2 分鐘（實測約 5 分鐘）；SDXL 4 步 Lightning 實測約 40 秒。
- `detail-tweaker` 可負值（如 `-1`）降低細節、柔化皮膚。
- `lightning-4step` 只建議草稿／快試；正式成品關掉它並回到 30 步。
- 使用未註冊 LoRA：把 `.safetensors` 上傳到遠端 `models/loras/` 後用檔名指定（或請技能維護者加入 `LORAS` 與 `MODEL_FILES`）。

## 範例：角色設定圖（兩視圖、16:9）

參考：`Money-全身三視圖_flip.jpg`（銀灰虎斑貓三視圖）→ 左正面坐姿＋右 3/4 右向坐姿，戴黑框眼鏡：

```
A 16:9 horizontal photorealistic character costume sheet of Money, a silver-grey classic
tabby male cat. Two views of the SAME cat standing side by side on one shared ground line:
LEFT — front view sitting pose, looking straight at the camera;
RIGHT — three-quarter view sitting pose, nose pointing toward the RIGHT edge of the image.
Keep his identity and markings identical in both views: curled-back upright ears, dark
charcoal-grey "M" mark on the forehead, large greenish-yellow eyes, brick-pink nose with
dark outline, white muzzle and whiskers, silver-grey classic tabby coat.
He wears small matte black-framed glasses with clear lenses. No collar. No text, no labels,
no watermark. Plain seamless neutral light-grey studio background, soft frontal side light.
```

實際輸出：1344×768，約 4 分鐘（`flux-kontext`、seed 1004、guidance 3.0）。

## 更多食譜

- **商品照**（flux-krea／dev）：`Studio product photo of a ceramic pour-over coffee dripper on a walnut table, soft window light from the left, minimal beige backdrop, 85mm macro, natural textures`
- **風景**（flux-dev／juggernautxl，16:9）：`Misty mountain lake at sunrise, pine forest along the shore, mirror-like reflection, soft pink and blue sky, wide landscape, 24mm, photorealistic`
- **一次多張試 seed**（schnell／klein／zimage）：`-n 4`，或迴圈換 `--seed`，從 `.json` 對照。
- **以圖改圖**（kontext／klein-edit）：先跑一次純文生圖得到喜歡的構圖，再以該 PNG 當 `--ref` 加 `Change only ... keep everything else identical.`
- **海報／招牌文字**（z-image-turbo）：把要出現的字用引號寫在提示詞裡（`a wooden sign reading "SLOW MORNING"`）；Z-Image 對中英文字形支援很好。
- **動漫立繪**（animagine-xl）：`1girl, solo, full body, standing, ... masterpiece, high score, great score, absurdres`，直幅 `--size 832x1216`。
