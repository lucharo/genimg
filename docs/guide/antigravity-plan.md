# Antigravity plan

- Images come out of your Google account's [Antigravity](https://antigravity.google/) plan, not an
  API bill.
- No API key: genimg runs the Antigravity CLI you are signed in to.

## Set up

Install the [Antigravity CLI](https://antigravity.google/docs/cli/overview), then:

```bash
agy              # sign in with Google once, then quit
genimg auth      # the antigravity row should show ✓ Google sign-in
```

`genimg setup` can also make Antigravity your default.

## Generate

```bash
genimg "a small red kite over a green hill, flat illustration" \
  --model antigravity:image \
  --aspect-ratio 4:3 \
  --output kite.jpg
genimg "make the kite blue" \
  --input kite.jpg \
  --model antigravity:image \
  --output blue-kite.jpg
```

Input and reference images, `--num`, `--diverse` and `--deltas` work as usual, and every output
lands in `genimg history`.

## What you don't control

- Antigravity picks the image model and size. On 25 December 2026 it used Nano Banana 3 and sent
  1152x864 JPEGs for `4:3`. `--aspect-ratio` only asks for a shape in the prompt.
- An edit can come back in another shape too: an 800x600 input came back as 1024x1024.
- For a pinned model and size, use the Gemini API (`--model gdm:nb3`).

genimg rejects `--quality`, `--resolution`, `--thinking` and `--mode batch` for Antigravity.

## Limits

- **The image allowance is small, and `agy usage` does not show it.** On a Google AI Pro plan it
  ran out after one or two images and came back within five hours (25 December 2026).
- When it runs out, genimg says when it resets and skips the rest of a `--num` run.
- Each image is its own Antigravity run, one at a time, with a five-minute timeout and no retry. The
  runs also use a little of the plan's ordinary Gemini allowance.
- Each run stays in Antigravity's own conversation list.

## Google's terms

[Google's terms for Antigravity](https://antigravity.google/terms) (read 25 December 2026) allow
"calling it as a tool or subagent from another harness" and "using the Antigravity CLI in headless
mode". They forbid using its sign-in tokens in other software, turning it into "a raw model proxy",
and sharing one plan between people. Breaking them can suspend your Antigravity access.

genimg keeps to that:

- It runs the unmodified `agy` command, as you would in a terminal.
- It never opens, copies or sends your sign-in token.
- It asks for one image at a time and does not work around a limit.

Your side: use it for your own images on your own account, and don't put it behind a service for
other people. This page is not legal advice, and the terms can change.
