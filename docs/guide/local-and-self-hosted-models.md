# Local and self-hosted image models

- **Hosted APIs are the practical choice** for almost everyone: a few cents and ~10 seconds per image,
  with no GPU to rent or gigabytes of weights to manage.
- **Fully local on a laptop isn't practical today.** Even quantised to 4-bit on a 48 GB M4 Pro
  MacBook, a current open-weight model takes over three minutes per 1024×1024 image.
- **With a big GPU it works well.** On an H100 80 GB GPU (your own or rented from a GPU cloud),
  an open-weight model serves images in 3–8 seconds.

If you already run speech-to-text locally on a laptop, it is natural to wonder whether image
generation is in the same place. It isn't yet — mostly because of model size and how diffusion
works. Open-weight transcription models are compact
([Whisper large-v3](https://huggingface.co/openai/whisper-large-v3) has about 1.55B parameters and
[Parakeet TDT 0.6B](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) has 0.6B), whereas a current
image model like Ideogram 4.6 dev pairs a 9.25B-parameter transformer with an 8B text encoder and
runs that transformer 12 times to build a single image.

!!! question "Does `llama.cpp` support image models?"

    No — `llama.cpp` is for text and multimodal language models. Its sister project,
    [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp), is built on the same
    `ggml` runtime and does support open-weight image models, including an OpenAI-compatible HTTP
    server (`sd-server`) with `/v1/images/generations` and `/v1/images/edits`.

## Worked example: Ideogram 4.6 dev

To see what self-hosting actually takes, we benchmarked
[Ideogram 4.6 dev](https://huggingface.co/ideogram-ai/Ideogram-4.6-dev) (official gated weights,
commit `3293483`) across six prompts at 1024×1024, 12 steps, seed 7, alongside hosted Nano Banana 3
(`gdm:nb3`) on the same prompts.

- **Architecture:** 9.25B single-stream DiT, Qwen3-VL-8B text encoder, FLUX.2 VAE, 12 steps (CFG 1).
- **Sizes on disk:**
  - **BF16:** 18.6 GB transformer + 16.3 GB text encoder + 0.17 GB VAE (~35.1 GB total).
  - **4-bit MLX:** 5.2 GB transformer + 5.2 GB text encoder (8-bit encoder: 8.6 GB) + 0.34 GB fp32
    VAE (~10.7 GB self-contained). You cannot swap the text encoder for a smaller model because the
    transformer reads 13 of its layers.
  - **GGUF (`stable-diffusion.cpp`):** transformer is 9.9 GB (`Q8_0`) or 5.3 GB (`Q4_K`); text
    encoder is 15.1 GB (`BF16`), 8.0 GB (`Q8_0`) or 4.3 GB (`Q4_K`). A `Q4_K` + `Q4_K` set plus VAE
    is about 9.9 GB.
- **Licence:** Released under the
  [Ideogram Non-Commercial Model Agreement](https://github.com/ideogram-oss/ideogram4.6/blob/main/model_licenses/LICENSE-IDEOGRAM-4-6-NON-COMMERCIAL) —
  free for non-commercial use, plus commercial use if your annual revenue is under US$1M; Ideogram
  claims no rights in outputs.

## Speed and memory

<!-- Chart regenerates with `uv run scripts/local_models_chart.py`. -->

![Time per 1024x1024 image across H100, hosted Nano Banana 3, and 48 GB M4 Pro MacBook. H100 runs take 3.1 to 8.1 seconds, hosted Nano Banana 3 takes 11.5 seconds, M4 Pro MLX 4-bit takes 182 to 217 seconds, and M4 Pro stable-diffusion.cpp Q4_K takes 509 seconds (two non-interleaved prompts measured under heavy background load).](../assets/charts/local-models-speed-light.svg#only-light)
![Time per 1024x1024 image across H100, hosted Nano Banana 3, and 48 GB M4 Pro MacBook. H100 runs take 3.1 to 8.1 seconds, hosted Nano Banana 3 takes 11.5 seconds, M4 Pro MLX 4-bit takes 182 to 217 seconds, and M4 Pro stable-diffusion.cpp Q4_K takes 509 seconds (two non-interleaved prompts measured under heavy background load).](../assets/charts/local-models-speed-dark.svg#only-dark)

The H100 and M4 Pro Ideogram 4.6 dev runs used 1024×1024, 12 steps, and seed 7 across the same six
prompts (two short prompts for `stable-diffusion.cpp` on the M4 Pro); hosted Nano Banana 3 (`gdm:nb3`)
used the same six prompts at 1K (`1:1`) with provider defaults.

| Hardware & runtime | Weights (transformer + encoder) | Seconds / image (short / rewritten) | Peak memory |
| --- | --- | --- | --- |
| H100 80 GB, `stable-diffusion.cpp` (`sd-server`) | BF16 + BF16 | 3.1 / 3.7 | 35.6 GiB |
| H100 80 GB, `diffusers` | BF16 + BF16 | 3.1–4.5 / 4.1 | 35.4 GiB (36.7 GiB rewritten) |
| H100 80 GB, `stable-diffusion.cpp` (`sd-server`) | Q8_0 + BF16 | 5.8 / 6.9 | 27.4 GiB |
| H100 80 GB, `stable-diffusion.cpp` (`sd-server`) | Q4_K + BF16 | 6.4 / 7.6 | 23.1 GiB |
| H100 80 GB, `stable-diffusion.cpp` (`sd-server`) | Q4_K + Q4_K | 6.4 / 7.6 | 13.0 GiB |
| H100 80 GB, MLX (CUDA) | 4-bit + precomputed embeds[^mlx-enc] | 8.1 / 9.7 | 20.8–21.2 GiB |
| 48 GB M4 Pro MacBook, MLX (Metal) | 4-bit + precomputed embeds[^mlx-enc] | 182 / 217 | 14.4–15.1 GiB |
| 48 GB M4 Pro MacBook, `stable-diffusion.cpp` (Metal) | Q4_K + Q4_K | 509[^sdcpp-mac] / not measured | 9.8 GiB |
| Hosted, Nano Banana 3 (`gdm:nb3`, reference) | hosted | 11.5 (~$0.04) | — |

[^mlx-enc]: The MLX runs above precomputed BF16 prompt embeddings to isolate diffusion speed and memory. Loading the 4-bit text encoder on-device alongside the transformer took 8.1 s (short) / 9.8 s (rewritten) at 25.5–25.6 GiB peak on the H100, and adds extra memory and latency on Apple Silicon.
[^sdcpp-mac]: Mean of two timed short prompts (522 s and 496 s; about 41 s/step) with the `Q4_K` transformer, `Q4_K` text encoder, and VAE all loaded on Metal (5-minute system load 24–31). Peak memory is the server's peak memory footprint from `/usr/bin/time -l` (max RSS 9.7 GiB).

- **On an H100, `sd-server` at BF16 is the fastest route**, beating both `diffusers` and 4-bit MLX.
  Quantised GGUFs trade speed for memory (cutting peak VRAM from 35.6 GiB to 13.0 GiB). Reference
  edits through `/v1/images/edits` take about 4 s per image.
- **On the M4 Pro, MLX was faster in our runs while `stable-diffusion.cpp` used less memory.**
  Three interleaved MLX rounds (raw, rewritten, raw repeat) agreed within 3.6% with bit-identical
  outputs, so the ~3-minute MLX floor is the hardware, not background load. `stable-diffusion.cpp`
  (`Q4_K` on Metal) averaged 509 s (~8.5 minutes per image, ~41 s/step), roughly 2.8× slower in our
  run, though those two non-interleaved prompts ran under heavy background load (5-minute load
  24–31) and may overstate the runtime gap. Its 9.8 GiB peak memory — 4.6 GiB less than MLX even
  with the `Q4_K` text encoder loaded live on Metal — is not affected by load.

### M1 Max (64 GB)

The [M1 Max run](https://github.com/lucharo/genimg/issues/126#issuecomment-7602263101) used a 32-core
GPU and four genimg docs prompts at 1024×1024, 12 steps, and seed 42. The table gives median times
for those prompts. Quantising MLX reduced peak memory while the timings stayed around five minutes.

| Runtime and weights | Median seconds / image | Peak memory |
| --- | --- | --- |
| MLX BF16 | 301 | 41.0 GiB (31.8 GiB with the text encoder unloaded between prompts) |
| MLX 8-bit | 306 | 18.8 GiB |
| MLX 4-bit | 304 | 14.4 GiB |
| `diffusers` BF16 (GPU) | 463 | 45.4 GiB |

The saved 4-bit build took 337 s per image under heavier load.

**4-bit MLX should fit in 16 GB at 768 px or below.** At 768×768, the M1 Max took 196 s and peaked
at 10.4 GiB. At 512×512, it took 83 s and peaked at 10.0 GiB. Pre-quantising the weights does not
lower the peak: loading peaks at 5.2 GiB, and sampling uses more. The 16 GB guidance is based on
these memory measurements on the 64 GB M1 Max; we did not run it on a 16 GB Mac.

Edits worked in all four builds at the reference image's size: changing `fox-1.webp` to dusk took
83 to 192 s at 512 px, and turning a generated triangle into an outlined circle took 327 to 651 s
at 1024 px. The runs used the `felix-ab/mflux` fork at `9bd12de` and `diffusers` from `main`
(`0.44.0.dev0`, with `transformers` `5.27.0` and `torch` `2.15.0`).

## Quality

<figure markdown>
  ![Four-column comparison across six prompts: Nano Banana 3 hosted, Ideogram 4.6 dev with short prompts, Ideogram 4.6 dev with Ideogram's prompt rewriter, and the 4-bit MLX build with rewritten prompts.](../assets/local-models-compare.webp)
  <figcaption>Six prompts at 1024×1024 (Ideogram 4.6 dev at 12 steps, seed 7; Nano Banana 3 at 1K <code>1:1</code> with provider defaults). Left to right: Nano Banana 3 (hosted), Ideogram 4.6 dev BF16 with your prompt, Ideogram 4.6 dev BF16 with Ideogram's prompt rewriter, and Ideogram 4.6 dev 4-bit MLX with the rewritten prompt.</figcaption>
</figure>

- **Short prompts miss on graphics and text.** Without rewriting, Ideogram 4.6 dev drew fake
  transparency checkerboards behind the fox logo and flowchart, flattened the sprint board into an
  empty grid, and put a stray comma on `OPEN LATE,`.
- **Ideogram's prompt rewriter fixes those, with trade-offs.** Running `magic_prompt_lora` on the
  8B Qwen3-VL encoder removes the checkerboards and fixes the sign, but takes about **58 seconds per
  prompt on an H100**, invents content (a `WILDFOX CO.` wordmark on the logo), and broke the
  flowchart's arrows.
- **4-bit tracks full precision closely.** Text-encoder cosine similarity against BF16 was 0.996 on
  short prompts and 0.957–0.991 on the long rewritten captions; visually the 4-bit column matches
  the full-precision column closely.
- **Hosted still leads out of the box.** On these six prompts, Nano Banana 3 (`gdm:nb3`) delivered
  clean logos, text, and arrows directly from the short prompts with no rewrite step.

## How to run it yourself

### On a big GPU: `stable-diffusion.cpp` (`sd-server`)

The cleanest self-hosted path is [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)
(tested at commit `50caf6d4`, CUDA backend, no patches). See the upstream
[build guide](https://github.com/leejet/stable-diffusion.cpp/blob/master/docs/build.md) and
[Ideogram 4.6 dev model guide](https://github.com/leejet/stable-diffusion.cpp/blob/master/docs/models/ideogram4.md#ideogram-46-dev)
for exact build flags and launch options.

You need three model files from the gated
[ideogram-ai/Ideogram-4.6-dev](https://huggingface.co/ideogram-ai/Ideogram-4.6-dev) repository:

1. **Transformer:** pass the official sharded BF16 `.safetensors.index.json` directly (keeping its
   shards beside it), or quantise to GGUF (`Q8_0` / `Q4_K`) with `sd-cli -M convert`.
2. **VAE:** load `vae/diffusion_pytorch_model.safetensors` from the 4.6 repo (or a compatible
   FLUX.2 VAE) directly.
3. **Text encoder (GGUF required):** the official repo ships `Qwen3VLModel` safetensors keys that
   `stable-diffusion.cpp` does not load directly. Convert it to GGUF with `llama.cpp`'s
   `convert_hf_to_gguf.py` (or use a compatible Qwen3-VL-8B-Instruct GGUF).

`sd-server` exposes `/v1/images/generations` and `/v1/images/edits`, so the standard `openai`
Python SDK talks to it out of the box. Ideogram's prompt rewriter (`magic_prompt_lora`) does not
run inside `sd-server`.

### On Apple Silicon: MLX (`mflux`)

The `ideogram-4.6` branch of [felix-ab/mflux](https://github.com/felix-ab/mflux/tree/ideogram-4.6)
loads, quantises to 4-bit, and runs Ideogram 4.6 dev on Metal (and CUDA) with no code changes.
See the [M1 Max measurements](#m1-max-64-gb) for resolution guidance on a 16 GB Mac.

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python \
  "mflux @ git+https://github.com/felix-ab/mflux.git@9bd12ded5edc438676453c09a48f152ed20a82b1"
```

See the [mflux repository](https://github.com/felix-ab/mflux/tree/ideogram-4.6) for generation
flags and quantisation commands. `stable-diffusion.cpp` also builds with Metal (`-DSD_METAL=ON`)
and fits under 10 GiB with `Q4_K` weights (509 s per 1024×1024 image in our two-prompt run under
heavy background load).

## Where genimg stands

`genimg` does not bundle a local inference runtime, but it can generate through a server you run.
Add a `server` profile pointing at any OpenAI-compatible image server, such as `sd-server`, and pick
its model with `-m server:<name>`:

```toml
[profiles.gpu]
provider = "server"
auth     = "server"
url      = "http://gpu-box:1234/v1"
```

```bash
genimg "a minimal fox logo" -m server:sd-cpp-local -r 1K -a 1:1
```

`-r` and `-a` resolve to a width and height in steps of 16 (256 to 8192 pixels a side, at most
4096×4096 in area; `-r WIDTHxHEIGHT` sets one directly), `-i` and reference images go through
the server's edit route, `-n` asks for all images in one request (unless `-d` gives each its own
prompt), and no API cost is recorded. The
optional `key_env` and `timeout_seconds` settings are in [config.toml](../reference/config.md).
