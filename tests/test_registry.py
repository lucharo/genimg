from __future__ import annotations

import unittest
from unittest.mock import patch

from genimg import registry


class RegistryResolveTests(unittest.TestCase):
  def test_resolve_alias_chain_to_spec(self) -> None:
    alias, spec = registry.resolve("gdm:nano-banana-2")  # → gdm:nb2
    self.assertEqual(alias, "gdm:nb2")
    self.assertEqual(spec.model_id, "gemini-3.1-flash-image")
    self.assertEqual(spec.provider, "google")

  def test_resolve_canonical_alias(self) -> None:
    alias, spec = registry.resolve("oai:gpt-image-2")
    self.assertEqual(alias, "oai:gpt-image-2")
    self.assertEqual(spec.provider, "openai")

  def test_resolve_short_alias(self) -> None:
    alias, _ = registry.resolve("oai:gi2")
    self.assertEqual(alias, "oai:gpt-image-2")

  def test_gpt_image_26_aliases_and_bare_ids(self) -> None:
    for short, model, rank in (
      ("oai:gi2.6", "gpt-image-2.6-sunburst", 10),
      ("oai:gi2.6-flare", "gpt-image-2.6-flare", 9),
    ):
      for name in (short, model, f"oai:{model}"):
        with self.subTest(name=name):
          self.assertEqual(
            registry.resolve(name),
            (f"oai:{model}", registry.ModelSpec("openai", model, quality_rank=rank)),
          )

  def test_resolve_bare_model_id(self) -> None:
    _, spec = registry.resolve("gpt-image-2")
    self.assertEqual(spec.model_id, "gpt-image-2")
    self.assertEqual(spec.provider, "openai")

  def test_unknown_raises(self) -> None:
    with self.assertRaises(ValueError):
      registry.resolve("nope:nothing")

  def test_pruned_mirrors_removed(self) -> None:
    for bad in ("google:nb2", "openai:gi2", "openai:gpt-image-2", "oai:gi1m"):
      with self.assertRaises(ValueError):
        registry.resolve(bad)

  def test_alias_cycle_detected(self) -> None:
    with patch.dict(registry._REGISTRY, {"x:a": "x:b", "x:b": "x:a"}, clear=False):
      with self.assertRaisesRegex(ValueError, "cycle"):
        registry.resolve("x:a")


class SignatureInferenceTests(unittest.TestCase):
  def test_unregistered_gemini_image_infers_google_global(self) -> None:
    alias, spec = registry.resolve("gemini-9.9-flash-image")  # not in registry
    self.assertEqual(alias, "gemini-9.9-flash-image")
    self.assertEqual(spec.provider, "google")
    self.assertEqual(spec.region, "global")
    self.assertEqual(spec.model_id, "gemini-9.9-flash-image")

  def test_current_gemini_aliases_use_serving_stable_ids(self) -> None:
    self.assertEqual(registry.resolve("gdm:nb2")[1].model_id, "gemini-3.1-flash-image")
    self.assertEqual(registry.resolve("gdm:nbp")[1].model_id, "gemini-3-pro-image")
    self.assertEqual(registry.resolve("gdm:nb3")[1].model_id, "gemini-nano-banana-3")
    self.assertEqual(registry.resolve("gdm:nano-banana-3")[0], "gdm:nb3")
    self.assertEqual(registry.resolve("gdm:nb2.1")[1].model_id, "gemini-nano-banana-2.1")
    self.assertEqual(registry.resolve("gemini-nano-banana-3")[0], "gdm:nb3")

  def test_unregistered_nano_banana_id_infers_google_global(self) -> None:
    # Nano Banana 3 dropped "image" from its id; later ones should still resolve by shape.
    alias, spec = registry.resolve("gemini-nano-banana-4")
    self.assertEqual(alias, "gemini-nano-banana-4")
    self.assertEqual((spec.provider, spec.region), ("google", "global"))

  def test_unregistered_gpt_image_infers_openai(self) -> None:
    _, spec = registry.resolve("gpt-image-9")
    self.assertEqual(spec.provider, "openai")
    self.assertIsNone(spec.region)

  def test_dalle_not_inferred(self) -> None:
    # dall-e is intentionally excluded: the OpenAI provider only speaks the gpt-image shape.
    with self.assertRaises(ValueError):
      registry.resolve("dall-e-3")

  def test_retired_imagen_ids_explain_the_supported_replacement(self) -> None:
    with self.assertRaisesRegex(ValueError, "Imagen 4 was retired.*gdm:nb2"):
      registry.resolve("imagen-4.0-generate-001")

  def test_retired_gemini_25_full_id_is_refused_not_inferred(self) -> None:
    # gemini-2.5-flash-image has the gemini-*-image shape that inference accepts.
    with self.assertRaisesRegex(ValueError, "gemini-2.5-flash-image retires.*gdm:nb2"):
      registry.resolve("gemini-2.5-flash-image")

  def test_registered_bare_id_keeps_curated_spec(self) -> None:
    # a registered id keeps its curated rank/region, not the inferred rank 0
    _, spec = registry.resolve("gpt-image-2")
    self.assertEqual(spec.quality_rank, 9)

  def test_non_image_and_garbage_still_unknown(self) -> None:
    for bad in ("gemini-2.5-flash", "google:nb2", "nope:nothing", "random", "gdm:typo"):
      with self.assertRaises(ValueError):
        registry.resolve(bad)


class RegistryHelperTests(unittest.TestCase):
  def test_all_canonical_only_specs(self) -> None:
    canon = registry.all_canonical()
    self.assertTrue(all(isinstance(s, registry.ModelSpec) for s in canon.values()))
    self.assertIn("gdm:nb2", canon)
    self.assertNotIn("gdm:nano-banana-2", canon)  # alias, not a canonical entry

  def test_aliases_for(self) -> None:
    self.assertIn("gdm:nano-banana-2", registry.aliases_for("gdm:nb2"))


if __name__ == "__main__":
  unittest.main()


class CapabilitiesFitTheRequestTests(unittest.TestCase):
  def test_every_advertised_size_and_thinking_level_builds_a_request(self) -> None:
    # The CLI validates against capabilities, then builds a GenerateRequest: a value one
    # accepts and the other rejects fails only after the dry run, at generation time.
    from pathlib import Path

    from genimg import providers
    from genimg.interfaces import GenerateRequest
    for alias, spec in registry.all_canonical().items():
      caps = providers.get(spec.provider).capabilities(spec.model_id)
      for res in caps.resolutions:
        GenerateRequest(prompt="p", output=Path("o.png"), model=spec.model_id, resolution=res)
      for level in caps.thinking_levels:
        GenerateRequest(prompt="p", output=Path("o.png"), model=spec.model_id, thinking_level=level)
