"""Provider plugin contract and registry.

A `Provider` bundles everything genimg needs to know about one image backend: its auth
modes, per-model capabilities (sizes, qualities, batch support), pricing, structural model
inference, discovery probing and the `IImageGen` factory. Providers self-register on import
(`register(GoogleProvider())`), and every other module (CLI validation, cost, grid, discovery,
setup wizard, Draw Studio) reads the registry instead of branching on provider names.

Adding a provider: subclass `Provider`, add its `AuthProfile` classes, register it in
`providers/__init__.py`, and add curated aliases to `registry.py`. The contract test in
`tests/test_provider_contract.py` checks every registered provider the same way.
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from ..auth.base import AuthProfile
from ..interfaces import IImageGen, ProbeResult, Usage

if TYPE_CHECKING:
  from ..registry import ModelSpec


ALL_RESOLUTIONS: frozenset[str] = frozenset({"512", "1K", "2K", "4K", "8K"})
ALL_ASPECTS: frozenset[str] = frozenset({
  "1:1", "1:4", "1:8", "2:3", "3:2", "3:4", "4:1",
  "4:3", "4:5", "5:4", "8:1", "9:16", "16:9", "21:9",
})

# Shapes a subscription agent is asked for in the prompt; the agent may ignore them.
PROMPT_ASPECTS: frozenset[str] = frozenset({
  "1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9",
})

_CUSTOM_SIZE_RE = re.compile(r"^(\d+)[xX](\d+)$")
# Nano Banana 3 custom WIDTHxHEIGHT bounds (~512x512 / 0.26 MP to ~2048x2048 / 4.2 MP, ratio 1:8..8:1).
CUSTOM_SIZE_MIN_EDGE = 64
CUSTOM_SIZE_MIN_PIXELS = 262_144
CUSTOM_SIZE_MAX_PIXELS = 4_250_000
CUSTOM_SIZE_MAX_RATIO = 8.0


def parse_custom_size(value: str | None) -> tuple[int, int] | None:
  """Return (width, height) when `value` has the form WIDTHxHEIGHT, else None."""
  if not value:
    return None
  m = _CUSTOM_SIZE_RE.fullmatch(value.strip())
  if not m:
    return None
  return int(m.group(1)), int(m.group(2))


def normalize_resolution(value: str | None) -> str | None:
  """Canonicalize custom WxH strings to lowercase 'WxH'; leave named tiers unchanged."""
  parsed = parse_custom_size(value)
  if parsed is not None:
    return f"{parsed[0]}x{parsed[1]}"
  return value


def custom_size_error(width: int, height: int) -> str | None:
  """Return an error string when custom WIDTHxHEIGHT falls outside supported bounds, else None."""
  if width < CUSTOM_SIZE_MIN_EDGE or height < CUSTOM_SIZE_MIN_EDGE:
    return f"custom size {width}x{height} is too small (min side {CUSTOM_SIZE_MIN_EDGE}px)."
  area = width * height
  if area < CUSTOM_SIZE_MIN_PIXELS:
    return f"custom size {width}x{height} ({area:,} px) is below the ~0.26 MP minimum (~512x512)."
  if area > CUSTOM_SIZE_MAX_PIXELS:
    return f"custom size {width}x{height} ({area:,} px) exceeds the ~4.2 MP maximum (~2048x2048)."
  ratio = max(width, height) / min(width, height)
  if ratio > CUSTOM_SIZE_MAX_RATIO:
    return f"custom size {width}x{height} exceeds the 1:8 to 8:1 aspect ratio range."
  return None


@dataclass(frozen=True)
class Capabilities:
  """What one model accepts. Empty `resolutions` means the provider picks the size."""
  resolutions: frozenset[str] = frozenset()
  aspect_ratios: frozenset[str] = frozenset()
  qualities: tuple[str, ...] = ()
  thinking_levels: tuple[str, ...] = ()
  batch: bool = False                 # supports --mode batch (one n-image request)
  custom_size: bool = False           # supports custom WIDTHxHEIGHT in --resolution
  transparent: bool = False           # supports --transparent (RGBA background=TRANSPARENT)
  mask_edit: bool = False             # supports --mask (BASE_IMAGE + binary PNG MASK)
  svg_layering: bool = False          # supports --svg (editable layered SVG output)
  upscale_resolutions: frozenset[str] = frozenset()  # supports `genimg upscale` tiers
  max_inputs: int | None = None
  input_exts: frozenset[str] | None = None
  max_input_mb: float | None = None
  # Explicit (resolution, aspect) → "WxH" table. When set, only its keys are valid pairs.
  sizes: dict[tuple[str, str], str] = field(default_factory=dict)
  default_resolution: str | None = None
  default_aspect: str | None = None
  # Optional custom-size validator `(width, height) -> str | None`; defaults to `custom_size_error`.
  custom_size_validator: Any = None

  def check_custom_size(self, width: int, height: int) -> str | None:
    validator = self.custom_size_validator or custom_size_error
    return validator(width, height)

  def supports_size(self, resolution: str | None, aspect: str | None) -> bool:
    parsed = parse_custom_size(resolution)
    if parsed is not None:
      return self.custom_size and aspect is None and self.check_custom_size(*parsed) is None
    if self.sizes:
      return (resolution or self.default_resolution or "1K",
              aspect or self.default_aspect or "1:1") in self.sizes
    if resolution is not None and resolution not in self.resolutions:
      return False
    return aspect is None or aspect in self.aspect_ratios

  def resolved_size(self, resolution: str | None, aspect: str | None) -> str | None:
    parsed = parse_custom_size(resolution)
    if parsed is not None:
      return f"{parsed[0]}x{parsed[1]}" if self.custom_size and aspect is None else None
    if not self.sizes:
      return None
    return self.sizes.get((resolution or self.default_resolution or "1K",
                           aspect or self.default_aspect or "1:1"))

  def resolution_options_by_aspect(self) -> dict[str, list[str]]:
    """Studio helper: aspect → ordered resolutions that pair with it."""
    if not self.sizes:
      return {}
    out: dict[str, list[str]] = {}
    for res, asp in sorted(self.sizes, key=lambda k: (_res_order(k[0]), k[1])):
      out.setdefault(asp, []).append(res)
    return out


def _res_order(res: str) -> int:
  return {"512": 0, "1K": 1, "2K": 2, "4K": 3, "8K": 4}.get(res, 9)


class Provider(ABC):
  """One image backend. Class attributes describe it; methods answer per-model questions."""

  name: ClassVar[str]                      # "google"
  label: ClassVar[str]                     # "Google · Gemini"
  alias_prefix: ClassVar[str]              # "gdm"
  auth_modes: ClassVar[tuple[type[AuthProfile], ...]] = ()  # detection order
  # CLI flags this provider understands beyond the shared set.
  flags: ClassVar[frozenset[str]] = frozenset()   # {"quality", "auth", "thinking", "thoughts", "region", "project"}
  billing: ClassVar[str] = "api"           # "api" | "subscription" | "self-hosted"
  runtime_selects_model: ClassVar[bool] = False
  # True when the provider serves user-defined endpoints whose models come from live discovery
  # (e.g. self-hosted servers) rather than genimg's static registry.
  dynamic_models: ClassVar[bool] = False
  # True when the provider's list endpoint enumerates every servable model, so "missing"
  # means unavailable. False when listing can under-report (Vertex Model Garden).
  listing_is_exhaustive: ClassVar[bool] = True
  order: ClassVar[int] = 50                # display order across providers

  # ── contract ──
  @abstractmethod
  def capabilities(self, model_id: str) -> Capabilities: ...

  @abstractmethod
  def make(self, profile: AuthProfile | None = None, **kw: Any) -> IImageGen:
    """Build the generator bound to a resolved auth profile (None = auto-resolve at call time)."""

  def infer_model(self, model_id: str) -> "ModelSpec | None":
    """Structural inference for an unregistered id; None when the shape isn't ours."""
    return None

  def price(self, model_id: str, quality: str | None = None, resolution: str | None = None,
            aspect: str | None = None) -> float | None:
    """Rough per-image USD, or None when unknown (subscription, unpriced model)."""
    return None

  def price_usage(self, model_id: str, usage: Usage, region: str | None = None) -> float | None:
    """USD the API bills for one response's reported token usage, or None when a token kind
    it reported has no published rate here."""
    return None

  def price_table(self, model_id: str) -> dict[str, dict[str, float]]:
    """quality ("" when n/a) → resolution ("" when n/a) → USD at the default aspect, plus a
    "resolution|aspect" key per size the provider prices differently. Used by the Draw Studio."""
    caps = self.capabilities(model_id)
    qualities = list(caps.qualities) or [""]
    resolutions = sorted(caps.resolutions, key=_res_order) or [""]
    table: dict[str, dict[str, float]] = {}
    for q in qualities:
      row: dict[str, float] = {}
      for r in resolutions:
        usd = self.price(model_id, q or None, r or None)
        if usd is not None:
          row[r] = usd
      for res, asp in sorted(caps.sizes, key=lambda k: (_res_order(k[0]), k[1])):
        usd = self.price(model_id, q or None, res, asp)
        if usd is not None and usd != row.get(res):
          row[f"{res}|{asp}"] = usd
      if row:
        table[q] = row
    return table

  def probe_listed(self, entries: list[tuple[str, "ModelSpec"]],
                   profile: AuthProfile | None = None) -> dict[str, ProbeResult]:
    """Free availability check for many registry entries (models.list or login status).
    Default: one `probe()` per entry through the generator."""
    gen = self.make(profile)
    return {alias: gen.probe(spec.model_id, spec.region) for alias, spec in entries}

  def discover_models(
    self, cfg: dict[str, Any] | None = None,
  ) -> list[tuple[str, "ModelSpec", ProbeResult, str | None]]:
    """Live model listing for dynamic providers (returns (alias, spec, probe, profile_name))."""
    return []

  def probe_default(self) -> tuple[str, str | None]:
    """(model_id, region) for `genimg auth --check`'s tiny live probe."""
    raise NotImplementedError

  def size_error(self, resolution: str | None, aspect: str | None, model_id: str = "") -> str:
    """Explain a (resolution, aspect) pair outside `model_id`'s explicit size table."""
    supported = ", ".join(f"{r}+{a}" for r, a in sorted(self.capabilities(model_id).sizes))
    return f"{self.label}: unsupported ({resolution or '-'}, {aspect or '-'}) size combo. Supported: {supported}."

  # ── auth helpers ──
  @property
  def modes(self) -> dict[str, type[AuthProfile]]:
    return {cls.mode: cls for cls in self.auth_modes}

  def __repr__(self) -> str:
    return f"<Provider {self.name}>"


# ── registry ──

_PROVIDERS: dict[str, Provider] = {}


def register(provider: Provider) -> Provider:
  _PROVIDERS[provider.name] = provider
  return provider


def get(name: str) -> Provider:
  try:
    return _PROVIDERS[name]
  except KeyError:
    raise ValueError(f"unknown provider {name!r}; registered: {', '.join(sorted(_PROVIDERS))}") from None


def all_providers() -> list[Provider]:
  return sorted(_PROVIDERS.values(), key=lambda p: (p.order, p.name))


def names() -> list[str]:
  return [p.name for p in all_providers()]


def usd_for_usage(usage: Usage, per_million: dict[str, float]) -> float | None:
  """Sum `usage` at USD-per-million-token rates keyed like Usage's fields. None when any
  kind with tokens has no rate, so a partial price never reads as the bill."""
  total = 0.0
  for kind in Usage.TOKEN_KINDS:
    tokens = getattr(usage, kind)
    if not tokens:
      continue
    rate = per_million.get(kind)
    if rate is None:
      return None
    total += tokens * rate / 1_000_000
  return total
