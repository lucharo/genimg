# Model-specific options

- **Gemini can return a whole set in one request** with `--mode batch`.
- **Nano Banana 3, 2.1 and 2 can think harder before they draw** with `--thinking high`.
- **Gemini can reply with text.** genimg saves it beside each image, and `--thoughts` adds its
  thought summaries.
- **Only GPT Image 2.5 has `xhigh` and `max` quality.**
- **Codex and Antigravity pick the model and size for you.** `--aspect-ratio` is only a request.

`--num`, `--diverse`, `--deltas`, `--output` and `--grid` work with every model. genimg rejects a
flag the model can't use, even on `--dry-run`.

| Flag | Gemini (`gdm:`) | OpenAI (`oai:`) | Codex (`codex:image`) | Antigravity (`antigravity:image`) | Self-hosted (`server:`) |
| --- | --- | --- | --- | --- | --- |
| `--mode batch` | ✅ | ❌ | ❌ | ❌ | ❌ |
| `--thinking` | ✅ `gdm:nb3`, `gdm:nb2.1`, `gdm:nb2`, `gdm:nb2-lite`; `medium` on `nb3` and `nb2.1` only | ❌ | ❌ | ❌ | ❌ |
| `--thoughts` | ✅ | ❌ | ❌ | ❌ | ❌ |
| `--quality` | ❌ | ✅ `xhigh`, `max` on 2.5 only | ❌ | ❌ | ❌ |
| `--resolution` | ✅ [by model](models.md#gemini); custom `WIDTHxHEIGHT` on `gdm:nb3` | ✅ [size table](models.md#openai), `1K` only on GPT Image 1.x | ❌ | ❌ | ✅ `512 1K 2K 4K` or custom `WxH` (multiples of 16) |
| `--aspect-ratio` | ✅ 10 ratios, 14 on `gdm:nb3`, `gdm:nb2.1`, `gdm:nb2`, `gdm:nb2-lite` | ✅ 5 ratios, `1:1` only on GPT Image 1.x | ✅ as a prompt request | ✅ as a prompt request | ✅ mapped to multiples of 16 |
| `--input`, reference images | ✅ | ✅ up to 16 files | ✅ | ✅ | ✅ |
| `--example BEFORE:AFTER` | ✅ interleaved labelled separate parts | ✅ ordered multi-image edit | ✅ | ✅ | ✅ ordered multi-image edit |
| `--mask MASK.png` | ✅ `gdm:nb3` only (`BASE_IMAGE` + binary PNG `MASK`, ≤2K) | ❌ | ❌ | ❌ | ❌ |
| `--transparent` | ✅ `gdm:nb3` only (4-channel RGBA PNG) | ❌ | ❌ | ❌ | ❌ |
| `--svg` | ✅ `gdm:nb3` only (editable layered `.svg` + `_preview.png`, ≤2K) | ❌ | ❌ | ❌ | ❌ |
| `genimg upscale` | ✅ `gdm:nb3` only (`2K`/`4K`/`8K`, 0 thinking tokens, auto 2K→8K) | ❌ | ❌ | ❌ | ❌ |
| `--region` | ✅ | ❌ | ❌ | ❌ | ❌ |
| `--project` | ✅ | ❌ | ❌ | ❌ | ❌ |
| `--auth` | ❌ | ✅ `azure` or `direct` | ❌ | ❌ | ❌ |
| Text reply | ✅ printed and saved per image | ❌ | ❌ dropped | ❌ dropped | ❌ |

## Gemini

- **With `--mode batch --diverse`, the model varies its own takes.** See
  [Diverse images](../guide/diversity.md).
- **A batch can come back short.** The model picks the count. genimg keeps what arrives and warns.
- **`--thinking high` costs more than the estimate.** Google bills thinking tokens, which the
  pre-call estimate leaves out. The cost genimg records after the run includes them, from the
  response's reported usage.
- **genimg saves every word Gemini returns.** Each image's entry in the metadata sidecar, and in
  `genimg history --json`, carries a `text` field, and the grid's metadata panel shows it as
  `model text #N`. With `--mode batch` the model writes text between its images: text goes to the
  image that follows it, and text after the last saved image goes to that image.
- **`--thoughts` asks for the model's thought summaries.** They land in a `thoughts` field beside
  `text`, and in the grid as `thoughts #N`. A model that does not think returns none. Thinking tokens
  are billed whether or not you ask to see the summaries.

```console
$ genimg "a minimal fox logo" \
    --model gdm:nb2 \
    --num 4 \
    --diverse \
    --mode batch \
    --thinking high \
    --dry-run
genimg google/direct gdm:nb2 → gemini-3.1-flash-image
  prompt   "a minimal fox logo"
  params   n=4 mode=batch diverse thinking=high
  cost     $0.2680 (estimate)  id=20260925_115942_6af52e
  outputs  ~/.genimg/generations/20260925_115942_6af52e_1.png
           …
  diverse  model-coordinated: the single batched request asks for deliberately different takes
dry-run: no API call made.
```

## OpenAI

- **`--quality` defaults to `medium`.** GPT Image 2.5 adds `xhigh` and `max`.
- **`--num` sends one request per image.** A batch returns near-duplicates, so genimg rejects it.
- **GPT Image 1, 1.5 and 1 mini take 1024×1024 only.**
- **Up to 16 input and reference images.** PNG, JPEG or WebP, 50 MB each.

```console
$ genimg "a lighthouse at dusk" \
    --model oai:gi2.5 \
    --quality xhigh \
    --resolution 2K \
    --aspect-ratio 16:9 \
    --dry-run
genimg openai/direct oai:gpt-image-2.5-sunburst → gpt-image-2.5-sunburst
  prompt   "a lighthouse at dusk"
  params   n=1 q=xhigh r=2K a=16:9 → 2048x1152
  cost     $0.0753 (estimate)  id=20260925_115943_ca5e9a
  output   ~/.genimg/generations/20260925_115943_ca5e9a.png
dry-run: no API call made.
```

## Codex

- **`--aspect-ratio` is only a request.** genimg adds it to the prompt, so check the result.
- **Runs use your Codex allowance.** genimg's API-equivalent price is for comparison, not a charge.
  See [Codex subscription](../guide/codex-subscription.md).

```console
$ genimg "a lighthouse at dusk" \
    --model codex:image \
    --aspect-ratio 16:9 \
    --dry-run
genimg codex/subscription codex:image → codex:image
  prompt   "a lighthouse at dusk"
  params   n=1 a=16:9
  cost     Codex subscription (usage limits apply)  id=20260925_115944_aa2c84
  runtime  Codex subscription selects the image model and size; aspect ratio is a prompt request.
  output   ~/.genimg/generations/20260925_115944_aa2c84.png
dry-run: no API call made.
```

## Antigravity

- **`--aspect-ratio` is only a request.** genimg adds it to the prompt, so check the result.
- **Runs use your Google AI plan's small image allowance.** See
  [Antigravity plan](../guide/antigravity-plan.md).
