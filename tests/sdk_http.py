"""The HTTP library the installed OpenAI SDK is built on: httpx2 from openai 3, httpx before it.

A test that hands the SDK a fake transport has to use the same one.
"""
import openai

if int(openai.__version__.split(".")[0]) >= 3:
  import httpx2 as httpx
else:
  import httpx

__all__ = ["httpx"]
