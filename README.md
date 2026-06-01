# codex-langfuse-hook

See what your team is doing in Codex.

This is a small tool that hooks into OpenAI Codex (CLI and desktop app) and sends every turn
to [Langfuse](https://langfuse.com/) — so you can see who used Codex,
on which project, how many tokens, and how much it cost.

You get:

- One trace per turn, grouped by session.
- Tagged with the project name and model.
- Attributed to the engineer's git email.
- Token counts (including prompt-cache hits) so Langfuse can show real cost.

---

## Before you start

**This works with Codex CLI and Codex desktop app.** Both share the same
`~/.codex/hooks.json` configuration, so installing once covers both.

**The costs are estimates.** Numbers are computed from token counts
using OpenAI's published API rates. Treat them as a way to get a feel
for usage by team, project, or person — not as a billing source of truth.

---

## Step 1 — Get a Langfuse instance

You need a Langfuse somewhere to send the data to. Three options:

- **Try it on your laptop** — run Langfuse locally with Docker Compose:
[langfuse.com/self-hosting/local](https://langfuse.com/self-hosting/local).
- **Self-host on a VM** — deploy on any VM or Kubernetes cluster:
[langfuse.com/self-hosting](https://langfuse.com/self-hosting).
- **Use the cloud** — sign up at [cloud.langfuse.com](https://cloud.langfuse.com/).

Once it's running, create a project inside Langfuse and copy the
**public key**, **secret key**, and **base URL**. You'll paste them in below.

---

## Step 2 — Install the hook

```bash
pipx install codex-langfuse-hook   # recommended
# or
pip install --user codex-langfuse-hook
```

Then plug it into Codex:

```bash
codex-langfuse install
```

This writes a `Stop` hook entry to `~/.codex/hooks.json`. Codex will ask you
to **trust** the hook the first time it fires — that's Codex's normal security
check for new hooks. Accept it once and you're done.

---

## Step 3 — Configure credentials

Run this to see what env vars you need:

```bash
codex-langfuse init
```

Drop the output into your project's `.env`:

```dotenv
CX_TRACE_TO_LANGFUSE=true
CX_PROJECT_NAME=my-project
CX_LANGFUSE_BASE_URL=https://your-langfuse-host
CX_LANGFUSE_PUBLIC_KEY=pk-lf-...
CX_LANGFUSE_SECRET_KEY=sk-lf-...
```

The hook walks up the directory tree from your project root looking for a `.env`
file, so any project-level `.env` works. OS environment always takes precedence
over `.env` values — set them however you normally manage secrets.

---

## Step 4 — Verify

```bash
codex-langfuse status   # is the hook registered? are the env vars set?
codex-langfuse test     # send a synthetic trace right now
```

Then open Codex, run a prompt, and look for it in your Langfuse dashboard.

---

## How it works

Codex fires a `Stop` event at the end of each turn. This hook:

1. Reads the JSON payload from stdin (`session_id`, `transcript_path`, `cwd`).
2. Resolves config from env vars or a `.env` file walked up from the project root.
3. Reads only the new bytes from the transcript (incremental — no double-counting).
4. Assembles messages into turns and emits one Langfuse trace per turn.
5. Exits 0 regardless of outcome — a hook failure never breaks your Codex session.

State is persisted to `~/.codex/state/codex_langfuse_state.json`. Logs go to
`~/.codex/state/codex_langfuse.log`.

---

## Langfuse trace structure

Each turn becomes one trace:

```
trace  "Codex - Turn N"
  └─ span       "Codex - Turn N"       (user prompt as input)
      ├─ generation  "Codex Response"  (model, token usage, assistant reply)
      └─ tool    "Tool: <name>"        (one per tool call, input + output)
```

---

## Uninstall

```bash
codex-langfuse uninstall
pipx uninstall codex-langfuse-hook
```

---

## Environment variables reference

| Variable | Required | Default | Description |
|---|---|---|---|
| `CX_TRACE_TO_LANGFUSE` | yes | — | Set to `true` to enable tracing |
| `CX_PROJECT_NAME` | yes | `unknown-project` | Slug tagged on every trace |
| `CX_LANGFUSE_BASE_URL` | yes | — | Langfuse host URL |
| `CX_LANGFUSE_PUBLIC_KEY` | yes | — | Langfuse public key |
| `CX_LANGFUSE_SECRET_KEY` | yes | — | Langfuse secret key |
| `CX_LANGFUSE_DEBUG` | no | `false` | Verbose logging |
| `CX_LANGFUSE_MAX_CHARS` | no | `20000` | Truncation cap for large payloads |
