# Models

- Pass `--model` an alias below or the provider's own model id. An id not listed here is sent as-is,
  with a note naming the nearest alias.
- `genimg models` shows which ones your credentials list. It caches for 5 days; `--refresh`
  probes again.

## Gemini

| Alias | Model id | Cost per image by `--resolution` | Aspect ratios | `--thinking` |
| --- | --- | --- | --- | --- |
| `gdm:nb3` | [`gemini-nano-banana-3`](https://docs.cloud.google.com/gemini/platform/models/gemini/nano-banana-3) | 1K $0.034 · 2K $0.05 · 4K $0.113 · 8K $0.34 | extended | `minimal` `medium` `high` |
| `gdm:nbp` | [`gemini-3-pro-image`](https://ai.google.dev/gemini-api/docs/models/gemini-3-pro-image) | 1K $0.134 · 2K $0.134 · 4K $0.24 | classic | ❌ |
| `gdm:nb2.1` | [`gemini-nano-banana-2.1`](https://docs.cloud.google.com/gemini/platform/models/gemini/nano-banana-2-1) | 1K $0.034 · 2K $0.05 · 4K $0.113 | extended | `minimal` `medium` `high` |
| `gdm:nb2` | [`gemini-3.1-flash-image`](https://ai.google.dev/gemini-api/docs/models/gemini-3.1-flash-image) | 512 $0.045 · 1K $0.067 · 2K $0.101 · 4K $0.151 | extended | `minimal` `high` |
| `gdm:nb2-lite` | [`gemini-3.1-flash-lite-image`](https://ai.google.dev/gemini-api/docs/models/gemini-3.1-flash-lite-image) | 1K $0.034 | extended | `minimal` `high` |

- **Classic** aspect ratios: `1:1 2:3 3:2 3:4 4:3 4:5 5:4 9:16 16:9 21:9`. **Extended** adds
  `1:4 4:1 1:8 8:1`.
- Every Gemini model accepts `--mode batch`. Aspect ratio does not change the price.
- `gdm:nb3` and `gdm:nb2.1` are tested on Vertex AI, where Google serves them on the `global`
  endpoint only. Without `--thinking` they think at `medium`.

## OpenAI

| Alias | Model id | Cost per 1K square image by `--quality` |
| --- | --- | --- |
| `oai:gi2.6` | [`gpt-image-2.6-sunburst`](https://developers.openai.com/api/docs/models/gpt-image-2.6-sunburst) | low $0.025 · medium $0.043 · high $0.053 · xhigh $0.094 · max $0.211 |
| `oai:gi2.6-flare` | [`gpt-image-2.6-flare`](https://developers.openai.com/api/docs/models/gpt-image-2.6-flare) | low $0.025 · medium $0.043 · high $0.053 · xhigh $0.094 · max $0.211 |
| `oai:gi2.5` | [`gpt-image-2.5-sunburst`](https://developers.openai.com/api/docs/models/gpt-image-2.5-sunburst) | low $0.006 · medium $0.013 · high $0.053 · xhigh $0.094 · max $0.211 |
| `oai:gi2.5-flare` | [`gpt-image-2.5-flare`](https://developers.openai.com/api/docs/models/gpt-image-2.5-flare) | low $0.006 · medium $0.013 · high $0.053 · xhigh $0.094 · max $0.211 |
| `oai:gi2` | [`gpt-image-2`](https://developers.openai.com/api/docs/models/gpt-image-2) | low $0.006 · medium $0.053 · high $0.211 |
| `oai:gi1.5` | [`gpt-image-1.5`](https://developers.openai.com/api/docs/models/gpt-image-1.5) | low $0.009 · medium $0.034 · high $0.133 |
| `oai:gi1` | [`gpt-image-1`](https://developers.openai.com/api/docs/models/gpt-image-1) | low $0.011 · medium $0.042 · high $0.167 |
| `oai:gi1-mini` | [`gpt-image-1-mini`](https://developers.openai.com/api/docs/models/gpt-image-1-mini) | low $0.005 · medium $0.011 · high $0.036 |

`--quality` defaults to `medium`; `auto` is estimated as `medium`.

GPT Image 2, 2.5 and 2.6 take any size in this table; GPT Image 1, 1.5 and 1 mini take only 1K `1:1`.
genimg rejects any other pair before the request:

| `--resolution` | `1:1` | `4:3` / `3:4` | `16:9` / `9:16` |
| --- | --- | --- | --- |
| 1K | 1024×1024 | 1024×768 | ❌ |
| 2K | 2048×2048 | 2048×1536 | 2048×1152 |
| 4K | 2880×2880 | ❌ | 3840×2160 |

- On GPT Image 2, 2.5 and 2.6 a wide 2K image can cost less than a 1K square.
- `--dry-run` prints the estimate for any combination.

Cost follows pixel count and quality: GPT Image 2, 2.5 and 2.6 count billable output tokens the way
OpenAI's calculator does, and the older models use OpenAI's per-image price for 1024×1024.
GPT Image 2.6 applies a 4.2× multiplier at `low` and 3.3× at `medium` after the 2.5 grid's
token calculation; higher qualities use the same counts as 2.5.

```console
$ genimg "a lighthouse at dusk" \
    --model oai:gi2 \
    --resolution 2K \
    --aspect-ratio 16:9 \
    --dry-run
genimg openai/direct oai:gpt-image-2 → gpt-image-2
  prompt   "a lighthouse at dusk"
  params   n=1 q=medium (default) r=2K a=16:9 → 2048x1152
  cost     $0.0424 (estimate)  id=20260925_114713_d61db9
  output   ~/.genimg/generations/20260925_114713_d61db9.png
dry-run: no API call made.
```

Estimates exclude text input, under a cent per prompt, and apply to Azure too.
`genimg models --refresh` shows which ids your deployment serves.

## Codex

| Alias | What runs | Controls | Cost |
| --- | --- | --- | --- |
| `codex:image` | [Codex image generation](https://learn.chatgpt.com/docs/image-generation); Codex picks the model and size | `--aspect-ratio` only, as a request in the prompt | Your ChatGPT plan's Codex allowance |

genimg records an API-equivalent price range for Codex runs, for comparison only. See
[Codex subscription](../guide/codex-subscription.md).

## Antigravity

| Alias | What runs | Controls | Cost |
| --- | --- | --- | --- |
| `antigravity:image` | The Antigravity CLI's image generation; Antigravity picks the model and size | `--aspect-ratio` only, as a request in the prompt | Your Google AI plan's Antigravity image allowance |

See [Antigravity plan](../guide/antigravity-plan.md) for its limits and Google's terms.

## Self-hosted server

Any OpenAI-compatible image server (such as `stable-diffusion.cpp`'s `sd-server`) configured as a
`provider = "server"` profile in [config.toml](config.md) works with `--model server:<name>`:

- `<name>` is sent verbatim as the request's `model` field (for `sd-server`, use
  `--model server:sd-cpp-local`).
- `genimg models` queries `/v1/models` on each configured `server` profile and lists whatever each
  server answers; a server that is not listening is shown as `unreachable` rather than failing the
  listing.
- `--resolution` (`512`, `1K`, `2K`, `4K`) and `--aspect-ratio` map to pixel widths and heights in
  multiples of 16 (256 to 8192 per side, up to 4096×4096 in area); custom `WIDTHxHEIGHT` values
  following those same bounds are also accepted. `--dry-run` prints the resolved pixel size.
- `--input` and reference images go through `/v1/images/edits`.
- No API cost is recorded (`billing = "self-hosted"` in metadata, history, `genimg cost` and grids).
- Flags the server ignores (`--quality`, `--thinking`, `--thoughts`, `--mode batch`, `--region`,
  `--project`, `--auth`) are refused before any request is sent.

## Other ids

- An id missing from the tables still works if it matches `gpt-image-*` (OpenAI),
  `gemini-*-image*` or `gemini-nano-banana-*` (Google), dated snapshots included, or
  `server:<name>` for a configured self-hosted server profile.
- `gdm:imagen4` errors and points to `gdm:nb2`, because Google retired Imagen 4.

## Prices last checked

| Provider | Source | Checked |
| --- | --- | --- |
| Google | [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing), [Vertex AI pricing](https://cloud.google.com/vertex-ai/generative-ai/pricing) | 25 September 2026 |
| Nano Banana 3, 2.1 | [Vertex AI pricing](https://cloud.google.com/vertex-ai/generative-ai/pricing) | 9 December 2026 |
| OpenAI | [API pricing](https://developers.openai.com/api/docs/pricing), [image cost calculator](https://developers.openai.com/api/docs/guides/image-generation#calculating-costs) | 24 September 2026 |
| GPT Image 2.6 | [API pricing](https://developers.openai.com/api/docs/pricing), [image cost calculator](https://developers.openai.com/api/docs/guides/image-generation#calculating-costs) | 5 November 2026 |
| Codex | [Codex pricing](https://learn.chatgpt.com/docs/pricing) | 25 September 2026 |

Before a call (`--dry-run`, the Draw Studio, the line printed before generating) prices are
estimates: your bill depends on tier, batch discounts and the exact pixels returned. After a
call, genimg records the cost from the token usage each API response reports (text, image and
reasoning tokens) at the per-token rates on the same pricing pages (read 1 December 2026), and
falls back to the estimate, labelled as one, when a response reports no usage or a token kind
without a published rate (a gpt-image-2 edit's image input, a non-global region for Gemini 3
Pro Image).
