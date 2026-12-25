"""Model registry: aliases → canonical (provider, model_id, region, quality_rank)."""
from __future__ import annotations

import difflib
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSpec:
  provider: str              # a registered provider name (see providers.names())
  model_id: str
  region: str | None = None  # google only
  quality_rank: int = 5      # higher = better, used for auto-select


_REGISTRY: dict[str, ModelSpec | str] = {
  # Subscription backends, not pinned image models. Opt in explicitly.
  "codex:image": ModelSpec("codex", "codex:image", quality_rank=0),
  "antigravity:image": ModelSpec("antigravity", "antigravity:image", quality_rank=0),
  # Google DeepMind / Gemini Image. Canonical alias is gdm:<short>; descriptive
  # nano-banana* names are kept for discoverability. Bare model ids also resolve.
  # Nano Banana 3 and 2.1: Vertex serves them on the global endpoint only.
  "gdm:nb3":             ModelSpec("google", "gemini-nano-banana-3",           region="global", quality_rank=11),
  "gdm:nano-banana-3":   "gdm:nb3",
  "gdm:nbp":             ModelSpec("google", "gemini-3-pro-image",             region="global", quality_rank=10),
  "gdm:nano-banana-pro": "gdm:nbp",
  "gdm:nb2.1":           ModelSpec("google", "gemini-nano-banana-2.1",         region="global", quality_rank=9),
  "gdm:nano-banana-2.1": "gdm:nb2.1",
  "gdm:nb2":             ModelSpec("google", "gemini-3.1-flash-image",         region="global", quality_rank=8),
  "gdm:nano-banana-2":   "gdm:nb2",
  "gdm:nb2-lite":        ModelSpec("google", "gemini-3.1-flash-lite-image",    region="global", quality_rank=6),
  "gdm:nano-banana-2-lite": "gdm:nb2-lite",
  # OpenAI / Azure OpenAI.
  # Availability varies by account and Azure deployment — run `genimg models` to see
  # what your credentials can actually reach. Some ids (e.g. gpt-image-1.5) may be
  # OpenAI-direct only and absent from a given Azure resource.
  "oai:gpt-image-2.6-sunburst": ModelSpec("openai", "gpt-image-2.6-sunburst", quality_rank=10),
  "oai:gi2.6":            "oai:gpt-image-2.6-sunburst",
  "oai:gpt-image-2.6-flare": ModelSpec("openai", "gpt-image-2.6-flare", quality_rank=9),
  "oai:gi2.6-flare":      "oai:gpt-image-2.6-flare",
  "oai:gpt-image-2.5-sunburst": ModelSpec("openai", "gpt-image-2.5-sunburst", quality_rank=10),
  "oai:gi2.5":            "oai:gpt-image-2.5-sunburst",
  "oai:gpt-image-2.5-flare": ModelSpec("openai", "gpt-image-2.5-flare", quality_rank=9),
  "oai:gi2.5-flare":      "oai:gpt-image-2.5-flare",
  "oai:gpt-image-2":      ModelSpec("openai", "gpt-image-2",      quality_rank=9),
  "oai:gi2":              "oai:gpt-image-2",
  "oai:gpt-image-1.5":    ModelSpec("openai", "gpt-image-1.5",    quality_rank=7),
  "oai:gi1.5":            "oai:gpt-image-1.5",
  "oai:gpt-image-1":      ModelSpec("openai", "gpt-image-1",      quality_rank=5),
  "oai:gi1":              "oai:gpt-image-1",
  "oai:gpt-image-1-mini": ModelSpec("openai", "gpt-image-1-mini", quality_rank=4),
  "oai:gi1-mini":         "oai:gpt-image-1-mini",
}

_RETIRED_IMAGEN_ALIASES = {"gdm:imagen4", "gdm:imagen4-fast", "gdm:imagen4-ultra"}


def _retired_imagen_error() -> ValueError:
  return ValueError(
    "Imagen 4 was retired by Google on August 17, 2026. "
    "Use gdm:nb2 (Gemini 3.1 Flash Image) instead."
  )


def _retired_gemini_25_error() -> ValueError:
  return ValueError(
    "gemini-2.5-flash-image retires on October 2, 2026 and genimg no longer supports it. "
    "Use gdm:nb2 (Gemini 3.1 Flash Image) instead."
  )

def _infer_spec(model_id: str) -> ModelSpec | None:
  """Infer a spec for a well-formed but unregistered model id from its shape.

  Each provider recognises its own id shapes (`Provider.infer_model`), so a new
  same-signature model works via `-m <full-id>` with no code change. The registry stays a
  pure curation layer (short aliases, quality_rank, region pins); inferred specs get
  quality_rank=0 (never auto-ranked) and the provider's default region.
  """
  from .providers import all_providers
  for provider in all_providers():
    spec = provider.infer_model(model_id)
    if spec is not None:
      return spec
  return None


def resolve(name: str) -> tuple[str, ModelSpec]:
  """Resolve an alias, a registered bare model id, or an unregistered same-signature id.

  Three tiers, tried in order:
    1. alias chain in the registry (gdm:nb2 → …)
    2. reverse lookup of a registered bare model id (e.g. 'gpt-image-2')
    3. structural inference for a well-formed but unregistered id (see _infer_spec) —
       lets a brand-new same-shape model work via its full id without a registry edit.
  """
  seen: set[str] = set()
  key = name.strip()
  if key.lower() in _RETIRED_IMAGEN_ALIASES or key.lower().startswith("imagen-"):
    raise _retired_imagen_error()
  # Checked before structural inference, which would otherwise accept this gemini-*-image id.
  if key.lower().startswith("gemini-2.5-flash-image"):
    raise _retired_gemini_25_error()
  # Aliases and registered ids match whatever the case (`-m OAI:GI2`, `-m GPT-IMAGE-2`).
  key = _lower_keys().get(key.lower(), key)
  while key in _REGISTRY:
    if key in seen:
      raise ValueError(f"alias cycle for {name!r}")
    seen.add(key)
    val = _REGISTRY[key]
    if isinstance(val, ModelSpec):
      return key, val
    key = val
  for alias, val in _REGISTRY.items():
    if isinstance(val, ModelSpec) and val.model_id.lower() == key.lower():
      return alias, val
  inferred = _infer_spec(key)
  if inferred is not None:
    return key, inferred
  close = suggest(name)
  hint = f" Did you mean {close}?" if close else ""
  raise ValueError(
    f"unknown model {name!r}.{hint} Known aliases: {', '.join(short_aliases())}. "
    f"A full provider model id (gpt-image-*, gemini-*-image or gemini-nano-banana-*) is sent as-is."
  )


def _lower_keys() -> dict[str, str]:
  return {k.lower(): k for k in _REGISTRY}


def is_registered(name: str) -> bool:
  """True for a registry alias or a registered model id, False for a passthrough id that only
  matched a provider's id shape (or for an unknown name)."""
  lowered = name.strip().lower()
  return lowered in _lower_keys() or any(
    isinstance(v, ModelSpec) and v.model_id.lower() == lowered for v in _REGISTRY.values())


def short_alias(canonical_alias: str) -> str:
  """The shortest name for a canonical entry: `oai:gi2` for `oai:gpt-image-2`."""
  return min([canonical_alias, *aliases_for(canonical_alias)], key=lambda a: (len(a), a))


def short_aliases() -> list[str]:
  """One short name per model, best first within each provider."""
  ordered = sorted(all_canonical().items(), key=lambda kv: (kv[1].provider, -kv[1].quality_rank, kv[0]))
  return [short_alias(alias) for alias, _ in ordered]


def suggest(name: str) -> str | None:
  """The registry's nearest model to an unknown or passthrough name, as its short alias, else None.

  In order: the name without its provider prefix (`nb2` → `gdm:nb2`), a registered id that starts
  with the name (`gpt-image-2.5` → `oai:gi2.5`, best-ranked first), then the closest spelling."""
  lowered = name.strip().lower()
  if not lowered:
    return None
  canonical = all_canonical()
  target: dict[str, str] = {}  # every alias and registered id, lowercased → canonical alias
  for key in _REGISTRY:
    try:
      target[key.lower()] = resolve_canonical(key)
    except ValueError:
      continue
  for alias, spec in canonical.items():
    target[spec.model_id.lower()] = alias

  bare = {k.split(":", 1)[1]: v for k, v in target.items() if ":" in k}
  if lowered in bare:
    return short_alias(bare[lowered])
  starts = {v for k, v in target.items() if k.startswith(lowered) and k != lowered}
  if starts:
    return short_alias(max(starts, key=lambda a: (canonical[a].quality_rank, a)))
  close = difflib.get_close_matches(lowered, list(target) + list(bare), n=1, cutoff=0.6)
  if close:
    return short_alias(target.get(close[0]) or bare[close[0]])
  return None


def resolve_canonical(alias: str) -> str:
  """Follow a registry alias chain to its canonical alias (no inference, no id lookup)."""
  key, seen = alias, set()
  while isinstance(_REGISTRY.get(key), str):
    if key in seen:
      raise ValueError(f"alias cycle for {alias!r}")
    seen.add(key)
    key = _REGISTRY[key]
  if key not in _REGISTRY:
    raise ValueError(f"unknown alias {alias!r}")
  return key


def all_canonical() -> dict[str, ModelSpec]:
  """Return alias → ModelSpec for every direct (non-aliased) entry."""
  return {k: v for k, v in _REGISTRY.items() if isinstance(v, ModelSpec)}


def aliases_for(canonical_alias: str) -> list[str]:
  """All aliases that resolve to the same canonical alias."""
  return sorted(k for k, v in _REGISTRY.items() if isinstance(v, str) and v == canonical_alias)
