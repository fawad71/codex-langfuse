"""`codex-langfuse` CLI.

Commands:
  install   — register the Stop hook in ~/.codex/hooks.json
  uninstall — remove it
  init      — print the env-var block to drop into your .env / .env.example
  status    — diagnose: hook registered? env vars resolved? identity?
  test      — send a synthetic trace to verify Langfuse connectivity
  hook      — internal: the Stop-hook entry point Codex calls
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__, config as config_mod, hook as hook_mod

CODEX_HOOKS_FILE = Path.home() / ".codex" / "hooks.json"
HOOK_COMMAND = "codex-langfuse hook"
HOOK_TIMEOUT_SECONDS = 15


# ---------------------------------------------------------------------------
# install / uninstall
# ---------------------------------------------------------------------------
def _load_hooks() -> dict:
    if CODEX_HOOKS_FILE.exists():
        try:
            return json.loads(CODEX_HOOKS_FILE.read_text())
        except json.JSONDecodeError:
            print(
                f"warning: {CODEX_HOOKS_FILE} was malformed; rewriting.",
                file=sys.stderr,
            )
        except OSError as exc:
            print(
                f"warning: could not read {CODEX_HOOKS_FILE} ({exc}); using empty config.",
                file=sys.stderr,
            )
    return {}


def _save_hooks(hooks: dict) -> None:
    CODEX_HOOKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CODEX_HOOKS_FILE.with_suffix(CODEX_HOOKS_FILE.suffix + ".tmp")
    tmp.write_text(json.dumps(hooks, indent=2) + "\n")
    os.replace(tmp, CODEX_HOOKS_FILE)


def _is_our_entry(entry: dict) -> bool:
    return any(
        HOOK_COMMAND in (h.get("command") or "")
        for h in entry.get("hooks", [])
    )


def cmd_install(_args: argparse.Namespace) -> int:
    data = _load_hooks()
    data.setdefault("hooks", {}).setdefault("Stop", [])
    data["hooks"]["Stop"] = [
        e for e in data["hooks"]["Stop"] if not _is_our_entry(e)
    ]
    data["hooks"]["Stop"].append(
        {
            "matcher": "",
            "hooks": [
                {
                    "type": "command",
                    "command": HOOK_COMMAND,
                    "timeout": HOOK_TIMEOUT_SECONDS,
                }
            ],
        }
    )
    _save_hooks(data)
    print(f"✓ Registered Stop hook in {CODEX_HOOKS_FILE}")
    print("  Next: add the env vars to your project's .env (see `codex-langfuse init`).")
    print("  Note: Codex will ask you to trust the hook on first run — that's expected.")
    return 0


def cmd_uninstall(_args: argparse.Namespace) -> int:
    if not CODEX_HOOKS_FILE.exists():
        print(f"Nothing to do — {CODEX_HOOKS_FILE} doesn't exist.")
        return 0
    data = _load_hooks()
    stop = data.get("hooks", {}).get("Stop", [])
    before = len(stop)
    data.setdefault("hooks", {})["Stop"] = [e for e in stop if not _is_our_entry(e)]
    if len(data["hooks"]["Stop"]) == before:
        print("No codex-langfuse Stop hook registered — nothing to remove.")
        return 0
    _save_hooks(data)
    print(f"✓ Removed Stop hook from {CODEX_HOOKS_FILE}")
    return 0


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------
ENV_TEMPLATE = """\
# --- Codex → Langfuse tracing ---
# Required for codex-langfuse-hook. All names use the CX_ prefix
# so they can't collide with env vars of any other Langfuse-using
# service in your repo. Commit the non-secret lines to .env.example;
# keep the keys out of git unless your repo is private.

CX_TRACE_TO_LANGFUSE=true
CX_PROJECT_NAME=REPLACE_ME
CX_LANGFUSE_BASE_URL=https://langfuse.internal.example.com
CX_LANGFUSE_PUBLIC_KEY=
CX_LANGFUSE_SECRET_KEY=
"""


def cmd_init(_args: argparse.Namespace) -> int:
    print("Add these to your project's .env (and commit the non-secret lines to .env.example):\n")
    print(ENV_TEMPLATE)
    print(
        "The hook picks them up from the OS env or from a .env file walked up "
        "from your project root.\n"
        "If you use direnv / doppler / vault, set them however you normally do — "
        "OS env always wins."
    )
    return 0


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------
def _mask(value: str) -> str:
    if not value:
        return "(empty)"
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}…{value[-3:]}"


def cmd_status(args: argparse.Namespace) -> int:
    print(f"codex-langfuse-hook v{__version__}\n")

    print(f"Global hook ({CODEX_HOOKS_FILE}):")
    data = _load_hooks() if CODEX_HOOKS_FILE.exists() else {}
    stop = data.get("hooks", {}).get("Stop", [])
    registered = any(_is_our_entry(e) for e in stop)
    print(f"  registered: {'yes' if registered else 'NO — run `codex-langfuse install`'}")

    cfg = config_mod.resolve(Path.cwd())
    print("\nResolved config:")
    if cfg.env_path:
        print(f"  .env file:     {cfg.env_path}")
    else:
        print("  .env file:     (none found in cwd or parents — values must come from OS env)")
    print(f"  project_name:  {cfg.project_name}")
    print(f"  trace_enabled: {cfg.trace_enabled}")
    print(f"  base_url:      {cfg.langfuse_base_url or '(empty)'}")
    print(f"  public_key:    {_mask(cfg.langfuse_public_key)}")
    print(f"  secret_key:    {_mask(cfg.langfuse_secret_key)}")

    from . import identity

    user_id = identity.resolve_user_id(cfg.project_root)
    print(f"\nIdentity:\n  user_id: {user_id}")

    ready = registered and cfg.trace_enabled and cfg.is_complete
    print(f"\nReady to trace: {'YES' if ready else 'no'}")
    if not ready and cfg.trace_enabled and not cfg.is_complete:
        print(f"  Missing: {', '.join(cfg.missing_fields())}")
    if args.exit_zero:
        return 0
    return 0 if ready else 1


# ---------------------------------------------------------------------------
# test
# ---------------------------------------------------------------------------
def cmd_test(_args: argparse.Namespace) -> int:
    cfg = config_mod.resolve(Path.cwd())
    if not cfg.is_complete:
        print(
            f"Config incomplete: missing {cfg.missing_fields()}. "
            "Set them in your .env or shell env.",
            file=sys.stderr,
        )
        return 1

    from langfuse import Langfuse, propagate_attributes

    from . import identity

    client = Langfuse(
        public_key=cfg.langfuse_public_key,
        secret_key=cfg.langfuse_secret_key,
        host=cfg.langfuse_base_url,
    )
    user_id = identity.resolve_user_id(cfg.project_root)
    trace_name = f"codex-langfuse:test:{cfg.project_name}"

    try:
        with propagate_attributes(
            session_id="codex-langfuse-cli-test",
            user_id=user_id,
            trace_name=trace_name,
            tags=[f"project:{cfg.project_name}", "synthetic", "codex"],
        ):
            with client.start_as_current_observation(
                name=trace_name,
                input={"role": "user", "content": "ping"},
                metadata={"source": "codex-langfuse test"},
            ) as span:
                span.update(output={"role": "assistant", "content": "pong"})
        client.flush()
    finally:
        try:
            client.shutdown()
        except Exception:
            pass

    print("✓ Sent synthetic trace.")
    print(f"  Look for it at: {cfg.langfuse_base_url}")
    print(f"  Trace name:     {trace_name}")
    print(f"  user_id:        {user_id}")
    print(f"  session_id:     codex-langfuse-cli-test")
    return 0


# ---------------------------------------------------------------------------
# hook
# ---------------------------------------------------------------------------
def cmd_hook(_args: argparse.Namespace) -> int:
    return hook_mod.run()


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-langfuse",
        description="Codex → Langfuse tracer.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("install", help="Register the Stop hook in ~/.codex/hooks.json").set_defaults(func=cmd_install)
    sub.add_parser("uninstall", help="Remove the Stop hook").set_defaults(func=cmd_uninstall)
    sub.add_parser("init", help="Print the env-var block to drop into your .env").set_defaults(func=cmd_init)
    status_p = sub.add_parser("status", help="Diagnose installation + resolved config")
    status_p.add_argument(
        "--exit-zero",
        action="store_true",
        help="Always exit 0, even when not ready to trace.",
    )
    status_p.set_defaults(func=cmd_status)
    sub.add_parser("test", help="Send a synthetic trace to verify connectivity").set_defaults(func=cmd_test)
    sub.add_parser("hook", help="Internal: Stop-hook entry point").set_defaults(func=cmd_hook)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
