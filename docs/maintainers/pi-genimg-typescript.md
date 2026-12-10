# Study: image generation in TypeScript inside pi-genimg

Issue [#130](https://github.com/lucharo/genimg/issues/130) asks what it would take for pi-genimg, the Pi
extension behind the `generate_image` tool, to generate images natively in TypeScript instead of
running the genimg CLI as a subprocess, and how that compares with
[#73](https://github.com/lucharo/genimg/issues/73), moving genimg's provider layer onto Pydantic AI. The
Python CLI is not being rewritten: it stays as it is. Counts are from genimg `main` at `1866073` and the
extension's `main` on 10 December 2026.

**Recommendation: do it in two stages.** First make the default route native: the ChatGPT subscription
through the Codex CLI (`codex:image`), which pi-genimg already picks when nothing else is set, plus a
`--json` report from the CLI for every other model. About 16 hours, and `generate_image` then works with
no Python for anyone signed in to Codex. Port the API-key providers (about 44 hours more) only if people
ask for them without installing genimg. #73 stays closed; it does not change pi-genimg.

## Today

pi-genimg is a 436-line TypeScript wrapper. It builds genimg's arguments, runs `genimg` as a subprocess,
reads the printed report and the metadata sidecar back, and runs `genimg models get-default` and
`genimg auth --json` to pick a default model. About 315 of those lines are that subprocess and parsing
layer; the rest registers the tool. Users install genimg separately (`uv tool install genimg`), so
`generate_image` fails until they have Python tooling.

## What pi-genimg would own in TypeScript

The Python lines each part mirrors:

| Part | Python today | Notes |
| --- | ---: | --- |
| Provider calls: OpenAI and Azure (`providers/openai.py`), Gemini and Vertex (`providers/google.py`), Codex (`providers/codex.py`) | 929 | `openai` 7.72 and `@google/genai` 3.9 on npm cover the same requests, including Gemini `thinkingLevel` and `imageConfig`; Codex drives a CLI |
| Model catalogue: aliases (`registry.py`), capabilities per model (in each provider) | ~250 | Today this is Python code, not data |
| Cost: rates and usage pricing (`cost.py`, rate tables in `providers/openai.py`) | ~180 | Needed for the cost line the tool returns |
| Auth and saved profiles (`auth/`, `config.py`) | 851 | API keys, Azure, Vertex application default credentials, the Codex login; reading `~/.config/genimg/config.toml` (or `GENIMG_CONFIG_HOME`) so `genimg setup` still counts |
| Generation records: sidecars, history, diverse variants (`metadata.py`, `history.py`, `diversify.py`) | 373 | Written under `~/.genimg` (or `GENIMG_HOME`) so `genimg history` and `genimg cost` still see images made in Pi |
| Content credentials (`provenance.py`) | 88 | Every sidecar records the C2PA generator, and the Codex route's API-equivalent cost is inferred from it; `@contentauth/c2pa-node` 0.12 binds the same Rust library but is pre-1.0 and ships a native binary |
| **Total** | **~2,670** | Against 7,062 lines of genimg |

## What stays in Python

The CLI and `genimg setup`, `genimg models` probing, the history viewer (Textual), the grid, Draw Studio, the bundled skills and the PyPI release. None of these runs
when an agent calls `generate_image`.

**Grid and Draw Studio in fluide.** fluide shows none of them today: `generate_image` returns file paths,
and reviews and questions show those images themselves, carousel included. Draw Studio's page (692 lines
of HTML and JavaScript inside `draw.py`) could later become a fluide view that calls the TypeScript
generator, but nothing in this study needs it.

## Keeping the two in step

Two implementations of the same providers drift unless the parts that change often are shared data. In
the 13 weeks since 10 September, 14 commits touched `registry.py`, `providers/` or `cost.py`, about one a
week. So:

1. **The catalogue becomes a data file in genimg** (aliases, capabilities, regions and cost rates), shipped
   in the wheel and read by the Python code. pi-genimg vendors a copy at a pinned genimg version, and a
   check fails when the copy is older than the version it names. A new model that uses an existing
   request shape is then a data change in one place.
2. **Shared request fixtures.** genimg's provider tests write the request each model and option set
   produces (`tests/test_provider_contract.py` already walks every provider); pi-genimg's tests build the
   same requests and compare. A new request shape fails in whichever side lacks it.
3. **One sidecar schema**, so a generation record from either side reads the same in `genimg history`.

A new provider, such as Ideogram ([#126](https://github.com/lucharo/genimg/issues/126)), still needs code
on both sides.

## Estimates

**Stage 1, the default route native (about 16 hours):**

| Work | Where | Hours |
| --- | --- | ---: |
| `--json` report on the generation command: paths, model and cost from the sidecar, plus the errors of variants that failed (the sidecar does not record them) | genimg | 2 |
| Codex provider in TypeScript, writing genimg-compatible sidecars | pi-genimg | 6 |
| Content-credential reading, for the sidecar and the API-equivalent cost | pi-genimg | 3 |
| pi-genimg: native for `codex:image`, the CLI with `--json` for everything else | pi-genimg | 3 |
| Tests and one real Codex generation | both | 2 |

**Stage 2, every provider native (about 44 hours more, 35 to 55):**

| Work | Where | Hours |
| --- | --- | ---: |
| Catalogue and cost rates moved to a data file | genimg | 6 |
| OpenAI and Azure | pi-genimg | 5 |
| Gemini and Vertex, batch mode and thinking level included | pi-genimg | 5 |
| Codex provider brought onto the shared catalogue | pi-genimg | 4 |
| Auth and saved profiles | pi-genimg | 6 |
| Cost | pi-genimg | 2 |
| Records, history and diverse variants | pi-genimg | 3 |
| Shared fixtures and tests | both | 8 |
| Drop the subprocess path from pi-genimg | pi-genimg | 3 |
| One paid generation per provider | both | 2 |

After stage 2 the ongoing cost is a second implementation of each provider request change, about one
small change a week at today's pace, mostly absorbed by the data file.

## Compared with #73 (Pydantic AI)

| | Native TypeScript in pi-genimg (#130) | Pydantic AI (#73) |
| --- | --- | --- |
| Effort | ~16 hours, then ~44 more | Small, but closed |
| What it changes for Pi users | No Python needed (Codex first, then every provider) | Nothing |
| genimg code | Unchanged, plus a catalogue data file in stage 2 | Drops request and response code in `providers/openai.py` and `providers/google.py`; keeps everything else |
| Features lost | None expected | Gemini thinking level, Gemini batch mode, text beside images |
| Implementations to maintain | Two, kept in step by shared data and fixtures | One |

The two answer different questions. #73 is about who owns provider plumbing inside the Python CLI; #130
is about whether the Pi extension needs that CLI at all. Neither blocks the other.
