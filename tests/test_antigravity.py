from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image
from typer.testing import CliRunner

from genimg import cli, metadata, providers, setup
from genimg.auth import antigravity as auth
from genimg.generate import generate
from genimg.interfaces import GenerateRequest
from genimg.providers import agent_cli, antigravity

_KEYS = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS")
# What agy 1.5.25 reported on 25 December 2026.
_QUOTA = ("Image generation failed. Exact error: image generation quota exceeded, try again later: transport error "
          "(ResourceExhausted, HTTP 429): You have exhausted your capacity on this model. Your quota will reset "
          "after 2h50m1s.: RESOURCE_EXHAUSTED (code 429)")
_CAPACITY = "HTTP 503: No capacity available for model gemini-nano-banana-3 on the server"


_login_status = auth.login_status  # conftest.py replaces it for every test


@pytest.fixture(autouse=True)
def _real_sign_in_check(_antigravity_signed_out, monkeypatch):
  monkeypatch.setattr(auth, "login_status", _login_status)
  monkeypatch.setattr(auth, "_signed_in", False)


def _jpeg(colour: str) -> bytes:
  out = io.BytesIO()
  Image.new("RGB", (24, 16), colour).save(out, format="JPEG")
  return out.getvalue()


@pytest.fixture
def fake_agy(tmp_path, monkeypatch):
  """Real child process; only the external Antigravity CLI is replaced."""
  home = tmp_path / "home"
  home.mkdir()
  binary_dir = tmp_path / "bin"
  binary_dir.mkdir()
  executable = binary_dir / "agy"
  executable.write_text(f"#!{sys.executable}\n" + f"""
import base64,json,os,sys,time,uuid
from pathlib import Path
KEYS={_KEYS!r}
SAYS={{'quota':{_QUOTA!r},'capacity':{_CAPACITY!r},'refused':'I cannot help with that request',
      'capacity_quota':'Cannot make the fishing quota poster. '+{_CAPACITY!r},
      'empty':'Encountered error in tool execution: image failed to generate: no image generated in response',
      'missing':'Image saved to /unrelated/stale.jpg'}}
WHITE,BLACK=(base64.b64decode(x) for x in {[base64.b64encode(_jpeg(c)).decode() for c in ("white", "black")]!r})
""" + '''
assert not any(os.environ.get(k) for k in KEYS)
home=Path(os.environ['HOME'])
mode=os.environ.get('FAKE_AGY_MODE','ok')
if sys.argv[1:]==['usage']:
  with (home/'usage.log').open('a') as f:f.write('asked\\n')
  print('private account detail')
  sys.exit(1 if mode=='signedout' else 0)
prompt=json.loads(sys.stdin.read())['message']['content']
cwd=Path.cwd()
with (home/'calls.jsonl').open('a') as f:
  f.write(json.dumps({'args':sys.argv[1:],'prompt':prompt,'cwd':str(cwd),
                      'files':{p.name:base64.b64encode(p.read_bytes()).decode() for p in cwd.iterdir()}})+'\\n')
if mode=='timeout':time.sleep(30)
if mode=='silent':sys.exit(1)
conversation='../unrelated' if mode=='badid' else str(uuid.uuid4())
print(json.dumps({'event':'init','conversation_id':conversation,'init':{'tools':['generate_image']}}))
print(json.dumps({'event':'step_update','step_update':{'initial_prompt':prompt}}))
folder=home/'.gemini'/'antigravity-cli'/'brain'/conversation
if mode not in ('badid',):
  (folder/'scratch').mkdir(parents=True)
  (folder/'scratch'/'input.jpg').write_bytes(BLACK)  # not a result: only the top level holds those
  (folder/'notes.md').write_text('not an image')
if mode in ('ok','late_error','late_hang','redrawn','stale','corrupt'):
  p=folder/'kite_1766600000000.jpg'
  p.write_bytes(b'not an image' if mode=='corrupt' else BLACK if mode=='redrawn' else WHITE)
  if mode=='stale':os.utime(p,(1,1))
  if mode=='redrawn':
    os.utime(p,(time.time()-0.5,)*2)
    (folder/'kite_1766600009999.jpg').write_bytes(WHITE)
if mode=='late_hang':
  sys.stdout.flush()
  time.sleep(30)
print(json.dumps({'event':'result','result':{'conversation_id':conversation,
  'status':'ERROR' if mode=='late_error' else 'SUCCESS','response':SAYS.get(mode,'Done.')}}))
sys.exit(1 if mode=='late_error' else 0)
''')
  executable.chmod(0o755)
  monkeypatch.setenv("PATH", str(binary_dir))
  monkeypatch.setenv("HOME", str(home))
  for key in _KEYS:
    monkeypatch.setenv(key, "must-not-reach-child")
  monkeypatch.setattr(cli.config, "load", lambda: {"default_resolution": "4K", "default_quality": "max"})
  monkeypatch.setattr(metadata, "META_DIR", tmp_path / "meta")
  return home


def _calls(home: Path) -> list[dict]:
  log = home / "calls.jsonl"
  return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _request(out: Path, **kw) -> GenerateRequest:
  return GenerateRequest(prompt="a kite", model="antigravity:image", output=out, **kw)


def test_cli_generates_from_the_prompt_on_stdin(fake_agy, tmp_path):
  out = tmp_path / "nested" / "out.png"
  result = CliRunner().invoke(cli._app, ["a kite", "-m", "antigravity:image", "-a", "16:9", "-o", str(out)])

  assert result.exit_code == 0, result.output
  with Image.open(out) as im:
    assert (im.format, im.size) == ("PNG", (24, 16))
  [call] = _calls(fake_agy)
  assert call["args"] == ["--sandbox", "--mode", "accept-edits", "--disable-slash-commands",
                          "--input-format", "stream-json", "--output-format", "stream-json"]
  assert "do not retry" in call["prompt"]
  assert "Requested aspect ratio: 16:9." in call["prompt"]
  assert call["prompt"].endswith("\nImage request:\na kite")
  assert call["files"] == {}
  assert not Path(call["cwd"]).exists()  # owned scratch cleaned
  saved = json.loads(next((tmp_path / "meta").glob("*.json")).read_text())
  assert {k: saved[k] for k in ("provider", "model_id", "quality", "resolution", "cost_usd_estimated",
                                "billing", "model_selection", "aspect_ratio_mode")} == {
    "provider": "antigravity", "model_id": "antigravity:image", "quality": None, "resolution": None,
    "cost_usd_estimated": None, "billing": "subscription", "model_selection": "runtime", "aspect_ratio_mode": "prompt",
  }


def test_without_an_output_path_the_jpeg_keeps_its_bytes(fake_agy, tmp_path):
  result = generate(_request(tmp_path / "out.png", keep_model_format=True))

  assert result.paths == [tmp_path / "out.jpg"]
  assert result.paths[0].read_bytes() == _jpeg("white")


def test_images_are_copied_beside_the_agent_and_named_in_order(fake_agy, tmp_path):
  names = ("before.png", "after.png", "edit me.PNG", "style.jpg", "mood.jpg")
  before, after, edit, style, mood = paths = [tmp_path / name for name in names]
  for k, path in enumerate(paths):
    Image.new("RGB", (10 + k, 10)).save(path)

  generate(_request(tmp_path / "out.jpg", examples=[(before, after)], input=edit, refs=[style, mood]))

  [call] = _calls(fake_agy)
  copies = ["image_1.png", "image_2.png", "image_3.png", "image_4.jpg", "image_5.jpg"]
  assert {name: base64.b64decode(raw) for name, raw in call["files"].items()} == {
    name: path.read_bytes() for name, path in zip(copies, paths, strict=True)}
  told = call["prompt"].splitlines()[1:-2]
  assert told == [
    "Pass these images to the tool, in this order: " + json.dumps([f"{call['cwd']}/{name}" for name in copies]) + ".",
    "Images 1 and 2 are example 1 (input → output).",
    "Image 3 is the image to edit in the same way.",
    "Images from 4 on are references to guide the result.",
    "Pass the image request below to the tool word for word.",
  ]


def test_a_missing_reference_stops_before_a_run(fake_agy, tmp_path):
  with pytest.raises(RuntimeError, match="Reference image not found"):
    generate(_request(tmp_path / "out.jpg", refs=[tmp_path / "gone.png"]))
  assert _calls(fake_agy) == []


@pytest.mark.parametrize("mode,match", [
  ("quota", r"allowance is used up; it resets in 2h50m1s\."), ("capacity", "no capacity"),
  ("refused", "refused the image request"), ("empty", "sent back no image"), ("missing", "returned no image"), ("silent", "returned no image"),
  ("stale", "returned no image"), ("corrupt", "invalid image"), ("badid", "invalid conversation ID"),
  ("timeout", "timed out after 1s; no retry"),
])
def test_a_failed_run_keeps_the_existing_output(fake_agy, tmp_path, monkeypatch, mode, match):
  monkeypatch.setenv("FAKE_AGY_MODE", mode)
  if mode == "timeout":
    monkeypatch.setattr(antigravity, "TIMEOUT_SECONDS", 1)
  out = tmp_path / "keep.png"
  out.write_bytes(b"keep existing output")
  with pytest.raises(RuntimeError, match=match):
    generate(_request(out))
  assert out.read_bytes() == b"keep existing output"


def test_a_prompt_about_quotas_is_not_read_as_a_spent_allowance(fake_agy, tmp_path, monkeypatch):
  monkeypatch.setenv("FAKE_AGY_MODE", "missing")
  with pytest.raises(RuntimeError, match="returned no image"):
    generate(GenerateRequest(prompt="a poster about fishing quota", model="antigravity:image", output=tmp_path / "o.png"))


@pytest.mark.parametrize("mode", ["late_error", "late_hang", "redrawn"])
def test_a_finished_image_is_kept(fake_agy, tmp_path, monkeypatch, mode):
  """It has used allowance, so a later error or hang does not lose it; of two, the last counts."""
  monkeypatch.setenv("FAKE_AGY_MODE", mode)
  if mode == "late_hang":
    monkeypatch.setattr(antigravity, "TIMEOUT_SECONDS", 5)  # long enough for a slow process start
  result = generate(_request(tmp_path / "out.jpg"))
  assert result.paths[0].read_bytes() == _jpeg("white")


def test_variants_run_one_at_a_time_with_their_own_prompts(fake_agy, tmp_path):
  assert antigravity.AntigravityImageGen.max_parallel == 1
  result = generate(_request(tmp_path / "out.png", n=2, prompt_variants=["a kite", "a red kite"]))
  assert result.paths == [tmp_path / "out_1.png", tmp_path / "out_2.png"]
  assert [c["prompt"].split("Image request:\n")[1] for c in _calls(fake_agy)] == ["a kite", "a red kite"]


@pytest.mark.parametrize("mode,runs", [("quota", 1), ("capacity", 3), ("capacity_quota", 3)])
def test_a_spent_allowance_stops_the_remaining_variants(fake_agy, tmp_path, monkeypatch, mode, runs):
  monkeypatch.setenv("FAKE_AGY_MODE", mode)
  with pytest.raises(RuntimeError):
    generate(_request(tmp_path / "out.png", n=3))
  assert len(_calls(fake_agy)) == runs


@pytest.mark.parametrize("flag,value", [("-q", "max"), ("-r", "4K"), ("--mode", "batch"),
                                       ("--thinking", "high"), ("--region", "global"), ("--auth", "direct")])
def test_unsupported_flags_are_refused_before_a_run(fake_agy, flag, value):
  result = CliRunner().invoke(cli._app, ["a kite", "-m", "antigravity:image", flag, value])
  assert result.exit_code == 1, result.output
  assert _calls(fake_agy) == []


@pytest.mark.parametrize("control", [{"quality": "high"}, {"resolution": "2K"}, {"transparent": True}, {"mode": "batch"}])
def test_api_controls_are_refused_from_python_too(fake_agy, tmp_path, control):
  with pytest.raises(RuntimeError, match="antigravity:image does not support .* Antigravity selects the image model"):
    generate(_request(tmp_path / "out.png", **control))
  assert _calls(fake_agy) == []


def test_signed_out_fails_before_a_run_and_a_sign_in_is_asked_for_once(fake_agy, tmp_path, monkeypatch):
  monkeypatch.setenv("FAKE_AGY_MODE", "signedout")
  with pytest.raises(RuntimeError, match="Run `agy` and sign in with Google"):
    generate(_request(tmp_path / "out.png"))
  assert _calls(fake_agy) == []

  monkeypatch.setenv("FAKE_AGY_MODE", "ok")
  asked = len((fake_agy / "usage.log").read_text().splitlines())
  generate(_request(tmp_path / "out.png"))
  generate(_request(tmp_path / "again.png"))
  assert len((fake_agy / "usage.log").read_text().splitlines()) == asked + 1


@pytest.mark.parametrize("which,run,ok,hint", [
  ("agy", SimpleNamespace(returncode=0), True, ""),
  ("agy", SimpleNamespace(returncode=1), False, "Run `agy` and sign in with Google; antigravity:image uses that account's plan."),
  ("agy", subprocess.TimeoutExpired("agy", 15), False, "Could not check the Antigravity sign-in. Run `agy usage` and retry."),
  (None, AssertionError("nothing to run"), False, "Install the Antigravity CLI, then run `agy` and sign in with Google."),
])
def test_auth_info_reports_the_sign_in(which, run, ok, hint):
  with patch.object(auth.shutil, "which", return_value=which), patch.object(auth.subprocess, "run", side_effect=[run]):
    info = auth.AntigravitySubscription().info().as_dict()
  assert info == {"mode": "subscription" if ok else "unset", "source": "agy sign-in", "endpoint": "Antigravity CLI",
                  "credential": "Google sign-in" if ok else "-", "ok": ok, "hint": hint, "profile": None}


def test_auth_table_never_shows_what_agy_printed(fake_agy):
  result = CliRunner().invoke(cli._app, ["auth", "--json"])
  assert json.loads(result.stdout)["antigravity"]["ok"] is True
  assert "private account detail" not in result.output


@pytest.mark.parametrize("use", [True, False])
def test_setup_offers_antigravity(fake_agy, use):
  saved = {"profiles": {"antigravity": {"provider": "antigravity", "auth": "subscription"}}}
  cfg = {} if use else saved
  with patch.object(setup.questionary, "confirm") as confirm:
    confirm.return_value.ask.return_value = use
    assert setup._setup_provider(providers.get("antigravity"), cfg) is use
  assert cfg == ({"profiles": {"antigravity": {"provider": "antigravity", "auth": "subscription"}}} if use else {})


def test_json_events_skips_what_is_not_an_event():
  assert agent_cli.json_events('starting\n{"event":"init"}\n[1]\n\n{"event":') == [{"event": "init"}]
