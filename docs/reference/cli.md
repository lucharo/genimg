# CLI reference

- One section per command. `genimg COMMAND --help` prints the same flags; `genimg --version` prints
  the version.

## genimg PROMPT { data-toc-label="PROMPT" }

- Generates images. With a saved default model, the prompt is all you must pass.

```text
genimg "PROMPT" [REF_PATHS...] [OPTIONS]
```

| Flag | Short | Values | Notes |
| --- | --- | --- | --- |
| `--model` | `-m` | alias or model id | Required unless a default is saved. `gdm:nb2`, `oai:gi2`, `codex:image`, `antigravity:image`, `server:sd-cpp-local`, `gpt-image-2`, … |
| `--profile` | | profile name | A `[profiles.NAME]` table in config.toml. Default: the provider's profile, else env detection. |
| `--name` | | text | Label recorded in history. |
| `--input` | `-i` | path | Image to edit. |
| `--example` | `-e` | `BEFORE:AFTER` | 1-shot visual example pair (repeatable). Works across Google, OpenAI, Codex and Antigravity. |
| `--mask` | | path | Binary PNG mask (`white` = edit, `black` = keep). Must match `--input` dimensions (≤2K). `gdm:nb3` only. |
| `--transparent` | | | Native RGBA transparent background PNG (`background=TRANSPARENT`). `gdm:nb3` only. |
| `--svg` | | | Editable layered SVG output (`task=SVG_LAYERING`) plus companion PNG preview. `gdm:nb3` only. |
| `REF_PATHS` | | paths after the prompt | Reference images, kept in order, never edited. |
| `--num` | `-n` | 1 to 10 | Number of variants. Separate parallel requests unless `--mode batch`. |
| `--diverse` | `-d` | | Deliberate variety across the takes. Needs `--num` of 2 or more. See [Diverse images](../guide/diversity.md). |
| `--deltas` | | `"a, b, c"` or `@file` | Your own deltas for takes 2 to n. Implies `--diverse`. Parallel mode only. |
| `--mode` | | `parallel` \| `batch` | `batch` sends one n-image request. Gemini only. |
| `--aspect-ratio` | `-a` | `1:1 16:9 9:16 4:3 3:4 …` | Depends on the model; see [Models](models.md). |
| `--resolution` | `-r` | `512 1K 2K 4K 8K` or `WxH` | Depends on the model; `gdm:nb3` accepts custom `WxH` (`262,144–4,250,000` total px, sides ≥ 64 px, aspect 1:8–8:1, e.g. `1440x900`); `server:<name>` accepts `512 1K 2K 4K` or custom `WxH` in multiples of 16 (256–8192 px, area ≤ 4096×4096). |
| `--output` | `-o` | path | Its suffix sets the format (`.png`, `.jpg`, `.webp`). Default `~/.genimg/generations/<id>.png`, or `.jpg` when the model sends a JPEG, with `_1` to `_n` for several takes. |
| `--grid` | `-g` | | With 2 or more takes, also writes an HTML grid. |
| `--open` | | | Opens the grid, or the image, in the browser. |
| `--dry-run` | | | Prints model, size, cost and output path. No API call. Exits `1` when auth is not ready. |
| `--json` | | | Prints only JSON on stdout: the plan with `--dry-run`, else the written paths, metadata path and recorded cost. Notes and errors go to stderr. |
| `--quality` | `-q` | `low medium high auto`; GPT Image 2.5 adds `xhigh max` | OpenAI only. Default `medium`. |
| `--auth` | | `azure` \| `direct` | OpenAI only. Forces an auth mode for this run. |
| `--thinking` | | `minimal` \| `medium` \| `high` | Nano Banana 3, 2.1, 2 and 2 Lite only; `medium` on 3 and 2.1 only. |
| `--thoughts` | | | Gemini only. Saves the model's thought summaries beside its answer text. See [Model-specific options](model-options.md#gemini). |
| `--region` | | `global`, `us-central1`, … | Google only. Overrides the registry region. |
| `--project` | | GCP project id | Google Vertex only. |

- Model aliases and option values match whatever the case: `-m OAI:GI2 -r 2k -q HIGH` works.
- An unknown model fails at once, with the nearest alias. A provider model id genimg's registry does
  not list (`gpt-image-2.5`) is sent as-is, with a note naming the nearest alias.
- `--input` and `REF_PATHS` must be image files (`.png .jpg .jpeg .webp .gif .heic .heif .bmp .tif
  .tiff`; OpenAI takes fewer); a folder
  or another file type fails before any call.
- A flag the model cannot use fails before any API call, even with `--dry-run`.
  [Model-specific options](model-options.md) lists each family's flags.
- A saved default the model cannot use is skipped. A flag you pass is never dropped.

## genimg setup { data-toc-label="setup" }

- Takes you from nothing to a working profile: finds or asks for credentials, tests them, saves a
  profile and, if you pick one, a default model. Walkthrough in [Getting started](../getting-started.md).

```text
genimg setup [--model ALIAS]
```

| Flag | Effect |
| --- | --- |
| `--model`, `-m` | Saves this default model instead of asking for one. Exits `1` if no profile covers its provider. |

- Without a terminal on stdin it never prompts: it saves each provider whose credentials are
  already in the environment and pass the check, and exits `1` if none does.

## genimg auth { data-toc-label="auth" }

- Shows each provider's active auth mode and whether it is ready.

```text
genimg auth \
  [--check] \
  [--json] \
  [--modes]
```

| Flag | Effect |
| --- | --- |
| `--check` | Runs a tiny live generation per provider. Codex and Antigravity check the login only; self-hosted servers probe `/v1/models` (free). |
| `--json` | JSON output. `models_listed` and `models_total` count the cached probes of registry models; a provider that picks its own model (`runtime_selected: true`, Codex and Antigravity) has `null` counts, and its `ok` is its readiness. |
| `--modes` | Lists every auth mode and the env vars it detects. |

## genimg models { data-toc-label="models" }

- Lists every model, its alias, and whether the provider's model list includes it. Cached for 5 days,
  except rows that failed on auth, which are probed again on the next run. Configured `server`
  profiles are queried live via `/v1/models` and shown as `unreachable` when not listening.

```text
genimg models \
  [--refresh] \
  [--aliases] \
  [--json]
genimg models set-default ALIAS
genimg models get-default
genimg models clear-default
```

| Flag or subcommand | Effect |
| --- | --- |
| `--refresh` | Probes again instead of reading the cache. |
| `--aliases` | Adds an aliases column to the table. |
| `--json` | JSON output. Each model also lists its `aliases`, `resolutions`, `aspect_ratios`, `sizes` (pixel sizes, where the model has a fixed table), `qualities`, `thinking_levels`, `batch`, `max_inputs`, `billing` and `unit_price_usd` (per quality and resolution, at the default aspect ratio). |
| `set-default ALIAS` | Saves a default, so you can drop `--model`. Takes an alias or a registered model id; add `--force` to save an id the registry does not list. |
| `get-default` | Prints the saved default. |
| `clear-default` | Removes it; `--model` is required again. |

## genimg history { data-toc-label="history" }

- Lists recent generations with name, model, prompt, cost and output path.

```text
genimg history \
  [--limit N] \
  [--summary] \
  [--json]
genimg history view
```

| Flag or subcommand | Effect |
| --- | --- |
| `--limit`, `-n` | Rows, 1 to 200. Default 20. |
| `--summary` | Total spend instead of rows. |
| `--json` | JSON output, without each image's C2PA manifest. |
| `--full` | With `--json`, keeps the manifests. |
| `view` | Browses every generation in the terminal with image previews. `yi` copies the image, `yp` its path, `?` lists keys. Without a terminal it exits `1`; use `--json`. |

## genimg cost { data-toc-label="cost" }

- Prints your total spend: each generation's cost from the API's reported usage, or its pre-call
  estimate when the API reported none. Same as `genimg history --summary`.

```text
genimg cost [--json]
```

## genimg grid { data-toc-label="grid" }

- Turns existing images, or every image in a folder, into an HTML grid. See [Grid and carousel](../visual-tools/grid.md).

```text
genimg grid PATHS... \
  [--output PATH] \
  [--open]
```

| Flag | Effect |
| --- | --- |
| `--output`, `-o` | Default `~/.genimg/grids/<timestamp>.html`. |
| `--open` | Opens the grid in the browser. |

## genimg draw { data-toc-label="draw" }

- Opens Draw Studio, a local canvas to sketch or annotate, then generate.
  See [Draw Studio](../visual-tools/draw-studio.md).

```text
genimg draw [PATHS...] \
  [--port PORT] \
  [--host IP] \
  [--model ALIAS] \
  [--no-open]
```

| Flag | Effect |
| --- | --- |
| `PATHS` | Images or folders to load. A path that does not exist exits `1`. |
| `--port` | Default `8788`; moves up if busy. |
| `--host` | Default `127.0.0.1`. Use your LAN or Tailscale IP to draw from a tablet. |
| `--model`, `-m` | Starting model. Default: your saved default, else `gdm:nb2`. An unknown model exits `1`; a model the studio cannot edit with starts on `gdm:nb2` with a warning. |
| `--no-open` | Does not open the browser. |

!!! warning "`--host` shares your credentials"
    Anyone who can reach that IP can generate with your credentials and open your generated and
    loaded images.

## genimg upscale { data-toc-label="upscale" }

- Direct promptless upsampling on `gdm:nb3` (`task=UPSCALE`, 0 thinking tokens). Accepts 1 to 14
  input images; sub-2K images requesting `8K` automatically chain a 2K intermediate pass. See
  [Nano Banana 3 vision modes](../guide/nano-banana-3-vision.md#5-direct-2k-4k-8k-upsampling-genimg-upscale).

```text
genimg upscale IMAGE [IMAGE...] [-r 2K|4K|8K] [--transparent] [-o OUTPUT] [--dry-run]
```

| Flag | Effect |
| --- | --- |
| `--resolution`, `-r` | Target tier: `2K` (default), `4K`, or `8K`. |
| `--transparent` | Preserve RGBA transparency on cutout inputs. |
| `--model`, `-m` | Default `gdm:nb3`. |
| `--output`, `-o` | Output file path (numbered `_1`..`_n` for multiple inputs; source-collision protected). |
| `--dry-run` | Prints planned passes and estimated cost without calling the API. |

## genimg config { data-toc-label="config" }

- Reads or edits your saved [config.toml](config.md).

```text
genimg config show
genimg config path
genimg config edit
```

| Subcommand | Effect |
| --- | --- |
| `show` | Prints the config as TOML. |
| `path` | Prints the file path. |
| `edit` | Opens the file in `$EDITOR`. |

## genimg skills { data-toc-label="skills" }

- Prints the install command for the bundled [agent skills](../skills/index.md):
  `npx skills add lucharo/genimg`, which needs Node.js.

```text
genimg skills
genimg skills path [SKILL]
```

| Subcommand | Effect |
| --- | --- |
| `path [SKILL]` | Prints a skill's source folder. Default `genimg`; `all` lists every skill. |

## Exit codes and output

| Code | Meaning |
| --- | --- |
| `0` | Success |
| `1` | Usage or config error: bad flag combination, unknown model or profile, auth not ready on `--dry-run` |
| `2` | The parser rejected the command line, or a generation failed |

- `genimg` with no arguments prints help and exits `0`.
- A one-word prompt that reads as a command (`help`, `list`, a typo of `models`) exits `2` instead
  of generating. `genimg -- WORD` generates it.
- An empty prompt exits `2`.
- A `2` alone does not prove a request reached the provider.
- An OpenAI or Azure image request that sends nothing back for 300 seconds is tried once more, then
  fails with exit `2` and a message naming the limit. Codex and Antigravity runs have their own five-minute limit
  and no retry. Self-hosted `server` profiles use `timeout_seconds` (default 900 s) with no
  automatic retry.
- Errors go to stderr. A generation also sends its notes, warnings and progress there, so stdout
  carries only the plan and results. Readouts such as `genimg auth` print their hints on stdout as
  part of the table.
- `--json` forms print only JSON on stdout, with absolute paths. Other output is for people and may
  shorten your home directory to `~`.

## Files

| Path | Contents |
| --- | --- |
| `~/.config/genimg/config.toml` | Defaults and `[profiles.*]`. Move with `GENIMG_CONFIG_HOME`. |
| `~/.genimg/generations/` | Images. Move `~/.genimg` with `GENIMG_HOME`. |
| `~/.genimg/metadata/<id>.json` | One file per generation: prompt, model, params, deltas, cost, provenance, and Gemini's text and thoughts per image. |
| `~/.genimg/grids/` | HTML grids |
| `~/.cache/genimg/models.json` | The `genimg models` cache |
