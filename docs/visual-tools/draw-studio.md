# Draw Studio

- Sketch on an image and a model redraws it.

Draw Studio is a browser canvas that genimg serves from your own computer.

```bash
genimg draw --model oai:gi2.5 fox-sketch.webp
```

<figure markdown>
  ![Draw Studio with a rough fox doodle on the canvas and the clean fox illustration GPT Image 2.5 made from it in the Generated panel](../assets/draw-studio.webp)
  <figcaption>The command above: the doodle on the canvas and, after a <b>Generate</b> at medium quality (about $0.013), the newest result at the top of the Generated panel.</figcaption>
</figure>

1. Click a source image to put it on the canvas, or draw on a blank one.
2. Mark what you want and describe it in the prompt.
3. **Generate** sends the canvas to the model. Put the result back on the canvas for another pass.

- Results save to `~/.genimg/generations/`; **All** lists earlier ones.
- **codex:image** draws on your [Codex subscription](../guide/codex-subscription.md), no API key.
- **antigravity:image** draws on your [Antigravity plan](../guide/antigravity-plan.md), no API key.
- `--no-open` prints the URL instead of opening a browser.
- Use the moon/sun button in the top-right corner to toggle **Light / Dark** theme (persisted in your browser).

## Nano Banana 3 vision tools

Selecting `gdm:nb3` unlocks precision vision controls right in the studio — see
[Nano Banana 3 vision modes](../guide/nano-banana-3-vision.md) for CLI equivalents:

<figure markdown>
  ![Draw Studio with gdm:nb3 selected, an amber diagonal-hatch mask painted on the raccoon, the Vision action bar, and a 1-shot fox Before-to-After example pair open](../assets/nb3-vision/draw-studio-nb3.webp)
  <figcaption>Draw Studio on <code>gdm:nb3</code>: Mask brush (<code>M</code>) with hatched overlay, toolbar offline PNG export, one-click Vision actions (Cutout, Split layers, Vector SVG, Upscale 2K/4K) with visual Before → After hover previews, and the collapsible 1-shot <b>Before → After</b> example drawer.</figcaption>
</figure>

- **Mask brush (`M`)**: paints a hatched edit region over the canvas and exports an exact matching
  binary mask (`--mask`) on Generate while leaving the base canvas clean.
- **Vision bar**: hover or focus any Vision button (or the Mask brush / toolbar Export PNG button)
  for a visual Before → After preview card. One-click **Cutout**, **Split layers** (results gain
  a **Load N layers** button that stacks all aligned layers onto the canvas with visibility toggles
  and `$0` offline **Export PNG**), **Vector SVG** (direct `.svg` download link on the tray card),
  and **Upscale 2K / 4K** at native source resolution with alpha preserved.
- **1-shot example pair**: click **▸ Before → After** (or the `B` / `A` buttons on any source or
  generated card) to attach a completed **Before → After** pair across any provider.

## Draw from an iPad

- Draw with a finger or Apple Pencil while the Studio runs on your Mac.

<!-- Zensical rewrites a video's src relative to this file but leaves poster relative to the page URL. -->
<figure>
  <video src="../assets/demos/draw-ipad.mp4" poster="../../assets/demos/draw-ipad.webp" autoplay loop muted playsinline controls title="Draw Studio in Safari on an iPad in landscape: draw a party hat on the fox, press Generate, and the fox comes back wearing it"></video>
  <figcaption>Draw, don't write: a hat drawn by touch, no prompt typed, one <b>Generate</b> at medium quality (about $0.013). The model's 45-second wait is cut. Recorded on the iPad Pro 13-inch simulator, which shares the Mac's localhost.</figcaption>
</figure>

| Method | Requires | Pros | Cons |
| --- | --- | --- | --- |
| [Sidecar](https://support.apple.com/en-gb/102597) | Mac and iPad on one Apple Account, within 10 m | Apple Pencil, nothing to install, the Studio stays on `localhost` | The iPad shows the Mac's screen; the Studio ignores pressure |
| [Tailscale](https://tailscale.com/) | Mac and iPad on the same tailnet | Works away from home; only your tailnet can reach it | Needs Tailscale on both |
| Same network | Mac and iPad on one network, such as home Wi-Fi | Nothing to install | Anyone on that network can reach it. Trusted home networks only |

```bash
genimg draw                                     # Sidecar
genimg draw --host "$(tailscale ip -4)"         # Tailscale
genimg draw --host "$(ipconfig getifaddr en0)"  # same network
```

With Sidecar, drag the browser window onto the iPad. With `--host`, open the printed URL in Safari
on the iPad; there is no login, so press Ctrl-C when you finish.

## Draw Studio or the CLI?

| Need | Draw Studio | CLI |
| --- | --- | --- |
| Sketch or annotate | ✅ | Pass a file with `--input` |
| Several variants | One per Generate | `--num` |
| Deliberate diversity | ❌ | `--diverse`, `--deltas` |
| Review grid | Generated panel | `--grid`, `genimg grid` |

## Security boundary

- By default only this computer can reach the Studio.
- With `--host`, anyone who can reach the address can generate, list your generation history, and
  open those images and the ones you loaded. There is no login.
- Your provider keys never reach the page.
- The provider receives your prompt and canvas.

The server binds to `127.0.0.1` or the one `--host` address. It refuses `0.0.0.0`, a Host header
naming anything but a loopback name or that address, and cross-site POSTs.
