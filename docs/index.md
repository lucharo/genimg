# genimg

[![Python 3.11 to 3.14](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue)](getting-started.md#install)
[![PyPI](https://img.shields.io/pypi/v/genimg)](https://pypi.org/project/genimg/)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-green)](https://github.com/lucharo/genimg/blob/main/LICENSE)

One simple CLI, made with both humans and agents in mind. The agent-native design is inspired
by [kenn-io](https://github.com/kenn-io) and the tools they put out, especially
[roborev](https://github.com/kenn-io/roborev) and [agentsview](https://github.com/kenn-io/agentsview).

Generate images with OpenAI and Google DeepMind [models](reference/models.md) in a unified
interface, via API, via [Codex with a ChatGPT subscription](guide/codex-subscription.md)
or via the [Antigravity CLI with a Google AI plan](guide/antigravity-plan.md). It
bundles an [image review tool](visual-tools/grid.md) and a
[drawing studio app](visual-tools/draw-studio.md) for image generation, as well as several
[skills](skills/index.md) for productive image generation workflows.

```bash
uv tool install genimg
genimg setup
```

## One prompt, four takes

```bash
genimg "a minimal fox logo, NOT a grid" \
  --model oai:gi2.5 \
  --num 4 \
  --deltas "line art, block print, brush stroke" \
  --output fox.png \
  --grid
```

??? example "Watch it run"

    <video src="assets/demos/generate.mp4" poster="assets/demos/generate.webp" controls preload="none" loop muted playsinline title="genimg writing four fox logos and a grid from one command"></video>

    A real run. The 30-second wait plays at 6x speed.

![The HTML grid genimg opened: four fox logos labelled base prompt, line art, block print and brush stroke](assets/grid.webp){ width="720" }

## Where next

<div class="grid cards" markdown>

- **[Getting started](getting-started.md)**: install, connect a provider, make a first image.
- **[For agents](agents.md)**: add the genimg skills to your coding agent.
- **[Diverse images](guide/diversity.md)**: get takes that really differ.
- **[Grid and carousel](visual-tools/grid.md)** and **[Draw Studio](visual-tools/draw-studio.md)**:
  review results and sketch prompts.

</div>
