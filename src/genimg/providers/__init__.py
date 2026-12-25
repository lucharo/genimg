"""Provider registry. Import order is display order; each module registers its provider."""
from .antigravity import AntigravityImageGen, AntigravityProvider
from .base import Capabilities, Provider, all_providers, get, names, register
from .codex import CodexImageGen, CodexProvider
from .google import GeminiImageGen, GoogleProvider
from .openai import OpenAIImageGen, OpenAIProvider
from .server import ServerImageGen, ServerProvider

register(GoogleProvider())
register(OpenAIProvider())
register(CodexProvider())
register(AntigravityProvider())
register(ServerProvider())

__all__ = [
  "Capabilities", "Provider", "all_providers", "get", "names", "register",
  "AntigravityImageGen", "CodexImageGen", "GeminiImageGen", "OpenAIImageGen", "ServerImageGen",
  "AntigravityProvider", "CodexProvider", "GoogleProvider", "OpenAIProvider", "ServerProvider",
]
