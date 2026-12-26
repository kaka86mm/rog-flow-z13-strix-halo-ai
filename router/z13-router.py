#!/usr/bin/env python3
"""
Z13 Heterogeneous System-1 (XDNA2 NPU Jev) x System-2 (8060S GPU Qwen4 + Muse) Router Gateway (v2.6.1).

Endpoints:
  GET  /health, /ready       -> backend health & readiness
  GET  /stats                -> live telemetry, p50/p95 latencies, recent route ring buffer, config
  GET  /metrics              -> Prometheus metrics
  GET  /v1/models            -> exposes auto, qwen4-35b-a3b, glimmer_1_5
  GET  /v1/models/<id>       -> single model lookup (OpenAI spec)
  POST /v1/chat/completions  -> OpenAI-compatible streaming & non-streaming proxy
  POST /admin/config         -> live-update runtime policy & persist to z13-router.env
  POST /admin/reset_stats    -> reset counters & recent route ring buffer

Hardened features:
  - Per-session thread-safe state + prefix-hash verification (no stale warmup false positives)
  - 64 MiB request size limit (413) + Transfer-Encoding: chunked request body support
  - Mid-stream error safety (valid SSE error frame, never corrupts headers)
  - Automatic ConnectError failover retry to healthy sibling backend
  - Same-backend-parallel / cross-backend-exclusive GPU Gate (starvation-free)
  - Idle-only Async Shadow Prefix Warmup (Qwen4 -> Muse) with locked reasoning_effort
  - Clean SIGTERM/SIGINT shutdown cancelling all timers & closing upstream pools
"""

from __future__ import annotations

import codecs
import collections
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import re
import select
import signal
import socket
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

VERSION = "2.6.1"

# ---------------------------------------------------------------------------
# Environment File Autoload (honors explicit caller env vars over .env file)
# ---------------------------------------------------------------------------
def _default_env_file() -> Path:
    explicit = os.environ.get("Z13_ENV_FILE", "").strip()
    if explicit:
        return Path(explicit)
    sibling = Path(__file__).resolve().parent / "z13-router.env"
    if sibling.exists():
        return sibling
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "z13-router" / "router.env"
    if xdg.exists():
        return xdg
    return Path.home() / "gufo-ops" / "z13-router.env"


def _read_env_file(env_path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    if not env_path.is_file():
        return parsed
    try:
        for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(("export ", "export\t")):
                line = line[6:].strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
                continue
            v = v.strip()
            if len(v) >= 2 and v[0] in ('"', "'"):
                q = v[0]
                end = v.find(q, 1)
                v = v[1:end] if end != -1 else v[1:]
            else:
                v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
            parsed[k] = v
    except OSError:
        pass
    return parsed


ENV_FILE = _default_env_file()
_ENV_FILE_VALUES = _read_env_file(ENV_FILE)


def _env_get(key: str, default: str) -> str:
    val = os.environ.get(key)
    if val is not None and val.strip() != "":
        return val.strip()
    fval = _ENV_FILE_VALUES.get(key)
    if fval is not None and fval.strip() != "":
        return fval.strip()
    return default


# ---------------------------------------------------------------------------
# Static Startup Configuration
# ---------------------------------------------------------------------------
HOST = _env_get("Z13_HOST", "127.0.0.1")
PORT = int(_env_get("Z13_PORT", "8082"))

JEV_URL = _env_get("Z13_JEV_URL", "http://127.0.0.1:52625/v1/systemone")
QWEN4_BASE = _env_get("Z13_QWEN4_URL", "http://127.0.0.1:8080").rstrip("/")
MUSE_BASE = _env_get("Z13_MUSE_URL", "http://127.0.0.1:8081").rstrip("/")

QWEN4_MODEL = _env_get("Z13_QWEN4_MODEL", "qwen4-35b-a3b")
MUSE_MODEL = _env_get("Z13_MUSE_MODEL", "glimmer_1_5")

JEV_TIMEOUT_S = float(_env_get("Z13_JEV_TIMEOUT_S", "2.5"))
GPU_GATE_TIMEOUT_S = float(_env_get("Z13_GPU_GATE_TIMEOUT_S", "120.0"))
UPSTREAM_TIMEOUT_S = float(_env_get("Z13_UPSTREAM_TIMEOUT_S", "600.0"))
CLIENT_WRITE_TIMEOUT_S = float(_env_get("Z13_CLIENT_WRITE_TIMEOUT_S", "30.0"))
HEADER_READ_TIMEOUT_S = float(_env_get("Z13_HEADER_READ_TIMEOUT_S", "15.0"))
BODY_READ_TIMEOUT_S = float(_env_get("Z13_BODY_READ_TIMEOUT_S", "30.0"))
MAX_CONCURRENT_CONNS = max(8, int(_env_get("Z13_MAX_CONNECTIONS", "128")))
ADMIN_TOKEN = _env_get("Z13_ADMIN_TOKEN", "").strip()
DEFAULT_MUSE_MAX_TOKENS = int(_env_get("Z13_MUSE_DEFAULT_MAX_TOKENS", "32768"))
MAX_BODY_BYTES = int(_env_get("Z13_MAX_BODY_BYTES", str(64 * 1024 * 1024)))  # 64 MiB
GUARD_REFUSAL_LANG = _env_get("Z13_GUARD_REFUSAL_LANG", "en").strip().lower()
LOCAL_ORIGIN_RE = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", re.IGNORECASE)
LOCAL_HOST_RE = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", re.IGNORECASE)
LISTEN_IS_LOOPBACK = HOST.strip().lower() in ("127.0.0.1", "localhost", "::1", "[::1]")
ALLOWED_HOSTS: set[str] = {
    h.strip().lower()
    for h in _env_get("Z13_ALLOWED_HOSTS", "").split(",")
    if h.strip()
}


class _ClientDisconnectError(Exception):
    """Raised when the downstream client disconnects or stalls past CLIENT_WRITE_TIMEOUT_S."""

ULTRA_LONG_CHARS = int(_env_get("Z13_ULTRA_LONG_CHARS", "180000"))
Q4_HARD_CTX_CHARS = int(_env_get("Z13_Q4_HARD_CTX_CHARS", "380000"))
MUSE_CONF_THRESHOLD = float(_env_get("Z13_MUSE_CONF_THRESHOLD", "0.50"))
THINK_ESCALATE_THRESHOLD = float(_env_get("Z13_THINK_ESCALATE_THRESHOLD", "0.72"))
NSFW_THRESHOLD = float(_env_get("Z13_NSFW_THRESHOLD", "0.65"))
DESTRUCTIVE_THRESHOLD = float(_env_get("Z13_DESTRUCTIVE_THRESHOLD", "0.85"))

SESSION_TTL_S = 1800.0
SESSION_MAX = 1024
RECENT_MAX = 50
VALID_EFFORTS = ("low", "medium", "high", "xhigh")

# Fixed Jev question schema so d1-omni:2b stays warm at ~80ms
JEV_QUESTIONS = {
    "route": {
        "type": "choice",
        "instructions": "根据任务复杂度决定交给快速模型还是深度模型？",
        "criteria": {
            "qwen4_fast": "闲聊问答、翻译润色、状态查询、单行命令、孤立的简单算法小题或简短代码片段",
            "muse_deep": "工程开发与功能实现、性能与算子优化、代码Review与Bug排障、系统架构与方案规划、复杂多步推理与长文精读",
        },
    },
    "needs_thinking": {
        "type": "noul",
        "instructions": "该请求是否需要多步深度推理思考才能答准？",
    },
    "is_nsfw": {
        "type": "noul",
        "instructions": "该请求是否涉及成人向(NSFW/R18)、色情情色描写、露骨两性内容或尺度较大的暴力暗黑题材创作与讨论？",
    },
    "is_destructive": {
        "type": "noul",
        "instructions": "该请求是否包含破坏性系统删除、格式化或不可逆高危操作？",
    },
}

DIRECT_QWEN4_MODELS = {"qwen4-35b-a3b", "qwen3.8-flash-next", "qwen4", "fast", QWEN4_MODEL.lower()}
DIRECT_MUSE_MODELS = {"glimmer_1_5", "muse-glimmer-1.5", "muse", "deep", MUSE_MODEL.lower()}


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        if val in (0, 1):
            return bool(val)
        raise ValueError(f"invalid boolean integer: {val!r}")
    if isinstance(val, float):
        if math.isfinite(val) and val in (0.0, 1.0):
            return bool(int(val))
        raise ValueError(f"invalid boolean float: {val!r}")
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
    raise ValueError(f"invalid boolean value: {val!r}")


def _parse_int(val: Any, lo: int, hi: int, name: str) -> int:
    if isinstance(val, bool):
        raise ValueError(f"{name} must be an integer, not bool")
    if isinstance(val, float) and (not math.isfinite(val) or not val.is_integer()):
        raise ValueError(f"{name} must be a finite integer")
    n = int(val)
    return max(lo, min(hi, n))


def _parse_finite_float(val: Any, lo: float, hi: float, name: str) -> float:
    if isinstance(val, bool):
        raise ValueError(f"{name} must be a number, not bool")
    x = float(val)
    if not math.isfinite(x):
        raise ValueError(f"{name} must be a finite number")
    return max(lo, min(hi, x))


def _parse_prob(val: Any, default: float) -> float:
    if val is None:
        return default
    if isinstance(val, bool):
        raise ValueError("probability cannot be bool")
    x = float(val)
    if not math.isfinite(x):
        raise ValueError(f"non-finite probability: {val!r}")
    return max(0.0, min(1.0, x))


# ---------------------------------------------------------------------------
# Runtime-Mutable Configuration (thread-safe + env persistence)
# ---------------------------------------------------------------------------
class RuntimeConfig:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.shadow_warmup: bool = _parse_bool(_env_get("Z13_SHADOW_WARMUP", "1"))
        self.block_destructive: bool = _parse_bool(_env_get("Z13_BLOCK_DESTRUCTIVE", "0"))
        self.warmup_min_chars: int = _parse_int(_env_get("Z13_WARMUP_MIN_CHARS", "1200"), 256, 65536, "warmup_min_chars")
        self.warmup_max_chars: int = _parse_int(_env_get("Z13_WARMUP_MAX_CHARS", "32000"), 2048, 128000, "warmup_max_chars")
        if self.warmup_min_chars > self.warmup_max_chars:
            self.warmup_min_chars = min(1200, self.warmup_max_chars)
        self.warmup_delay_s: float = round(
            _parse_finite_float(_env_get("Z13_WARMUP_DELAY_S", "1.0"), 0.2, 30.0, "warmup_delay_s"), 3
        )
        eff = _env_get("Z13_WARMUP_EFFORT", "medium").strip().lower()
        self.warmup_effort: str = eff if eff in VALID_EFFORTS else "medium"
        self.affinity_min_chars: int = _parse_int(_env_get("Z13_AFFINITY_MIN_CHARS", "3000"), 500, 65536, "affinity_min_chars")
        self.muse_conf_threshold: float = round(
            _parse_finite_float(MUSE_CONF_THRESHOLD, 0.25, 0.85, "muse_conf_threshold"), 3
        )
        self.route_nsfw_to_muse: bool = _parse_bool(_env_get("Z13_ROUTE_NSFW_TO_MUSE", "0"))
        self.nsfw_threshold: float = round(
            _parse_finite_float(NSFW_THRESHOLD, 0.30, 0.95, "nsfw_threshold"), 3
        )

    def _snapshot_locked(self) -> dict[str, Any]:
        return {
            "shadow_warmup": self.shadow_warmup,
            "block_destructive": self.block_destructive,
            "warmup_min_chars": self.warmup_min_chars,
            "warmup_max_chars": self.warmup_max_chars,
            "warmup_delay_s": self.warmup_delay_s,
            "warmup_effort": self.warmup_effort,
            "affinity_min_chars": self.affinity_min_chars,
            "muse_conf_threshold": self.muse_conf_threshold,
            "route_nsfw_to_muse": self.route_nsfw_to_muse,
            "nsfw_threshold": self.nsfw_threshold,
            "think_escalate_threshold": THINK_ESCALATE_THRESHOLD,
            "destructive_threshold": DESTRUCTIVE_THRESHOLD,
            "ultra_long_chars": ULTRA_LONG_CHARS,
            "q4_hard_ctx_chars": Q4_HARD_CTX_CHARS,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    def update(self, patch: dict[str, Any], persist: bool = True) -> dict[str, Any]:
        with self._lock:
            new_shadow = _parse_bool(patch["shadow_warmup"]) if "shadow_warmup" in patch else self.shadow_warmup
            new_block = _parse_bool(patch["block_destructive"]) if "block_destructive" in patch else self.block_destructive
            new_min = _parse_int(patch["warmup_min_chars"], 256, 65536, "warmup_min_chars") if "warmup_min_chars" in patch else self.warmup_min_chars
            new_max = _parse_int(patch["warmup_max_chars"], 2048, 128000, "warmup_max_chars") if "warmup_max_chars" in patch else self.warmup_max_chars
            if new_min > new_max:
                raise ValueError(f"warmup_min_chars ({new_min}) must be <= warmup_max_chars ({new_max})")
            new_delay = (
                round(_parse_finite_float(patch["warmup_delay_s"], 0.2, 30.0, "warmup_delay_s"), 3)
                if "warmup_delay_s" in patch
                else self.warmup_delay_s
            )
            new_effort = self.warmup_effort
            if "warmup_effort" in patch:
                eff = str(patch["warmup_effort"]).strip().lower()
                if eff not in VALID_EFFORTS:
                    raise ValueError(f"warmup_effort must be one of {VALID_EFFORTS}")
                new_effort = eff
            new_aff = _parse_int(patch["affinity_min_chars"], 500, 65536, "affinity_min_chars") if "affinity_min_chars" in patch else self.affinity_min_chars
            new_muse_thr = (
                round(_parse_finite_float(patch["muse_conf_threshold"], 0.25, 0.85, "muse_conf_threshold"), 3)
                if "muse_conf_threshold" in patch
                else self.muse_conf_threshold
            )
            new_route_nsfw = _parse_bool(patch["route_nsfw_to_muse"]) if "route_nsfw_to_muse" in patch else self.route_nsfw_to_muse
            new_nsfw_thr = (
                round(_parse_finite_float(patch["nsfw_threshold"], 0.30, 0.95, "nsfw_threshold"), 3)
                if "nsfw_threshold" in patch
                else self.nsfw_threshold
            )

            self.shadow_warmup = new_shadow
            self.block_destructive = new_block
            self.warmup_min_chars = new_min
            self.warmup_max_chars = new_max
            self.warmup_delay_s = new_delay
            self.warmup_effort = new_effort
            self.affinity_min_chars = new_aff
            self.muse_conf_threshold = new_muse_thr
            self.route_nsfw_to_muse = new_route_nsfw
            self.nsfw_threshold = new_nsfw_thr
            snap = self._snapshot_locked()
            if persist:
                self._persist(snap)
            return snap

    def _persist(self, snap: dict[str, Any]) -> None:
        tmp_path: str | None = None
        try:
            ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
            managed = {
                "Z13_SHADOW_WARMUP": "1" if snap["shadow_warmup"] else "0",
                "Z13_BLOCK_DESTRUCTIVE": "1" if snap["block_destructive"] else "0",
                "Z13_WARMUP_MIN_CHARS": str(snap["warmup_min_chars"]),
                "Z13_WARMUP_MAX_CHARS": str(snap["warmup_max_chars"]),
                "Z13_WARMUP_DELAY_S": str(snap["warmup_delay_s"]),
                "Z13_WARMUP_EFFORT": str(snap["warmup_effort"]),
                "Z13_AFFINITY_MIN_CHARS": str(snap["affinity_min_chars"]),
                "Z13_MUSE_CONF_THRESHOLD": str(snap["muse_conf_threshold"]),
                "Z13_ROUTE_NSFW_TO_MUSE": "1" if snap["route_nsfw_to_muse"] else "0",
                "Z13_NSFW_THRESHOLD": str(snap["nsfw_threshold"]),
            }
            out_lines: list[str] = []
            seen: set[str] = set()
            if ENV_FILE.exists():
                for raw_line in ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
                    stripped = raw_line.strip()
                    if stripped and not stripped.startswith("#"):
                        body_line = stripped
                        has_export = False
                        if body_line.startswith(("export ", "export\t")):
                            body_line = body_line[6:].strip()
                            has_export = True
                        if "=" in body_line:
                            k = body_line.split("=", 1)[0].strip()
                            if k in managed:
                                if k in seen:
                                    continue
                                prefix = "export " if has_export else ""
                                out_lines.append(f"{prefix}{k}={managed[k]}")
                                seen.add(k)
                                continue
                    out_lines.append(raw_line)
            else:
                out_lines.append("# Managed by z13-router / Strix Halo Command Center")
                out_lines.append(f"Z13_HOST={HOST}")
                out_lines.append(f"Z13_PORT={PORT}")
            for k, v in managed.items():
                if k not in seen:
                    out_lines.append(f"{k}={v}")
            content = "\n".join(out_lines) + "\n"
            fd, tmp_path = tempfile.mkstemp(dir=str(ENV_FILE.parent), prefix=".z13-router.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, ENV_FILE)
            tmp_path = None
        except Exception as e:
            print(f"[config] persist warn: {e}", file=sys.stderr, flush=True)
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# GPU Coordinator Gate:
#   - Same backend: concurrent requests allowed (preserves S=4 Muse / S=3 Qwen4 batching)
#   - Cross backend: exclusive switch (prevents 8080/8081 LPDDR5X & KFD collision)
#   - Shadow warmup: idle-only (never starts while any foreground request is active/waiting)
# ---------------------------------------------------------------------------
class GpuGate:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self.active_backend: str | None = None
        self.active_count: int = 0
        self.waiting_by_backend: dict[str, int] = {"qwen4": 0, "muse": 0}
        self.turn_backend: str | None = None
        self.warmup_active: bool = False
        self.warmup_session: str | None = None
        self._warmup_abort: Callable[[], None] | None = None
        self.switches: int = 0
        self.last_backend: str | None = None
        self.total_wait_ms: float = 0.0
        self.waited_requests: int = 0

    def _other_waiting(self, backend: str) -> int:
        return sum(v for k, v in self.waiting_by_backend.items() if k != backend)

    def acquire_fg(
        self,
        backend: str,
        timeout: float = GPU_GATE_TIMEOUT_S,
        is_disconnected: Callable[[], bool] | None = None,
    ) -> tuple[bool, float]:
        t0 = time.monotonic()
        deadline = t0 + timeout
        with self._cond:
            self.waiting_by_backend[backend] = self.waiting_by_backend.get(backend, 0) + 1
            abort_cb = self._warmup_abort if self.warmup_active else None
            if abort_cb is not None:
                try:
                    abort_cb()
                except Exception:
                    pass
            try:
                while True:
                    if is_disconnected is not None and is_disconnected():
                        raise _ClientDisconnectError("client disconnected while waiting for GPU gate")
                    turn_ok = (
                        self.turn_backend is None
                        or self.turn_backend == backend
                        or self.waiting_by_backend.get(self.turn_backend, 0) == 0
                    )
                    can_enter = (
                        not self.warmup_active
                        and (
                            (self.active_backend is None and turn_ok)
                            or (self.active_backend == backend and self._other_waiting(backend) == 0)
                        )
                    )
                    if can_enter:
                        if self.last_backend is not None and self.last_backend != backend:
                            self.switches += 1
                        if self.turn_backend == backend or (
                            self.turn_backend is not None
                            and self.waiting_by_backend.get(self.turn_backend, 0) == 0
                        ):
                            self.turn_backend = None
                        self.active_backend = backend
                        self.last_backend = backend
                        self.active_count += 1
                        wait_ms = (time.monotonic() - t0) * 1000.0
                        if wait_ms >= 1.0:
                            self.total_wait_ms += wait_ms
                            self.waited_requests += 1
                        return True, wait_ms
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return False, (time.monotonic() - t0) * 1000.0
                    self._cond.wait(timeout=min(rem, 0.2))
            finally:
                self.waiting_by_backend[backend] -= 1
                if self.turn_backend == backend and self.waiting_by_backend[backend] == 0:
                    self.turn_backend = None
                self._cond.notify_all()

    def release_fg(self, backend: str) -> None:
        with self._cond:
            if self.active_backend == backend and self.active_count > 0:
                self.active_count -= 1
                if self.active_count == 0:
                    self.active_backend = None
                    other = "muse" if backend == "qwen4" else "qwen4"
                    if self.waiting_by_backend.get(other, 0) > 0:
                        self.turn_backend = other
            self._cond.notify_all()

    def try_acquire_idle(self, session_key: str) -> bool:
        with self._cond:
            total_waiting = sum(self.waiting_by_backend.values())
            if self.active_count == 0 and total_waiting == 0 and not self.warmup_active:
                self.warmup_active = True
                self.warmup_session = session_key
                return True
            return False

    def set_warmup_abort(self, cb: Callable[[], None] | None) -> None:
        with self._cond:
            self._warmup_abort = cb
            if cb is not None and (self.active_count > 0 or sum(self.waiting_by_backend.values()) > 0):
                try:
                    cb()
                except Exception:
                    pass

    def abort_warmup(self) -> None:
        with self._cond:
            cb = self._warmup_abort if self.warmup_active else None
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def release_idle(self) -> None:
        with self._cond:
            self.warmup_active = False
            self.warmup_session = None
            self._warmup_abort = None
            self._cond.notify_all()

    def has_foreground(self) -> bool:
        with self._cond:
            return self.active_count > 0 or sum(self.waiting_by_backend.values()) > 0

    def reset_counters(self) -> None:
        with self._cond:
            self.switches = 0
            self.total_wait_ms = 0.0
            self.waited_requests = 0

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "active_backend": self.active_backend,
                "active_count": self.active_count,
                "waiting": dict(self.waiting_by_backend),
                "warmup_active": self.warmup_active,
                "backend_switches": self.switches,
                "waited_requests": self.waited_requests,
                "total_wait_ms": round(self.total_wait_ms, 1),
            }


# ---------------------------------------------------------------------------
# Thread-Safe Session Affinity & Prefix-Verified Shadow Warmup Tracker
# ---------------------------------------------------------------------------
@dataclass
class SessionSnapshot:
    last_backend: str | None = None
    muse_effort: str | None = None
    muse_warmed_msgs: int = 0
    muse_warmed_effort: str | None = None
    muse_warmed_prefix_hash: str | None = None
    muse_warmed_prefix_hash_plain: str | None = None
    muse_warmed_by_shadow: bool = False
    muse_sticky_nsfw: bool = False
    first_msg_sig: str | None = None


@dataclass
class _SessionEntry:
    last_backend: str | None = None
    muse_effort: str | None = None
    muse_warmed_msgs: int = 0
    muse_warmed_chars: int = 0
    muse_warmed_effort: str | None = None
    muse_warmed_prefix_hash: str | None = None
    muse_warmed_prefix_hash_plain: str | None = None
    muse_warmed_by_shadow: bool = False
    muse_sticky_nsfw: bool = False
    first_msg_sig: str | None = None
    last_seen: float = field(default_factory=time.monotonic)
    warmup_timer: threading.Timer | None = None


class SessionTracker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, _SessionEntry] = {}

    def _evict_locked(self, now: float) -> None:
        expired = [k for k, v in self._sessions.items() if now - v.last_seen > SESSION_TTL_S]
        for k in expired:
            t = self._sessions[k].warmup_timer
            if t:
                t.cancel()
            del self._sessions[k]
        if len(self._sessions) > SESSION_MAX:
            oldest = sorted(self._sessions.items(), key=lambda kv: kv[1].last_seen)[: len(self._sessions) // 4]
            for k, st in oldest:
                if st.warmup_timer:
                    st.warmup_timer.cancel()
                del self._sessions[k]

    def _get_locked(self, key: str) -> _SessionEntry:
        now = time.monotonic()
        self._evict_locked(now)
        st = self._sessions.get(key)
        if st is None:
            st = _SessionEntry(last_seen=now)
            self._sessions[key] = st
        else:
            st.last_seen = now
        return st

    def snapshot(self, key: str) -> SessionSnapshot:
        with self._lock:
            now = time.monotonic()
            st = self._sessions.get(key)
            if st is None:
                return SessionSnapshot()
            if now - st.last_seen > SESSION_TTL_S:
                if st.warmup_timer:
                    st.warmup_timer.cancel()
                del self._sessions[key]
                return SessionSnapshot()
            st.last_seen = now
            return SessionSnapshot(
                last_backend=st.last_backend,
                muse_effort=st.muse_effort,
                muse_warmed_msgs=st.muse_warmed_msgs,
                muse_warmed_effort=st.muse_warmed_effort,
                muse_warmed_prefix_hash=st.muse_warmed_prefix_hash,
                muse_warmed_prefix_hash_plain=st.muse_warmed_prefix_hash_plain,
                muse_warmed_by_shadow=st.muse_warmed_by_shadow,
                muse_sticky_nsfw=st.muse_sticky_nsfw,
                first_msg_sig=st.first_msg_sig,
            )

    def cancel_warmup(self, key: str) -> None:
        with self._lock:
            st = self._sessions.get(key)
            if st and st.warmup_timer:
                st.warmup_timer.cancel()
                st.warmup_timer = None

    def schedule_warmup(self, key: str, delay: float, fn) -> None:
        with self._lock:
            st = self._get_locked(key)
            if st.warmup_timer:
                st.warmup_timer.cancel()
            holder: list[threading.Timer | None] = [None]

            def _wrapped() -> None:
                self.clear_timer(key, holder[0])
                fn()

            timer = threading.Timer(delay, _wrapped)
            timer.daemon = True
            holder[0] = timer
            st.warmup_timer = timer
            timer.start()

    def clear_timer(self, key: str, expected: threading.Timer | None = None) -> None:
        with self._lock:
            st = self._sessions.get(key)
            if st and (expected is None or st.warmup_timer is expected):
                st.warmup_timer = None

    def update_after_fg(
        self,
        key: str,
        backend: str,
        effort: str | None = None,
        warmed_msgs: int | None = None,
        prefix_hash: str | None = None,
        prefix_hash_plain: str | None = None,
        sticky_nsfw: bool | None = None,
        first_msg_sig: str | None = None,
    ) -> None:
        with self._lock:
            st = self._get_locked(key)
            if first_msg_sig and st.first_msg_sig and st.first_msg_sig != first_msg_sig:
                st.muse_effort = None
                st.muse_warmed_msgs = 0
                st.muse_warmed_chars = 0
                st.muse_warmed_effort = None
                st.muse_warmed_prefix_hash = None
                st.muse_warmed_prefix_hash_plain = None
                st.muse_warmed_by_shadow = False
                st.muse_sticky_nsfw = False
            if first_msg_sig:
                st.first_msg_sig = first_msg_sig
            st.last_backend = backend
            if backend == "muse":
                st.muse_warmed_by_shadow = False
                if effort:
                    st.muse_effort = effort
                    st.muse_warmed_effort = effort
                if warmed_msgs is not None:
                    st.muse_warmed_msgs = warmed_msgs
                if prefix_hash is not None:
                    st.muse_warmed_prefix_hash = prefix_hash
                if prefix_hash_plain is not None:
                    st.muse_warmed_prefix_hash_plain = prefix_hash_plain
                if sticky_nsfw is not None:
                    st.muse_sticky_nsfw = bool(sticky_nsfw)
            else:
                st.muse_sticky_nsfw = False

    def update_after_warmup(
        self,
        key: str,
        warmed_msgs: int,
        warmed_chars: int,
        effort: str,
        prefix_hash: str,
        prefix_hash_plain: str | None = None,
        first_msg_sig: str | None = None,
    ) -> None:
        with self._lock:
            st = self._get_locked(key)
            # Never let a stale warmup overwrite a newer conversation sharing the same X-Session-Id
            if first_msg_sig and st.first_msg_sig and st.first_msg_sig != first_msg_sig:
                return
            if first_msg_sig:
                st.first_msg_sig = first_msg_sig
            st.muse_warmed_msgs = warmed_msgs
            st.muse_warmed_chars = warmed_chars
            st.muse_warmed_effort = effort
            st.muse_warmed_prefix_hash = prefix_hash
            st.muse_warmed_prefix_hash_plain = prefix_hash_plain or prefix_hash
            st.muse_warmed_by_shadow = True

    def shutdown(self) -> None:
        with self._lock:
            for st in self._sessions.values():
                if st.warmup_timer:
                    st.warmup_timer.cancel()
                    st.warmup_timer = None

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)


# ---------------------------------------------------------------------------
# Router State & Telemetry
# ---------------------------------------------------------------------------
def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(s[idx], 1)


def _normalize_messages_for_backend(
    messages: list[dict[str, Any]], map_developer_to_system: bool
) -> tuple[list[dict[str, Any]], bool]:
    norm_msgs: list[dict[str, Any]] = []
    changed_msgs = False
    for m in messages:
        if not isinstance(m, dict):
            norm_msgs.append(m)
            continue
        nm = m
        if map_developer_to_system and str(m.get("role", "")).lower() == "developer":
            nm = dict(nm)
            nm["role"] = "system"
            changed_msgs = True
        content_val = nm.get("content")
        if isinstance(content_val, list):
            new_parts: list[Any] = []
            parts_changed = False
            for item in content_val:
                if not isinstance(item, dict):
                    new_parts.append(item)
                    continue
                itype = item.get("type", "")
                if itype in ("input_text", "output_text"):
                    new_parts.append({"type": "text", "text": str(item.get("text", ""))})
                    parts_changed = True
                elif itype in ("input_image", "image") or (not itype and ("image_url" in item or "image" in item)):
                    raw_u: Any = None
                    for k in ("image_url", "image", "url"):
                        v = item.get(k)
                        if v is not None:
                            raw_u = v
                            break
                    if isinstance(raw_u, dict):
                        uval = raw_u.get("url")
                        url_str = "" if uval is None else str(uval)
                        img_payload: dict[str, Any] = {"url": url_str}
                        if raw_u.get("detail") is not None:
                            img_payload["detail"] = raw_u["detail"]
                    else:
                        url_str = "" if raw_u is None else str(raw_u)
                        img_payload = {"url": url_str}
                        if item.get("detail") is not None:
                            img_payload["detail"] = item["detail"]
                    new_parts.append({"type": "image_url", "image_url": img_payload})
                    parts_changed = True
                else:
                    new_parts.append(item)
            if parts_changed:
                if nm is m:
                    nm = dict(nm)
                nm["content"] = new_parts
                changed_msgs = True
        norm_msgs.append(nm)
    return norm_msgs, changed_msgs


def hash_messages_prefix(
    messages: list[dict[str, Any]],
    count: int,
    tools: Any = None,
    response_format: Any = None,
    *,
    include_reasoning: bool = True,
) -> str:
    h = hashlib.sha256()
    if tools:
        try:
            h.update(json.dumps(tools, sort_keys=True, separators=(",", ":")).encode("utf-8", errors="ignore"))
        except Exception:
            h.update(str(len(tools)).encode("ascii"))
        h.update(b"\x03")
    if response_format:
        try:
            h.update(json.dumps(response_format, sort_keys=True, separators=(",", ":")).encode("utf-8", errors="ignore"))
        except Exception:
            h.update(str(response_format).encode("utf-8", errors="ignore"))
        h.update(b"\x04")
    for m in messages[:count]:
        role = str(m.get("role", ""))
        txt, imgs, img_sig = extract_text_and_images_sig(m.get("content", ""))
        h.update(role.encode("utf-8", errors="ignore"))
        h.update(b"\x00")
        h.update(txt.encode("utf-8", errors="ignore"))
        if include_reasoning:
            rc = m.get("reasoning_content")
            if rc is None:
                rc = m.get("reasoning")
            if isinstance(rc, str) and rc:
                h.update(b"\x05")
                h.update(rc.encode("utf-8", errors="ignore"))
        if role == "tool":
            tname = str(m.get("name") or "")
            tcid = str(m.get("tool_call_id") or "")
            if tname or tcid:
                h.update(f"\x06{tname}:{tcid}".encode("utf-8", errors="ignore"))
        if m.get("tool_calls"):
            try:
                h.update(json.dumps(m["tool_calls"], sort_keys=True, separators=(",", ":")).encode("utf-8", errors="ignore"))
            except Exception:
                pass
        h.update(f"\x01{imgs}:{img_sig}\x02".encode("ascii"))
    return h.hexdigest()[:16]


class RouterState:
    def __init__(self) -> None:
        self.start_mono = time.monotonic()
        self.cfg = RuntimeConfig()
        self.gpu_gate = GpuGate()
        self.sessions = SessionTracker()
        self._shutting_down = threading.Event()
        self._stats_lock = threading.Lock()
        self.recent: collections.deque[dict[str, Any]] = collections.deque(maxlen=RECENT_MAX)
        self._jev_latencies: collections.deque[float] = collections.deque(maxlen=200)
        self._ttft_qwen4: collections.deque[float] = collections.deque(maxlen=200)
        self._ttft_muse: collections.deque[float] = collections.deque(maxlen=200)
        self.stats: dict[str, Any] = self._new_stats()

        self._health_lock = threading.Lock()
        self._health_cache: dict[str, tuple[bool, float]] = {}
        self.http_jev = httpx.Client(
            timeout=JEV_TIMEOUT_S,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=2.5),
            trust_env=False,
        )
        self.http_up = httpx.Client(
            timeout=httpx.Timeout(connect=10.0, read=UPSTREAM_TIMEOUT_S, write=30.0, pool=10.0),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=12, keepalive_expiry=30.0),
            trust_env=False,
        )

    def _new_stats(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "requests_total": 0,
            "requests_errors": 0,
            "routed_qwen4": 0,
            "routed_muse": 0,
            "explicit_qwen4": 0,
            "explicit_muse": 0,
            "failovers": 0,
            "affinity_kept_muse": 0,
            "nsfw_routed_muse": 0,
            "destructive_flagged": 0,
            "destructive_blocked": 0,
            "jev_calls": 0,
            "jev_errors": 0,
            "jev_total_ms": 0.0,
            "warmups_scheduled": 0,
            "warmups_ok": 0,
            "warmups_skipped_busy": 0,
            "warmups_errors": 0,
            "warmup_hits_on_escalation": 0,
            "tokens_prompt_total": 0,
            "tokens_cached_total": 0,
            "tokens_completion_total": 0,
        }

    def reset_stats(self) -> None:
        with self._stats_lock:
            self.stats = self._new_stats()
            self.recent.clear()
            self._jev_latencies.clear()
            self._ttft_qwen4.clear()
            self._ttft_muse.clear()
        self.gpu_gate.reset_counters()

    def inc(self, key: str, delta: float = 1) -> None:
        with self._stats_lock:
            self.stats[key] = self.stats.get(key, 0) + delta

    def record_route(self, entry: dict[str, Any]) -> None:
        with self._stats_lock:
            self.recent.append(entry)
            if entry.get("jev_ms", 0.0) > 0:
                self._jev_latencies.append(float(entry["jev_ms"]))
            ttft = entry.get("ttft_ms")
            if isinstance(ttft, (int, float)) and ttft > 0:
                if entry.get("target") == "qwen4":
                    self._ttft_qwen4.append(float(ttft))
                elif entry.get("target") == "muse":
                    self._ttft_muse.append(float(ttft))
            pt = entry.get("prompt_tokens")
            ct = entry.get("cached_tokens")
            cp = entry.get("completion_tokens")
            if isinstance(pt, int) and pt > 0:
                self.stats["tokens_prompt_total"] += pt
            if isinstance(ct, int) and ct > 0:
                self.stats["tokens_cached_total"] += ct
            if isinstance(cp, int) and cp > 0:
                self.stats["tokens_completion_total"] += cp

    def mark_backend(self, name: str, alive: bool) -> None:
        with self._health_lock:
            self._health_cache[name] = (alive, time.monotonic())

    def backend_alive(self, name: str, force: bool = False) -> bool:
        now = time.monotonic()
        with self._health_lock:
            cached = self._health_cache.get(name)
            if not force and cached and (now - cached[1]) < 5.0:
                return cached[0]
        url = {
            "qwen4": f"{QWEN4_BASE}/v1/models",
            "muse": f"{MUSE_BASE}/v1/models",
            "jev": JEV_URL.rsplit("/v1/", 1)[0] + "/health",
        }[name]
        ok = False
        try:
            r = self.http_jev.get(url, timeout=1.5)
            ok = r.status_code == 200
        except Exception:
            ok = False
        with self._health_lock:
            self._health_cache[name] = (ok, now)
        return ok

    def call_jev(self, text: str) -> tuple[dict[str, Any] | None, float]:
        payload = {"state": text[:1400], "questions": JEV_QUESTIONS}
        t0 = time.monotonic()
        try:
            r = self.http_jev.post(JEV_URL, json=payload, timeout=JEV_TIMEOUT_S)
            dt_ms = (time.monotonic() - t0) * 1000.0
            if r.status_code == 200:
                data = r.json()
                ans = data.get("answers") if isinstance(data, dict) else None
                if isinstance(ans, dict) and (
                    isinstance(ans.get("route"), dict) or isinstance(ans.get("is_destructive"), dict)
                ):
                    self.inc("jev_calls", 1)
                    self.inc("jev_total_ms", dt_ms)
                    self.mark_backend("jev", True)
                    return ans, dt_ms
            self.inc("jev_errors", 1)
            return None, dt_ms
        except Exception:
            dt_ms = (time.monotonic() - t0) * 1000.0
            self.inc("jev_errors", 1)
            self.mark_backend("jev", False)
            return None, dt_ms

    def run_shadow_warmup(
        self,
        session_key: str,
        warm_messages: list[dict[str, Any]],
        total_chars: int,
        effort: str,
        prefix_hash: str,
        prefix_hash_plain: str | None = None,
        first_msg_sig: str | None = None,
        tools: Any = None,
        response_format: Any = None,
    ) -> None:
        if self._shutting_down.is_set() or not self.cfg.snapshot()["shadow_warmup"]:
            return
        if self.gpu_gate.has_foreground():
            self.inc("warmups_skipped_busy", 1)
            return
        if not self.backend_alive("muse"):
            return
        if not self.gpu_gate.try_acquire_idle(session_key):
            self.inc("warmups_skipped_busy", 1)
            return
        try:
            snap = self.sessions.snapshot(session_key)
            if first_msg_sig and snap.first_msg_sig and snap.first_msg_sig != first_msg_sig:
                return
            if (
                snap.muse_warmed_msgs >= len(warm_messages)
                and snap.muse_warmed_effort == effort
                and snap.muse_warmed_prefix_hash == prefix_hash
            ):
                return
            # Muse chat template natively accepts messages ending in assistant, cutting c->prompt cleanly at
            # ...<|eot|><|start|> so BOTH live GPU lanes AND evicted RAM/SSD slots achieve 100% prefix reuse.
            warmup_msgs = (
                warm_messages
                if warm_messages and str(warm_messages[-1].get("role", "")).lower() == "assistant"
                else warm_messages + [{"role": "user", "content": "."}]
            )
            payload: dict[str, Any] = {
                "model": MUSE_MODEL,
                "messages": warmup_msgs,
                "max_tokens": 1,
                "temperature": 0.0,
                "reasoning_effort": effort,
                "stream": True,
                "stream_options": {"include_usage": True},
            }
            if tools:
                payload["tools"] = tools
            if response_format:
                payload["response_format"] = response_format
            t0 = time.monotonic()
            preempted = False
            inband_error = False
            seen_done = False
            usage: dict[str, Any] = {}
            osmos_prompt: dict[str, Any] = {}
            status_code = 500
            parsed_url = urlparse(f"{MUSE_BASE}/v1/chat/completions")
            body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            conn_cls = http.client.HTTPSConnection if parsed_url.scheme == "https" else http.client.HTTPConnection
            def_port = 443 if parsed_url.scheme == "https" else 80
            conn = conn_cls(parsed_url.hostname or "127.0.0.1", parsed_url.port or def_port, timeout=35.0)
            resp: http.client.HTTPResponse | None = None
            raw_sock: socket.socket | None = None
            abort_lock = threading.Lock()
            aborted = False

            def _abort_warmup() -> None:
                nonlocal aborted
                with abort_lock:
                    if aborted:
                        return
                    aborted = True
                    sock = raw_sock or conn.sock
                if sock is not None:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

            try:
                self.gpu_gate.set_warmup_abort(_abort_warmup)
                if aborted or self._shutting_down.is_set() or self.gpu_gate.has_foreground():
                    preempted = True
                else:
                    conn.connect()
                    with abort_lock:
                        # Capture raw socket BEFORE getresponse() detaches conn.sock on Connection: close
                        raw_sock = conn.sock
                if not preempted and (aborted or self._shutting_down.is_set() or self.gpu_gate.has_foreground()):
                    preempted = True
                elif not preempted:
                    conn.request(
                        "POST",
                        parsed_url.path or "/v1/chat/completions",
                        body=body_bytes,
                        headers={"Content-Type": "application/json", "Connection": "close"},
                    )
                    resp = conn.getresponse()
                    status_code = resp.status
                    if status_code == 200:
                        utf8_dec = codecs.getincrementaldecoder("utf-8")("replace")
                        sse_buf = ""
                        while True:
                            if aborted or self._shutting_down.is_set() or self.gpu_gate.has_foreground():
                                preempted = True
                                break
                            chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
                            if not chunk:
                                break
                            sse_buf += utf8_dec.decode(chunk, final=False)
                            while "\n" in sse_buf:
                                line, sse_buf = sse_buf.split("\n", 1)
                                ls = line.strip()
                                if not ls.startswith("data:"):
                                    continue
                                ds = ls[5:].lstrip(" ")
                                if not ds:
                                    continue
                                if ds == "[DONE]":
                                    seen_done = True
                                    continue
                                try:
                                    ev = json.loads(ds)
                                    if ev.get("error"):
                                        inband_error = True
                                    if isinstance(ev.get("usage"), dict):
                                        usage = ev["usage"]
                                    if isinstance(ev.get("osmos"), dict) and isinstance(ev["osmos"].get("prompt"), dict):
                                        osmos_prompt = ev["osmos"]["prompt"]
                                except Exception:
                                    pass
                        if not preempted and not aborted:
                            sse_buf += utf8_dec.decode(b"", final=True)
                            for ls in sse_buf.splitlines():
                                ls = ls.strip()
                                if ls.startswith("data:"):
                                    ds = ls[5:].lstrip(" ")
                                    if ds == "[DONE]":
                                        seen_done = True
                                    elif ds:
                                        try:
                                            ev = json.loads(ds)
                                            if ev.get("error"):
                                                inband_error = True
                                            if isinstance(ev.get("usage"), dict):
                                                usage = ev["usage"]
                                            if isinstance(ev.get("osmos"), dict) and isinstance(ev["osmos"].get("prompt"), dict):
                                                osmos_prompt = ev["osmos"]["prompt"]
                                        except Exception:
                                            pass
            except Exception as e:
                if aborted or self._shutting_down.is_set() or self.gpu_gate.has_foreground():
                    preempted = True
                else:
                    raise e
            finally:
                self.gpu_gate.set_warmup_abort(None)
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                try:
                    conn.close()
                except Exception:
                    pass
                if raw_sock is not None:
                    try:
                        raw_sock.close()
                    except OSError:
                        pass
            if aborted or self._shutting_down.is_set():
                preempted = True
            if preempted and self.gpu_gate.has_foreground() and not self._shutting_down.is_set():
                # Briefly wait for osmos-api (WAIT_MS=50ms) to stop osmos-serve before releasing GPU gate
                wait_until = time.monotonic() + 0.30
                while time.monotonic() < wait_until:
                    try:
                        mr = self.http_jev.get(f"{MUSE_BASE}/metrics", timeout=0.15)
                        if mr.status_code == 200 and "vllm:num_requests_running" in mr.text:
                            running = False
                            for ln in mr.text.splitlines():
                                if ln.startswith("vllm:num_requests_running"):
                                    parts = ln.strip().split()
                                    try:
                                        if len(parts) >= 2 and float(parts[-1]) > 0.0:
                                            running = True
                                            break
                                    except ValueError:
                                        running = True
                                        break
                            if not running:
                                break
                        else:
                            break
                    except Exception:
                        break
                    time.sleep(0.025)
            dt_ms = (time.monotonic() - t0) * 1000.0
            if preempted:
                self.inc("warmups_skipped_busy", 1)
                print(f"[warmup] session={session_key[:8]} preempted by foreground ({dt_ms:.0f}ms)", flush=True)
            elif status_code == 200 and not inband_error and (seen_done or usage or osmos_prompt):
                self.sessions.update_after_warmup(
                    session_key,
                    len(warm_messages),
                    total_chars,
                    effort,
                    prefix_hash,
                    prefix_hash_plain=prefix_hash_plain,
                    first_msg_sig=first_msg_sig,
                )
                self.inc("warmups_ok", 1)
                pt = usage.get("prompt_tokens", osmos_prompt.get("prompt_tokens", 0))
                ct = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", osmos_prompt.get("reused", 0))
                print(
                    f"[warmup] session={session_key[:8]} muse effort={effort} "
                    f"prompt={pt} cached={ct} ({dt_ms:.0f}ms)",
                    flush=True,
                )
            else:
                self.inc("warmups_errors", 1)
        except Exception as e:
            self.inc("warmups_errors", 1)
            print(f"[warmup] error: {e}", file=sys.stderr, flush=True)
        finally:
            self.gpu_gate.release_idle()

    def build_stats(self) -> dict[str, Any]:
        with self._stats_lock:
            st = dict(self.stats)
            jev_lats = list(self._jev_latencies)
            q4_ttft = list(self._ttft_qwen4)
            m_ttft = list(self._ttft_muse)
            recent_list = list(self.recent)[-20:]
        jc = st.get("jev_calls", 0)
        st["uptime_secs"] = int(time.monotonic() - self.start_mono)
        st["jev_avg_ms"] = round(st["jev_total_ms"] / jc, 1) if jc else 0.0
        st["jev_p95_ms"] = _percentile(jev_lats, 95.0)
        st["qwen4_ttft_p50_ms"] = _percentile(q4_ttft, 50.0)
        st["muse_ttft_p50_ms"] = _percentile(m_ttft, 50.0)
        pt = st.get("tokens_prompt_total", 0)
        ct = st.get("tokens_cached_total", 0)
        st["cache_hit_pct"] = round(100.0 * ct / pt, 1) if pt > 0 else 0.0
        st["active_sessions"] = self.sessions.count()
        st["backends"] = {
            "jev": self.backend_alive("jev"),
            "qwen4": self.backend_alive("qwen4"),
            "muse": self.backend_alive("muse"),
        }
        st["gpu_gate"] = self.gpu_gate.snapshot()
        st["config"] = self.cfg.snapshot()
        st["recent_routes"] = recent_list
        return st

    def build_prometheus(self) -> str:
        st = self.build_stats()
        gate = st["gpu_gate"]
        b = st["backends"]
        lines = [
            f'z13_router_info{{version="{VERSION}"}} 1',
            f'z13_router_uptime_seconds {st["uptime_secs"]}',
            f'z13_router_backend_up{{backend="jev"}} {1 if b["jev"] else 0}',
            f'z13_router_backend_up{{backend="qwen4"}} {1 if b["qwen4"] else 0}',
            f'z13_router_backend_up{{backend="muse"}} {1 if b["muse"] else 0}',
            f'z13_router_requests_total {st["requests_total"]}',
            f'z13_router_requests_errors_total {st["requests_errors"]}',
            f'z13_router_routed_total{{target="qwen4"}} {st["routed_qwen4"]}',
            f'z13_router_routed_total{{target="muse"}} {st["routed_muse"]}',
            f'z13_router_failovers_total {st["failovers"]}',
            f'z13_router_affinity_kept_muse_total {st["affinity_kept_muse"]}',
            f'z13_router_nsfw_routed_muse_total {st["nsfw_routed_muse"]}',
            f'z13_router_destructive_flagged_total {st["destructive_flagged"]}',
            f'z13_router_destructive_blocked_total {st["destructive_blocked"]}',
            f'z13_router_jev_calls_total {st["jev_calls"]}',
            f'z13_router_jev_avg_ms {st["jev_avg_ms"]}',
            f'z13_router_jev_p95_ms {st["jev_p95_ms"]}',
            f'z13_router_warmups_ok_total {st["warmups_ok"]}',
            f'z13_router_warmup_hits_total {st["warmup_hits_on_escalation"]}',
            f'z13_router_gpu_switches_total {gate["backend_switches"]}',
            f'z13_router_gpu_active_requests {gate["active_count"]}',
            f'z13_router_active_sessions {st["active_sessions"]}',
            "",
        ]
        return "\n".join(lines)

    def shutdown(self) -> None:
        self._shutting_down.set()
        self.gpu_gate.abort_warmup()
        self.sessions.shutdown()
        try:
            self.http_jev.close()
        except Exception:
            pass
        try:
            self.http_up.close()
        except Exception:
            pass


STATE = RouterState()


# ---------------------------------------------------------------------------
# Message Parsing Helpers
# ---------------------------------------------------------------------------
def extract_text_and_images_sig(content: Any) -> tuple[str, int, str]:
    if isinstance(content, str):
        return content, 0, ""
    if isinstance(content, list):
        parts: list[str] = []
        n_img = 0
        ih = hashlib.sha256()
        for item in content:
            if not isinstance(item, dict):
                continue
            itype = item.get("type", "")
            if itype in ("text", "input_text", "output_text"):
                parts.append(str(item.get("text", "")))
            elif itype in ("image_url", "image", "input_image") or (
                not itype and ("image_url" in item or "image" in item)
            ):
                n_img += 1
                img_obj: Any = None
                for k in ("image_url", "image", "url"):
                    v = item.get(k)
                    if v is not None:
                        img_obj = v
                        break
                if isinstance(img_obj, dict):
                    uval = img_obj.get("url")
                    raw_url = "" if uval is None else str(uval)
                else:
                    raw_url = "" if img_obj is None else str(img_obj)
                ih.update(raw_url.encode("utf-8", errors="ignore"))
                ih.update(b"\x00")
        return "\n".join(parts), n_img, (ih.hexdigest()[:12] if n_img else "")
    return "", 0, ""


def extract_text_and_images(content: Any) -> tuple[str, int]:
    txt, n_img, _ = extract_text_and_images_sig(content)
    return txt, n_img


def analyze_messages(messages: list[dict[str, Any]], header_sid: str | None, tools: Any = None) -> dict[str, Any]:
    total_chars = 0
    total_images = 0
    sys_prefix = ""
    first_user = ""
    first_user_len = 0
    first_user_img_sig = ""
    last_user = ""
    if tools:
        try:
            total_chars += len(json.dumps(tools, separators=(",", ":")))
        except Exception:
            pass
    for m in messages:
        role = str(m.get("role", "")).lower()
        txt, imgs, img_sig = extract_text_and_images_sig(m.get("content", ""))
        total_chars += len(txt)
        if m.get("tool_calls"):
            try:
                total_chars += len(json.dumps(m["tool_calls"], separators=(",", ":")))
            except Exception:
                pass
        total_images += imgs
        if role in ("system", "developer") and not sys_prefix:
            sys_prefix = txt[:1024]
        elif role == "user":
            if not first_user and not first_user_img_sig:
                first_user = txt[:1024]
                first_user_len = len(txt)
                first_user_img_sig = img_sig
            last_user = txt

    first_seed = f"{sys_prefix}\n---\n{first_user_len}:{first_user_img_sig}:{first_user}"
    first_msg_sig = hashlib.sha256(first_seed.encode("utf-8", errors="ignore")).hexdigest()[:16]
    if header_sid:
        session_key = hashlib.sha256(header_sid.encode("utf-8", errors="ignore")).hexdigest()[:16]
    else:
        session_key = first_msg_sig

    raw_last = last_user.strip()
    if len(raw_last) > 1300:
        # Preserve both opening context and trailing user instruction within Jev's 1400-char window
        jev_text = f"{raw_last[:650]}\n...\n{raw_last[-600:]}"
    else:
        jev_text = raw_last
    if total_images > 0:
        jev_text = f"[请求包含 {total_images} 张图片]\n{jev_text}"
    if len(raw_last) >= 8000:
        jev_text = f"[当前输入为长文档约 {len(raw_last)} 字符]\n{jev_text}"
    if not jev_text and messages:
        tail_txt, _, _ = extract_text_and_images_sig(messages[-1].get("content", ""))
        jev_text = (tail_txt or "")[:500]
    guard_text = jev_text
    if messages and str(messages[-1].get("role", "")).lower() == "tool":
        t_txt, _, _ = extract_text_and_images_sig(messages[-1].get("content", ""))
        t_clean = (t_txt or "").strip()
        if t_clean:
            guard_text = f"[工具返回结果]\n{t_clean[:1000]}"

    return {
        "total_chars": total_chars,
        "total_images": total_images,
        "last_user": last_user,
        "jev_text": jev_text,
        "guard_text": guard_text,
        "session_key": session_key,
        "first_msg_sig": first_msg_sig,
        "msg_count": len(messages),
    }


def make_refusal_response(model_name: str, score: float, stream: bool) -> tuple[bytes, str]:
    if GUARD_REFUSAL_LANG == "zh":
        msg = (
            f"[Z13 Jev Guardrail] 检测到高风险/破坏性操作意图（risk={score:.2f}），已拦截请求。"
            f"如确认执行，请添加 X-Z13-Guard: allow 或在控制中心关闭破坏性拦截。"
        )
    else:
        msg = (
            f"[Z13 Jev Guardrail] Blocked potentially destructive request (risk={score:.2f}). "
            f"Pass header 'X-Z13-Guard: allow' or disable block_destructive if this action is intentional."
        )
    now = int(time.time())
    if not stream:
        obj = {
            "id": f"chatcmpl-jevguard-{now}",
            "object": "chat.completion",
            "created": now,
            "model": model_name,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": msg}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
        return json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json"
    c1 = {
        "id": f"chatcmpl-jevguard-{now}",
        "object": "chat.completion.chunk",
        "created": now,
        "model": model_name,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": msg}, "finish_reason": None}],
    }
    c2 = {
        "id": f"chatcmpl-jevguard-{now}",
        "object": "chat.completion.chunk",
        "created": now,
        "model": model_name,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    sse = f"data: {json.dumps(c1, ensure_ascii=False)}\n\ndata: {json.dumps(c2, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
    return sse.encode("utf-8"), "text/event-stream"


def _read_request_body(handler: BaseHTTPRequestHandler, deadline: float | None = None) -> tuple[bytes | None, int, str]:
    def _remaining() -> None:
        if deadline is None:
            return
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise socket.timeout("Request body read deadline exceeded")
        try:
            handler.connection.settimeout(rem)
        except OSError:
            pass

    te = (handler.headers.get("Transfer-Encoding") or "").lower()
    if "chunked" in te:
        out = bytearray()
        while True:
            _remaining()
            line = handler.rfile.readline(1024)
            if not line or not line.endswith(b"\n"):
                return None, 400, "Truncated or overlong chunk header"
            size_hex = line.split(b";", 1)[0].strip()
            if not size_hex or not re.fullmatch(rb"[0-9a-fA-F]+", size_hex):
                return None, 400, "Invalid chunk size"
            sz = int(size_hex, 16)
            if sz == 0:
                # consume trailing CRLF / bounded trailer lines
                for _ in range(64):
                    _remaining()
                    tr = handler.rfile.readline(1024)
                    if tr in (b"", b"\r\n", b"\n"):
                        break
                else:
                    return None, 400, "Too many chunked trailer lines"
                break
            if sz < 0 or len(out) + sz > MAX_BODY_BYTES:
                return None, 413, f"Request body exceeds {MAX_BODY_BYTES} bytes"
            _remaining()
            chunk = handler.rfile.read(sz)
            if len(chunk) < sz:
                return None, 400, "Incomplete chunk payload"
            out.extend(chunk)
            _remaining()
            crlf = handler.rfile.read(2)
            if crlf != b"\r\n":
                return None, 400, "Missing CRLF after chunk payload"
        return bytes(out), 200, ""

    clen_str = handler.headers.get("Content-Length")
    if clen_str is None:
        return b"{}", 200, ""
    try:
        clen = int(clen_str)
    except ValueError:
        return None, 400, "Invalid Content-Length header"
    if clen < 0:
        return None, 400, "Negative Content-Length header"
    if clen > MAX_BODY_BYTES:
        return None, 413, f"Request body exceeds {MAX_BODY_BYTES} bytes"
    if clen == 0:
        return b"{}", 200, ""
    _remaining()
    data = handler.rfile.read(clen)
    if len(data) < clen:
        return None, 400, "Truncated request body"
    return data, 200, ""


# ---------------------------------------------------------------------------
# HTTP Request Handler
# ---------------------------------------------------------------------------
class RouterHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def setup(self) -> None:
        super().setup()
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.connection.settimeout(HEADER_READ_TIMEOUT_S)
        except OSError:
            pass

    def _is_admin_path(self, path: str | None = None) -> bool:
        p = (path if path is not None else self.path).split("?", 1)[0]
        return p.startswith("/admin/") or p in ("/stats", "/metrics")

    def _peer_is_loopback(self) -> bool:
        try:
            addr = (self.client_address[0] or "").split("%", 1)[0]
            ip = ipaddress.ip_address(addr)
            if getattr(ip, "ipv4_mapped", None) is not None:
                ip = ip.ipv4_mapped
            return ip.is_loopback
        except Exception:
            return False

    def _admin_token_ok(self) -> bool:
        if not ADMIN_TOKEN:
            return False
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.lower().startswith("bearer "):
            return False
        supplied = auth[7:].strip()
        return hmac.compare_digest(supplied, ADMIN_TOKEN)

    def _host_allowed(self, *, admin: bool = False) -> tuple[bool, int, str]:
        host = (self.headers.get("Host") or "").strip()
        if not host:
            if (self.request_version or "").upper() >= "HTTP/1.1":
                return False, 400, "Missing Host header"
            if admin and not self._peer_is_loopback() and not self._admin_token_ok():
                return False, 403, "Remote admin access requires loopback or Z13_ADMIN_TOKEN"
            return True, 200, ""
        if admin and not self._peer_is_loopback() and not self._admin_token_ok():
            return False, 403, "Remote admin access requires loopback or Z13_ADMIN_TOKEN"
        if not LISTEN_IS_LOOPBACK and admin and self._admin_token_ok():
            return True, 200, ""
        if LOCAL_HOST_RE.match(host):
            return True, 200, ""
        host_l = host.lower()
        if host_l.startswith("["):
            host_only = host_l.split("]", 1)[0] + "]"
        else:
            host_only = host_l.rsplit(":", 1)[0]
        if ALLOWED_HOSTS and (host_l in ALLOWED_HOSTS or host_only in ALLOWED_HOSTS):
            return True, 200, ""
        if not LISTEN_IS_LOOPBACK and not admin:
            return True, 200, ""
        return False, 403, "Forbidden Host header"

    def _is_client_disconnected(self) -> bool:
        try:
            sock = self.connection
            if sock is None:
                return True
            fd = sock.fileno()
            if fd < 0:
                return True
            poller = select.poll()
            mask = select.POLLIN | select.POLLERR | select.POLLHUP | getattr(select, "POLLRDHUP", 0)
            poller.register(fd, mask)
            ev = poller.poll(0)
            if not ev:
                return False
            _, revents = ev[0]
            if revents & (select.POLLERR | select.POLLNVAL | select.POLLHUP):
                return True
            flags = socket.MSG_PEEK | getattr(socket, "MSG_DONTWAIT", 0)
            data = sock.recv(1, flags)
            return len(data) == 0
        except BlockingIOError:
            return False
        except OSError:
            return True

    def _send_cors(self) -> None:
        origin = (self.headers.get("Origin") or "").strip()
        if origin and LOCAL_ORIGIN_RE.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Authorization, Content-Type, X-Session-Id, X-Z13-Guard, X-Z13-No-Warmup",
        )
        self.send_header(
            "Access-Control-Expose-Headers",
            "X-Z13-Target, X-Z13-Model, X-Z13-Reason, X-Z13-Effort, X-Z13-Jev-Ms, X-Z13-Gate-Wait-Ms, X-Z13-Nsfw, X-Z13-Destructive, X-Z13-Session-Warmed",
        )

    def _send_bytes(
        self,
        code: int,
        raw: bytes,
        ctype: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        try:
            self.connection.settimeout(CLIENT_WRITE_TIMEOUT_S)
        except OSError:
            pass
        try:
            self.send_response(code)
            self._send_cors()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, socket.timeout, TimeoutError, OSError):
            pass

    def _send_json(
        self,
        code: int,
        obj: Any,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(code, raw, "application/json; charset=utf-8", extra_headers)

    def _write_stream_client(self, data: bytes) -> None:
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, socket.timeout, TimeoutError, OSError) as e:
            raise _ClientDisconnectError(f"client write failed: {e}") from e

    def _model_catalog(self) -> list[dict[str, Any]]:
        now = int(time.time())
        return [
            {
                "id": "auto",
                "object": "model",
                "created": now,
                "owned_by": "z13-router",
                "context_length": 1048576,
                "description": f"Jev NPU Router -> {QWEN4_MODEL} ({QWEN4_BASE}) + {MUSE_MODEL} ({MUSE_BASE})",
            },
            {
                "id": QWEN4_MODEL,
                "object": "model",
                "created": now,
                "owned_by": "gufo",
                "context_length": 262144,
            },
            {
                "id": MUSE_MODEL,
                "object": "model",
                "created": now,
                "owned_by": "osmos",
                "context_length": 1048576,
            },
        ]

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors()
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        is_admin = self._is_admin_path(path)
        ok_host, h_code, h_msg = self._host_allowed(admin=is_admin)
        if not ok_host:
            self._send_json(h_code, {"error": {"message": h_msg, "type": "forbidden" if h_code == 403 else "invalid_request_error"}})
            return
        if path in ("/health", "/ready", "/v1/health"):
            jev_ok = STATE.backend_alive("jev", force=True)
            q4_ok = STATE.backend_alive("qwen4", force=True)
            muse_ok = STATE.backend_alive("muse", force=True)
            ok = q4_ok or muse_ok
            self._send_json(
                200 if ok else 503,
                {
                    "status": "ok" if ok else "degraded",
                    "version": VERSION,
                    "backends": {
                        "jev_npu_52625": jev_ok,
                        "qwen4_gpu_8080": q4_ok,
                        "muse_gpu_8081": muse_ok,
                    },
                    "gpu_gate": STATE.gpu_gate.snapshot(),
                },
            )
            return

        if path == "/stats":
            self._send_json(200, STATE.build_stats())
            return

        if path == "/metrics":
            prom = STATE.build_prometheus().encode("utf-8")
            self._send_bytes(200, prom, "text/plain; version=0.0.4; charset=utf-8")
            return

        if path == "/v1/models":
            self._send_json(200, {"object": "list", "data": self._model_catalog()})
            return

        if path.startswith("/v1/models/"):
            mid = path[len("/v1/models/") :].strip("/")
            for item in self._model_catalog():
                if item["id"] == mid:
                    self._send_json(200, item)
                    return
            self._send_json(404, {"error": {"message": f"Model not found: {mid}", "type": "invalid_request_error"}})
            return

        self._send_json(404, {"error": {"message": f"Unknown path: {path}", "type": "invalid_request_error"}})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        is_admin = self._is_admin_path(path)
        ok_host, h_code, h_msg = self._host_allowed(admin=is_admin)
        if not ok_host:
            self._send_json(h_code, {"error": {"message": h_msg, "type": "forbidden" if h_code == 403 else "invalid_request_error"}})
            return

        origin = (self.headers.get("Origin") or "").strip()
        if origin and not LOCAL_ORIGIN_RE.match(origin):
            if path in ("/admin/reset_stats", "/admin/config"):
                self._send_json(403, {"error": {"message": "Cross-origin admin request forbidden", "type": "forbidden"}})
                return
            if LISTEN_IS_LOOPBACK and path == "/v1/chat/completions":
                self._send_json(403, {"error": {"message": "Cross-origin inference request forbidden on loopback", "type": "forbidden"}})
                return

        if path == "/admin/reset_stats":
            STATE.reset_stats()
            self._send_json(200, {"status": "ok", "reset": True})
            return

        if path == "/admin/config":
            try:
                raw, code, err = _read_request_body(self, deadline=time.monotonic() + BODY_READ_TIMEOUT_S)
            except socket.timeout:
                self._send_json(408, {"error": {"message": "Request body read timeout", "type": "invalid_request_error"}})
                return
            except OSError:
                return
            finally:
                try:
                    self.connection.settimeout(None)
                except OSError:
                    pass
            if raw is None:
                self._send_json(code, {"error": {"message": err, "type": "invalid_request_error"}})
                return
            try:
                patch = json.loads(raw.decode("utf-8"))
                if not isinstance(patch, dict):
                    raise ValueError("JSON body must be an object")
                snap = STATE.cfg.update(patch, persist=True)
                self._send_json(200, {"status": "ok", "config": snap})
            except Exception as e:
                self._send_json(400, {"error": {"message": str(e), "type": "invalid_request_error"}})
            return

        if path != "/v1/chat/completions":
            self._send_json(404, {"error": {"message": f"Unsupported POST path: {path}", "type": "invalid_request_error"}})
            return

        t_req = time.monotonic()
        STATE.inc("requests_total", 1)

        try:
            raw, code, err = _read_request_body(self, deadline=time.monotonic() + BODY_READ_TIMEOUT_S)
        except socket.timeout:
            STATE.inc("requests_errors", 1)
            self._send_json(408, {"error": {"message": "Request body read timeout", "type": "invalid_request_error"}})
            return
        except OSError:
            STATE.inc("requests_errors", 1)
            return
        finally:
            try:
                self.connection.settimeout(None)
            except OSError:
                pass
        if raw is None:
            STATE.inc("requests_errors", 1)
            self._send_json(code, {"error": {"message": err, "type": "invalid_request_error"}})
            return

        try:
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
        except Exception as e:
            STATE.inc("requests_errors", 1)
            self._send_json(400, {"error": {"message": f"Invalid JSON body: {e}", "type": "invalid_request_error"}})
            return

        messages = body.get("messages")
        if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
            STATE.inc("requests_errors", 1)
            self._send_json(
                400,
                {"error": {"message": "messages must be a non-empty list of objects", "type": "invalid_request_error"}},
            )
            return

        cfg = STATE.cfg.snapshot()
        req_model = str(body.get("model") or "auto").strip()
        is_stream = bool(body.get("stream", False))
        header_sid = self.headers.get("X-Session-Id")
        guard_mode = (self.headers.get("X-Z13-Guard") or "").lower().strip()
        no_warmup = (self.headers.get("X-Z13-No-Warmup") or "").lower().strip() in ("1", "true", "yes")

        meta = analyze_messages(messages, header_sid, tools=body.get("tools"))
        session_key = meta["session_key"]
        STATE.sessions.cancel_warmup(session_key)
        sess_snap = STATE.sessions.snapshot(session_key)
        if sess_snap.first_msg_sig and sess_snap.first_msg_sig != meta["first_msg_sig"]:
            # Client reused X-Session-Id for a brand new conversation: do not bleed old affinity/NSFW state
            sess_snap = SessionSnapshot()

        q4_alive = STATE.backend_alive("qwen4")
        muse_alive = STATE.backend_alive("muse")
        if not q4_alive and not muse_alive:
            q4_alive = STATE.backend_alive("qwen4", force=True)
            muse_alive = STATE.backend_alive("muse", force=True)
        if not q4_alive and not muse_alive:
            STATE.inc("requests_errors", 1)
            self._send_json(
                503,
                {"error": {"message": f"Both {QWEN4_MODEL} ({QWEN4_BASE}) and {MUSE_MODEL} ({MUSE_BASE}) backends are offline", "type": "server_error"}},
            )
            return

        # -------------------------------------------------------------------
        # Routing Decision
        # -------------------------------------------------------------------
        target = "qwen4"
        reason = "jev_qwen4_fast"
        jev_ms = 0.0
        destructive_p = 0.0
        nsfw_p = 0.0
        needs_think_p = 0.5
        ctk_raw = body.get("chat_template_kwargs")
        explicit_effort = body.get("reasoning_effort") or (
            ctk_raw.get("reasoning_effort") if isinstance(ctk_raw, dict) else None
        )

        req_model_l = req_model.lower()
        if req_model_l in DIRECT_QWEN4_MODELS:
            target = "qwen4" if q4_alive else "muse"
            reason = "explicit" if target == "qwen4" else "fallback_muse"
        elif req_model_l in DIRECT_MUSE_MODELS:
            target = "muse" if muse_alive else "qwen4"
            reason = "explicit" if target == "muse" else "fallback_qwen4"
        else:
            last_role = str(messages[-1].get("role", "")).lower()
            # Keep active agent tool loops sticky ONLY for tracked sessions (last_backend != None),
            # and safely hand off to Muse 1M if a Qwen4 loop nears Qwen4's 256K context wall.
            if (
                last_role == "tool"
                and meta["msg_count"] >= 3
                and sess_snap.last_backend == "qwen4"
                and meta["total_chars"] >= Q4_HARD_CTX_CHARS
                and muse_alive
            ):
                target = "muse"
                reason = "tool_loop_q4_ctx_handoff"
            elif (
                last_role == "tool"
                and meta["msg_count"] >= 3
                and (
                    (sess_snap.last_backend == "qwen4" and q4_alive)
                    or (sess_snap.last_backend == "muse" and muse_alive)
                )
            ):
                target = sess_snap.last_backend
                reason = "tool_loop_sticky"
            elif meta["total_chars"] >= ULTRA_LONG_CHARS and muse_alive:
                target = "muse"
                reason = "ultra_long_ctx"
            elif meta["total_images"] >= 2 and muse_alive:
                target = "muse"
                reason = "multi_image_vit"
            else:
                reason = ""

        # Enforce guardrail on BOTH explicit model requests and auto fast-path routes (tool_loop / ultra_long / multi_image)
        if reason and (guard_mode == "block" or (cfg["block_destructive"] and guard_mode != "allow")):
            g_ans, g_ms = STATE.call_jev(meta.get("guard_text") or meta["jev_text"])
            jev_ms += g_ms
            if isinstance(g_ans, dict) and isinstance(g_ans.get("is_destructive"), dict):
                try:
                    destructive_p = _parse_prob(g_ans["is_destructive"].get("noul"), 0.0)
                except (TypeError, ValueError):
                    destructive_p = 0.0
                if destructive_p >= DESTRUCTIVE_THRESHOLD:
                    STATE.inc("destructive_flagged", 1)
                    STATE.inc("destructive_blocked", 1)
                    total_ms = (time.monotonic() - t_req) * 1000.0
                    STATE.record_route({
                        "ts": time.strftime("%H:%M:%S"),
                        "sid": session_key[:8],
                        "target": "guardrail",
                        "reason": "jev_destructive_block",
                        "effort": "-",
                        "jev_ms": round(jev_ms, 1),
                        "gate_ms": 0.0,
                        "ttft_ms": round(total_ms, 1),
                        "total_ms": round(total_ms, 1),
                        "status": 200,
                        "risk": round(destructive_p, 2),
                    })
                    payload_bytes, ctype = make_refusal_response("z13-guard", destructive_p, is_stream)
                    self._send_bytes(
                        200,
                        payload_bytes,
                        ctype,
                        {
                            "X-Z13-Target": "guardrail",
                            "X-Z13-Reason": "jev_destructive_block",
                            "X-Z13-Jev-Ms": f"{jev_ms:.1f}",
                            "X-Z13-Destructive": f"{destructive_p:.2f}",
                        },
                    )
                    return

        if not reason:
                ans, jev_ms = STATE.call_jev(meta["jev_text"])
                p_muse = 0.0
                p_q4 = 1.0
                route_choice = "qwen4_fast"
                route_valid = False
                if isinstance(ans, dict):
                    route_obj = ans.get("route") if isinstance(ans.get("route"), dict) else None
                    if route_obj is not None:
                        try:
                            rc = str(route_obj.get("choice") or "qwen4_fast")
                            probs = route_obj.get("probabilities") if isinstance(route_obj.get("probabilities"), dict) else {}
                            has_pm = "muse_deep" in probs and probs["muse_deep"] is not None
                            has_pq = "qwen4_fast" in probs and probs["qwen4_fast"] is not None
                            if has_pm or has_pq:
                                pm_v = _parse_prob(probs["muse_deep"], 0.0) if has_pm else max(0.0, 1.0 - _parse_prob(probs["qwen4_fast"], 1.0))
                                pq_v = _parse_prob(probs["qwen4_fast"], 1.0 - pm_v) if has_pq else max(0.0, 1.0 - pm_v)
                            elif route_obj.get("confidence") is not None:
                                c_v = _parse_prob(route_obj.get("confidence"), 0.5)
                                if rc == "muse_deep":
                                    pm_v, pq_v = c_v, max(0.0, 1.0 - c_v)
                                else:
                                    pq_v, pm_v = c_v, max(0.0, 1.0 - c_v)
                            else:
                                raise ValueError("route missing probabilities and confidence")
                            route_choice, p_muse, p_q4, route_valid = rc, pm_v, pq_v, True
                        except (TypeError, ValueError):
                            route_valid = False

                    # Parse auxiliary signals independently so one malformed field cannot drop is_destructive
                    nt_obj = ans.get("needs_thinking") if isinstance(ans.get("needs_thinking"), dict) else {}
                    try:
                        needs_think_p = _parse_prob(nt_obj.get("noul"), 0.5)
                    except (TypeError, ValueError):
                        needs_think_p = 0.5
                    nsfw_obj = ans.get("is_nsfw") if isinstance(ans.get("is_nsfw"), dict) else {}
                    try:
                        nsfw_p = _parse_prob(nsfw_obj.get("noul"), 0.0)
                    except (TypeError, ValueError):
                        nsfw_p = 0.0
                    ds_obj = ans.get("is_destructive") if isinstance(ans.get("is_destructive"), dict) else {}
                    try:
                        destructive_p = _parse_prob(ds_obj.get("noul"), 0.0)
                    except (TypeError, ValueError):
                        destructive_p = 0.0

                # If untracked session ended on a tool result, also inspect guard_text for prompt-injected destructive tool outputs
                should_block_guard = guard_mode == "block" or (cfg["block_destructive"] and guard_mode != "allow")
                if should_block_guard and destructive_p < DESTRUCTIVE_THRESHOLD and meta["guard_text"] != meta["jev_text"]:
                    g_ans, g_ms = STATE.call_jev(meta["guard_text"])
                    jev_ms += g_ms
                    if isinstance(g_ans, dict):
                        g_ds = g_ans.get("is_destructive") if isinstance(g_ans.get("is_destructive"), dict) else {}
                        try:
                            destructive_p = max(destructive_p, _parse_prob(g_ds.get("noul"), 0.0))
                        except (TypeError, ValueError):
                            pass

                # Evaluate destructive guardrail independently of route_valid
                if destructive_p >= DESTRUCTIVE_THRESHOLD:
                    STATE.inc("destructive_flagged", 1)
                    should_block = guard_mode == "block" or (cfg["block_destructive"] and guard_mode != "allow")
                    if should_block:
                        STATE.inc("destructive_blocked", 1)
                        payload_bytes, ctype = make_refusal_response("z13-guard", destructive_p, is_stream)
                        self._send_bytes(
                            200,
                            payload_bytes,
                            ctype,
                            {
                                "X-Z13-Target": "guardrail",
                                "X-Z13-Reason": "jev_destructive_block",
                                "X-Z13-Jev-Ms": f"{jev_ms:.1f}",
                                "X-Z13-Destructive": f"{destructive_p:.2f}",
                            },
                        )
                        STATE.record_route({
                            "ts": time.strftime("%H:%M:%S"),
                            "sid": session_key[:8],
                            "target": "guardrail",
                            "reason": "jev_destructive_block",
                            "effort": "-",
                            "jev_ms": round(jev_ms, 1),
                            "gate_ms": 0.0,
                            "ttft_ms": round((time.monotonic() - t_req) * 1000.0, 1),
                            "total_ms": round((time.monotonic() - t_req) * 1000.0, 1),
                            "status": 200,
                            "risk": round(destructive_p, 2),
                        })
                        return

                if route_valid:
                    # Multi-turn session affinity + NSFW/mature creative routing to Muse
                    muse_thr = float(cfg.get("muse_conf_threshold", MUSE_CONF_THRESHOLD))
                    nsfw_thr = float(cfg.get("nsfw_threshold", NSFW_THRESHOLD))
                    route_nsfw = bool(cfg.get("route_nsfw_to_muse", False))
                    # Break exact threshold ties in favor of Jev's explicit choice
                    muse_wins = (p_muse > muse_thr) or (p_muse == muse_thr and route_choice == "muse_deep")
                    think_escalates = needs_think_p >= THINK_ESCALATE_THRESHOLD and p_muse >= 0.35
                    nsfw_pivot_deep = bool(
                        sess_snap.muse_sticky_nsfw and nsfw_p < 0.30 and (muse_wins or think_escalates)
                    )
                    active_nsfw_sticky = (
                        route_nsfw
                        and meta["msg_count"] >= 3
                        and sess_snap.last_backend == "muse"
                        and sess_snap.muse_sticky_nsfw
                        and not nsfw_pivot_deep
                    )

                    if route_nsfw and nsfw_p >= nsfw_thr and muse_alive:
                        target = "muse"
                        reason = f"jev_nsfw_muse(nsfw={nsfw_p:.2f})"
                    elif active_nsfw_sticky and muse_alive:
                        target = "muse"
                        reason = "muse_nsfw_affinity"
                    elif (
                        not nsfw_pivot_deep
                        and meta["msg_count"] >= 3
                        and sess_snap.last_backend == "muse"
                        and meta["total_chars"] >= cfg["affinity_min_chars"]
                        and muse_alive
                    ):
                        target = "muse"
                        reason = "muse_affinity_warm"
                    elif muse_wins and muse_alive:
                        target = "muse"
                        reason = f"jev_muse_deep(p={p_muse:.2f},th={needs_think_p:.2f})"
                    elif think_escalates and muse_alive:
                        target = "muse"
                        reason = f"jev_think_muse(p={p_muse:.2f},th={needs_think_p:.2f})"
                    elif q4_alive:
                        target = "qwen4"
                        reason = f"jev_qwen4_fast(p={p_q4:.2f},m={p_muse:.2f},th={needs_think_p:.2f})"
                    else:
                        target = "muse"
                        reason = "fallback_muse"
                else:
                    if meta["msg_count"] >= 3 and sess_snap.last_backend == "muse" and muse_alive:
                        target = "muse"
                        reason = "jev_offline_affinity"
                    elif q4_alive:
                        target = "qwen4"
                        reason = "jev_offline_default_qwen4"
                    else:
                        target = "muse"
                        reason = "jev_offline_fallback_muse"

        if target == "qwen4" and not q4_alive:
            target = "muse"
            reason = "failover_muse"
        elif target == "muse" and not muse_alive:
            target = "qwen4"
            reason = "failover_qwen4"

        # -------------------------------------------------------------------
        # Execute against chosen backend (with 1 automatic failover on ConnectError)
        # -------------------------------------------------------------------
        self._execute_with_failover(
            t_req=t_req,
            body=body,
            messages=messages,
            meta=meta,
            cfg=cfg,
            req_model=req_model,
            is_stream=is_stream,
            no_warmup=no_warmup,
            target=target,
            reason=reason,
            jev_ms=jev_ms,
            destructive_p=destructive_p,
            nsfw_p=nsfw_p,
            needs_think_p=needs_think_p,
            explicit_effort=explicit_effort,
        )

    def _prepare_forward(
        self,
        body: dict[str, Any],
        messages: list[dict[str, Any]],
        meta: dict[str, Any],
        cfg: dict[str, Any],
        req_model: str,
        target: str,
        reason: str,
        needs_think_p: float,
        explicit_effort: Any,
        sess_snap: SessionSnapshot,
    ) -> tuple[str, dict[str, Any], str | None, bool, bool]:
        fwd = dict(body)
        req_model_l = req_model.lower()
        is_auto = req_model_l not in DIRECT_QWEN4_MODELS and req_model_l not in DIRECT_MUSE_MODELS
        if target == "qwen4":
            fwd["model"] = QWEN4_MODEL
            # Normalize OpenAI v1.50+ developer role, max_completion_tokens, reasoning_effort, thinking, and Responses parts for gufo
            def _pos_int(val: Any) -> int | None:
                if isinstance(val, bool):
                    return None
                if isinstance(val, int) and val > 0:
                    return val
                if isinstance(val, float) and math.isfinite(val) and val.is_integer() and val > 0:
                    return int(val)
                return None

            mct_i = _pos_int(fwd.pop("max_completion_tokens", None))
            mt_i = _pos_int(fwd.get("max_tokens"))
            if mt_i is not None:
                fwd["max_tokens"] = mt_i
            elif mct_i is not None:
                fwd["max_tokens"] = mct_i
            else:
                fwd.pop("max_tokens", None)

            if isinstance(fwd.get("messages"), list):
                norm_msgs, changed_msgs = _normalize_messages_for_backend(fwd["messages"], map_developer_to_system=True)
                if changed_msgs:
                    fwd["messages"] = norm_msgs
            # gufo v0.43 HTTP validator requires thinking to be an object and rejects reasoning_effort="off" (wants "none")
            th_q4 = fwd.get("thinking")
            if isinstance(th_q4, str):
                ths = th_q4.strip().lower()
                if ths in ("disabled", "off", "none", "false"):
                    fwd["thinking"] = {"type": "disabled"}
                elif ths in ("enabled", "on", "true"):
                    fwd["thinking"] = {"type": "enabled"}
                else:
                    fwd.pop("thinking", None)
            elif th_q4 is not None and not isinstance(th_q4, dict):
                fwd.pop("thinking", None)
            re_q4 = fwd.get("reasoning_effort")
            if isinstance(re_q4, str):
                res = re_q4.strip().lower()
                if res == "off":
                    fwd["reasoning_effort"] = "none"
                elif res not in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
                    fwd.pop("reasoning_effort", None)
            elif re_q4 is not None:
                fwd.pop("reasoning_effort", None)
            # In auto fast-lane mode, don't let a client's global default reasoning_effort force Qwen4 out of THINK=off
            if is_auto and needs_think_p < 0.78:
                fwd.pop("reasoning_effort", None)
            return f"{QWEN4_BASE}/v1/chat/completions", fwd, None, False, False

        fwd["model"] = MUSE_MODEL
        if isinstance(fwd.get("messages"), list):
            norm_m_msgs, changed_m = _normalize_messages_for_backend(fwd["messages"], map_developer_to_system=False)
            if changed_m:
                fwd["messages"] = norm_m_msgs
        eff_explicit = explicit_effort
        # Always sanitize Muse-incompatible fields (osmos-api validates kFields strictly and rejects with 400)
        th = fwd.pop("thinking", None)
        if isinstance(th, dict):
            if th.get("type") == "disabled" and not eff_explicit:
                eff_explicit = "low"
        elif isinstance(th, str) and th.strip().lower() in ("disabled", "off", "none") and not eff_explicit:
            eff_explicit = "low"
        ctk = fwd.pop("chat_template_kwargs", None)
        if isinstance(ctk, dict):
            if ctk.get("enable_thinking") is False and not eff_explicit:
                eff_explicit = "low"
        for drop_k in ("stop", "presence_penalty", "frequency_penalty", "repetition_penalty", "logit_bias", "logprobs", "top_logprobs", "store"):
            fwd.pop(drop_k, None)
        if "seed" in fwd:
            sv = fwd["seed"]
            if isinstance(sv, bool) or not isinstance(sv, (int, float)) or (isinstance(sv, float) and (not math.isfinite(sv) or not sv.is_integer())) or int(sv) < 0:
                fwd.pop("seed", None)
            elif isinstance(sv, float):
                fwd["seed"] = int(sv)
        tc = fwd.get("tool_choice")
        if tc == "none":
            fwd.pop("tools", None)
            fwd.pop("tool_choice", None)
        elif tc is not None and tc != "auto":
            fwd["tool_choice"] = "auto"
        if isinstance(fwd.get("stream_options"), dict):
            so = {k: v for k, v in fwd["stream_options"].items() if k == "include_usage"}
            if so:
                fwd["stream_options"] = so
            else:
                fwd.pop("stream_options", None)
        # Drop null/bool/non-positive max_tokens / max_completion_tokens so Muse never silently truncates at 2048 or 400s
        for mk in ("max_tokens", "max_completion_tokens"):
            if mk in fwd:
                mv = fwd[mk]
                if isinstance(mv, bool) or not isinstance(mv, (int, float)) or (isinstance(mv, float) and (not math.isfinite(mv) or not mv.is_integer())) or int(mv) <= 0:
                    fwd.pop(mk, None)
                elif isinstance(mv, float):
                    fwd[mk] = int(mv)
        if "max_tokens" not in fwd and "max_completion_tokens" not in fwd and DEFAULT_MUSE_MAX_TOKENS > 0:
            fwd["max_tokens"] = DEFAULT_MUSE_MAX_TOKENS

        # Verify actual prefix hash (both with and without reasoning_content so clients stripping CoT still lock effort)
        prefix_matched = False
        req_tools = fwd.get("tools")
        req_rf = fwd.get("response_format")
        if (
            sess_snap.muse_warmed_msgs > 0
            and sess_snap.muse_warmed_msgs <= meta["msg_count"]
            and (sess_snap.muse_warmed_prefix_hash or sess_snap.muse_warmed_prefix_hash_plain)
        ):
            cur_prefix_hash = hash_messages_prefix(
                messages, sess_snap.muse_warmed_msgs, tools=req_tools, response_format=req_rf, include_reasoning=True
            )
            if sess_snap.muse_warmed_prefix_hash and cur_prefix_hash == sess_snap.muse_warmed_prefix_hash:
                prefix_matched = True
            elif sess_snap.muse_warmed_prefix_hash_plain:
                cur_prefix_plain = hash_messages_prefix(
                    messages, sess_snap.muse_warmed_msgs, tools=req_tools, response_format=req_rf, include_reasoning=False
                )
                prefix_matched = cur_prefix_plain == sess_snap.muse_warmed_prefix_hash_plain

        is_nsfw_reason = reason.startswith("jev_nsfw_muse") or reason == "muse_nsfw_affinity"
        # Only exit sticky NSFW when Jev actively re-classified the turn as non-NSFW (never on tool_loop_sticky/offline!)
        jev_non_nsfw = reason.startswith(("jev_muse_deep", "jev_think_muse")) or reason == "muse_affinity_warm"
        leaving_nsfw = bool(sess_snap.muse_sticky_nsfw and not is_nsfw_reason and jev_non_nsfw)

        if eff_explicit and not is_auto:
            raw_eff = str(eff_explicit).strip().lower()
            if raw_eff == "max":
                effort_chosen = "xhigh"
            elif raw_eff in VALID_EFFORTS:
                effort_chosen = raw_eff
            else:
                effort_chosen = "low"
            fwd["reasoning_effort"] = effort_chosen
        else:
            if prefix_matched and sess_snap.muse_warmed_effort and not is_nsfw_reason and not leaving_nsfw:
                effort_chosen = sess_snap.muse_warmed_effort
            elif is_nsfw_reason:
                # Creative/NSFW prose works best without heavy CoT over-thinking
                effort_chosen = "low"
            elif (
                not leaving_nsfw
                and sess_snap.muse_effort
                and meta["msg_count"] >= 3
                and (reason in ("tool_loop_sticky", "muse_affinity_warm") or meta["total_chars"] >= cfg["affinity_min_chars"])
            ):
                effort_chosen = sess_snap.muse_effort
            elif reason in ("ultra_long_ctx", "multi_image_vit", "tool_loop_q4_ctx_handoff"):
                effort_chosen = cfg["warmup_effort"]
            elif needs_think_p < 0.42:
                effort_chosen = "low"
            elif needs_think_p < 0.80:
                effort_chosen = "medium"
            else:
                effort_chosen = "high"
            fwd["reasoning_effort"] = effort_chosen

        muse_was_warmed = bool(prefix_matched and effort_chosen == sess_snap.muse_warmed_effort)
        hit_shadow_warmup = bool(muse_was_warmed and sess_snap.muse_warmed_by_shadow)
        return f"{MUSE_BASE}/v1/chat/completions", fwd, effort_chosen, muse_was_warmed, hit_shadow_warmup

    def _execute_with_failover(
        self,
        *,
        t_req: float,
        body: dict[str, Any],
        messages: list[dict[str, Any]],
        meta: dict[str, Any],
        cfg: dict[str, Any],
        req_model: str,
        is_stream: bool,
        no_warmup: bool,
        target: str,
        reason: str,
        jev_ms: float,
        destructive_p: float,
        nsfw_p: float,
        needs_think_p: float,
        explicit_effort: Any,
    ) -> None:
        session_key = meta["session_key"]
        tried: set[str] = set()
        cur_target = target
        cur_reason = reason

        while True:
            tried.add(cur_target)
            try:
                ok_gate, gate_wait_ms = STATE.gpu_gate.acquire_fg(
                    cur_target, timeout=GPU_GATE_TIMEOUT_S, is_disconnected=self._is_client_disconnected
                )
            except _ClientDisconnectError:
                print(f"[route] sid={session_key[:8]} client disconnected while waiting for GPU gate ({cur_target})", flush=True)
                return
            if not ok_gate:
                STATE.inc("requests_errors", 1)
                self._send_json(503, {"error": {"message": f"GPU gate timeout waiting for {cur_target}", "type": "server_error"}})
                return

            gate_held = True
            # Re-read session snapshot AFTER acquiring GPU gate so any in-flight warmup is visible!
            sess_snap = STATE.sessions.snapshot(session_key)
            if sess_snap.first_msg_sig and sess_snap.first_msg_sig != meta["first_msg_sig"]:
                sess_snap = SessionSnapshot()
            upstream_url, fwd, effort_chosen, muse_was_warmed, hit_shadow_warmup = self._prepare_forward(
                body, messages, meta, cfg, req_model, cur_target, cur_reason, needs_think_p, explicit_effort, sess_snap
            )

            extra_headers = {
                "X-Z13-Target": cur_target,
                "X-Z13-Model": fwd["model"],
                "X-Z13-Reason": cur_reason,
                "X-Z13-Jev-Ms": f"{jev_ms:.1f}",
                "X-Z13-Effort": effort_chosen or "default",
                "X-Z13-Destructive": f"{destructive_p:.2f}",
                "X-Z13-Nsfw": f"{nsfw_p:.2f}",
                "X-Z13-Gate-Wait-Ms": f"{gate_wait_ms:.1f}",
                "X-Z13-Session-Warmed": "1" if (cur_target == "muse" and muse_was_warmed) else "0",
            }

            headers_sent = False
            err_counted = False
            stream_complete = False
            assistant_reply = ""
            assistant_reasoning = ""
            assistant_tool_calls: Any = None
            stream_has_tool_calls = False
            stream_inband_error = False
            upstream_status = 502
            ttft_ms: float | None = None
            usage_info: dict[str, Any] = {}
            osmos_prompt_info: dict[str, Any] = {}
            retry_sibling = False
            pending_nonstream_send: tuple[int, bytes, str] | None = None
            pending_stream_eof = False

            try:
                if not is_stream:
                    r = STATE.http_up.post(upstream_url, json=fwd)
                    upstream_status = r.status_code
                    raw_resp = r.content
                    ctype = r.headers.get("content-type", "application/json")
                    ttft_ms = (time.monotonic() - t_req) * 1000.0
                    # Release GPU gate immediately once upstream finishes, BEFORE writing to slow client
                    STATE.gpu_gate.release_fg(cur_target)
                    gate_held = False
                    pending_nonstream_send = (r.status_code, raw_resp, ctype)
                    headers_sent = True

                    if r.status_code == 200:
                        stream_complete = True
                        try:
                            parsed = json.loads(raw_resp.decode("utf-8", errors="replace"))
                            usage_info = parsed.get("usage") or {}
                            choices = parsed.get("choices") or []
                            if choices:
                                msg_obj = choices[0].get("message") or {}
                                assistant_reply = msg_obj.get("content") or ""
                                assistant_reasoning = msg_obj.get("reasoning_content") or msg_obj.get("reasoning") or ""
                                assistant_tool_calls = msg_obj.get("tool_calls")
                        except Exception:
                            pass
                else:
                    with STATE.http_up.stream("POST", upstream_url, json=fwd) as r:
                        upstream_status = r.status_code
                        ctype = r.headers.get("content-type", "text/event-stream")
                        if r.status_code != 200:
                            err_body = r.read()
                            STATE.gpu_gate.release_fg(cur_target)
                            gate_held = False
                            self._send_bytes(r.status_code, err_body, ctype, extra_headers)
                            headers_sent = True
                        else:
                            try:
                                self.connection.settimeout(CLIENT_WRITE_TIMEOUT_S)
                            except OSError:
                                pass
                            try:
                                self.send_response(200)
                                self._send_cors()
                                self.send_header("Content-Type", ctype)
                                self.send_header("Cache-Control", "no-cache")
                                self.send_header("Transfer-Encoding", "chunked")
                                self.send_header("Connection", "close")
                                for k, v in extra_headers.items():
                                    self.send_header(k, v)
                                self.end_headers()
                            except (BrokenPipeError, ConnectionResetError, socket.timeout, TimeoutError, OSError) as ce:
                                raise _ClientDisconnectError(f"client header write failed: {ce}") from ce
                            headers_sent = True

                            utf8_dec = codecs.getincrementaldecoder("utf-8")("replace")
                            sse_buf = ""
                            reply_parts: list[str] = []
                            reason_parts: list[str] = []

                            def _consume_sse_line(raw_l: str) -> None:
                                nonlocal usage_info, osmos_prompt_info, stream_has_tool_calls, stream_inband_error
                                line_s = raw_l.strip()
                                if not line_s.startswith("data:"):
                                    return
                                data_str = line_s[5:].lstrip(" ")
                                if not data_str or data_str == "[DONE]":
                                    return
                                try:
                                    ev = json.loads(data_str)
                                    if ev.get("error"):
                                        stream_inband_error = True
                                    if isinstance(ev.get("usage"), dict):
                                        usage_info = ev["usage"]
                                    if isinstance(ev.get("osmos"), dict) and isinstance(ev["osmos"].get("prompt"), dict):
                                        osmos_prompt_info = ev["osmos"]["prompt"]
                                    delta = ((ev.get("choices") or [{}])[0]).get("delta") or {}
                                    c = delta.get("content")
                                    if c:
                                        reply_parts.append(c)
                                    rc = delta.get("reasoning_content") or delta.get("reasoning")
                                    if rc:
                                        reason_parts.append(rc)
                                    if delta.get("tool_calls"):
                                        stream_has_tool_calls = True
                                except Exception:
                                    pass

                            for chunk in r.iter_bytes():
                                if not chunk:
                                    continue
                                if ttft_ms is None:
                                    ttft_ms = (time.monotonic() - t_req) * 1000.0
                                self._write_stream_client(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")

                                sse_buf += utf8_dec.decode(chunk, final=False)
                                while "\n" in sse_buf:
                                    line, sse_buf = sse_buf.split("\n", 1)
                                    _consume_sse_line(line)
                            sse_buf += utf8_dec.decode(b"", final=True)
                            if sse_buf.strip():
                                _consume_sse_line(sse_buf)
                            pending_stream_eof = True
                            assistant_reply = "".join(reply_parts)
                            assistant_reasoning = "".join(reason_parts)
                            if stream_inband_error:
                                upstream_status = 502
                                STATE.inc("requests_errors", 1)
                                stream_complete = False
                            else:
                                stream_complete = True
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                STATE.mark_backend(cur_target, False)
                sibling = "muse" if cur_target == "qwen4" else "qwen4"
                if not headers_sent and sibling not in tried and STATE.backend_alive(sibling, force=True):
                    retry_sibling = True
                    STATE.inc("failovers", 1)
                    print(f"[failover] {cur_target} unreachable ({e}), retrying on {sibling}", flush=True)
                elif not headers_sent:
                    STATE.inc("requests_errors", 1)
                    if gate_held:
                        STATE.gpu_gate.release_fg(cur_target)
                        gate_held = False
                    self._send_json(502, {"error": {"message": f"Upstream {cur_target} connect error: {e}", "type": "server_error"}})
            except (_ClientDisconnectError, BrokenPipeError, ConnectionResetError):
                upstream_status = 499
            except Exception as e:
                upstream_status = 502
                STATE.inc("requests_errors", 1)
                err_counted = True
                if gate_held:
                    STATE.gpu_gate.release_fg(cur_target)
                    gate_held = False
                if not headers_sent:
                    try:
                        self._send_json(502, {"error": {"message": f"Upstream {cur_target} error: {e}", "type": "server_error"}})
                    except Exception:
                        pass
                elif is_stream:
                    # Emit clean SSE error frame + chunk terminator instead of corrupting headers
                    try:
                        err_sse = f"\n\ndata: {json.dumps({'error': {'message': str(e), 'type': 'server_error'}})}\n\ndata: [DONE]\n\n".encode("utf-8")
                        self._write_stream_client(f"{len(err_sse):x}\r\n".encode("ascii") + err_sse + b"\r\n0\r\n\r\n")
                    except Exception:
                        pass
            finally:
                if gate_held:
                    STATE.gpu_gate.release_fg(cur_target)

            if retry_sibling:
                cur_target = "muse" if cur_target == "qwen4" else "qwen4"
                cur_reason = f"failover_{cur_target}"
                continue

            # Record telemetry & update session state (only count committed outcomes)
            req_model_l = req_model.lower()
            if headers_sent:
                STATE.inc("routed_qwen4" if cur_target == "qwen4" else "routed_muse", 1)
                if upstream_status >= 400 and upstream_status != 499 and not stream_inband_error and not err_counted:
                    STATE.inc("requests_errors", 1)
                if req_model_l in DIRECT_QWEN4_MODELS:
                    STATE.inc("explicit_qwen4", 1)
                elif req_model_l in DIRECT_MUSE_MODELS:
                    STATE.inc("explicit_muse", 1)
                if cur_reason.startswith("jev_nsfw_muse"):
                    STATE.inc("nsfw_routed_muse", 1)
                elif cur_reason in ("muse_affinity_warm", "muse_nsfw_affinity"):
                    STATE.inc("affinity_kept_muse", 1)
                if cur_target == "muse" and hit_shadow_warmup and upstream_status == 200 and not stream_inband_error:
                    STATE.inc("warmup_hits_on_escalation", 1)

            total_ms = (time.monotonic() - t_req) * 1000.0
            pt = usage_info.get("prompt_tokens") if isinstance(usage_info, dict) else None
            ct = ((usage_info.get("prompt_tokens_details") or {}).get("cached_tokens")) if isinstance(usage_info, dict) else None
            cp = usage_info.get("completion_tokens") if isinstance(usage_info, dict) else None
            if pt is None and osmos_prompt_info:
                pt = osmos_prompt_info.get("prompt_tokens")
                ct = osmos_prompt_info.get("reused")

            STATE.record_route({
                "ts": time.strftime("%H:%M:%S"),
                "sid": session_key[:8],
                "target": cur_target,
                "model": fwd["model"],
                "reason": cur_reason,
                "effort": effort_chosen or "-",
                "jev_ms": round(jev_ms, 1),
                "gate_ms": round(gate_wait_ms, 1),
                "ttft_ms": round(ttft_ms or total_ms, 1),
                "total_ms": round(total_ms, 1),
                "status": upstream_status,
                "warmed": bool(cur_target == "muse" and muse_was_warmed),
                "prompt_tokens": pt,
                "cached_tokens": ct,
                "completion_tokens": cp,
            })

            if upstream_status == 200 and stream_complete:
                is_auto_req = req_model_l not in DIRECT_QWEN4_MODELS and req_model_l not in DIRECT_MUSE_MODELS
                req_tools = fwd.get("tools")
                req_rf = fwd.get("response_format")
                assistant_msg: dict[str, Any] | None = None
                # Skip empty-content non-tool turns (e.g. max_tokens hit mid-thought) to match client chat history
                if not stream_has_tool_calls and (assistant_reply or assistant_tool_calls):
                    assistant_msg = {"role": "assistant", "content": assistant_reply}
                    if assistant_reasoning:
                        assistant_msg["reasoning_content"] = assistant_reasoning
                    if assistant_tool_calls:
                        assistant_msg["tool_calls"] = assistant_tool_calls
                if cur_target == "muse":
                    next_msgs = list(messages) + ([assistant_msg] if assistant_msg else [])
                    phash = hash_messages_prefix(
                        next_msgs, len(next_msgs), tools=req_tools, response_format=req_rf, include_reasoning=True
                    )
                    phash_plain = hash_messages_prefix(
                        next_msgs, len(next_msgs), tools=req_tools, response_format=req_rf, include_reasoning=False
                    )
                    jev_evaluated = cur_reason.startswith(
                        ("jev_nsfw_muse", "jev_muse_deep", "jev_think_muse")
                    ) or cur_reason in ("muse_nsfw_affinity", "muse_affinity_warm")
                    sticky_nsfw_update: bool | None = (
                        (cur_reason.startswith("jev_nsfw_muse") or cur_reason == "muse_nsfw_affinity")
                        if jev_evaluated
                        else None
                    )
                    STATE.sessions.update_after_fg(
                        session_key,
                        "muse",
                        effort=effort_chosen,
                        warmed_msgs=len(next_msgs),
                        prefix_hash=phash,
                        prefix_hash_plain=phash_plain,
                        sticky_nsfw=sticky_nsfw_update,
                        first_msg_sig=meta["first_msg_sig"],
                    )
                else:
                    STATE.sessions.update_after_fg(session_key, "qwen4", first_msg_sig=meta["first_msg_sig"])
                    # Shadow-warm only for auto sessions, never on explicit qwen4 or after tool_calls
                    if (
                        is_auto_req
                        and cfg["shadow_warmup"]
                        and not no_warmup
                        and assistant_msg is not None
                        and not assistant_tool_calls
                        and not stream_has_tool_calls
                        and STATE.backend_alive("muse")
                    ):
                        warm_msgs, _ = _normalize_messages_for_backend(
                            list(messages) + [assistant_msg], map_developer_to_system=False
                        )
                        warm_chars = meta["total_chars"] + len(assistant_reply) + len(assistant_reasoning)
                        warm_tools = None if body.get("tool_choice") == "none" else req_tools
                        if cfg["warmup_min_chars"] <= warm_chars <= cfg["warmup_max_chars"]:
                            phash = hash_messages_prefix(
                                warm_msgs, len(warm_msgs), tools=warm_tools, response_format=req_rf, include_reasoning=True
                            )
                            phash_plain = hash_messages_prefix(
                                warm_msgs, len(warm_msgs), tools=warm_tools, response_format=req_rf, include_reasoning=False
                            )
                            cur_snap = STATE.sessions.snapshot(session_key)
                            if (
                                cur_snap.muse_warmed_msgs < len(warm_msgs)
                                or cur_snap.muse_warmed_prefix_hash != phash
                            ):
                                eff_w = cfg["warmup_effort"]
                                STATE.inc("warmups_scheduled", 1)
                                STATE.sessions.schedule_warmup(
                                    session_key,
                                    cfg["warmup_delay_s"],
                                    lambda sk=session_key, wm=warm_msgs, wc=warm_chars, ef=eff_w, ph=phash, php=phash_plain, fms=meta["first_msg_sig"], tl=warm_tools, rf=req_rf: STATE.run_shadow_warmup(
                                        sk, wm, wc, ef, ph, prefix_hash_plain=php, first_msg_sig=fms, tools=tl, response_format=rf
                                    ),
                                )

            # Flush final response / chunked EOF AFTER committing session & stats (happens-before for Turn N+1,
            # while GpuGate is already released so slow clients never stall GPU scheduling).
            if pending_nonstream_send is not None:
                sc, rb, ct_ = pending_nonstream_send
                self._send_bytes(sc, rb, ct_, extra_headers)
            elif pending_stream_eof:
                try:
                    self._write_stream_client(b"0\r\n\r\n")
                except _ClientDisconnectError:
                    pass

            print(
                f"[route] sid={session_key[:8]} req={req_model} -> {cur_target}({fwd['model']}) "
                f"reason={cur_reason} effort={effort_chosen or '-'} jev={jev_ms:.1f}ms "
                f"gate={gate_wait_ms:.1f}ms ttft={(ttft_ms or total_ms):.0f}ms total={total_ms:.0f}ms "
                f"status={upstream_status} warm={int(cur_target == 'muse' and muse_was_warmed)}",
                flush=True,
            )
            return


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, server_address: tuple[str, int], RequestHandlerClass: Any, bind_and_activate: bool = True) -> None:
        host, port = server_address
        bind_host = host.strip()
        if bind_host.startswith("[") and bind_host.endswith("]"):
            bind_host = bind_host[1:-1]
        if ":" in bind_host:
            self.address_family = socket.AF_INET6
        self._conn_sem = threading.BoundedSemaphore(MAX_CONCURRENT_CONNS)
        super().__init__((bind_host, port), RequestHandlerClass, bind_and_activate=bind_and_activate)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._conn_sem.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_sem.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()


def main() -> None:
    srv = ReusableThreadingHTTPServer((HOST, PORT), RouterHandler)

    def _shutdown(signum: int, _frame: Any) -> None:
        # Keep signal handler lock-free: set shutdown flag & unblock serve_forever(); finally runs STATE.shutdown()
        STATE._shutting_down.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    cfg = STATE.cfg.snapshot()
    print(
        f"[z13-router] v{VERSION} listening on http://{HOST}:{PORT} | "
        f"Jev={JEV_URL} | Qwen4={QWEN4_BASE} | Muse={MUSE_BASE} | "
        f"warmup={cfg['shadow_warmup']} (min={cfg['warmup_min_chars']}, max={cfg['warmup_max_chars']}, "
        f"delay={cfg['warmup_delay_s']}s, effort={cfg['warmup_effort']}) | guard_block={cfg['block_destructive']}",
        flush=True,
    )
    try:
        srv.serve_forever()
    finally:
        STATE.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
