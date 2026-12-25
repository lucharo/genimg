"""Typer CLI. `genimg PROMPT [opts]` is the default action; subcommands are utilities."""
from __future__ import annotations

import contextlib
import difflib
import os
import sys
import time
from pathlib import Path
from typing import Annotated, NoReturn, get_args

import click
import typer
from rich.console import Console
from rich.markup import escape as _rich_escape
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from . import (
  __version__,
  config,
  cost,
  discovery,
  diversify,
  history,
  metadata,
  provenance,
  providers,
  registry,
)
from . import grid as grid_module
from . import setup as setup_module
from .auth import resolve as auth_resolve
from .generate import generate as run_generate
from .interfaces import GenerateRequest, IImageGen, ThinkingLevel
from .paths import tilde

_PIPED_WIDTH = 200


def _console(stderr: bool = False) -> Console:
  """Piped output with no COLUMNS (an agent's shell) gets 200 columns, not Rich's fallback of
  80, which cuts model ids, env-var names and paths mid-word."""
  stream = sys.stderr if stderr else sys.stdout
  piped = not stream.isatty() and not os.environ.get("COLUMNS")
  return Console(width=_PIPED_WIDTH if piped else None, stderr=stderr)


console = _console()
# Errors and warnings go to stderr, so stdout carries only a command's output (JSON with --json).
err_console = _console(stderr=True)

# One-word prompts that read as a command, never as a prompt: with a default model saved,
# `genimg help` would otherwise buy an image of the word "help". Maps word → what to run.
_COMMAND_WORDS = {
  "help": "genimg --help", "version": "genimg --version",
  "list": "genimg models", "ls": "genimg models",
  "login": "genimg setup", "logout": "genimg setup", "init": "genimg setup",
  "status": "genimg auth", "whoami": "genimg auth",
  "settings": "genimg config", "profiles": "genimg config",
  "install": "genimg --help", "uninstall": "genimg --help",
  "update": "genimg --help", "upgrade": "genimg --help",
}


_RUN_USAGE = '"PROMPT" [REF_PATHS...] [OPTIONS]'


class _DefaultGroup(typer.core.TyperGroup):
  """Group that routes unknown first positional to a hidden default command,
  AND merges the default command's option panels into the root help."""
  default_cmd_name = "_run"

  def format_usage(self, ctx, formatter) -> None:
    # One usage line covering both forms; click's default implies a COMMAND is required.
    formatter.write_usage(ctx.command_path, f"{_RUN_USAGE} | COMMAND [ARGS]...")

  def parse_args(self, ctx, args):
    # `genimg -- WORD` makes WORD a prompt even when it is a command name or a reserved word.
    ctx.meta["genimg_literal_prompt"] = bool(args) and args[0] == "--"
    return super().parse_args(ctx, args)

  def resolve_command(self, ctx, args):
    if not ctx.meta.get("genimg_literal_prompt"):
      try:
        return super().resolve_command(ctx, args)
      except click.UsageError:
        self._refuse_command_like_prompt(args[0])
    return super().resolve_command(ctx, [self.default_cmd_name, *args])

  def _refuse_command_like_prompt(self, word: str) -> None:
    """Exit 2 when a one-word prompt is a reserved word or close to a subcommand."""
    if len(word.split()) != 1:
      return
    lowered = word.strip().lower()  # `genimg "help "` is still the word help
    suggestion = _COMMAND_WORDS.get(lowered)
    if suggestion is None:
      visible = [name for name, cmd in self.commands.items() if not cmd.hidden]
      close = difflib.get_close_matches(lowered, visible, n=1, cutoff=0.75)
      suggestion = f"genimg {close[0]}" if close else None
    if suggestion is None:
      return
    err_console.print(
      f"[red]error:[/red] unknown command {_rich_escape(repr(word))}; did you mean '{suggestion}'? "
      f'To generate an image of that word, run genimg -- "{_rich_escape(word)}"',
      soft_wrap=True,
    )
    raise typer.Exit(2)

  def get_help(self, ctx):
    """Render group help + default command's named option panels (so `genimg -h` shows everything).

    rich_click renders help via console.print side-effects (not via return value),
    so we capture _run's help to a buffer, filter to named panels, and append.

    NOTE (deferred): this scrapes rendered help text for panel titles, so it is fragile
    to typer/rich_click rendering changes. Kept because it works and a clean reimplementation
    is non-trivial. If option panels ever stop showing in `genimg -h`, start here.
    """
    import contextlib
    import io
    import sys

    super().get_help(ctx)  # renders group help to stdout
    default_cmd = self.commands.get(self.default_cmd_name)
    if default_cmd is None:
      return ""

    # Capture _run's help (otherwise it'd render to stdout + show Usage/Arguments/Options noise).
    sub_ctx = click.Context(default_cmd, info_name="", parent=ctx)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      default_cmd.get_help(sub_ctx)
    captured = buf.getvalue()

    keep_panels = ("─ Core", "─ Output", "─ OpenAI", "─ Google")
    lines = captured.splitlines()
    start = next((i for i, line in enumerate(lines) if any(p in line for p in keep_panels)), None)
    if start is not None:
      sys.stdout.write("\n".join(lines[start:]) + "\n")
    return ""


_ROOT_HELP = """Multi-provider image generation.

REF_PATHS are reference images after the prompt: they steer style and content and are never
edited. To edit an image, pass it with -i/--input.

First-time setup: `genimg setup`."""


def _version_callback(value: bool):
  if value:
    typer.echo(f"genimg {__version__}")
    raise typer.Exit()


_app = typer.Typer(
  name="genimg",
  cls=_DefaultGroup,
  help=_ROOT_HELP,
  context_settings={"help_option_names": ["-h", "--help"]},
  add_completion=False,
  invoke_without_command=True,
)


@_app.callback()
def _root_callback(
  ctx: typer.Context,
  version: Annotated[bool | None, typer.Option("--version", callback=_version_callback, is_eager=True,
    help="Show version and exit.")] = None,
):
  if ctx.invoked_subcommand is None:  # bare `genimg`: asked for nothing, so help is a success
    ctx.get_help()
    raise typer.Exit(0)


class _RunContext(click.Context):
  @property
  def command_path(self) -> str:
    # The generate command is hidden: errors and help name `genimg`, never `genimg _run`.
    return self.parent.command_path if self.parent is not None else "genimg"


class _RunCommand(typer.core.TyperCommand):
  context_class = _RunContext

  def format_usage(self, ctx, formatter) -> None:
    formatter.write_usage(ctx.command_path, _RUN_USAGE)


_PANEL_CORE = "Core"
_PANEL_OUTPUT = "Output"
_PANEL_GOOGLE = "Google-only (Gemini Image)"
_PANEL_OPENAI = "OpenAI-only (gpt-image-*)"


@_app.command("_run", hidden=True, cls=_RunCommand)
def _run(
  prompt: Annotated[str, typer.Argument(help="Text prompt.")],
  refs: Annotated[list[Path] | None, typer.Argument(metavar="REF_PATHS...",
    help="Reference images (space-separated, after PROMPT): they steer style and content and are never edited.")] = None,
  model: Annotated[str | None, typer.Option("-m", "--model", rich_help_panel=_PANEL_CORE,
    help="Model alias (gdm:nb2, oai:gi2, ...) or canonical id. Defaults to the user-set default; if none, pass -m or run `genimg setup`.")] = None,
  profile: Annotated[str | None, typer.Option("--profile", rich_help_panel=_PANEL_CORE,
    help="Auth profile name from config.toml (\\[profiles.NAME]). Default: the provider's configured profile, else env auto-detection.")] = None,
  name: Annotated[str | None, typer.Option("--name", rich_help_panel=_PANEL_CORE,
    help="Optional human-readable generation name (duplicates allowed).")] = None,
  input: Annotated[Path | None, typer.Option("-i", "--input", rich_help_panel=_PANEL_CORE,
    help="Input image to edit (image-to-image).")] = None,
  examples_arg: Annotated[list[str] | None, typer.Option("-e", "--example", rich_help_panel=_PANEL_CORE,
    help="One-shot visual example pair BEFORE:AFTER (repeatable). Passed as separate labelled images, never a packed grid.")] = None,
  diverse: Annotated[bool, typer.Option("-d", "--diverse", rich_help_panel=_PANEL_CORE,
    help="Diversify the -n generations — usually what you want with -n; plain -n converges on "
         "near-duplicates for simple subjects. Parallel mode: #1 keeps the base prompt, the rest each get "
         "a distinct style/composition delta from a curated list (recorded in metadata + grid). "
         "Batch mode (Gemini only): the model is asked to differentiate its n takes itself. Requires -n >= 2.")] = False,
  deltas_arg: Annotated[str | None, typer.Option("--deltas", rich_help_panel=_PANEL_CORE,
    help='Your own diversity deltas (implies -d): comma-separated ("isometric, blueprint, macro photo") '
         'or @file with one delta per line. Applied in order to generations #2..#n (#1 keeps the base prompt). '
         'Prefer this over the built-in pool when the subject is not an illustration/logo — '
         'pass deltas that fit diagrams, photos, etc. Parallel mode only.')] = None,
  n: Annotated[int, typer.Option("-n", "--num", min=1, max=10, rich_help_panel=_PANEL_CORE,
    help="Number of variants 1-10 (n>1 runs in parallel). Pair with -d for deliberate variety.")] = 1,
  mode: Annotated[str | None, typer.Option("--mode", rich_help_panel=_PANEL_CORE,
    help="parallel = n separate API requests (default); batch = ONE n-image "
         "request, Google only: Gemini multi-image response (pair with -d for a model-curated set; "
         "may return fewer than n). Rejected on OpenAI — gpt-image n>1 "
         "returns near-duplicate independent samples (verified live), i.e. wasted spend.")] = None,
  aspect_ratio: Annotated[str | None, typer.Option("-a", "--aspect-ratio", rich_help_panel=_PANEL_CORE,
    help="Output aspect ratio. Options depend on the model: `genimg models --json` lists each "
         "model's aspect_ratios and sizes.")] = None,
  output: Annotated[Path | None, typer.Option("-o", "--output", rich_help_panel=_PANEL_OUTPUT,
    help="Output path; its suffix sets the format (.png, .jpg, .webp). Default: ~/.genimg/generations/<id>.png, "
         "or <id>.jpg when the model sends a JPEG.")] = None,
  grid: Annotated[bool, typer.Option("-g", "--grid", rich_help_panel=_PANEL_OUTPUT,
    help="When n>=2, also write HTML grid to ~/.genimg/grids/<id>.html.")] = False,
  open_after: Annotated[bool, typer.Option("--open", rich_help_panel=_PANEL_OUTPUT,
    help="Open the grid (n>1) or first image (n=1) in browser.")] = False,
  resolution: Annotated[str | None, typer.Option("-r", "--resolution", rich_help_panel=_PANEL_CORE,
    help="512 | 1K | 2K | 4K | 8K, or custom WIDTHxHEIGHT (e.g. 1440x900 on gdm:nb3; mutually exclusive with -a). "
         "Options depend on the model (`genimg models --json`).")] = None,
  quality: Annotated[str | None, typer.Option("-q", "--quality", rich_help_panel=_PANEL_OPENAI,
    help="low | medium (default) | high | auto; GPT Image 2.5 also supports xhigh | max.")] = None,
  thinking_level: Annotated[str | None, typer.Option("--thinking", rich_help_panel=_PANEL_GOOGLE,
    help="minimal | medium | high. Nano Banana 3, 2.1, 2 and 2 Lite only (medium on 3 and 2.1 only); high trades latency for more reasoning.")] = None,
  mask: Annotated[Path | None, typer.Option("--mask", rich_help_panel=_PANEL_GOOGLE,
    help="Binary PNG mask matching --input dimensions (white = edit, black = keep). Nano Banana 3 only (<=2K).")] = None,
  transparent: Annotated[bool, typer.Option("--transparent", rich_help_panel=_PANEL_GOOGLE,
    help="Transparent 4-channel RGBA PNG background (background=TRANSPARENT). Nano Banana 3 only.")] = False,
  svg: Annotated[bool, typer.Option("--svg", rich_help_panel=_PANEL_GOOGLE,
    help="Editable layered SVG with live <text> nodes + composite PNG preview (task=SVG_LAYERING). Nano Banana 3 only (<=2K).")] = False,
  thoughts: Annotated[bool, typer.Option("--thoughts", rich_help_panel=_PANEL_GOOGLE,
    help="Ask Gemini for summaries of its reasoning and save them in the metadata sidecar and grid, "
         "apart from its answer text. Models that don't think return none.")] = False,
  auth: Annotated[str | None, typer.Option("--auth", rich_help_panel=_PANEL_OPENAI,
    help="azure | direct — force an OpenAI auth mode for this run (default: profile, else env auto-detect).")] = None,
  region: Annotated[str | None, typer.Option("--region", rich_help_panel=_PANEL_GOOGLE,
    help="Override registry region (e.g. global, us-central1).")] = None,
  project: Annotated[str | None, typer.Option("--project", rich_help_panel=_PANEL_GOOGLE,
    help="GCP project for Vertex (else the profile's project / GOOGLE_CLOUD_PROJECT / SA-JSON / gcloud).")] = None,
  dry_run: Annotated[bool, typer.Option("--dry-run", rich_help_panel=_PANEL_OUTPUT,
    help="Print model + estimated cost + params, don't call the API.")] = False,
  json_out: Annotated[bool, typer.Option("--json", rich_help_panel=_PANEL_OUTPUT,
    help="Print only JSON on stdout: the plan with --dry-run, else the written paths. "
         "Errors, warnings and hints go to stderr.")] = False,
):
  # stdout carries the plan and results; notes, warnings, failures and the progress spinner go to
  # stderr. With --json, stdout is one JSON document instead, so the human plan is not printed.
  ui = Console(quiet=True) if json_out else console
  note = err_console
  if not prompt.strip():
    err_console.print("[red]error:[/red] prompt is empty")
    raise typer.Exit(2)
  if name is not None:
    if "\n" in name or "\r" in name:
      _die("--name must be one line")
    name = name.strip() or None
  # Option values match whatever the case: -r 2k, -q HIGH, --mode Batch, --thinking High.
  resolution, quality, mode, thinking_level, auth = (
    _norm_resolution(resolution), _norm_word(quality), _norm_word(mode), _norm_word(thinking_level), _norm_word(auth))
  if deltas_arg is not None and n < 2:
    _die("--deltas needs -n 2 or more: take #1 keeps the base prompt and each later take gets the "
         "next delta. Try -n 4 --deltas \"…\".")
  if diverse and n < 2:
    _die("--diverse needs -n 2 or more (diversity across a single image is meaningless). Try -n 4 -d.")
  diverse = diverse or deltas_arg is not None
  if mode is not None and mode not in ("parallel", "batch"):
    _die(f"--mode must be 'parallel' or 'batch', got {mode!r}")
  custom_pool = None
  if deltas_arg is not None:
    if mode == "batch":
      _die("--deltas is a parallel-mode mechanism (one delta per request); with --mode batch "
           "the model diversifies its own takes. Drop --deltas or use --mode parallel.")
    try:
      custom_pool = diversify.parse_deltas_arg(deltas_arg)
    except (ValueError, OSError) as e:
      _die(f"--deltas: {e}" if not str(e).startswith("--deltas") else str(e))
    if len(custom_pool) > n - 1:
      unused = custom_pool[n - 1:]
      note.print(f"[yellow]warning:[/yellow] -n {n} uses {n - 1} of your {len(custom_pool)} deltas; "
                 f"not used: {_rich_escape(', '.join(unused))}. Raise -n to use them.", soft_wrap=True)

  user_cfg = config.load()
  model_was_explicit = model is not None
  resolved = model or user_cfg.get("default_model")
  if not resolved:
    _die(
      "no model specified. Pass -m <alias> (e.g. -m gdm:nb2 or -m oai:gi2), "
      "set a default with `genimg models set-default <alias>`, or run `genimg setup`. "
      "See `genimg models` for the full list."
    )
  try:  # offline: an unknown model never triggers a provider probe
    alias, spec = registry.resolve(resolved)
  except ValueError as e:
    _die(_rich_escape(str(e)))
  registered = registry.is_registered(resolved)
  suggestion = None if registered else registry.suggest(resolved)

  provider = providers.get(spec.provider)
  caps = provider.capabilities(spec.model_id)

  examples = _parse_examples(examples_arg)
  resolution = providers.base.normalize_resolution(resolution)

  # Apply config defaults for generation params (flag → config → built-in).
  resolution_was_explicit = resolution is not None
  aspect_was_explicit = aspect_ratio is not None
  quality_was_explicit = quality is not None
  if mask is None:
    cfg_res = _norm_resolution(user_cfg.get("default_resolution"))
    if svg and cfg_res in ("4K", "8K"):
      cfg_res = None  # embedded SVG raster layers cap at 2K
    cfg_aspect = None if providers.base.parse_custom_size(resolution) is not None else user_cfg.get("default_aspect_ratio")
    resolution, aspect_ratio = _compatible_size_defaults(
      caps, resolution, aspect_ratio, cfg_res, cfg_aspect,
    )
  if quality is None and _norm_word(user_cfg.get("default_quality")) in caps.qualities:
    quality = _norm_word(user_cfg["default_quality"])  # a saved quality this model cannot use is skipped

  _validate_provider_flags(
    provider, caps, quality=quality, region=region, project=project, auth=auth,
    resolution=resolution, aspect_ratio=aspect_ratio, refs=refs, input=input,
    model_id=spec.model_id, mode=mode, diverse=diverse, thinking_level=thinking_level,
    thoughts=thoughts, examples=examples, mask=mask, transparent=transparent, svg=svg,
  )
  if profile is not None:
    try:  # a misspelt profile is a user error: fail before any banner, even on --dry-run
      auth_resolve.resolve(spec.provider, profile_name=profile, force_mode=auth, cfg=user_cfg)
    except RuntimeError as e:
      _die(str(e))
  auth_info = auth_resolve.info(spec.provider, profile_name=profile, force_mode=auth, cfg=user_cfg)  # display only

  gen_id = metadata.make_id(prompt, spec.model_id)
  out_path = output if output is not None else metadata.auto_output_path(gen_id, suffix=".svg" if svg else ".png")
  planned_paths = _planned_output_paths(out_path, n)
  planned_grid = metadata.auto_grid_path(gen_id) if grid and n > 1 else None

  # Diverse mechanics differ by mode: parallel gets per-request curated deltas;
  # batch (Gemini) asks the model to differentiate its n takes in the one request.
  batch_diverse = diverse and mode == "batch"
  if diverse and not batch_diverse:
    try:
      deltas = diversify.pick_deltas(n, pool=custom_pool)
    except ValueError as e:
      _die(str(e))
  else:
    deltas = None
  variants = [diversify.apply(prompt, d) for d in deltas] if deltas else None

  effective_q = (quality or "medium") if caps.qualities else None
  params = [f"n={n}"]
  if mode:
    params.append(f"mode={mode}")
  if diverse:
    params.append("diverse")
  if effective_q:
    params.append(f"q={effective_q}{'' if quality_was_explicit else ' (default)'}")
  if resolution:
    params.append(f"r={resolution}{'' if resolution_was_explicit else ' (default)'}")
  elif not caps.sizes and "1K" in caps.resolutions:
    params.append("r=1K (provider default)")  # Gemini sizes by tier: no image_size means 1K
  if aspect_ratio:
    params.append(f"a={aspect_ratio}{'' if aspect_was_explicit else ' (default)'}")
  if thinking_level:
    params.append(f"thinking={thinking_level}")
  if transparent:
    params.append("transparent")
  if svg:
    params.append("svg")
  if thoughts:
    params.append("thoughts")
  plan_region = plan_project = None
  if {"region", "project"} <= provider.flags:
    plan_region = region or spec.region or "global"
    params.append(f"region={plan_region}{'' if region else ' (default)'}")
    # The service-account route's project label is the one it sends. The gcloud ADC route picks its
    # project when the client is built (possibly from gcloud itself), so a dry run shows only --project.
    vertex_project = auth_info.endpoint if auth_info.mode == "vertex" and auth_info.endpoint != "-" else None
    plan_project = project or vertex_project
    if plan_project:
      params.append(f"project={plan_project}")

  resolved_size = caps.resolved_size(resolution, aspect_ratio)
  est_res = resolution or ("2K" if svg else None)
  est_cost = cost.estimate(provider=spec.provider, model_id=spec.model_id, n=n,
                           quality=effective_q, resolution=est_res, aspect_ratio=aspect_ratio)
  auth_mode_str = auth_info.mode + (f"@{auth_info.profile}" if auth_info.profile else "")
  if provider.billing == "subscription":
    cost_label = f"{provider.label} (usage limits apply)"
  elif provider.billing == "self-hosted":
    cost_label = f"{provider.label} (no API cost)"
  else:
    cost_label = f"{cost.format_usd(est_cost)} (estimate)"
  default_marker = "" if model_was_explicit else " [dim](default)[/dim]"

  ui.print(
    f"[cyan]genimg[/cyan] [magenta]{spec.provider}/{auth_mode_str}[/magenta] "
    f"{alias}{default_marker} → [bold]{spec.model_id}[/bold]"
  )
  if not registered and not provider.dynamic_models:
    did_you_mean = f" (did you mean {suggestion}?)" if suggestion else ""
    note.print(f"  [dim]note[/dim]     {_rich_escape(resolved)} is not in genimg's registry; sent as-is{did_you_mean}",
               soft_wrap=True)
  prompt_preview = prompt if len(prompt) <= 80 else prompt[:77] + "…"
  # Escape user input — bracketed prompts would otherwise be parsed as Rich markup.
  ui.print(f'  [dim]prompt[/dim]   "{_rich_escape(prompt_preview)}"')
  if name:
    ui.print(f"  [dim]name[/dim]     {_rich_escape(name)}")
  if input:
    ui.print(
      f"  [dim]{'input':<7}[/dim]  {_rich_escape(_short_path(input))}", soft_wrap=True
    )
  if mask:
    ui.print(
      f"  [dim]{'mask':<7}[/dim]  {_rich_escape(_short_path(mask))}", soft_wrap=True
    )
  for i, (before, after) in enumerate(examples):
    row_label = "example" if i == 0 else ""
    ui.print(
      f"  [dim]{row_label:<7}[/dim]  #{i + 1} {_rich_escape(_short_path(before))} → {_rich_escape(_short_path(after))}",
      soft_wrap=True,
    )
  for i, ref in enumerate(refs or []):
    row_label = "refs" if i == 0 else ""
    ui.print(
      f"  [dim]{row_label:<7}[/dim]  #{i + 1} {_rich_escape(_short_path(ref))}",
      soft_wrap=True,
    )
  size_note = f" → {resolved_size}" if resolved_size and resolved_size != resolution else ""
  ui.print(f"  [dim]params[/dim]   {' '.join(params)}{size_note}")
  ui.print(f"  [dim]cost[/dim]     {cost_label}  [dim]id={gen_id}[/dim]")
  if provider.runtime_selects_model:
    ui.print(f"  [dim]runtime[/dim]  {provider.label} selects the image model and size; aspect ratio is a prompt request.")
  _print_planned_paths(planned_paths, ui)
  if deltas:
    for i, d in enumerate(deltas):
      row_label = "deltas" if i == 0 else ""
      ui.print(f"  [dim]{row_label:<7}[/dim]  #{i + 1} {_rich_escape(d) if d else '(base prompt)'}")
  elif batch_diverse:
    ui.print("  [dim]diverse[/dim]  model-coordinated: the single batched request asks for deliberately different takes")
  elif n >= 2 and mode != "batch":  # -d/--deltas guidance doesn't apply to batch submissions
    note.print(
      "  [dim]hint[/dim]     plain -n often converges on near-duplicates — add -d for curated variety, "
      'or pass your own subject-appropriate deltas: --deltas "isometric, blueprint, macro photo" (or --deltas @file, one per line)'
    )
  if planned_grid:
    ui.print(f"  [dim]grid[/dim]     {_rich_escape(_short_path(planned_grid))}", soft_wrap=True)
  if grid and n == 1:
    note.print("[yellow]warning:[/yellow] --grid needs -n 2 or more; ignored.")
  if effective_q == "high":
    note.print("[yellow]heads-up:[/yellow] -q high on gpt-image-2 is 30-90s/image. Try -q medium or -q low for speed.")

  if dry_run:
    # Dry-run is the preflight: a run that would fail on auth says so and exits 1.
    if not auth_info.ok:
      hint = auth_info.hint or "not ready; see `genimg auth`."
      note.print(f"  [dim]auth[/dim]     [red]✗[/red] {_rich_escape(hint)}", soft_wrap=True)
    ui.print("[dim]dry-run: no API call made.[/dim]")
    if json_out:
      _echo_json({
        "dry_run": True, "id": gen_id,
        "model": {"alias": alias, "model_id": spec.model_id, "provider": spec.provider,
                  "registered": registered, "suggestion": suggestion},
        "auth": {"mode": auth_info.mode, "profile": auth_info.profile, "ready": auth_info.ok,
                 "hint": auth_info.hint or None},
        "prompt": prompt, "name": name,
        "input": _abs(input) if input else None, "refs": [_abs(r) for r in refs or []],
        "n": n, "mode": mode or "parallel", "diverse": diverse,
        "deltas": deltas if deltas else None,
        "quality": effective_q, "resolution": resolution, "aspect_ratio": aspect_ratio,
        "thinking": thinking_level, "thoughts": thoughts, "size": resolved_size,
        "region": plan_region, "project": plan_project,
        "billing": provider.billing,
        "estimated_cost_usd": None if provider.billing != "api" else est_cost,
        "outputs": [_abs(p) for p in planned_paths],
        "grid": _abs(planned_grid) if planned_grid else None,
      })
    if not auth_info.ok:
      raise typer.Exit(1)
    return

  t0 = time.time()

  req = GenerateRequest(
    prompt=prompt, output=out_path, model=resolved,
    refs=refs or [], input=input, examples=examples, mask=mask,
    transparent=transparent, task=("svg_layering" if svg else None), n=n,
    resolution=resolution, aspect_ratio=aspect_ratio, quality=quality,
    thinking_level=thinking_level,
    region=region, project=project, prompt_variants=variants,
    mode=mode, diverse=diverse, include_thoughts=thoughts, keep_model_format=output is None,
  )
  try:
    # Path helpers only plan; the folder is made here, once the run is real (a dry run writes nothing).
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with Progress(
      SpinnerColumn(),
      TextColumn("[progress.description]{task.description}"),
      TimeElapsedColumn(),
      console=note,
      transient=True,
    ) as progress:
      label = _progress_label(n, grid, mode)
      progress.add_task(label, total=None)
      # Providers print diagnostics (a model's text reply, a retry) with print(): they are notes,
      # so they go to stderr, and stdout keeps only the plan and results (one JSON document with --json).
      with contextlib.redirect_stdout(sys.stderr):
        result = run_generate(req, profile=profile, auth_mode=auth)
  except RuntimeError as e:
    err_console.print(f"[red]error:[/red] {e}")
    raise typer.Exit(2)
  except Exception as e:
    err_console.print(f"[red]error[/red] ({type(e).__name__}): {e}")
    raise typer.Exit(2)

  elapsed = time.time() - t0

  # On partial success paths is compacted — realign per-generation deltas by the
  # surviving original indices, or image #3 would inherit failed #2's delta.
  output_deltas = deltas
  if deltas is not None and result.indices is not None:
    output_deltas = [deltas[i] for i in result.indices]

  meta = metadata.build(
    gen_id=gen_id, prompt=prompt, alias=alias, spec=spec, paths=result.paths,
    n=n, cost_usd=est_cost, input=input, refs=refs, examples=examples,
    mask=mask, transparent=transparent, task=("svg_layering" if svg else None),
    cost_usd_billed=result.cost_usd, usage=result.usage,
    resolution=resolution, aspect_ratio=aspect_ratio, quality=quality,
    thinking_level=thinking_level, prompt_deltas=output_deltas, mode=mode, diverse=diverse,
    name=name, model_text=result.text, include_thoughts=thoughts,
  )
  metadata.embed_into_images(meta)
  meta_path = metadata.save(meta, gen_id)

  # Print sizes after PNG metadata embedding so the reported byte count matches the file on disk.
  for p in result.paths:
    ui.print(f"  [green]wrote[/green] {p} [dim]({p.stat().st_size:,}B)[/dim]", soft_wrap=True)
  for err in result.errors:
    note.print(f"  [yellow]skipped[/yellow] {_rich_escape(err)}", soft_wrap=True)

  written_grid: Path | None = None
  if grid and len(result.paths) > 1:
    target = planned_grid or metadata.auto_grid_path(gen_id)
    written_grid, _ = grid_module.render(result.paths, target, provider=spec.provider, quality=quality, meta=meta)
    meta = metadata.build(
      gen_id=gen_id, prompt=prompt, alias=alias, spec=spec, paths=result.paths,
      n=n, cost_usd=est_cost, input=input, refs=refs, examples=examples,
      mask=mask, transparent=transparent, task=("svg_layering" if svg else None),
      cost_usd_billed=result.cost_usd, usage=result.usage,
      resolution=resolution, aspect_ratio=aspect_ratio, quality=quality,
      thinking_level=thinking_level, grid_path=written_grid,
      prompt_deltas=output_deltas, mode=mode, diverse=diverse,
      name=name, model_text=result.text, include_thoughts=thoughts,
    )
    meta_path = metadata.save(meta, gen_id)
    grid_cost = ("self-hosted server, no API cost" if provider.billing == "self-hosted"
                 else "subscription" if provider.billing == "subscription"
                 else cost.format_recorded(meta))
    ui.print(f"  [cyan]grid[/cyan] {written_grid} [dim]({grid_cost})[/dim]", soft_wrap=True)
  elif grid and n > 1 and len(result.paths) == 1:
    note.print("[dim]--grid skipped: only one image came back[/dim]")

  if provider.billing == "api":
    # After the call, the cost comes from the usage the API reported; the estimate stays only
    # when a response reported none (or a token kind genimg has no published rate for).
    cost_label = cost.format_recorded(meta)
  ui.print(
    f"  [dim]cost {cost_label}  •  {elapsed:.1f}s  •  meta {meta_path}[/dim]",
    soft_wrap=True,
  )

  _print_provenance(meta, ui)
  if json_out:
    recorded_usd, recorded_is_estimate = cost.recorded(meta)
    _echo_json({
      "id": gen_id, "paths": [_abs(p) for p in result.paths],
      "grid": _abs(written_grid) if written_grid else None, "metadata": _abs(meta_path),
      "billing": cost.billing_label(meta),
      "cost_usd": None if provider.billing != "api" else recorded_usd,
      "cost_is_estimate": None if provider.billing != "api" else recorded_is_estimate,
      "errors": list(result.errors),
    })

  if open_after and (written_grid or result.paths):
    grid_module.open_in_browser(written_grid or result.paths[0])


def _print_provenance(meta: dict, out: Console) -> None:
  outputs = meta.get("outputs", [])
  if provenance.has_manifest(outputs):
    out.print(f"  reported generator: {provenance.describe(outputs)} (C2PA, unverified)", markup=False)
  billing = cost.billing_label(meta)
  if billing == "self-hosted":
    out.print("  billing: self-hosted (no API cost)", markup=False)
  else:
    out.print(f"  billing: {billing}; theoretical API equivalent: "
              f"{cost.format_equivalent(meta.get('api_equivalent_cost'))} (rough output-only estimate)", markup=False)


# ────────────────────── models sub-typer ──────────────────────

models_app = typer.Typer(
  help="Model registry: list, set/get/clear default. Aliases AND canonical model IDs accepted with -m.",
  context_settings={"help_option_names": ["-h", "--help"]},
  invoke_without_command=True,
  no_args_is_help=False,
)
_app.add_typer(models_app, name="models")


@models_app.callback(invoke_without_command=True)
def _models_root(
  ctx: typer.Context,
  refresh: Annotated[bool, typer.Option("--refresh", help="Force re-probe.")] = False,
  show_aliases: Annotated[bool, typer.Option("--aliases", help="Add an aliases column to the table (--json always lists them).")] = False,
  json_out: Annotated[bool, typer.Option("--json", help="Emit JSON instead of a Rich table: every model's "
    "aliases, resolutions, aspect ratios, qualities, thinking levels, max inputs and unit prices.")] = False,
):
  if ctx.invoked_subcommand is not None:
    return
  _list_models(refresh=refresh, show_aliases=show_aliases, json_out=json_out)


def _list_models(refresh: bool, show_aliases: bool, json_out: bool = False) -> None:
  cached = None if refresh or json_out else discovery.load_cache()
  if not json_out:
    if refresh:
      n_models = len(registry.all_canonical())
      console.print(f"[dim]refreshing {n_models} model probe(s) in parallel...[/dim]")
    elif cached is None:
      n_models = len(registry.all_canonical())
      console.print(f"[dim]first probe of {n_models} model(s) in parallel — this may take a few minutes...[/dim]")
    elif discovery.is_cache_stale(cached):
      n_models = len(registry.all_canonical())
      console.print(
        f"[dim]cache age: {_fmt_age(discovery.cache_age_seconds(cached))}; "
        f"refreshing {n_models} model probe(s) in parallel...[/dim]"
      )
    else:
      console.print("[dim]" + " | ".join(f"{name}: {_auth_summary(i)}" for name, i in auth_resolve.all_info().items()) + "[/dim]")
      console.print("[dim]loading cache (--refresh to re-probe)...[/dim]")
  probes, age = discovery.get_or_probe(refresh=refresh, cached=cached)
  dynamic_rows = discovery.discover_dynamic_models()

  if json_out:
    current_default = config.get_default_model()
    payload = [_model_json(alias, spec, probes.get(alias), alias == current_default)
               for alias, spec in registry.all_canonical().items()]
    for alias, spec, probe, prof_name in dynamic_rows:
      row = _model_json(alias, spec, probe, alias == current_default)
      if prof_name:
        row["profile"] = prof_name
      payload.append(row)
    _echo_json(payload)
    return

  current_default = config.get_default_model()
  table = Table(title=f"genimg models  •  cache age: {_fmt_age(age)}  •  default: {current_default or '(none — pass -m)'}")
  table.add_column("", width=1)
  table.add_column("alias", style="cyan")
  table.add_column("model_id")
  table.add_column("provider", style="magenta")
  table.add_column("region", style="dim")
  table.add_column("status")
  if show_aliases:
    table.add_column("aliases", style="dim")

  for alias, spec in sorted(registry.all_canonical().items(),
                            key=lambda kv: (kv[1].provider, -kv[1].quality_rank, kv[0])):
    p = probes.get(alias)
    marker = "[bold green]★[/bold green]" if alias == current_default else " "
    row = [marker, alias, spec.model_id, spec.provider, spec.region or "-",
           _color_status(p.status if p else "?")]
    if show_aliases:
      row.append(", ".join(registry.aliases_for(alias)))
    table.add_row(*row)

  for alias, spec, p, prof_name in dynamic_rows:
    marker = "[bold green]★[/bold green]" if alias == current_default else " "
    prov_cell = f"{spec.provider} ({prof_name})" if prof_name else spec.provider
    row = [marker, alias, spec.model_id, prov_cell, spec.region or "-", _color_status(p.status)]
    if show_aliases:
      row.append("")
    table.add_row(*row)

  console.print(table)
  # Why rows failed, once per provider and reason (a provider's rows share one list call).
  reasons = dict.fromkeys(
    (spec.provider, p.detail) for alias, spec in registry.all_canonical().items()
    if (p := probes.get(alias)) and p.detail and p.status not in ("listed", "ready", "missing")
  )
  for _, spec, p, prof_name in dynamic_rows:
    if p.detail and p.status not in ("listed", "ready", "missing"):
      label = f"{spec.provider} ({prof_name})" if prof_name else spec.provider
      reasons[(label, p.detail)] = None
  for provider_name, detail in reasons:
    console.print(f"  [yellow]{provider_name}[/yellow] · {_rich_escape(detail)}", soft_wrap=True)
  console.print("[dim]★ = current default. Change with `genimg models set-default <alias>`.[/dim]")
  if any((p.status if p else "") == "missing" for p in probes.values()):
    console.print(
      "[dim]missing = not enumerated by the provider's list endpoint; on Vertex this can be a "
      "false negative (Model Garden models may still generate). Confirm with a direct run.[/dim]"
    )


def _aspect_key(aspect: str) -> tuple[float, str]:
  w, _, h = aspect.partition(":")
  return (int(w) / int(h), aspect)


def _model_json(alias: str, spec: registry.ModelSpec, probe, is_default: bool) -> dict:
  """One `models --json` row: everything an agent needs to build a valid command for this model."""
  provider = providers.get(spec.provider)
  caps = provider.capabilities(spec.model_id)
  resolutions = sorted(caps.resolutions | {r for r, _ in caps.sizes}, key=providers.base._res_order)
  aspects = sorted(caps.aspect_ratios | {a for _, a in caps.sizes}, key=_aspect_key)
  # One price per quality and resolution, at the model's default aspect ratio (cost.estimate's basis).
  prices = [
    {"quality": q, "resolution": r, "usd": round(usd, 5)}
    for q in (caps.qualities or (None,)) for r in (resolutions or [None])
    if (usd := provider.price(spec.model_id, q, r)) is not None
  ]
  return {
    "alias": alias, "aliases": registry.aliases_for(alias),
    "model_id": spec.model_id, "provider": spec.provider, "region": spec.region,
    "status": probe.status if probe else "unknown", "detail": probe.detail if probe else "",
    "is_default": is_default,
    "resolutions": resolutions, "aspect_ratios": aspects,
    "sizes": [{"resolution": r, "aspect_ratio": a, "pixels": px}
              for (r, a), px in sorted(caps.sizes.items(),
                                       key=lambda kv: (providers.base._res_order(kv[0][0]), _aspect_key(kv[0][1])))],
    "qualities": list(caps.qualities), "thinking_levels": list(caps.thinking_levels),
    "batch": caps.batch, "max_inputs": caps.max_inputs,
    "billing": provider.billing, "unit_price_usd": prices,
  }


@models_app.command("set-default", help="Pick a default model alias for `genimg PROMPT` (no -m).")
def models_set_default(
  alias: Annotated[str, typer.Argument(help="Alias or canonical id (e.g. gdm:nbp or gpt-image-2).")],
  force: Annotated[bool, typer.Option("--force", help="Save a model id genimg's registry does not know "
    "(sent to the provider as-is).")] = False,
):
  try:
    canonical, spec = registry.resolve(alias)
  except ValueError as e:
    _die(_rich_escape(str(e)))
  if not registry.is_registered(alias) and not providers.get(spec.provider).dynamic_models and not force:
    close = registry.suggest(alias)
    _die(f"{_rich_escape(alias)} is not in genimg's registry"
         + (f" (did you mean {close}?)" if close else "")
         + ". Pass --force to save it anyway; it will be sent to the provider as-is.")
  config.set_default_model(canonical)
  if alias != canonical:
    console.print(f"[dim]resolved {alias!r} → {canonical}[/dim]")
  console.print(f"[green]default →[/green] {canonical} ({spec.provider} / {spec.model_id})")
  console.print(f"[dim]saved to {_rich_escape(str(config.CONFIG_PATH))}[/dim]", soft_wrap=True)


@models_app.command("get-default", help="Show the current default model.")
def models_get_default():
  user_default = config.get_default_model()
  if user_default:
    try:
      canonical, spec = registry.resolve(user_default)
    except ValueError as e:
      _die(
        f"{_rich_escape(str(e))} Replace the saved default with "
        "`genimg models set-default gdm:nb2`, or remove it with "
        "`genimg models clear-default`."
      )
    console.print(f"[bold]{canonical}[/bold]  ({spec.provider} / {spec.model_id})  [dim]from {config.CONFIG_PATH}[/dim]", soft_wrap=True)
  else:
    console.print("[dim]no default model set. Pass -m each run, or set one with `genimg models set-default <alias>`.[/dim]")


@models_app.command("clear-default", help="Remove the user-set default (after this, -m is required).")
def models_clear_default():
  config.clear_default_model()
  console.print("[green]cleared.[/green] No default set — pass -m each run, or `genimg models set-default <alias>`.")


# ────────────────────── setup command ──────────────────────

@_app.command("setup", help="Interactive wizard: detect creds, pick providers, save config. "
             "Without a terminal it never prompts: it saves each provider whose env credentials validate.")
def setup_cmd(
  model: Annotated[str | None, typer.Option("-m", "--model",
    help="Save this default model (alias or model id) instead of asking for one.")] = None,
):
  if model is not None:
    try:
      model = registry.resolve(model)[0]
    except ValueError as e:
      _die(_rich_escape(str(e)))
  if not setup_module.run_setup(model=model):
    raise typer.Exit(1)


# ────────────────────── auth command ──────────────────────

@_app.command("auth", help="Show auth status for every provider and profile.")
def auth_cmd(
  check: Annotated[bool, typer.Option("--check", help="Run a tiny live generation probe per provider (Codex, Antigravity: login only; self-hosted server: /v1/models).")] = False,
  json_out: Annotated[bool, typer.Option("--json", help="Emit JSON instead of a Rich table (agent-friendly).")] = False,
  modes: Annotated[bool, typer.Option("--modes", help="List every auth mode and the env vars it auto-detects.")] = False,
):
  if modes:
    _print_auth_modes(json_out)
    return
  cached = discovery.load_fresh_cache()
  # Count only models the registry still has: the cache can hold rows for removed aliases.
  canonical = registry.all_canonical()
  statuses = [(canonical[a].provider, p["status"])
              for a, p in (cached or {}).get("probes", {}).items() if a in canonical]
  infos = auth_resolve.all_info()
  rows = [(p, infos[p.name], [s for name, s in statuses if name == p.name])
          for p in providers.all_providers()]

  # On `--check`, probe dynamic (self-hosted server) endpoints via `/v1/models` (free) before
  # rendering the table so a stopped server reads as not ready rather than ready.
  preflight_probes: dict[str, tuple[str, object]] = {}
  if check and not json_out:
    checked_rows = []
    for p, info, cohort in rows:
      if p.dynamic_models and info.ok:
        model_id, region = p.probe_default()
        try:
          probe_res = p.make(auth_resolve.resolve(p.name)).probe(model_id, region)
          preflight_probes[p.name] = (model_id, probe_res)
          if probe_res.status not in ("listed", "ready", "working"):
            info = auth_resolve.AuthInfo(
              mode=info.mode, source=info.source, endpoint=info.endpoint,
              credential=info.credential, ok=False, profile=info.profile,
              hint=probe_res.detail or f"server probe failed ({probe_res.status})",
            )
        except RuntimeError as e:
          preflight_probes[p.name] = (model_id, e)
          info = auth_resolve.AuthInfo(
            mode=info.mode, source=info.source, endpoint=info.endpoint,
            credential=info.credential, ok=False, profile=info.profile,
            hint=str(e),
          )
      checked_rows.append((p, info, cohort))
    rows = checked_rows

  if json_out:
    # A runtime-selected (Codex, Antigravity) or dynamic (server) provider has no static model list to count.
    _echo_json({p.name: {**info.as_dict(), "runtime_selected": p.runtime_selects_model,
                         "models_listed": None if (p.runtime_selects_model or p.dynamic_models)
                         else sum(1 for s in cohort if _status_counts_as_available(s)),
                         "models_total": None if (p.runtime_selects_model or p.dynamic_models) else len(cohort)}
                for p, info, cohort in rows})
    return

  table = Table(title="genimg auth")
  table.add_column("provider", style="cyan")
  table.add_column("mode", style="magenta")
  table.add_column("source", style="dim")
  table.add_column("endpoint")
  table.add_column("credential", style="dim")
  table.add_column("ready", justify="center")
  table.add_column("models", justify="right")

  for p, info, cohort in rows:
    ok_probes = sum(1 for s in cohort if _status_counts_as_available(s))
    summary = f"{ok_probes}/{len(cohort)} listed" if cohort else "[yellow]no cache[/yellow]"
    if p.runtime_selects_model:
      summary = "runtime-selected"
    elif p.dynamic_models:
      summary = "server-defined"
    cred_cell = f"[green]✓[/green] {info.credential}" if info.credential != "-" else "[red]✗ unset[/red]"
    endpoint_cell = (info.endpoint if info.endpoint != "-"
                     else "[red]✗ not set[/red]" if info.mode in ("azure", "server") else "-")
    ready_cell = "[green]✓[/green]" if info.ok else "[red]✗[/red]"
    table.add_row(p.name, info.mode, info.source, endpoint_cell, cred_cell, ready_cell, summary)

  console.print(table)
  for p, info, _ in rows:
    if not info.ok and info.hint:
      console.print(f"  [yellow]{p.name}[/yellow] · {_rich_escape(info.hint)}")

  if all(info.mode == "unset" for _, info, _ in rows):
    console.print("[yellow]no providers configured.[/yellow] Run [bold]genimg setup[/bold] to get started.")
  if not cached:
    console.print("[dim]run `genimg models` to populate the probe cache.[/dim]")
  else:
    console.print(f"[dim]cache age: {_fmt_age(discovery.cache_age_seconds(cached))}  •  `genimg models --refresh` to re-probe[/dim]")

  if check:
    console.print("\n[dim]live probe...[/dim]")
    for p, info, _ in rows:
      if p.name in preflight_probes:
        model_id, outcome = preflight_probes[p.name]
        status = (f"[red]{_rich_escape(str(outcome))}[/red]" if isinstance(outcome, Exception)
                  else _color_status(outcome.status))
      else:
        model_id, region = p.probe_default()
        try:
          r = p.make(auth_resolve.resolve(p.name) if info.ok else None).probe(model_id, region)
          status = _color_status(r.status)
        except RuntimeError as e:
          status = f"[red]{_rich_escape(str(e))}[/red]"
      note = (" (login only)" if p.runtime_selects_model
              else " (/v1/models)" if p.dynamic_models else "")
      console.print(f"  {p.name} → {model_id:<24} {status}{note}")


def _auth_summary(info) -> str:
  return f"{info.mode} ({info.credential})" if info.mode != "unset" else "unset"


def _print_auth_modes(json_out: bool) -> None:
  """Every provider's auth modes with the env vars each auto-detects."""
  entries = [
    {"provider": p.name, "mode": cls.mode, "label": cls.label, "env": list(cls.env_vars),
     "settings": [sp.key for sp in cls.settings_spec]}
    for p in providers.all_providers() for cls in p.auth_modes
  ]
  if json_out:
    import json as _json
    typer.echo(_json.dumps(entries, indent=2))
    return
  table = Table(title=_rich_escape("auth modes  •  config.toml: [profiles.NAME] provider = ..., auth = ..."))
  table.add_column("provider", style="cyan")
  table.add_column("auth", style="magenta")
  table.add_column("what it is")
  table.add_column("env vars auto-detected", style="dim")
  table.add_column("profile settings", style="dim")
  for e in entries:
    table.add_row(e["provider"], e["mode"], e["label"], ", ".join(e["env"]) or "-", ", ".join(e["settings"]) or "-")
  console.print(table)


# ────────────────────── history commands ─────────────────────

history_app = typer.Typer(
  help="Read-only history of automatically recorded generations; list or browse interactively.",
  context_settings={"help_option_names": ["-h", "--help"]},
  invoke_without_command=True,
  no_args_is_help=False,
)
_app.add_typer(history_app, name="history")


def _keep_paths_whole_if_they_fit(table: Table) -> None:
  """Print the last (output path) column unwrapped when every path then renders whole, so the
  prompt wraps first and each path can be copied in one piece. A path that cannot fit keeps
  folding: an unwrapped column that is too wide gets cropped. Rich's column allocation near the
  console width is not predictable from minimum widths, so render once and look."""
  import io

  from rich.cells import cell_len
  from rich.text import Text

  paths = table.columns[-1]
  wanted = [Text.from_markup(str(cell)).plain for cell in paths.cells]
  paths.no_wrap = True
  probe = Console(width=console.width, file=io.StringIO(), color_system=None, force_terminal=False)
  probe.print(table, crop=False)  # uncropped, so a table wider than the console shows as such
  rendered = probe.file.getvalue()
  paths.no_wrap = (all(cell_len(line) <= console.width for line in rendered.splitlines())
                   and all(path in rendered for path in wanted))


@history_app.callback(invoke_without_command=True)
def _history_root(
  ctx: typer.Context,
  limit: Annotated[int, typer.Option("-n", "--limit", min=1, max=200, help="Max rows.")] = 20,
  summary: Annotated[bool, typer.Option("--summary", help="Aggregate total spend across all generations.")] = False,
  json_out: Annotated[bool, typer.Option("--json", help="Emit JSON instead of a Rich table.")] = False,
  full: Annotated[bool, typer.Option("--full", help="With --json, keep each image's full C2PA manifest "
    "(left out by default: it is most of the size).")] = False,
):
  if ctx.invoked_subcommand is not None:
    return
  _show_history(limit=limit, summary=summary, json_out=json_out, full=full)


def _show_history(limit: int, summary: bool, json_out: bool = False, full: bool = False) -> None:
  if summary:
    total, count = history.total_spent()
    if json_out:
      import json as _json
      typer.echo(_json.dumps({"total_usd": round(total, 4), "generations": count}))
      return
    self_hosted = history.count_billing("self-hosted")
    if count == 0 and self_hosted:
      console.print(f"[bold]no API spend[/bold] ({self_hosted} self-hosted server generation(s), no API cost)")
    else:
      extra = f" [dim](+{self_hosted} self-hosted server, no API cost)[/dim]" if self_hosted else ""
      console.print(f"[bold green]${total:.4f}[/bold green] across {count} generation(s){extra}")
    console.print("[dim]API costs only, priced from the usage each response reported (else the pre-call estimate); "
                  "subscription, self-hosted server and unknown costs are excluded.[/dim]")
    if count:
      console.print(f"[dim]avg ${total/count:.4f}/gen  •  reads ~/.genimg/metadata/*.json[/dim]")
    return

  entries, skipped = history.load(limit=limit)
  if json_out:
    _echo_json(entries if full else [history.without_manifests(e) for e in entries])
    return

  if not entries:
    console.print("[dim]no generations yet. Run `genimg \"a prompt\"` to start.[/dim]")
    if skipped:
      console.print(f"[yellow]{skipped} unreadable metadata sidecars skipped.[/yellow]")
    return

  table = Table(title=f"recent {len(entries)} generation(s)")
  table.add_column("time", style="dim")
  table.add_column("name", style="bold", min_width=12, max_width=24, overflow="fold")
  table.add_column("model", style="cyan", overflow="fold")
  table.add_column("prompt", ratio=3, overflow="fold")
  table.add_column("made/req", justify="right")
  table.add_column("cost", justify="right")
  table.add_column("output", style="dim", ratio=2, overflow="fold")
  for e in entries:
    paths = e.get("outputs", [])
    first = paths[0] if paths else None
    out = first.get("path", "?") if isinstance(first, dict) else first or "?"
    out_short = tilde(out)
    prompt = e.get("prompt", "")
    prompt_short = prompt[:100] + ("…" if len(prompt) > 100 else "")
    alias = e.get("alias", "?")
    model_id = e.get("model_id", "?")
    model = alias if alias == model_id else f"{alias}\n→ {model_id}"
    requested = int(e.get("n", len(paths) or 1))
    delivered = len(paths)
    image_count = str(delivered) if delivered == requested else f"{delivered}/{requested}"
    billing = cost.billing_label(e)
    if billing == "subscription":
      cost_cell = "subscription\nAPI equiv. " + cost.format_equivalent(e.get("api_equivalent_cost"))
    elif billing == "self-hosted":
      cost_cell = "self-hosted\nno API cost"
    else:
      cost_cell = cost.format_recorded(e) + "\nAPI"
    table.add_row(
      e.get("time", "")[:19].replace("T", " "),
      _rich_escape(e.get("name") or "-"),
      model,
      _rich_escape(prompt_short),
      image_count,
      cost_cell,
      _rich_escape(out_short),
    )
  _keep_paths_whole_if_they_fit(table)
  console.print(table)
  if skipped:
    console.print(f"[yellow]{skipped} unreadable metadata sidecars skipped.[/yellow]")
  console.print("[dim]Interactive browser: genimg history view[/dim]")


@history_app.command("view", help="Interactively browse all generated images and their metadata.")
def history_view_cmd():
  if not _is_interactive():
    _die("history view is interactive; use genimg history --json")
  from . import history_view

  history_view.run()


# ────────────────────── cost command ──────────────────────

# Thin delegator to `history --summary`. Kept as a real command (not removed) because the
# root group routes an unknown first word to the hidden generate command — so a bare
# `genimg cost` would otherwise be treated as a prompt and could trigger a paid generation
# when a default model is set.
@_app.command("cost", help="Total recorded spend (shorthand for `history --summary`).")
def cost_cmd(
  json_out: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
):
  _show_history(limit=20, summary=True, json_out=json_out)


# ────────────────────── upscale command ──────────────────────

@_app.command("upscale", help="Direct upsampling to 2K, 4K or 8K with 0 thinking tokens (Nano Banana 3).")
def upscale_cmd(
  paths: Annotated[list[Path], typer.Argument(help="1 to 14 input image paths to upscale.")],
  resolution: Annotated[str, typer.Option("-r", "--resolution",
    help="Target resolution tier: 2K (default) | 4K | 8K (sub-2K inputs auto-run 2K → 8K).")] = "2K",
  output: Annotated[Path | None, typer.Option("-o", "--output",
    help="Output path; its suffix sets the format (multiple inputs write stem_1.png … stem_n.png). "
         "Default: ~/.genimg/generations/<id>.png, or <id>.jpg when the model sends a JPEG.")] = None,
  transparent: Annotated[bool, typer.Option("--transparent",
    help="Preserve/produce a transparent RGBA PNG background (background=TRANSPARENT).")] = False,
  model: Annotated[str | None, typer.Option("-m", "--model",
    help="Model alias or id supporting upscale (default: gdm:nb3).")] = None,
  profile: Annotated[str | None, typer.Option("--profile",
    help="Auth profile name from config.toml (\\[profiles.NAME]).")] = None,
  region: Annotated[str | None, typer.Option("--region",
    help="Override registry region (Nano Banana 3 requires global).")] = None,
  project: Annotated[str | None, typer.Option("--project",
    help="GCP project for Vertex.")] = None,
  name: Annotated[str | None, typer.Option("--name",
    help="Optional one-line history label.")] = None,
  open_after: Annotated[bool, typer.Option("--open",
    help="Open the first upscaled image in the browser.")] = False,
  dry_run: Annotated[bool, typer.Option("--dry-run",
    help="Print model, cost estimate and planned paths without calling the API.")] = False,
):
  if not paths or len(paths) > 14:
    _die(f"upscale takes 1 to 14 input images, got {len(paths)}")
  for p in paths:
    if not p.exists():
      _die(f"input not found: {p}")
    if not p.is_file():
      _die(f"input is not a file: {p}")
  if name is not None:
    if "\n" in name or "\r" in name:
      _die("--name must be one line")
    name = name.strip() or None

  user_cfg = config.load()
  chosen = model
  if chosen is None:
    saved = user_cfg.get("default_model")
    if saved:
      try:
        _, saved_spec = registry.resolve(saved)
        if providers.get(saved_spec.provider).capabilities(saved_spec.model_id).upscale_resolutions:
          chosen = saved
      except ValueError:
        pass
    chosen = chosen or "gdm:nb3"

  try:
    alias, spec = registry.resolve(chosen)
  except ValueError as e:
    _die(str(e))
  provider = providers.get(spec.provider)
  caps = provider.capabilities(spec.model_id)
  if not caps.upscale_resolutions:
    _die(f"{spec.model_id} does not support direct upscaling. Use -m gdm:nb3.")
  if resolution not in caps.upscale_resolutions:
    allowed = ", ".join(sorted(caps.upscale_resolutions, key=providers.base._res_order))
    _die(f"upscale --resolution must be one of {allowed} (custom WIDTHxHEIGHT is invalid with upscale), got {resolution!r}")
  if transparent and not caps.transparent:
    _die(f"{spec.model_id} does not support --transparent.")
  if profile is not None:
    try:
      auth_resolve.resolve(spec.provider, profile_name=profile, cfg=user_cfg)
    except RuntimeError as e:
      _die(str(e))
  auth_info = auth_resolve.info(spec.provider, profile_name=profile, cfg=user_cfg)

  from PIL import Image
  for p in paths:
    try:
      with Image.open(p) as im:
        im.verify()
    except (OSError, SyntaxError, ValueError):
      _die(f"not a readable image: {p}")

  from .providers import google as gp
  small_count = gp.count_two_step_8k(paths) if resolution == "8K" else 0
  two_step = small_count > 0
  est_cost = cost.estimate(provider=spec.provider, model_id=spec.model_id, n=len(paths), resolution=resolution)
  if two_step and est_cost is not None:
    step1 = cost.estimate(provider=spec.provider, model_id=spec.model_id, n=small_count, resolution="2K")
    if step1 is not None:
      est_cost += step1

  gen_id = metadata.make_id(f"upscale:{resolution}:{paths[0].name}", spec.model_id)
  out_path = output if output is not None else metadata.auto_output_path(gen_id)
  planned_paths = _planned_output_paths(out_path, len(paths))
  auth_mode_str = auth_info.mode + (f"@{auth_info.profile}" if auth_info.profile else "")
  params = ["task=upscale", f"r={resolution}", f"inputs={len(paths)}"]
  if transparent:
    params.append("transparent")
  if two_step:
    params.append("2-step=2K→8K")

  console.print(
    f"[cyan]genimg upscale[/cyan] [magenta]{spec.provider}/{auth_mode_str}[/magenta] "
    f"{alias} → [bold]{spec.model_id}[/bold]"
  )
  for i, p in enumerate(paths):
    row_label = "input" if i == 0 else ""
    console.print(f"  [dim]{row_label:<7}[/dim]  {_rich_escape(_short_path(p))}", soft_wrap=True)
  console.print(f"  [dim]params[/dim]   {' '.join(params)}")
  console.print(f"  [dim]cost[/dim]     {cost.format_usd(est_cost)} (estimate)  [dim]id={gen_id}[/dim]")
  _print_planned_paths(planned_paths, console)

  if dry_run:
    if not auth_info.ok:
      hint = auth_info.hint or "not ready; see `genimg auth`."
      console.print(f"  [dim]auth[/dim]     [red]✗[/red] {_rich_escape(hint)}", soft_wrap=True)
    console.print("[dim]dry-run: no API call made.[/dim]")
    if not auth_info.ok:
      raise typer.Exit(1)
    return

  t0 = time.time()
  req = GenerateRequest(
    prompt="", output=out_path, model=chosen,
    input=paths[0], refs=paths[1:], resolution=resolution,
    transparent=transparent, task="upscale", region=region, project=project,
    keep_model_format=output is None,
  )
  try:
    with Progress(
      SpinnerColumn(),
      TextColumn("[progress.description]{task.description}"),
      TimeElapsedColumn(),
      console=console,
      transient=True,
    ) as progress:
      progress.add_task(f"upscaling {len(paths)} image(s) to {resolution}...", total=None)
      result = run_generate(req, profile=profile)
  except RuntimeError as e:
    console.print(f"[red]error:[/red] {e}")
    raise typer.Exit(2)
  except Exception as e:
    console.print(f"[red]error[/red] ({type(e).__name__}): {e}")
    raise typer.Exit(2)

  elapsed = time.time() - t0
  meta = metadata.build(
    gen_id=gen_id, prompt=f"[upscale {resolution}]", alias=alias, spec=spec, paths=result.paths,
    n=len(paths), cost_usd=est_cost, input=paths[0], refs=paths[1:],
    transparent=transparent, task="upscale",
    cost_usd_billed=result.cost_usd, usage=result.usage,
    resolution=resolution, name=name,
  )
  metadata.embed_into_images(meta)
  meta_path = metadata.save(meta, gen_id)
  for p in result.paths:
    console.print(f"  [green]wrote[/green] {p} [dim]({p.stat().st_size:,}B)[/dim]", soft_wrap=True)
  console.print(
    f"  [dim]cost {cost.format_recorded(meta)}  •  {elapsed:.1f}s  •  meta {meta_path}[/dim]",
    soft_wrap=True,
  )
  _print_provenance(meta, console)
  if open_after and result.paths:
    grid_module.open_in_browser(result.paths[0])


# ────────────────────── grid command (standalone) ──────────────────────

@_app.command("grid", help="Render an HTML grid from existing image files.")
def grid_cmd(
  paths: Annotated[list[Path], typer.Argument(help="Image files and/or directories to include in the grid.")],
  output: Annotated[Path | None, typer.Option("-o", "--output", help="Output HTML path. Default: ~/.genimg/grids/<timestamp>.html")] = None,
  open_after: Annotated[bool, typer.Option("--open", help="Open the grid in the browser.")] = False,
):
  from . import draw as draw_module

  if not paths:
    err_console.print("[red]error:[/red] need at least one image path.")
    raise typer.Exit(1)
  for p in paths:
    if not p.exists():
      err_console.print(f"[red]error:[/red] not found: {p}")
      raise typer.Exit(1)
    if p.is_file() and p.suffix.lower() not in draw_module.IMAGE_EXTS:
      err_console.print(f"[red]error:[/red] not an image: {p}")
      raise typer.Exit(1)
  # Directories expand to the images directly inside them, as `genimg draw` does.
  images = draw_module.discover_images(paths)
  if not images:
    err_console.print("[red]error:[/red] no images found in the given path(s).")
    raise typer.Exit(1)
  from PIL import Image
  for image in images:  # the extension is a name, not the content: an empty bad.png would be a broken card
    try:
      with Image.open(image) as im:
        im.load()  # decode the pixels: a valid header over a truncated or corrupt payload is broken too
    except (OSError, SyntaxError, ValueError):
      err_console.print(f"[red]error:[/red] not a readable image: {_rich_escape(str(image))}", soft_wrap=True)
      raise typer.Exit(1)
  target = output or metadata.auto_grid_path(metadata.make_id("grid", "standalone"))
  # No cost_total — provenance of arbitrary input files is unknown, so any estimate
  # would be misleading. The footer is omitted rather than guessed.
  written, _total = grid_module.render(images, target)
  console.print(f"[green]wrote[/green] {written} [dim]({len(images)} images)[/dim]")
  if open_after:
    grid_module.open_in_browser(written)


# ────────────────────── draw command (studio web app) ──────────────────────

@_app.command("draw", help="Open the draw studio: sketch/annotate on a canvas, generate via genimg.")
def draw_cmd(
  paths: Annotated[list[Path] | None, typer.Argument(
    help="Image files and/or directories to load into the studio (optional).")] = None,
  port: Annotated[int, typer.Option("--port", min=1, max=65535,
    help="Port to serve on (auto-bumps if busy).")] = 8788,
  host: Annotated[str, typer.Option("--host",
    help="IPv4 address to serve on, e.g. your Tailscale or LAN IP for an iPad. "
         "Anyone who can reach it can generate with your credentials and open your "
         "generated and loaded images.")] = "127.0.0.1",
  model: Annotated[str | None, typer.Option("-m", "--model",
    help="Initial model alias (default: your set default → gdm:nb2).")] = None,
  no_open: Annotated[bool, typer.Option("--no-open", help="Don't auto-open the browser.")] = False,
):
  from . import draw as draw_module

  for p in paths or []:
    if not p.expanduser().exists():
      _die(f"not found: {_rich_escape(str(p))}")
  sources = draw_module.discover_images(paths or [])
  if paths and not sources:
    err_console.print("[yellow]no images in the given path(s); starting with an empty canvas.[/yellow]")

  # The studio can prompt-generate a first image, but later canvas iterations send -i,
  # so the selected model must remain image-editable. Canonicalize aliases; fall back to
  # gdm:nb2 otherwise.
  studio_aliases = [m["alias"] for m in draw_module.STUDIO_MODELS]
  requested = model or config.get_default_model() or "gdm:nb2"
  try:
    canonical = registry.resolve(requested)[0]
  except ValueError as e:
    if model:  # a model you named is never swapped silently: an unknown one is an error
      _die(_rich_escape(str(e)))
    canonical = requested
  if canonical in studio_aliases:
    default_model = canonical
  else:
    if model:
      err_console.print(f"[yellow]{_rich_escape(requested)} is not one of the studio's image-editing models "
                        "(`genimg draw` lists them in its model picker); starting with gdm:nb2.[/yellow]")
    default_model = "gdm:nb2"

  try:
    draw_module.serve(sources, port=port, model=default_model, open_browser=not no_open,
                      host=host)
  except RuntimeError as e:
    _die(str(e))


# ────────────────────── config sub-typer ──────────────────────

config_app = typer.Typer(
  help="Inspect / edit the saved config (~/.config/genimg/config.toml).",
  context_settings={"help_option_names": ["-h", "--help"]},
  invoke_without_command=True,
  no_args_is_help=False,
)
_app.add_typer(config_app, name="config")


@config_app.callback(invoke_without_command=True)
def _config_root(ctx: typer.Context):
  if ctx.invoked_subcommand is None:
    config_show()


@config_app.command("show", help="Print the current saved config (TOML).")
def config_show():
  data = config.load()
  if not data:
    console.print(f"[dim]no config yet at {config.CONFIG_PATH}. Run `genimg setup` to create one.[/dim]", soft_wrap=True)
    return
  console.print(config.dumps(data).rstrip(), markup=False, highlight=False)
  console.print(f"[dim]{config.CONFIG_PATH}[/dim]", soft_wrap=True)


@config_app.command("path", help="Print the config file path.")
def config_path():
  typer.echo(str(config.CONFIG_PATH))


@config_app.command("edit", help="Open the config file in $EDITOR.")
def config_edit():
  config.open_in_editor()
  console.print(f"[dim]edited {config.CONFIG_PATH}[/dim]", soft_wrap=True)


# ────────────────────── skills sub-typer ──────────────────────

SKILLS_INSTALL_COMMAND = "npx skills add lucharo/genimg"

skills_app = typer.Typer(
  help=f"Bundled agent skills. Install them with `{SKILLS_INSTALL_COMMAND}`.",
  context_settings={"help_option_names": ["-h", "--help"]},
  invoke_without_command=True,
  no_args_is_help=False,
)
_app.add_typer(skills_app, name="skills")


@skills_app.callback(invoke_without_command=True)
def _skills_root(ctx: typer.Context):
  if ctx.invoked_subcommand is None:
    typer.echo(f"Install the bundled skills into your agent:\n  {SKILLS_INSTALL_COMMAND}\nNeeds Node.js (for npx).")


def _skill_sources() -> dict[str, Path]:
  pkg_dir = Path(__file__).parent
  for candidate in (pkg_dir / "_skills", pkg_dir.parent.parent / "skills"):
    if candidate.exists():
      sources = {
        child.name: child
        for child in sorted(candidate.iterdir())
        if child.is_dir() and (child / "SKILL.md").exists()
      }
      if sources:
        return sources

  # Legacy source layout used before multiple skills were bundled.
  for candidate in (pkg_dir / "_skill", pkg_dir.parent.parent / "skill"):
    if (candidate / "SKILL.md").exists():
      return {"genimg": candidate}

  raise FileNotFoundError("skill assets not found in package")


def _resolve_skill_names(skill: str, sources: dict[str, Path]) -> list[str]:
  if skill == "all":
    return list(sources)
  if skill not in sources:
    err_console.print(f"[red]unknown skill {skill!r}. Choose: {', '.join(sources)} or 'all'.[/red]")
    raise typer.Exit(1)
  return [skill]


@skills_app.command("path", help="Print bundled skill source paths.")
def skills_path(
  skill: Annotated[str, typer.Argument(help="Skill name or 'all'.")] = "genimg",
):
  sources = _skill_sources()
  skill_names = _resolve_skill_names(skill, sources)
  for skill_name in skill_names:
    if len(skill_names) == 1:
      console.print(str(sources[skill_name]), soft_wrap=True)
    else:
      console.print(f"{skill_name}: {sources[skill_name]}", soft_wrap=True)


# ────────────────────── helpers ──────────────────────

_RESOLUTION_VALUES = set(providers.base.ALL_RESOLUTIONS)
_ASPECT_VALUES = set(providers.base.ALL_ASPECTS)


def _split_example_pair(item: str) -> tuple[str, str]:
  """Split `BEFORE:AFTER` without breaking Windows drive letters like `C:\\a.png:D:\\b.png`."""
  # Skip an optional leading Windows drive letter (`X:` followed by `/` or `\`).
  start = 2 if len(item) >= 3 and item[0].isalpha() and item[1] == ":" and item[2] in ("/", "\\") else 0
  sep = item.find(":", start)
  if sep < 0:
    _die(f"--example must be BEFORE:AFTER (two paths separated by ':'), got {item!r}")
  before_s, after_s = item[:sep], item[sep + 1:]
  if not before_s.strip() or not after_s.strip():
    _die(f"--example must name both before and after paths (BEFORE:AFTER), got {item!r}")
  return before_s, after_s


def _parse_examples(raw: list[str] | None) -> list[tuple[Path, Path]]:
  """Parse repeatable `--example BEFORE:AFTER` arguments into (before, after) path pairs."""
  pairs: list[tuple[Path, Path]] = []
  for item in raw or []:
    before_s, after_s = _split_example_pair(item)
    pairs.append((Path(before_s), Path(after_s)))
  return pairs


def _size_params_supported(caps: providers.Capabilities, resolution: str | None,
                           aspect_ratio: str | None) -> bool:
  """Return whether a resolution/aspect pair is valid without printing or exiting."""
  if resolution is not None and resolution not in _RESOLUTION_VALUES:
    if providers.base.parse_custom_size(resolution) is None:
      return False
  if aspect_ratio is not None and aspect_ratio not in _ASPECT_VALUES:
    return False
  return caps.supports_size(resolution, aspect_ratio)


def _compatible_size_defaults(
  caps: providers.Capabilities,
  resolution: str | None,
  aspect_ratio: str | None,
  configured_resolution: str | None,
  configured_aspect: str | None,
) -> tuple[str | None, str | None]:
  """Apply global size defaults only when the selected model supports the resulting pair.

  Explicit flags are never discarded; incompatible config-only values fall back to provider
  defaults so a default chosen for one model cannot make another model unusable.
  """
  resolution_defaults = [configured_resolution, None] if resolution is None else [None]
  aspect_defaults = [configured_aspect, None] if aspect_ratio is None else [None]
  candidates = [(r, a) for r in resolution_defaults for a in aspect_defaults]
  candidates.sort(key=lambda pair: (pair[0] is None) + (pair[1] is None))
  for default_resolution, default_aspect in candidates:
    candidate_resolution = resolution if resolution is not None else default_resolution
    candidate_aspect = aspect_ratio if aspect_ratio is not None else default_aspect
    if _size_params_supported(caps, candidate_resolution, candidate_aspect):
      return candidate_resolution, candidate_aspect
  return resolution, aspect_ratio


def _short_path(p: Path) -> str:
  return tilde(p)


def _planned_output_paths(out_path: Path, n: int) -> list[Path]:
  return [IImageGen.numbered_path(out_path, i, n) for i in range(n)]


def _print_planned_paths(paths: list[Path], out: Console) -> None:
  label = "output" if len(paths) == 1 else "outputs"
  for i, path in enumerate(paths):
    row_label = label if i == 0 else ""
    out.print(f"  [dim]{row_label:<7}[/dim]  {_rich_escape(_short_path(path))}", soft_wrap=True)


def _progress_label(n: int, grid: bool, mode: str | None = None) -> str:
  if n == 1:
    return "generating 1 image..."
  how = "in one batched request" if mode == "batch" else "in parallel"
  if grid:
    return f"generating {n} images for grid {how}..."
  return f"generating {n} images {how}..."


def _validate_provider_flags(
  provider: providers.Provider, caps: providers.Capabilities, *, quality, region, project, auth,
  resolution, aspect_ratio, refs, input, model_id: str | None = None, mode: str | None = None,
  diverse: bool = False, thinking_level: str | None = None, thoughts: bool = False,
  examples: list[tuple[Path, Path]] | None = None, mask: Path | None = None,
  transparent: bool = False, svg: bool = False,
) -> None:
  """Reject incompatible provider/flag combinations early with clear errors, using the
  provider's declared capabilities rather than provider-name branches."""
  refs = refs or []
  examples = examples or []
  name = provider.name

  # Provider-neutral: every input, mask, example, and reference path must be an image file, before any call.
  example_paths = [p for pair in examples for p in pair]
  for p in ([input] if input else []) + ([mask] if mask else []) + example_paths + refs:
    _check_input_image(p, is_ref=p in refs)

  if mask is not None:
    if not caps.mask_edit:
      _die(f"{model_id} does not support binary mask editing (--mask). Use -m gdm:nb3.")
    if input is None:
      _die("--mask requires --input (-i) specifying the base image.")
    if svg:
      _die("--mask cannot be combined with --svg.")
    if mode == "batch":
      _die("--mode batch is not supported with --mask; use the default parallel mode.")
    if resolution in ("4K", "8K"):
      _die("binary mask editing caps at 2K (~4.2 MP); drop -r 4K/8K.")

  if transparent and not caps.transparent:
    _die(f"{model_id} does not support --transparent. Use -m gdm:nb3.")

  if svg:
    if not caps.svg_layering:
      _die(f"{model_id} does not support editable SVG layering (--svg). Use -m gdm:nb3.")
    if mode == "batch":
      _die("--mode batch is not supported with --svg; use the default parallel mode.")
    if resolution in ("4K", "8K"):
      _die("--svg raster layers cap at 2K; pass -r 1K, -r 2K, custom WIDTHxHEIGHT, or omit -r.")

  if mode == "batch" and not caps.batch:
    if name == "openai":
      _die(
        "--mode batch on OpenAI is wasted spend: gpt-image n>1 returns near-duplicate independent "
        "samples of one prompt (verified live). Use the default parallel mode — add -d or "
        '--deltas "..." for variety — or switch to a Gemini model (-m gdm:nb2) for batch.'
      )
    _die(f"{model_id} does not support --mode batch; {provider.label} sends one request per image. Drop --mode."
         if provider.runtime_selects_model else
         f"{model_id} does not support --mode batch; use the default parallel mode.")

  if quality is not None:
    if "quality" not in provider.flags:
      _die(f"--quality is not supported on provider {name!r}; drop the flag, or use an OpenAI model (-m oai:gi2).")
    if quality not in caps.qualities:
      _die(f"--quality for {model_id} must be one of {list(caps.qualities)}, got {quality!r}")

  if thinking_level is not None:
    if thinking_level not in get_args(ThinkingLevel):
      _die(f"--thinking must be minimal, medium or high, got {thinking_level!r}")
    if not caps.thinking_levels:
      _die("--thinking is supported only by Nano Banana 3, 2.1, 2 and 2 Lite "
           "(-m gdm:nb3, gdm:nb2.1, gdm:nb2, gdm:nb2-lite).")
    if thinking_level not in caps.thinking_levels:
      _die(f"--thinking for {model_id} must be one of {list(caps.thinking_levels)}, got {thinking_level!r}")

  if thoughts and "thoughts" not in provider.flags:
    _die(f"--thoughts is not supported on provider {name!r}; drop the flag, or use a Gemini model (-m gdm:nb2).")

  custom_size = providers.base.parse_custom_size(resolution)
  if resolution is not None and resolution not in _RESOLUTION_VALUES and custom_size is None:
    suffix = " or WIDTHxHEIGHT" if caps.custom_size else ""
    _die(f"--resolution must be one of {sorted(_RESOLUTION_VALUES, key=providers.base._res_order)}{suffix}, got {resolution!r}")
  if aspect_ratio is not None and aspect_ratio not in _ASPECT_VALUES:
    _die(f"--aspect-ratio must be one of {sorted(_ASPECT_VALUES, key=_aspect_key)}, got {aspect_ratio!r}")

  if provider.runtime_selects_model and resolution is not None:
    _die(f"{model_id} does not support --resolution; {provider.label} selects the image size. Drop the flag.")

  if custom_size is not None:
    if not caps.custom_size:
      _die(f"{model_id} does not support custom WIDTHxHEIGHT resolution. Use -m gdm:nb3.")
    if aspect_ratio is not None:
      _die("--aspect-ratio cannot be combined with custom WIDTHxHEIGHT --resolution; drop -a.")
    err = caps.check_custom_size(*custom_size)
    if err:
      _die(err)
  elif caps.sizes:
    if not caps.supports_size(resolution, aspect_ratio):
      _die(provider.size_error(resolution, aspect_ratio, model_id or ""))
  else:
    if resolution is not None and resolution not in caps.resolutions:
      shown = ", ".join(sorted(caps.resolutions, key=providers.base._res_order)) or "provider default only"
      _die(f"{model_id} supports image sizes: {shown}.")
    if aspect_ratio is not None and caps.aspect_ratios and aspect_ratio not in caps.aspect_ratios:
      _die(f"{model_id} does not support aspect ratio {aspect_ratio}.")

  if (region is not None or project is not None) and not {"region", "project"} <= provider.flags:
    _die(f"--region/--project are not supported on provider {name!r}; drop the flag.")

  if auth is not None:
    if "auth" not in provider.flags:
      _die(f"--auth is not supported on provider {name!r}; drop the flag.")
    if auth not in provider.modes:
      _die(f"--auth must be one of {', '.join(provider.modes)}, got {auth!r}")

  inputs = example_paths + ([input] if input else []) + ([mask] if mask else []) + refs
  if caps.max_inputs is not None and len(inputs) > caps.max_inputs:
    _die(f"{provider.label} accepts max {caps.max_inputs} input images, got {len(inputs)}")
  for p in inputs:
    if caps.input_exts is not None and p.suffix.lower() not in caps.input_exts:
      _die(f"{provider.label} inputs must be {sorted(caps.input_exts)}, got {p.suffix} ({p.name})")
    if caps.max_input_mb is not None:
      mb = p.stat().st_size / 1_048_576
      if mb > caps.max_input_mb:
        _die(f"input {p.name} is {mb:.1f}MB, exceeds {provider.label} cap {caps.max_input_mb}MB")


def _abs(p: Path) -> str:
  """An absolute path for JSON output: agents should never have to resolve `~` or a cwd."""
  return str(Path(p).expanduser().absolute())


def _echo_json(payload) -> None:
  import json as _json
  typer.echo(_json.dumps(payload, indent=2))


# Image types any provider may take; a provider narrows this with Capabilities.input_exts.
_INPUT_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif",
                               ".bmp", ".tif", ".tiff"})


def _check_input_image(p: Path, *, is_ref: bool) -> None:
  """Exit unless `p` exists, is a file and has an image extension. The provider reads the pixels."""
  if not p.exists():
    quote_hint = ""
    if is_ref and p.suffix.lower() not in _INPUT_IMAGE_EXTS:
      quote_hint = ' Did you forget to quote the prompt? genimg "a fox in the snow" -m …'
    _die(f"input not found: {_rich_escape(str(p))}.{quote_hint}")
  if not p.is_file():
    _die(f"input is not a file: {_rich_escape(str(p))}. Pass image files, not folders.")
  if p.suffix.lower() not in _INPUT_IMAGE_EXTS:
    _die(f"input is not an image: {_rich_escape(str(p))} (images are {', '.join(sorted(_INPUT_IMAGE_EXTS))}).")


def _norm_resolution(value):
  """`2k` → `2K`, `1440X900` → `1440x900`; non-strings (a TOML `512`) become strings."""
  if value is None:
    return None
  s = str(value).strip()
  if providers.base.parse_custom_size(s) is not None:
    return providers.base.normalize_resolution(s)
  return s.upper()


def _norm_word(value):
  return value.strip().lower() if isinstance(value, str) else value


def _is_interactive() -> bool:
  """A person at a terminal: both stdin and stdout are TTYs (not an agent's shell, CI or a pipe)."""
  return sys.stdin.isatty() and sys.stdout.isatty()


def _die(msg: str) -> NoReturn:
  err_console.print(f"[red]error:[/red] {msg}")
  raise typer.Exit(1)


def _fmt_age(seconds: float) -> str:
  if seconds < 60:
    return f"{seconds:.0f}s"
  if seconds < 3600:
    return f"{seconds / 60:.0f}m"
  if seconds < 86400:
    return f"{seconds / 3600:.1f}h"
  return f"{seconds / 86400:.1f}d"


def _color_status(s: str) -> str:
  return {
    "listed": "[green]listed[/green]",
    "ready": "[green]login ready[/green]",
    "missing": "[yellow]missing[/yellow]",
    "working": "[green]working[/green]",
    "404": "[yellow]404[/yellow]",
    "403": "[red]403[/red]",
    "auth": "[red]auth[/red]",
    "unreachable": "[red]unreachable[/red]",
    "error": "[red]error[/red]",
  }.get(s, s)


def _status_counts_as_available(s: str) -> bool:
  return s in {"listed", "working"}


def app() -> None:
  try:
    _app()
  except config.ConfigError as e:
    err_console.print(f"[red]error:[/red] {_rich_escape(str(e))}")
    raise SystemExit(1)


if __name__ == "__main__":
  app()
