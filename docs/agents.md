# For agents

Your coding agent runs the same `genimg` commands you do. The skills teach it how.

## Install the skills

- Your agent gets the `genimg` skill plus four workflows built on it:
  [infographics](skills/genimg-infographic.md),
  [visual exploration](skills/genimg-visual-exploration.md),
  [visual review](skills/genimg-visual-review.md) and [image-to-app](skills/image-to-app.md).

```bash
npx skills add lucharo/genimg
```

Needs Node.js. The [skills](https://github.com/vercel-labs/skills) CLI asks which agents and
skills to install into this project; `--global` installs for your user instead, and
`npx skills update` refreshes them.

## Let your agent set it up

Paste this to your agent:

```text
Run `npx skills add lucharo/genimg --skill genimg --global --yes`, then read that skill
and set genimg up for me with my Google AI Studio account.
```

The agent installs the CLI and tells you when to create the key. You paste the key into
`genimg setup` in your own terminal, never into the chat.

## What the `genimg` skill teaches

- First-time setup: installing the CLI, getting a key, and proving it with one cheap image.
- Real variation: `--num` with `--diverse` or `--deltas`, and Gemini batch mode.
- Edit versus reference: `--input` changes an image; images after the prompt steer its style.
- Model and quality choice by task, with logo, icon and favicon recipes.
- Diagrams and infographics, where model choice and prompting differ from illustrations.
- Every flag and its model limits, so the agent never parses `--help`.

## What an agent can read

| Source | Returns |
| --- | --- |
| `genimg auth --json` | which providers are ready |
| `genimg models --json` | which models your credentials list, with each model's aliases, sizes, aspect ratios, qualities, thinking levels and prices |
| `genimg PROMPT … --dry-run` | model, size, cost and paths, with no API call; exit `1` and an `auth ✗` line when auth is not ready |
| `genimg PROMPT … --json` | the same plan as JSON with `--dry-run`, else the written paths as JSON; errors on stderr |
| `genimg history --json` | past generations: prompt, model, paths, cost (`--full` adds the C2PA manifests) |
| `genimg grid *.png` | an HTML page for a human to pick from |
| `~/.genimg/metadata/<id>.json` | one generation: absolute paths, prompt, parameters, per-image deltas, cost |

Exit code `2` does not prove a request was sent; see [exit codes](reference/cli.md#exit-codes-and-output).
