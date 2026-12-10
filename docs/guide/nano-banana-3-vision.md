# Nano Banana 3 vision modes

Nano Banana 3 (`gdm:nb3`, `gemini-nano-banana-3`) is more than a text-to-image generator. It adds
five precision editing and vision capabilities that other image models in `genimg` do not expose as
dedicated modes:

| Capability | CLI flag / command | `gdm:nb3` | `gdm:nb2` / `gdm:nbp` | `oai:gi2` / `oai:gi2.5` |
| --- | --- | :---: | :---: | :---: |
| 1-shot Before → After example pairs | `-e BEFORE:AFTER` | ✅ | ✅ | ✅ |
| Binary mask region editing (preserves unmasked regions) | `--mask MASK.png` | ✅ | ❌ | ❌ |
| Native RGBA alpha cutout & multi-layer splits | `--transparent` | ✅ | ❌ | ❌ |
| Flat PNG → editable layered SVG (live `<text>`) | `--svg` | ✅ | ❌ | ❌ |
| Direct 2K / 4K / 8K upsampling (0 thinking tokens) | `genimg upscale` | ✅ | ❌ | ❌ |
| Exact custom pixel dimensions (`262k–4.25M` px, sides ≥ 64 px, 1:8–8:1) | `-r WxH` (e.g. `1440x900`) | ✅ | ❌ | fixed sizes |

1-shot pairs, binary masks, RGBA cutouts, multi-layer splits, SVG export, and 2K/4K upscaling all
work visually in [Draw Studio](../visual-tools/draw-studio.md#nano-banana-3-vision-tools) (custom
`WxH` dimensions and 8K upscaling are CLI-only).

## 1. Teach a transformation in 1 shot: `--example BEFORE:AFTER`

Instead of describing a style or editing rule in a paragraph of prose (0-shot), show the model one
completed **Before → After** example pair and a new target image.

```bash
genimg "Apply the exact same dusk transformation from the example (deep indigo night sky background, warm orange rim lighting, crisp paper-cut shading) to this raccoon; keep the raccoon's exact pose, proportions, and centered framing." \
  --example fox-1.webp:fox-dusk.webp \
  --input raccoon-ref.webp \
  --model gdm:nb3 \
  --resolution 1K \
  --output raccoon-dusk-1shot.png
```

<div class="grid" markdown>
![Example Before: fox on cream](../assets/fox-1.webp){ width="210" }
![Example After: fox at dusk](../assets/fox-dusk.webp){ width="210" }
![Query input: raccoon on cream](../assets/raccoon-ref.webp){ width="210" }
![1-shot output: raccoon at dusk in the exact same style](../assets/nb3-vision/raccoon-dusk-1shot.webp){ width="210" }
</div>

*Live run: `gdm:nb3`, 1K, 9.6 s, $0.0452. Left to right: example Before, example After, query input, and 1-shot output.*

- **Provider-agnostic.** `--example BEFORE:AFTER` works across `gdm:nb3`, `gdm:nb2`, `oai:gi2`,
  `oai:gi2.5`, and `codex:image`. Repeat `-e` for 2–3 pairs when a rule is subtle.
- **Separate files beat packed grids.** `genimg` sends each example image as its own labelled part
  rather than stitching a collage — DeepMind's
  [Visual In-Context Learning](https://video-in-context-learning.github.io/) ablations measured up
  to +16 percentage points higher accuracy from separate image inputs.

## 2. Edit only inside a binary mask: `--mask`

Standard `--input` edits can subtly shift typography, borders, or layout elsewhere in an image.
`gdm:nb3` accepts a lossless binary mask (`white` = edit, `black` = keep untouched) at the exact
same resolution as `--input` (up to ~2K):

```bash
genimg "Replace ONLY the preview inside the white masked region with a clean flat-vector illustration of a warm terracotta coffee cup with gentle steam on a plain white background. Keep all surrounding UI completely unchanged." \
  --input draw-studio.webp \
  --mask draw-studio-mask.png \
  --model gdm:nb3 \
  --resolution 1440x900 \
  --output draw-studio-cup.png
```

<div class="grid" markdown>
![Original Draw Studio screenshot with the masked region hatched in amber](../assets/nb3-vision/mask-overlay.webp){ width="420" }
![Result: only the masked preview card changed to a coffee cup; surrounding UI stayed nearly untouched](../assets/nb3-vision/mask-result.webp){ width="420" }
</div>

*Live run: `gdm:nb3`, `1440x900` custom dimensions. Outside the mask, 99.4% of pixels differed by
≤3/255 (mean absolute difference 0.32/255).*

- Use `-r WxH` (e.g. `1440x900`) when editing UI screenshots so the output matches the input pixel
  for pixel without aspect-ratio cropping.
- You can paint the mask directly in [Draw Studio](../visual-tools/draw-studio.md#nano-banana-3-vision-tools)
  using the **Mask brush (`M`)** — it exports the matching lossless binary mask automatically.

## 3. Native RGBA cutouts & multi-layer scene decomposition: `--transparent`

`gdm:nb3` supports true PNG alpha transparency (`background="TRANSPARENT"`), so you get crisp
anti-aliased cutouts with no green-screen halo — and when you ask for a layered scene split, it
returns **multiple aligned PNG layers in a single call** (`_layer0.png`, `_layer1.png`, …).

### Single subject cutout

```bash
genimg "Extract ONLY the orange paper-cut fox onto a fully transparent background with crisp anti-aliased edges and no background colour." \
  --input fox-1.webp \
  --transparent \
  --model gdm:nb3 \
  --resolution 2K \
  --output fox-cutout.png
```

<div class="grid" markdown>
![Source fox on cream background](../assets/fox-1.webp){ width="300" }
![True RGBA cutout shown over a transparency checkerboard](../assets/nb3-vision/fox-cutout-rgba.webp){ width="300" }
</div>

### Multi-layer scene decomposition → offline recomposition ($0)

```bash
genimg "Decompose this desk scene into aligned layers in order: Layer 0 = opaque inpainted empty wooden desk with all foreground objects cleanly removed; Layer 1 = ceramic mug with its soft contact shadow on a transparent background; Layer 2 = notebook and pen with shadow on transparent; Layer 3 = potted succulent with shadow on transparent. Preserve exact framing and pixel alignment across every layer." \
  --input desk-scene.png \
  --model gdm:nb3 \
  --resolution 2K \
  --thinking high \
  --output desk-layers.png
```

<figure markdown>
  ![Four aligned PNG layers returned from one API call: inpainted empty desk background plus three transparent RGBA foreground objects](../assets/nb3-vision/desk-layers-2x2.webp)
  <figcaption>One <code>gdm:nb3</code> call wrote <code>desk-layers_layer0.png</code> through <code>desk-layers_layer3.png</code>. Each foreground object keeps its natural soft contact shadow on an RGBA alpha channel.</figcaption>
</figure>

Once separated, moving or hiding objects happens locally in Pillow or Draw Studio's Layer bar at
**$0 and zero regeneration drift**:

<div class="grid" markdown>
![Original desk photograph](../assets/nb3-vision/desk-source.webp){ width="420" }
![Recomposed offline at $0: mug shifted right, succulent layer hidden](../assets/nb3-vision/desk-recomposed.webp){ width="420" }
</div>

## 4. Flat PNG → editable layered SVG: `--svg`

Pass `--svg` to run `gdm:nb3`'s dedicated `SVG_LAYERING` mode. `genimg` saves both the vector
`.svg` file (with semantic `<g>` groups and live `<text>` elements) and its companion `_preview.png`
render:

```bash
genimg "Convert this architecture diagram into a clean, faithful editable layered SVG with semantic groups and live editable text elements for every label." \
  --input diagram.png \
  --svg \
  --model gdm:nb3 \
  --output diagram-editable.svg
```

<div class="grid" markdown>
![Original SVG render produced by gdm:nb3 with 15 live text nodes](../assets/nb3-vision/svg-original.webp){ width="420" }
![Same SVG after editing 4 labels and recolouring the right-hand column from red to teal offline with no API call](../assets/nb3-vision/svg-edited-offline.webp){ width="420" }
</div>

*Live run: `gdm:nb3 --svg` produced 15 live `<text>` nodes. Changing four labels and recolouring
the right-hand "WITH AGENTS" column from red (`#cc322d`) to teal (`#0f766e`) took a plain text edit
+ `rsvg-convert` at **$0**.*

- `--svg` sets a 300 s client timeout automatically (complex vectorization can take 60–180 s).
- `genimg history view` displays the companion `_preview.png` while `Enter` opens the `.svg`.

## 5. Direct 2K / 4K / 8K upsampling: `genimg upscale`

`genimg upscale` calls `gdm:nb3` with `task="UPSCALE"`, a dedicated promptless upsampling path that
uses **0 thinking tokens** and sharpens fine detail without hallucinating new content.

```bash
genimg upscale fox-dusk.webp -r 4K -o fox-dusk-upscaled.png
```

<div class="grid" markdown>
![512×512 source cropped and nearest-neighbour magnified](../assets/nb3-vision/upscale-1k-crop.webp){ width="320" }
![Direct 4×-per-side upscale crop from gdm:nb3 (2048×2048, 0 thinking tokens, 11.8 s)](../assets/nb3-vision/upscale-4k-crop.webp){ width="320" }
</div>

*Live run: `512×512` → `2048×2048` (4× per side, 16× pixels) in 11.8 s, 0 thinking tokens, $0.0504
(a `1024×1024` input scales 4× per side to `4096×4096`).*

- **Batch up to 14 images** in one call: `genimg upscale a.png b.png c.png -r 4K`.
- **Automatic two-step 8K**: Google's 8K upscaler requires inputs ≥ 2K (~2.1 MP) or longest side
  ≥ 4096 px. For smaller inputs, `genimg upscale -r 8K` automatically runs a 2K intermediate pass
  for only the sub-2K images (leaving already-eligible inputs untouched) and preserves exact MIME
  types.
- **Transparent upscaling**: pass `--transparent` to preserve alpha on RGBA cutouts (`genimg
  upscale cutout.png -r 2K --transparent`).

## When to reach for `gdm:nb3` vs `oai:gi2.5`

- Pick **`gdm:nb3`** for precision editing (`--mask`), transparent cutouts and layered scenes
  (`--transparent`), editable vector diagrams (`--svg`), exact pixel sizes (`-r WxH`), fast
  0-thinking upscaling (`genimg upscale`), or structured diagrams.
- Pick **`oai:gi2.5`** for top single-shot text-to-image aesthetics or typography-heavy hero
  graphics — and pair it with `--example BEFORE:AFTER` whenever you want consistent 1-shot styling.

See [Choosing a model](../reference/choosing-a-model.md) and [Model-specific options](../reference/model-options.md)
for full pricing and flag tables.
