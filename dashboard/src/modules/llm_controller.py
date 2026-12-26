import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _safe_port_env(key, default):
    raw = os.environ.get(key)
    try:
        p = int(str(raw).strip())
        return p if 1 <= p <= 65535 else default
    except (TypeError, ValueError):
        return default


LLM_CONTAINER = os.environ.get("Z13_LLM_CONTAINER", "gufo-flashnext")
LLM_API_PORT = _safe_port_env("Z13_LLM_PORT", 8080)
LLM_ROUTER_PORT = _safe_port_env("Z13_ROUTER_PORT", 8082)
LLM_MODEL_ID = os.environ.get("Z13_QWEN4_MODEL", "qwen4-35b-a3b")
LLM_STOP_TIMEOUT = 60  # seconds; clean KFD/GTT unload before stop
LLM_CACHE_DIR = Path(os.environ.get("Z13_LLM_CACHE_DIR", str(Path.home() / "gufo-cache-qwen4")))


def _read_int(path):
    try:
        return int(Path(path).read_text().strip())
    except Exception:
        return None


def _read_str(path):
    try:
        return Path(path).read_text().strip()
    except Exception:
        return None


class LLMController:
    """Start/stop, metrics, logs, and quick-bench controller for the local gufo LLM container."""

    def __init__(self, notifier):
        self.notifier = notifier
        self._sudo_denied = False
        self.available = self.check_available()
        self._meta_cache = None
        self._meta_ts = 0.0

    def refresh_availability(self):
        self.available = self.check_available()
        return self.available

    def check_available(self):
        if not shutil.which("docker"):
            return False
        result = self._run_docker(
            ["inspect", "-f", "{{.State.Running}}", LLM_CONTAINER], timeout=5, allow_sudo=False
        )
        return bool(result and result.returncode == 0)

    def _run_docker(self, args, timeout=15, allow_sudo=True):
        docker_bin = shutil.which("docker")
        if not docker_bin:
            return None
        try:
            result = subprocess.run(
                [docker_bin] + args, capture_output=True, text=True, timeout=timeout
            )
        except Exception:
            result = None
        if result is not None and result.returncode == 0:
            return result
        err_txt = ((result.stderr or "") + "\n" + (result.stdout or "")).lower() if result else ""
        if "permission denied" in err_txt or "got permission" in err_txt:
            if not allow_sudo and self._sudo_denied:
                return result
            try:
                sudo_res = subprocess.run(
                    ["sudo", "-n", docker_bin] + args, capture_output=True, text=True, timeout=timeout
                )
                if sudo_res.returncode == 0:
                    self._sudo_denied = False
                    return sudo_res
                self._sudo_denied = True
            except Exception:
                self._sudo_denied = True
        return result

    def _result_error(self, result):
        if result is None:
            return "Unable to execute docker"
        return result.stderr.strip() or result.stdout.strip() or "Unknown error"

    def is_running(self):
        result = self._run_docker(
            ["inspect", "-f", "{{.State.Running}}", LLM_CONTAINER], timeout=5
        )
        if result and result.returncode == 0:
            return result.stdout.strip().lower() == "true"
        return False

    def get_health(self):
        """Return (ok, detail) from gufo's /ready (v0.43+) or /health endpoint."""
        for ep in ("/ready", "/health"):
            try:
                with _LOCAL_OPENER.open(
                    f"http://127.0.0.1:{LLM_API_PORT}{ep}", timeout=2
                ) as resp:
                    if resp.status == 200:
                        raw = resp.read().decode("utf-8", "replace").strip()
                        if not raw:
                            return True, "ok"
                        try:
                            body = json.loads(raw)
                            st = body.get("status", "ok")
                            return st in ("ok", "ready", True), str(st)
                        except Exception:
                            return True, raw[:32]
            except Exception:
                continue
        return False, ""

    def get_engine_meta(self, force=False):
        """Inspect container for gufo version, speculative mode (DFlash2/MTP), and HW flags."""
        now = time.monotonic()
        if not force and self._meta_cache and (now - self._meta_ts) < 30.0:
            return self._meta_cache
        meta = {
            "version": None,
            "spec_mode": "AR",
            "hw_queues_1": False,
            "npu_passed": False,
            "restart_policy": None,
            "model_id": LLM_MODEL_ID,
            "cache_dir": None,
        }
        res = self._run_docker(["inspect", LLM_CONTAINER], timeout=5)
        if res and res.returncode == 0:
            try:
                info = json.loads(res.stdout)[0]
                cfg = info.get("Config", {})
                hcfg = info.get("HostConfig", {})
                cmd_list = cfg.get("Cmd") or []
                cmd = " ".join(cmd_list)
                if "dflash2" in cmd.lower():
                    meta["spec_mode"] = "DFlash2"
                elif "--speculative mtp" in cmd.lower():
                    meta["spec_mode"] = "MTP"
                for idx, tok in enumerate(cmd_list[:-1]):
                    if tok == "--served-model-name":
                        meta["model_id"] = cmd_list[idx + 1]
                        break
                for mnt in info.get("Mounts") or []:
                    if mnt.get("Destination") == "/cache" and mnt.get("Source"):
                        meta["cache_dir"] = mnt["Source"]
                        break
                envs = cfg.get("Env") or []
                meta["hw_queues_1"] = any(e == "GPU_MAX_HW_QUEUES=1" for e in envs)
                devs = hcfg.get("Devices") or []
                meta["npu_passed"] = any("accel" in (d.get("PathOnHost") or "") for d in devs)
                meta["restart_policy"] = (hcfg.get("RestartPolicy") or {}).get("Name")
                if info.get("State", {}).get("Running"):
                    vres = self._run_docker(["exec", LLM_CONTAINER, "gufo", "--version"], timeout=5)
                    if vres and vres.returncode == 0:
                        for p in vres.stdout.strip().split():
                            if p[0].isdigit() and "." in p:
                                meta["version"] = f"v{p}"
                                break
            except Exception:
                pass
        self._meta_cache = meta
        self._meta_ts = now
        return meta

    def get_status_text(self):
        if not self.available:
            return "gufo container not found"
        if not self.is_running():
            return "Stopped"
        ok, _ = self.get_health()
        meta = self.get_engine_meta()
        tag = f"{meta['version']} · {meta['spec_mode']}" if meta.get("version") else meta.get("spec_mode", "")
        prefix = f"{tag} · " if tag else ""
        return f"{prefix}Serving :{LLM_API_PORT}" if ok else f"{prefix}Loading :{LLM_API_PORT}"

    def _action(self, verb, past, args, timeout):
        self._sudo_denied = False
        if not self.available:
            self.notifier.notify(
                "AI Engine",
                f"Container {LLM_CONTAINER} not found on this device.",
                "warning",
                4000,
            )
            return False
        model_label = self.get_engine_meta().get("model_id") or LLM_MODEL_ID
        self.notifier.notify("AI Engine", f"{verb} {model_label}…", "info", 2000)
        result = self._run_docker(args, timeout=timeout)
        self._meta_cache = None
        if result and result.returncode == 0:
            self.notifier.notify("AI Engine", f"{model_label} {past}", "success", 3000)
            return True
        self.notifier.notify_error("AI Engine", self._result_error(result))
        return False

    def start(self):
        return self._action("Starting", "started", ["start", LLM_CONTAINER], timeout=120)

    def stop(self):
        return self._action(
            "Stopping",
            "stopped",
            ["stop", "-t", str(LLM_STOP_TIMEOUT), LLM_CONTAINER],
            timeout=180,
        )

    def restart(self):
        return self._action(
            "Restarting",
            "restarted",
            ["restart", "-t", str(LLM_STOP_TIMEOUT), LLM_CONTAINER],
            timeout=300,
        )

    def get_logs(self, lines=120):
        result = self._run_docker(["logs", "--tail", str(lines), LLM_CONTAINER], timeout=10)
        if result and result.returncode == 0:
            return (result.stdout or "") + (result.stderr or "")
        return ""

    # ------------------------------------------------------------------
    # Runtime metrics (call from worker thread)
    # ------------------------------------------------------------------
    def _http_json(self, path, timeout=3):
        try:
            with _LOCAL_OPENER.open(
                f"http://127.0.0.1:{LLM_API_PORT}{path}", timeout=timeout
            ) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:
            return None

    def _read_gpu_hw(self):
        gtt_used = gtt_total = gpu_busy = apu_power = None
        try:
            for card in sorted(Path("/sys/class/drm").glob("card*")):
                if not re.fullmatch(r"card\d+", card.name):
                    continue
                dev = card / "device"
                used = _read_int(dev / "mem_info_gtt_used")
                total = _read_int(dev / "mem_info_gtt_total")
                if used is not None and total:
                    gtt_used = used / (1024 ** 3)
                    gtt_total = total / (1024 ** 3)
                    gpu_busy = _read_int(dev / "gpu_busy_percent")
                    break
            for h in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
                if _read_str(h / "name") == "amdgpu":
                    p = _read_int(h / "power1_average")
                    if p is None:
                        p = _read_int(h / "power1_input")
                    if p is not None:
                        apu_power = p / 1_000_000.0
                    break
        except Exception:
            pass
        return gtt_used, gtt_total, gpu_busy, apu_power

    def _read_disk_cache_gib(self, cache_dir=None):
        try:
            root = Path(cache_dir) if cache_dir else LLM_CACHE_DIR
            if not root.exists():
                return None
            total = 0
            for f in root.rglob("*"):
                try:
                    if f.is_file():
                        total += f.stat().st_size
                except OSError:
                    continue
            return total / (1024 ** 3)
        except Exception:
            return None

    def get_active_model_id(self):
        models = self._http_json("/v1/models", timeout=3)
        try:
            mid = models["data"][0].get("id")
            if mid:
                return mid
        except Exception:
            pass
        return self.get_engine_meta().get("model_id") or LLM_MODEL_ID

    def get_metrics(self):
        meta = self.get_engine_meta()
        gtt_used, gtt_total, gpu_busy, apu_power = self._read_gpu_hw()
        out = {
            "running": self.is_running(),
            "model": meta.get("model_id") or LLM_MODEL_ID,
            "engine_version": meta.get("version"),
            "spec_mode": meta.get("spec_mode", "AR"),
            "hw_queues_1": meta.get("hw_queues_1", False),
            "npu_passed": meta.get("npu_passed", False),
            "context_length": None,
            "status": "stopped",
            "processing": None,
            "deferred": None,
            "kv_ratio": None,
            "prompt_total": None,
            "prompt_cached_total": None,
            "cache_hit_pct": None,
            "predict_total": None,
            "prompt_tps": None,
            "predict_tps": None,
            "spec_drafts": None,
            "spec_draft_tokens": None,
            "spec_accepted_tokens": None,
            "spec_accept_pct": None,
            "spec_tok_per_round": None,
            "device_lost_total": None,
            "cpu_pct": None,
            "mem_used": None,
            "gtt_used_gib": gtt_used,
            "gtt_total_gib": gtt_total,
            "gpu_busy_pct": gpu_busy,
            "apu_power_w": apu_power,
            "disk_cache_gib": self._read_disk_cache_gib(meta.get("cache_dir")),
            "uptime_secs": None,
            "restarts": None,
        }
        if not out["running"]:
            return out

        ok, _ = self.get_health()
        out["status"] = "serving" if ok else "loading"

        models = self._http_json("/v1/models")
        try:
            entry = models["data"][0]
            out["model"] = entry.get("id", LLM_MODEL_ID)
            out["context_length"] = entry.get("context_length")
        except Exception:
            pass

        try:
            with _LOCAL_OPENER.open(
                f"http://127.0.0.1:{LLM_API_PORT}/metrics", timeout=3
            ) as resp:
                for line in resp.read().decode("utf-8", "replace").splitlines():
                    if line.startswith("#") or " " not in line:
                        continue
                    key, _, val = line.partition(" ")
                    try:
                        num = float(val)
                    except ValueError:
                        continue
                    if key.endswith("requests_processing"):
                        out["processing"] = int(num)
                    elif key.endswith("requests_deferred"):
                        out["deferred"] = int(num)
                    elif key.endswith("kv_cache_usage_ratio"):
                        out["kv_ratio"] = num
                    elif key.endswith("prompt_tokens_total"):
                        out["prompt_total"] = int(num)
                    elif key.endswith("prompt_tokens_cached_total"):
                        out["prompt_cached_total"] = int(num)
                    elif key.endswith("tokens_predicted_total"):
                        out["predict_total"] = int(num)
                    elif key.endswith("prompt_tokens_seconds"):
                        out["prompt_tps"] = num
                    elif key.endswith("predicted_tokens_seconds"):
                        out["predict_tps"] = num
                    elif key.endswith("spec_decode_num_drafts_total"):
                        out["spec_drafts"] = int(num)
                    elif key.endswith("spec_decode_num_draft_tokens_total"):
                        out["spec_draft_tokens"] = int(num)
                    elif key.endswith("spec_decode_num_accepted_tokens_total"):
                        out["spec_accepted_tokens"] = int(num)
                    elif key.endswith("device_lost_total"):
                        out["device_lost_total"] = int(num)
        except Exception:
            pass

        if out["prompt_total"] is not None and out["prompt_cached_total"] is not None:
            denom = out["prompt_total"] + out["prompt_cached_total"]
            if denom > 0:
                out["cache_hit_pct"] = 100.0 * out["prompt_cached_total"] / denom

        if out["spec_draft_tokens"] and out["spec_accepted_tokens"] is not None:
            out["spec_accept_pct"] = 100.0 * out["spec_accepted_tokens"] / out["spec_draft_tokens"]
        if out["spec_drafts"] and out["spec_accepted_tokens"] is not None:
            out["spec_tok_per_round"] = 1.0 + (out["spec_accepted_tokens"] / out["spec_drafts"])

        stats = self._run_docker(
            ["stats", "--no-stream", "--format", "{{.CPUPerc}}\t{{.MemUsage}}", LLM_CONTAINER],
            timeout=10,
        )
        if stats and stats.returncode == 0:
            parts = stats.stdout.strip().split("\t")
            if len(parts) == 2:
                out["cpu_pct"] = parts[0].strip()
                out["mem_used"] = parts[1].strip()

        insp = self._run_docker(
            ["inspect", "-f", "{{.State.StartedAt}}\t{{.RestartCount}}", LLM_CONTAINER],
            timeout=5,
        )
        if insp and insp.returncode == 0:
            parts = insp.stdout.strip().split("\t")
            if len(parts) == 2:
                try:
                    started_str = parts[0].strip().rstrip("Z")
                    if "." in started_str:
                        head, frac = started_str.split(".", 1)
                        started_str = f"{head}.{frac[:6]}"
                    started = datetime.fromisoformat(started_str).replace(tzinfo=timezone.utc)
                    out["uptime_secs"] = max(0, int((datetime.now(timezone.utc) - started).total_seconds()))
                except Exception:
                    pass
                try:
                    out["restarts"] = int(parts[1].strip())
                except ValueError:
                    pass
        return out

    def run_quick_bench(self):
        """Run a short greedy 128-token generation (via z13-router GpuGate when up, else direct :8080)."""
        import socket
        from modules.ops_controller import RouterController
        model_id = self.get_active_model_id()
        rtr_port = RouterController()._port()
        use_router = False
        try:
            with socket.create_connection(("127.0.0.1", rtr_port), timeout=0.4):
                use_router = True
        except OSError:
            use_router = False
        target_port = rtr_port if use_router else LLM_API_PORT
        payload = json.dumps({
            "model": model_id,
            "max_tokens": 128,
            "temperature": 0,
            "reasoning_effort": "none",
            "messages": [{
                "role": "user",
                "content": "Write a concise Python quicksort implementation in ~15 lines with brief comments.",
            }],
        }).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if use_router:
            headers["X-Z13-No-Warmup"] = "1"
        req = urllib.request.Request(
            f"http://127.0.0.1:{target_port}/v1/chat/completions",
            data=payload,
            headers=headers,
            method="POST",
        )
        with _LOCAL_OPENER.open(req, timeout=60) as resp:
            routed_target = resp.headers.get("X-Z13-Target")
            if use_router and routed_target and routed_target.lower() != "qwen4":
                raise RuntimeError(f"router failed over bench request to '{routed_target}' instead of qwen4")
            data = json.loads(resp.read().decode("utf-8", "replace"))
        t = data.get("timings") or {}
        u = data.get("usage") or {}
        g = u.get("gufo") or {}
        return {
            "decode_tps": t.get("predicted_per_second") or u.get("completion_tokens_per_second"),
            "prefill_tps": t.get("prompt_per_second") or u.get("prompt_tokens_per_second"),
            "ttft_ms": g.get("ttft_ms"),
            "tokens": t.get("predicted_n") or u.get("completion_tokens"),
            "draft_n": t.get("draft_n") or u.get("draft_tokens"),
            "draft_acc": t.get("draft_n_accepted") or u.get("draft_tokens_accepted"),
            "cache_hit": g.get("cache_hit"),
        }
