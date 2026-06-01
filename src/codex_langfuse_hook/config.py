"""Config resolution — env vars first, with an optional `.env` loader.

Required:
  CX_TRACE_TO_LANGFUSE     "true" to enable
  CX_PROJECT_NAME          project slug tagged onto every trace
  CX_LANGFUSE_BASE_URL     Langfuse host
  CX_LANGFUSE_PUBLIC_KEY   Langfuse public key
  CX_LANGFUSE_SECRET_KEY   Langfuse secret key

Optional:
  CX_LANGFUSE_DEBUG        "true" for verbose logging
  CX_LANGFUSE_MAX_CHARS    truncation cap for prompt/response/tool bodies
                           (default 20000; original length + sha256 are
                           preserved in metadata)

All variables use the `CX_` prefix to keep this hook isolated from any
other Langfuse-using service that might share the engineer's environment.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

ENV_FILENAME = ".env"

TRACE_ENABLED_VAR = "CX_TRACE_TO_LANGFUSE"
PROJECT_NAME_VAR = "CX_PROJECT_NAME"
BASE_URL_VAR = "CX_LANGFUSE_BASE_URL"
PUBLIC_KEY_VAR = "CX_LANGFUSE_PUBLIC_KEY"
SECRET_KEY_VAR = "CX_LANGFUSE_SECRET_KEY"
DEBUG_VAR = "CX_LANGFUSE_DEBUG"
MAX_CHARS_VAR = "CX_LANGFUSE_MAX_CHARS"

DEFAULT_MAX_CHARS = 20_000


@dataclass(frozen=True)
class Config:
    project_root: Path
    env_path: Optional[Path]
    trace_enabled: bool
    project_name: str
    langfuse_base_url: str
    langfuse_public_key: str
    langfuse_secret_key: str
    debug: bool
    max_chars: int

    @property
    def is_complete(self) -> bool:
        return bool(
            self.trace_enabled
            and self.langfuse_base_url
            and self.langfuse_public_key
            and self.langfuse_secret_key
        )

    def missing_fields(self) -> list[str]:
        out: list[str] = []
        if not self.langfuse_base_url:
            out.append(BASE_URL_VAR)
        if not self.langfuse_public_key:
            out.append(PUBLIC_KEY_VAR)
        if not self.langfuse_secret_key:
            out.append(SECRET_KEY_VAR)
        return out


def find_env_file(start: Path) -> Optional[Path]:
    start = start.resolve()
    try:
        home = Path.home().resolve()
    except (RuntimeError, OSError):
        home = None
    for directory in [start, *start.parents]:
        candidate = directory / ENV_FILENAME
        if candidate.is_file():
            return candidate
        if (directory / ".git").exists():
            break
        if home is not None and directory == home:
            break
    return None


def parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        log.warning("Could not read %s: %s", path, exc)
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            out[key] = val
    return out


def _as_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def resolve(start: Optional[Path] = None) -> Config:
    start = (start or Path.cwd()).resolve()
    env_path = find_env_file(start)

    file_vars: dict[str, str] = {}
    project_root = start
    if env_path is not None:
        file_vars = parse_env_file(env_path)
        project_root = env_path.parent

    def pick(name: str) -> str:
        v = os.environ.get(name)
        if v:
            return v
        return file_vars.get(name, "")

    raw_max = pick(MAX_CHARS_VAR)
    try:
        max_chars = int(raw_max) if raw_max else DEFAULT_MAX_CHARS
    except ValueError:
        max_chars = DEFAULT_MAX_CHARS

    return Config(
        project_root=project_root,
        env_path=env_path,
        trace_enabled=_as_bool(pick(TRACE_ENABLED_VAR)),
        project_name=pick(PROJECT_NAME_VAR) or "unknown-project",
        langfuse_base_url=pick(BASE_URL_VAR),
        langfuse_public_key=pick(PUBLIC_KEY_VAR),
        langfuse_secret_key=pick(SECRET_KEY_VAR),
        debug=_as_bool(pick(DEBUG_VAR)),
        max_chars=max_chars,
    )
