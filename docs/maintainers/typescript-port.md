# Study: one TypeScript codebase for genimg and pi-genimg

Issue [#130](https://github.com/lucharo/genimg/issues/130) asks what it would take to rewrite genimg in
TypeScript so that genimg and pi-genimg (the Pi extension behind `generate_image`) share one codebase,
and how that compares with [#73](https://github.com/lucharo/genimg/issues/73), moving genimg's provider
layer onto Pydantic AI. Counts are from genimg `main` at `1866073` and fluide-plugins `main` at `53e56e024`,
10 December 2026.

**Recommendation: don't port now.** A port costs about 70 hours (60 to 90) and removes about 300 lines of
glue in pi-genimg, plus the separate `uv tool install genimg` step for Pi users. The same glue problem
shrinks for about 5 hours by giving the generation command a `--json` report. #73 stays closed for its own
reasons and does not touch pi-genimg at all.

## What exists today

pi-genimg is not a second image generator. It is a 436-line wrapper (`extensions/pi-genimg.ts`) that runs
the `genimg` binary as a subprocess and reads back what it printed. So there is one implementation and
one adapter, not two implementations.

| Part | Lines | Notes |
| --- | ---: | --- |
| genimg core: config, registry, discovery, cost, history, interfaces, diversify, provider base | 1,066 | Plain Python, no hard dependency |
| Providers: `openai.py` 378, `google.py` 338, `codex.py` 213 | 929 | `openai` and `google-genai` SDKs; Codex drives the Codex CLI |
| Auth: API keys, Azure, Vertex, Codex login | 716 | Vertex uses Google application default credentials |
| CLI (`cli.py`, Typer) and setup wizard (`setup.py`, questionary) | 1,644 | Typer's default-command routing is pinned (`typer<0.26`) |
| Draw Studio (`draw.py`) | 1,248 | 692 lines are one inline HTML and JS page; 556 lines of Python server |
| Grid (`grid.py`) | 614 | 363 lines are an inline HTML and JS page |
| History viewer (`history_view.py`, Textual) | 509 | Terminal UI with inline images (`textual-image`) |
| Provenance and metadata (`provenance.py`, `metadata.py`) | 336 | `c2pa-python` reads content credentials; Pillow writes PNG text chunks |
| **genimg total** | **7,062** | Plus 5,489 lines of tests (391 test functions) |
| pi-genimg: argv, subprocess, report parsing, default-model checks (lines 35 to 349) | ~315 | Would mostly go with a shared library |
| pi-genimg: `generate()` and tool registration (lines 350 to 436) | ~87 | Stays in any design |
| pi-genimg tests (`test/pi-genimg.test.mjs`, with a fake `genimg` binary) | 392 | Mostly test the subprocess and parsing layer |

## What a TypeScript port costs

**Code.** About 6,000 lines of Python to rewrite. The 1,055 lines of Draw Studio and grid HTML and JS
carry over as they are, since they are already browser code.

**Provider SDKs.** No gap found. OpenAI's TypeScript SDK (`openai` 7.72) covers OpenAI and Azure.
Google's `@google/genai` 3.9 has `thinkingLevel` and `imageConfig` in its types, the two settings that
Pydantic AI lacks (#73). The Codex provider drives a CLI, which ports directly.

**Hard parts.**

- The history viewer: Textual has no TypeScript equal. It would be rebuilt on Ink or similar, with its
  own terminal-image code. This is the biggest risk to feature parity.
- Content credentials: `@contentauth/c2pa-node` 0.12 is the Node binding of the same Rust library, but it
  is pre-1.0 and ships a native binary. Pillow's work (sizes, PNG text chunks, flattening) moves to
  `sharp` (also native) or a pure-JS PNG library.
- Native binaries matter for pi-genimg: Pi installs extensions as packages, and every Pi session would
  load the provider SDKs and native modules unless they are imported lazily.

**Release path.** Today release-please tags and publishes to PyPI through trusted publishing
(`release.yml`). A port moves this to npm (the name `genimg` is free there), with release-please's Node
release type and npm trusted publishing. The bundled skills (`skills/`, shipped as `genimg/_skills`) need
a new home in the npm package.

**Current users.** genimg is installed with `uv tool install genimg` or `pipx`. PyPI counted 257
downloads in the last 30 days and 539 since 25 September (downloads, not people; CI installs count).
Those users would need a last PyPI release that tells them to move, and the 8 files in docs, skills,
the README and CONTRIBUTING that give a uv or pip command would change. Config (`~/.genimg`) and history stay compatible if the port keeps
the file formats.

**Estimate (agent-built, with review):**

| Work | Hours |
| --- | ---: |
| Core | 6 |
| Providers | 6 |
| Auth | 5 |
| CLI and setup wizard, with help and output parity | 10 |
| Draw Studio and grid servers | 5 |
| History viewer rebuild | 8 |
| Provenance and metadata | 3 |
| Tests: 391 functions to port | 15 |
| Release path, docs, last PyPI release | 6 |
| pi-genimg on the shared library | 4 |
| Paid parity checks, one generation per provider | 3 |
| **Total** | **71** (range 60 to 90) |

## What it removes

- About 300 lines of pi-genimg: argv building, report parsing, process-tree killing and the two cached
  `genimg` checks for the default model. Its tests shrink with them.
- The separate install step for Pi users: `generate_image` would work wherever Pi runs, with
  `codex login` as the only setup.
- One language across genimg and the fluide plugins.

It does not remove a second image generator, because there is none.

## Compared with #73 (Pydantic AI)

| | TypeScript port (#130) | Pydantic AI (#73) |
| --- | --- | --- |
| Effort | ~71 hours | Small, but closed |
| genimg code removed | None net; all rewritten | Request and response code in `providers/openai.py` and `providers/google.py` (716 lines), but `IImageGen`, Codex, auth, cost, history and provenance stay |
| Features lost | None expected; the history viewer is the risk | Gemini thinking level, Gemini batch mode, text beside images |
| pi-genimg | Becomes a thin caller of a shared library | Unchanged |
| Current users | Move from PyPI to npm | Unchanged |
| One implementation? | Yes, plus no install step for Pi | No change: still genimg plus the pi-genimg adapter |

The two answer different questions. #73 is about who owns provider plumbing inside genimg; #130 is about
how Pi gets at genimg. Neither blocks the other.

## Recommendation

Keep genimg in Python and close the gap that #130 points at for a fraction of the cost:

1. Add `--json` to the generation command, printing what the metadata sidecar already holds (paths, model,
   cost, skipped variants). About 2 hours with tests.
2. Switch pi-genimg (in fluide-plugins) to it and drop the text parsing (`parseReport` and its
   fallbacks). About 2 hours.
3. When `genimg` is not on PATH but `uv` is, have pi-genimg run `uvx genimg` instead of failing. About
   1 to 2 hours.

Revisit the port if Pi needs `generate_image` where Python cannot be assumed (a phone or a hosted web
client), or if the history viewer is retired, which removes the riskiest part of the rewrite.
