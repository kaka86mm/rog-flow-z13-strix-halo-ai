"""
Ops & Maintenance Controllers for Strix Halo Command Center (v8.8.6)
Provides live telemetry, diagnostics, and maintenance actions for:
  - Z13 Smart Router Gateway (z13-router.service, :8082)
  - Muse Glimmer 1.5 30B (osmos-muse-glimmer.service, :8081)
  - Jev / System One NPU Decision Server (FastFlowLM / flm-decision.service, :52625)
  - Optional: Clash / Mihomo Proxy Core (verge-mihomo.service, auto-hidden if not installed)
  - Optional: NodeBabyLink Mesh (owjdxb.service, auto-hidden if not installed)
  - System Ops (z13-router, osmos-muse-glimmer, z13ctl, z13-refresh, memory/NPU/gufo/Muse/Router diagnostics)
"""
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

def _safe_port_env(key, default, fallback_key=None):
    raw = os.environ.get(key)
    if (raw is None or not str(raw).strip()) and fallback_key:
        raw = os.environ.get(fallback_key)
    try:
        p = int(str(raw).strip())
        return p if 1 <= p <= 65535 else default
    except (TypeError, ValueError):
        return default


def _parse_env_file(path: Path):
    vals = {}
    try:
        if not path.is_file():
            return vals
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
                if "=" not in line:
                    continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if len(v) >= 2 and v[0] in ('"', "'"):
                end = v.find(v[0], 1)
                v = v[1:end] if end != -1 else v[1:]
            else:
                v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
            if k and v:
                vals[k] = v
    except Exception:
        pass
    return vals


_OPS_DIR = Path(os.environ.get("Z13_OPS_DIR", os.environ.get("OPS_DIR", str(Path.home() / "gufo-ops"))))
_ROUTER_PORT = _safe_port_env("Z13_ROUTER_PORT", 8082, fallback_key="Z13_PORT")
_MUSE_PORT = _safe_port_env("Z13_MUSE_PORT", 8081)
_LLM_PORT = _safe_port_env("Z13_LLM_PORT", 8080)
_JEV_PORT = _safe_port_env("Z13_JEV_PORT", 52625)
_LLM_CONTAINER = os.environ.get("Z13_LLM_CONTAINER", "gufo-flashnext")


def _unit_installed(unit, *, user=False):
    """Fast check whether a systemd unit file exists on this host."""
    if user:
        xdg = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "systemd" / "user" / unit
        if xdg.exists() or (Path("/etc/systemd/user") / unit).exists() or (Path("/usr/lib/systemd/user") / unit).exists():
            return True
        rc, out, _ = _run(["systemctl", "--user", "list-unit-files", unit, "--no-legend"], timeout=3)
        return rc == 0 and unit in (out or "")
    for base in (Path("/etc/systemd/system"), Path("/usr/lib/systemd/system"), Path("/lib/systemd/system")):
        if (base / unit).exists():
            return True
    rc, out, _ = _run(["systemctl", "list-unit-files", unit, "--no-legend"], timeout=3)
    return rc == 0 and unit in (out or "")


ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(s):
    return ANSI_RE.sub("", s or "")


def _run(cmd, timeout=15, env=None):
    """Run a subprocess safely with bounded timeout; never raises on non-zero exit."""
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except Exception as e:
        return 1, "", str(e)


def _fmt_bytes(n):
    if n is None:
        return "--"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.1f} PB"


def _tcp_open(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except Exception:
        return False


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP client over a Unix domain socket (used for Mihomo controller API)."""

    def __init__(self, sock_path, timeout=4.0):
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._sock_path)
        self.sock = sock


# =============================================================================
# 1. Clash (verge-mihomo) Maintenance Controller
# =============================================================================
class ClashController:
    SERVICE = "verge-mihomo.service"
    SOCK_PATH = "/tmp/verge/verge-mihomo.sock"
    CONFIG_DIR = Path.home() / ".local/share/io.github.clash-verge-rev.clash-verge-rev"
    CONFIG_FILE = CONFIG_DIR / "clash-verge.yaml"
    GUI_BIN = "/usr/bin/clash-verge"
    PREFERRED_GROUPS = ("Proxies", "Proxy", "PROXY", "节点选择", "手动切换", "Final")

    def __init__(self, notifier=None):
        self.notifier = notifier
        self._installed_cache = None

    def is_installed(self):
        if self._installed_cache is None:
            self._installed_cache = bool(
                _unit_installed(self.SERVICE, user=False)
                or os.path.exists(self.SOCK_PATH)
                or os.path.exists(self.GUI_BIN)
            )
        return self._installed_cache

    def _read_secret(self):
        try:
            with open(self.CONFIG_FILE, "r", encoding="utf-8", errors="ignore") as f:
                for _ in range(80):
                    line = f.readline()
                    if not line:
                        break
                    m = re.match(r"^\s*secret\s*:\s*['\"]?([^'\"\r\n#]+)['\"]?", line)
                    if m:
                        return m.group(1).strip()
        except Exception:
            pass
        return ""

    def _api(self, method, path, body=None, timeout=4.0):
        if not os.path.exists(self.SOCK_PATH):
            return False, None, "unix socket not found"
        conn = None
        try:
            conn = _UnixHTTPConnection(self.SOCK_PATH, timeout=timeout)
            headers = {"Host": "localhost"}
            secret = self._read_secret()
            if secret:
                headers["Authorization"] = f"Bearer {secret}"
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            ok = 200 <= resp.status < 300
            data = None
            if raw.strip():
                try:
                    data = json.loads(raw)
                except Exception:
                    data = raw
            return ok, data, "" if ok else f"HTTP {resp.status}: {raw[:160]}"
        except Exception as e:
            return False, None, str(e)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def is_active(self):
        rc, out, _ = _run(["systemctl", "is-active", self.SERVICE], timeout=3)
        return rc == 0 and out == "active"

    def get_status(self):
        active = self.is_active()
        info = {
            "active": active,
            "state": "running" if active else "stopped",
            "version": "--",
            "mode": "--",
            "mixed_port": 7897,
            "port_open": False,
            "conns": 0,
            "upload": "--",
            "download": "--",
            "primary_group": None,
            "primary_now": "--",
            "resolved_node": "--",
            "selectors": {},
            "sub_info": [],
            "summary": "Stopped",
            "error": "",
        }
        if not active:
            return info

        ok_v, v_data, err_v = self._api("GET", "/version", timeout=2.5)
        if ok_v and isinstance(v_data, dict):
            info["version"] = v_data.get("version", "--")
        elif err_v:
            info["error"] = err_v

        ok_c, c_data, _ = self._api("GET", "/configs", timeout=2.5)
        if ok_c and isinstance(c_data, dict):
            info["mode"] = str(c_data.get("mode", "rule")).lower()
            mp = c_data.get("mixed-port") or 7897
            info["mixed_port"] = int(mp)

        info["port_open"] = _tcp_open("127.0.0.1", info["mixed_port"], timeout=1.0)

        ok_conn, conn_data, _ = self._api("GET", "/connections", timeout=2.5)
        if ok_conn and isinstance(conn_data, dict):
            info["conns"] = len(conn_data.get("connections") or [])
            info["upload"] = _fmt_bytes(conn_data.get("uploadTotal", 0))
            info["download"] = _fmt_bytes(conn_data.get("downloadTotal", 0))

        ok_p, p_data, _ = self._api("GET", "/proxies", timeout=3.0)
        if ok_p and isinstance(p_data, dict):
            proxies = p_data.get("proxies", {})
            selectors = {}
            for name, meta in proxies.items():
                if not isinstance(meta, dict):
                    continue
                if meta.get("type") == "Selector":
                    all_list = meta.get("all") or []
                    selectors[name] = {
                        "now": meta.get("now", ""),
                        "all": all_list,
                    }
            info["selectors"] = selectors

            # Extract optional Traffic/Expire info lines if present in GLOBAL
            for item in (selectors.get("GLOBAL", {}).get("all") or []):
                if any(k in item for k in ("Traffic:", "Expire:", "剩余流量", "套餐到期")):
                    info["sub_info"].append(item)

            primary = None
            for cand in self.PREFERRED_GROUPS:
                if cand in selectors:
                    primary = cand
                    break
            if primary is None and selectors:
                non_global = [k for k in selectors if k != "GLOBAL"]
                primary = non_global[0] if non_global else "GLOBAL"

            if primary:
                info["primary_group"] = primary
                now = selectors[primary]["now"]
                info["primary_now"] = now
                # Follow nested selector chain to the resolved leaf proxy node
                cur = now
                seen = {primary}
                while cur in selectors and cur not in seen:
                    seen.add(cur)
                    cur = selectors[cur]["now"]
                info["resolved_node"] = cur or now

        mode_disp = info["mode"].title() if info["mode"] != "--" else "?"
        if info["port_open"]:
            node_short = info["primary_now"]
            if len(node_short) > 16:
                node_short = node_short[:15] + "…"
            info["summary"] = f"{mode_disp} · :{info['mixed_port']} · {node_short}"
            info["state"] = "serving"
        else:
            info["summary"] = f"Active · :{info['mixed_port']} closed"
            info["state"] = "warning"
        return info

    def service_action(self, action):
        if action not in ("start", "stop", "restart"):
            return False, "invalid action"
        rc, _, err = _run(["sudo", "-n", "systemctl", action, self.SERVICE], timeout=20)
        ok = rc == 0
        if self.notifier:
            self.notifier.notify(
                "Clash (Mihomo)",
                f"{action.title()} {'succeeded' if ok else 'failed: ' + err}",
                "success" if ok else "error",
                3000,
            )
        return ok, "" if ok else err

    def set_mode(self, mode):
        mode = mode.lower()
        if mode not in ("rule", "global", "direct"):
            return False, "invalid mode"
        ok, _, err = self._api("PATCH", "/configs", {"mode": mode}, timeout=4.0)
        if self.notifier:
            self.notifier.notify(
                "Clash Mode",
                f"Switched to {mode.title()}" if ok else f"Failed: {err}",
                "success" if ok else "error",
                2500,
            )
        return ok, err

    def select_proxy(self, group, node):
        q_group = urllib.parse.quote(group, safe="")
        ok, _, err = self._api("PUT", f"/proxies/{q_group}", {"name": node}, timeout=4.0)
        if self.notifier:
            self.notifier.notify(
                f"Clash [{group}]",
                f"→ {node}" if ok else f"Switch failed: {err}",
                "success" if ok else "error",
                2500,
            )
        return ok, err

    def reload_config(self):
        ok, _, err = self._api(
            "PUT",
            "/configs?force=true",
            {"path": str(self.CONFIG_FILE)},
            timeout=8.0,
        )
        if self.notifier:
            self.notifier.notify(
                "Clash Reload",
                "Config hot-reloaded" if ok else f"Reload failed: {err}",
                "success" if ok else "error",
                3000,
            )
        return ok, err

    def flush_caches_and_conns(self):
        msgs = []
        ok_f, _, _ = self._api("POST", "/cache/fakeip/flush", timeout=4.0)
        if ok_f:
            msgs.append("FakeIP")
        ok_d, _, _ = self._api("POST", "/cache/dns/flush", timeout=4.0)
        if ok_d:
            msgs.append("DNS")
        ok_c, _, _ = self._api("DELETE", "/connections", timeout=4.0)
        if ok_c:
            msgs.append("Connections")
        ok = bool(msgs)
        summary = "Flushed: " + ", ".join(msgs) if ok else "Flush failed (core unreachable)"
        if self.notifier:
            self.notifier.notify("Clash Maintenance", summary, "success" if ok else "warning", 3000)
        return ok, summary

    def test_connectivity(self):
        st = self.get_status()
        port = st.get("mixed_port", 7897)
        if not st.get("port_open"):
            return False, f"Proxy port 127.0.0.1:{port} is not listening"
        proxy_handler = urllib.request.ProxyHandler({
            "http": f"http://127.0.0.1:{port}",
            "https": f"http://127.0.0.1:{port}",
        })
        opener = urllib.request.build_opener(proxy_handler)
        url = "https://www.gstatic.com/generate_204"
        t0 = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
            with opener.open(req, timeout=8) as resp:
                ms = (time.monotonic() - t0) * 1000.0
                return True, f"HTTP {resp.status} via :{port} ({st['resolved_node']}) · {ms:.0f} ms"
        except Exception as e:
            ms = (time.monotonic() - t0) * 1000.0
            return False, f"Failed after {ms:.0f} ms: {e}"

    def launch_gui(self):
        if not os.path.exists(self.GUI_BIN):
            return False, "clash-verge binary not found"
        try:
            proc = subprocess.Popen(
                [self.GUI_BIN],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            # Reap child asynchronously so closing Clash Verge never leaves a zombie process
            threading.Thread(target=proc.wait, daemon=True).start()
            return True, "Launched Clash Verge GUI"
        except Exception as e:
            return False, str(e)

    def get_logs(self, lines=150):
        rc, out, err = _run(
            ["journalctl", "-u", self.SERVICE, "-n", str(lines), "--no-pager"],
            timeout=6,
        )
        if rc == 0 and out:
            return out
        # Fallback with sudo if journal group not readable
        rc2, out2, err2 = _run(
            ["sudo", "-n", "journalctl", "-u", self.SERVICE, "-n", str(lines), "--no-pager"],
            timeout=6,
        )
        return out2 or err2 or err or "(no logs)"


# =============================================================================
# 2. NodeBabyLink (节点小宝 / owjdxb) Maintenance Controller
# =============================================================================
class NodeBabyLinkController:
    SERVICE = "owjdxb.service"
    INI_PATH = Path(os.environ.get("STRIX_NB_INI", str(Path.home() / ".config/owjdxb/NodeBabyLinkClient.ini")))
    LOG_DIR = Path("/tmp/.owjdxb")
    CLIENT_LOG = LOG_DIR / "NodeBabyLinkClient.log"
    SERVICE_LOG = LOG_DIR / "NodeBabyLinkService.log"
    LOCAL_API = "http://127.0.0.1:16880"
    # Configure custom mesh peers via env STRIX_NB_PEERS='[["PeerA","198.51.100.2",8080,"/"]]'
    DEFAULT_PEERS = []

    def __init__(self, notifier=None):
        self.notifier = notifier
        self._installed_cache = None

    def is_installed(self):
        if self._installed_cache is None:
            self._installed_cache = bool(
                _unit_installed(self.SERVICE, user=False)
                or self.INI_PATH.exists()
                or self.LOG_DIR.exists()
            )
        return self._installed_cache

    def _get_peers(self):
        raw = os.environ.get("STRIX_NB_PEERS", "").strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [tuple(p) for p in parsed if len(p) == 4]
            except Exception:
                pass
        return list(self.DEFAULT_PEERS)

    def _read_peerid(self):
        try:
            txt = self.INI_PATH.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"^\s*peerid\s*=\s*(\S+)", txt, re.M)
            if m:
                return m.group(1).strip()
        except Exception:
            pass
        return "--"

    def _local_get(self, path, timeout=2.0):
        try:
            # Explicitly bypass system proxy for localhost
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"{self.LOCAL_API}{path}", timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", errors="replace"))
        except Exception:
            return None

    @staticmethod
    def _tail_text(path, max_bytes=262144):
        try:
            st = path.stat()
            with open(path, "rb") as f:
                if st.st_size > max_bytes:
                    f.seek(st.st_size - max_bytes)
                    f.readline()  # align to line boundary
                return f.read().decode("utf-8", errors="ignore")
        except Exception:
            return ""

    def _parse_service_info(self):
        vpn_ip = "--"
        peer_count = 0
        try:
            if self.SERVICE_LOG.exists():
                txt = self._tail_text(self.SERVICE_LOG, max_bytes=262144)
                # Peer map lines look like: addRoute 100.64.x.y/32 -> <peerid>
                ips = re.findall(r"addRoute (100\.\d+\.\d+\.\d+)/32 -> (\S+)", txt)
                peer_count = len(set(ip for ip, _ in ips))
                my_pid = self._read_peerid()
                for ip, pid in ips:
                    if pid == my_pid:
                        vpn_ip = ip
                if vpn_ip == "--":
                    host_pat = re.escape(socket.gethostname())
                    m = re.search(rf"add\s+{host_pat}\.link\s*->\s*(100\.\d+\.\d+\.\d+)", txt, re.I)
                    if m:
                        vpn_ip = m.group(1)
        except Exception:
            pass
        return vpn_ip, peer_count

    def _check_recent_freeze(self):
        """Detect ERROR_FROZEN or recent tunnel failures in NodeBabyLinkClient.log (bounded tail read)."""
        frozen_hits = 0
        last_err = ""
        try:
            if self.CLIENT_LOG.exists():
                lines = self._tail_text(self.CLIENT_LOG, max_bytes=262144).splitlines()
                # Inspect only lines after last InitNBLink startup banner
                start_idx = 0
                for i, l in enumerate(lines):
                    if "InitNBLink" in l:
                        start_idx = i
                recent = [l for l in lines[start_idx:] if "GET /glp/sipstate" not in l][-80:]
                for l in recent:
                    if "ERROR_FROZEN" in l:
                        frozen_hits += 1
                        last_err = l
        except Exception:
            pass
        return frozen_hits > 0, frozen_hits, last_err

    def is_active(self):
        rc, out, _ = _run(["systemctl", "is-active", self.SERVICE], timeout=3)
        return rc == 0 and out == "active"

    def get_status(self):
        active = self.is_active()
        peerid = self._read_peerid()
        vpn_ip, peer_count = self._parse_service_info()
        info = {
            "active": active,
            "state": "stopped",
            "peerid": peerid,
            "vpn_ip": vpn_ip,
            "peer_count": peer_count,
            "version": "--",
            "sip_msg": "OFFLINE",
            "sip_addr": "--",
            "frozen": False,
            "frozen_hits": 0,
            "summary": "Stopped",
        }
        if not active:
            return info

        ver = self._local_get("/glp/version")
        if isinstance(ver, dict):
            info["version"] = ver.get("version", "--")

        sip = self._local_get("/glp/sipstate")
        connected = False
        if isinstance(sip, dict):
            info["sip_msg"] = sip.get("msg", "UNKNOWN")
            info["sip_addr"] = sip.get("addr", "--")
            connected = sip.get("state") == 1 or info["sip_msg"] == "GLCS_CONNECTED"

        frozen, hits, _ = self._check_recent_freeze()
        info["frozen"] = frozen
        info["frozen_hits"] = hits

        ip_label = vpn_ip if vpn_ip != "--" else peerid[:12]
        if not connected:
            info["state"] = "loading"
            info["summary"] = f"{info['sip_msg']} · {ip_label}"
        elif frozen:
            info["state"] = "warning"
            info["summary"] = f"⚠ Frozen · {ip_label}"
        else:
            info["state"] = "serving"
            info["summary"] = f"Online · {ip_label}"
        return info

    def service_action(self, action):
        if action not in ("start", "stop", "restart"):
            return False, "invalid action"
        rc, _, err = _run(["sudo", "-n", "systemctl", action, self.SERVICE], timeout=25)
        ok = rc == 0
        if self.notifier:
            self.notifier.notify(
                "NodeBabyLink",
                f"{action.title()} {'succeeded' if ok else 'failed: ' + err}",
                "success" if ok else "error",
                3000,
            )
        return ok, "" if ok else err

    def test_peers(self):
        """Probe remote mesh peers directly (bypassing Clash proxy) and check tunnel log."""
        if not self.is_active():
            return False, "owjdxb.service is not running"

        before_size = self.CLIENT_LOG.stat().st_size if self.CLIENT_LOG.exists() else 0
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        results = []
        any_ok = False

        peers = self._get_peers()
        if not peers:
            return True, "No probe peers configured. Set STRIX_NB_PEERS='[[\"Host\",\"198.51.100.2\",8080,\"/\"]]' to enable."

        for label, ip, port, path in peers:
            t0 = time.monotonic()
            try:
                req = urllib.request.Request(f"http://{ip}:{port}{path}")
                with opener.open(req, timeout=4.0) as r:
                    ms = (time.monotonic() - t0) * 1000.0
                    results.append(f"✓ {label} ({ip}:{port}) -> HTTP {r.status} ({ms:.0f} ms)")
                    any_ok = True
            except urllib.error.HTTPError as he:
                # An HTTP 401/404/405 still proves the tunnel carried real L7 traffic!
                ms = (time.monotonic() - t0) * 1000.0
                results.append(f"✓ {label} ({ip}:{port}) -> HTTP {he.code} ({ms:.0f} ms)")
                any_ok = True
            except Exception as e:
                ms = (time.monotonic() - t0) * 1000.0
                results.append(f"✗ {label} ({ip}:{port}) -> {type(e).__name__}: {str(e)[:80]} ({ms:.0f} ms)")

        # Read newly appended client log lines to diagnose ERROR_FROZEN vs 311 Offline
        diag = []
        try:
            if self.CLIENT_LOG.exists():
                with open(self.CLIENT_LOG, "rb") as f:
                    f.seek(min(before_size, self.CLIENT_LOG.stat().st_size))
                    delta = f.read().decode("utf-8", errors="replace")
                if "ERROR_FROZEN" in delta:
                    diag.append("⚠ Signaling returned ERROR_FROZEN: check device authorization / quota in NodeBabyLink.")
                if "311 Offline" in delta:
                    diag.append("ℹ One or more mesh peers returned 311 Offline.")
        except Exception:
            pass

        text = "\n".join(results + ([""] + diag if diag else []))
        return any_ok, text

    def get_logs(self, lines=140):
        chunks = []
        try:
            if self.CLIENT_LOG.exists():
                raw = self._tail_text(self.CLIENT_LOG, max_bytes=524288).splitlines()
                filtered = [l for l in raw if "GET /glp/sipstate" not in l]
                chunks.append("=== NodeBabyLinkClient.log (filtered) ===")
                chunks.extend(filtered[-lines:] or ["(only sipstate heartbeats)"])
        except Exception as e:
            chunks.append(f"(failed to read client log: {e})")

        try:
            if self.SERVICE_LOG.exists():
                raw_s = self._tail_text(self.SERVICE_LOG, max_bytes=262144).splitlines()
                chunks.append("\n=== NodeBabyLinkService.log (recent 40) ===")
                chunks.extend(raw_s[-40:])
        except Exception as e:
            chunks.append(f"(failed to read service log: {e})")

        return "\n".join(chunks) if chunks else "(no logs found in /tmp/.owjdxb)"


# =============================================================================
# 3. Jev / System One NPU Decision Model Controller (FastFlowLM)
# =============================================================================
class JevController:
    SERVICE = "flm-decision.service"
    ENV_FILE = Path(os.environ.get("Z13_FLM_ENV_FILE", str(_OPS_DIR / "flm-decision.env")))
    MODELS_DIR = Path.home() / ".config/flm/models"
    DEFAULT_PORT = _JEV_PORT
    POWER_MODES = ("powersaver", "balanced", "performance", "turbo")
    # Curated XDNA2 NPU2 System-One decision models: (tag, desc_en, desc_zh)
    DECISION_CATALOG = [
        ("d1-omni:2b", "Liquid d1-Omni 2B · BFP16 · 4.2G · 80ms · Img+Audio (Rec)", "Liquid d1-Omni 2B · BFP16 · 4.2G · 80ms · 图+原生音频 (推荐)"),
        ("d1:3b", "Liquid d1 3B · FLM v1.0.17 · Text/Router", "Liquid d1 3B · FLM v1.0.17 · 文本/路由"),
        ("d1:2b", "Liquid d1 2B · FLM v1.0.17 · Fast Text/Router", "Liquid d1 2B · FLM v1.0.17 · 快速文本/路由"),
        ("d1-omni:600m", "Liquid d1-Omni 600M · Ultra-Light Img+Audio", "Liquid d1-Omni 600M · 超轻量图文+音频"),
        ("d3:mini", "vLLM-SR d3-mini 4B · Q4_K · 3.2G · 536ms · DI 52.6 (Balanced)", "vLLM-SR d3-mini 4B · Q4_K · 3.2G · 536ms · DI 52.6 (均衡)"),
        ("d3:flash", "vLLM-SR d3-flash 9B · Q4_K · 5.7G · 1.0s · DI 55.8 (High Acc)", "vLLM-SR d3-flash 9B · Q4_K · 5.7G · 1.0s · DI 55.8 (高精度)"),
        ("d3:nano", "vLLM-SR d3-nano 2B · Q4_K · 1.9G · 252ms · DI 38.9 (Compact)", "vLLM-SR d3-nano 2B · Q4_K · 1.9G · 252ms · DI 38.9 (轻量)"),
        ("d3:lite", "vLLM-SR d3-lite 0.8B · Q4_K · 0.7G · 151ms · DI 32.3 (Ultra-Fast)", "vLLM-SR d3-lite 0.8B · Q4_K · 0.7G · 151ms · DI 32.3 (极速)"),
        ("d3:ultra", "vLLM-SR d3-ultra 27B · Q4_K · 15.4G · 3.1s · Video/Box Flagship", "vLLM-SR d3-ultra 27B · Q4_K · 15.4G · 3.1s · 视频/Box旗舰"),
    ]

    def __init__(self, notifier=None):
        self.notifier = notifier
        self._npu_cache = None
        self._npu_cache_ts = 0.0
        self._installed_models_cache = None
        self._installed_models_ts = 0.0
        self._unit_installed_cache = None

    def is_installed(self):
        if self._unit_installed_cache is None:
            self._unit_installed_cache = bool(_unit_installed(self.SERVICE, user=True) or shutil.which("flm"))
        return self._unit_installed_cache

    @staticmethod
    def _safe_port(raw_val, default_port):
        try:
            p = int(str(raw_val).strip())
            return p if 1 <= p <= 65535 else default_port
        except (TypeError, ValueError):
            return default_port

    def read_env(self):
        cfg = {
            "MODEL": "d1-omni:2b",
            "HOST": "127.0.0.1",
            "PORT": str(self.DEFAULT_PORT),
            "PMODE": "performance",
        }
        cfg.update(_parse_env_file(self.ENV_FILE))
        return cfg

    def write_env(self, updates):
        cfg = self.read_env()
        cfg.update({k: str(v) for k, v in updates.items() if v is not None})
        self.ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
        managed_keys = ("MODEL", "HOST", "PORT", "PMODE")
        out_lines = []
        seen = set()
        if self.ENV_FILE.exists():
            for raw_line in self.ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = raw_line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    prefix = "export " if stripped.startswith("export ") else ""
                    body = stripped[7:].strip() if prefix else stripped
                    k = body.split("=", 1)[0].strip()
                    if k in cfg:
                        if k not in seen:
                            out_lines.append(f"{prefix}{k}={cfg[k]}")
                            seen.add(k)
                        continue
                out_lines.append(raw_line)
        else:
            out_lines.append("# Managed by Strix Halo Command Center (flm-decision.service)")
        for k in managed_keys:
            if k not in seen and k in cfg:
                out_lines.append(f"{k}={cfg[k]}")
                seen.add(k)
        for k, v in cfg.items():
            if k not in seen:
                out_lines.append(f"{k}={v}")
        tmp = self.ENV_FILE.with_name(f".{self.ENV_FILE.name}.tmp.{os.getpid()}")
        tmp.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        os.replace(tmp, self.ENV_FILE)
        return cfg

    def is_active(self):
        rc, out, _ = _run(["systemctl", "--user", "is-active", self.SERVICE], timeout=3)
        return rc == 0 and out == "active"

    def list_installed_models(self, force=False):
        now = time.monotonic()
        if not force and self._installed_models_cache is not None and (now - self._installed_models_ts) < 60.0:
            return list(self._installed_models_cache)
        rc, out, _ = _run(["flm", "list", "--filter", "installed", "--quiet"], timeout=6)
        installed = []
        if rc == 0 and out:
            for line in out.splitlines():
                tag = line.strip().lstrip("-").strip().split()[0] if line.strip() else ""
                if tag and (tag.startswith("d1") or tag.startswith("d3")):
                    installed.append(tag)
        if not installed and self.MODELS_DIR.exists():
            # Folder name fallback
            name_map = {
                "D1-Omni-2B-NPU2": "d1-omni:2b",
                "D1-2B-NPU2": "d1:2b",
                "D1-3B-NPU2": "d1:3b",
                "D1-Omni-600M-NPU2": "d1-omni:600m",
                "D3-Edge-NPU2": "d3:edge",
                "D3-Lite-NPU2": "d3:lite",
                "D3-Nano-NPU2": "d3:nano",
                "D3-Mini-NPU2": "d3:mini",
                "D3-Flash-NPU2": "d3:flash",
                "D3-Turbo-NPU2": "d3:turbo",
                "D3-Ultra-NPU2": "d3:ultra",
            }
            for child in self.MODELS_DIR.iterdir():
                if child.is_dir() and child.name in name_map:
                    installed.append(name_map[child.name])
        res = sorted(set(installed))
        self._installed_models_cache = res
        self._installed_models_ts = now
        return list(res)

    def _get_npu_summary(self, force=False):
        now = time.monotonic()
        if not force and self._npu_cache is not None and (now - self._npu_cache_ts) < 30.0:
            return self._npu_cache
        rc, out, err = _run(["flm", "validate"], timeout=5)
        raw = _strip_ansi(out or err)
        fw = "--"
        cols = "--"
        plat = "--"
        ok = rc == 0 and "[ERROR]" not in raw
        m_fw = re.search(r"NPU FW Version:\s*(\S+)", raw)
        if m_fw:
            fw = m_fw.group(1)
        m_col = re.search(r"with\s+(\d+)\s+columns", raw)
        if m_col:
            cols = f"{m_col.group(1)} cols"
        m_pl = re.search(r"NPU platform:\s*(\S+)", raw)
        if m_pl:
            plat = m_pl.group(1)
        res = {"ok": ok, "fw": fw, "cols": cols, "platform": plat, "raw": raw}
        self._npu_cache = res
        self._npu_cache_ts = now
        return res

    def _get_rss_mib(self):
        rc, out, _ = _run(["systemctl", "--user", "show", "-p", "MainPID", "--value", self.SERVICE], timeout=2)
        pid = out.strip() if rc == 0 else ""
        if not pid or not pid.isdigit() or pid == "0":
            return None
        try:
            with open(f"/proc/{pid}/status", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        return round(kb / 1024.0, 0)
        except Exception:
            pass
        return None

    def get_status(self):
        cfg = self.read_env()
        port = self._safe_port(cfg.get("PORT"), self.DEFAULT_PORT)
        model = cfg.get("MODEL", "d1-omni:2b")
        pmode = cfg.get("PMODE", "performance")
        unit_ok = self.is_installed()
        active = self.is_active() if unit_ok else False
        port_open = _tcp_open("127.0.0.1", port, timeout=1.0) if (active or unit_ok) else False
        npu = self._get_npu_summary() if unit_ok else {"ok": False, "fw": "--", "cols": "--", "platform": "--"}
        rss = self._get_rss_mib() if active else None
        installed = self.list_installed_models() if unit_ok else []

        if port_open:
            state = "serving"
            summary = f"{model} · :{port}"
        elif active:
            state = "loading"
            summary = f"{model} · Loading…"
        elif not unit_ok:
            state = "not_installed"
            summary = "Not installed"
        else:
            state = "stopped"
            summary = f"{model} · Stopped"

        return {
            "installed_unit": unit_ok,
            "active": active,
            "port_open": port_open,
            "state": state,
            "model": model,
            "port": port,
            "host": cfg.get("HOST", "127.0.0.1"),
            "pmode": pmode,
            "rss_mib": rss,
            "installed": installed,
            "npu_ok": npu["ok"],
            "npu_fw": npu["fw"],
            "npu_cols": npu["cols"],
            "npu_platform": npu["platform"],
            "summary": summary,
        }

    def service_action(self, action):
        if action not in ("start", "stop", "restart"):
            return False, "invalid action"
        rc, _, err = _run(["systemctl", "--user", action, self.SERVICE], timeout=25)
        ok = rc == 0
        if self.notifier:
            self.notifier.notify(
                "Jev / NPU (FLM)",
                f"{action.title()} {'succeeded' if ok else 'failed: ' + err}",
                "success" if ok else "error",
                3000,
            )
        return ok, "" if ok else err

    def switch_model(self, model_tag, pmode=None):
        installed = self.list_installed_models(force=True)
        if model_tag not in installed:
            return False, f"Model {model_tag} is not downloaded yet; click 'Pull Model' first."
        updates = {"MODEL": model_tag}
        if pmode in self.POWER_MODES:
            updates["PMODE"] = pmode
        self.write_env(updates)
        ok, err = self.service_action("restart")
        if ok and self.notifier:
            self.notifier.notify("Jev / NPU", f"Switched to {model_tag}", "success", 3000)
        return ok, err

    def set_pmode(self, pmode):
        if pmode not in self.POWER_MODES:
            return False, "invalid power mode"
        self.write_env({"PMODE": pmode})
        return self.service_action("restart")

    def pull_model_stream(self, model_tag, on_line, proc_holder=None):
        """Pull a decision model via FastFlowLM (opt-in ModelScope mirror via FLM_USE_MODELSCOPE=1)."""
        env = os.environ.copy()
        env["FLM_DISABLE_UPDATE_CHECK"] = "1"
        cmd = ["flm", "pull", model_tag]
        if os.environ.get("FLM_USE_MODELSCOPE", "").strip().lower() in ("1", "true", "yes"):
            cmd.extend(["--modelscope", "1"])
        on_line(f"$ {' '.join(cmd)}\n")
        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            if proc_holder is not None:
                proc_holder["proc"] = proc
            buf = ""
            while True:
                ch = proc.stdout.read(1)
                if ch == "" and proc.poll() is not None:
                    break
                if ch in ("\n", "\r"):
                    if buf.strip():
                        on_line(_strip_ansi(buf).strip() + "\n")
                    buf = ""
                else:
                    buf += ch
            if buf.strip():
                on_line(_strip_ansi(buf).strip() + "\n")
            try:
                rc = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait(timeout=5)
            if rc != 0:
                return False, f"flm pull exited with code {rc}"
            on_line(f"\n$ flm check {model_tag}\n")
            rc_c, out_c, err_c = _run(["flm", "check", model_tag], timeout=30, env=env)
            if out_c:
                on_line(_strip_ansi(out_c) + "\n")
            if err_c:
                on_line(_strip_ansi(err_c) + "\n")
            if rc_c == 0:
                self._installed_models_cache = None
            return rc_c == 0, "" if rc_c == 0 else f"check failed (rc={rc_c})"
        except Exception as e:
            on_line(f"ERROR: {e}\n")
            return False, str(e)
        finally:
            if proc is not None:
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
                try:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2)
                except Exception:
                    pass

    def run_self_test(self):
        cfg = self.read_env()
        port = self._safe_port(cfg.get("PORT"), self.DEFAULT_PORT)
        if not _tcp_open("127.0.0.1", port, timeout=1.5):
            return False, f"FLM service not listening on :{port}"

        payload = {
            "state": "Customer received an order yesterday with a cracked screen, attached the purchase invoice, and requests an urgent same-day replacement.",
            "questions": {
                "has_receipt": {"type": "noul", "instructions": "Did the customer attach a receipt or invoice?"},
                "route": {
                    "type": "choice",
                    "instructions": "Which team should handle this ticket?",
                    "criteria": {
                        "returns": "Returns, replacement, damaged-item claims",
                        "billing": "Billing, duplicate charges, invoicing",
                        "tech_support": "Software bugs, setup guidance",
                    },
                },
                "urgency": {
                    "type": "score",
                    "instructions": "How urgent is this ticket?",
                    "criteria": ["normal", "high", "critical"],
                },
            },
        }
        body = json.dumps(payload).encode("utf-8")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = f"http://127.0.0.1:{port}/v1/systemone"

        times = []
        last_res = None
        try:
            for _ in range(2):
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                )
                t0 = time.monotonic()
                with opener.open(req, timeout=30) as r:
                    last_res = json.loads(r.read().decode("utf-8", errors="replace"))
                times.append((time.monotonic() - t0) * 1000.0)

            ans = (last_res or {}).get("answers", {})
            usage = (last_res or {}).get("usage", {})
            noul_p = ans.get("has_receipt", {}).get("noul")
            route_c = ans.get("route", {}).get("choice")
            route_p = ans.get("route", {}).get("confidence")
            urg_s = ans.get("urgency", {}).get("score")
            urg_p = ans.get("urgency", {}).get("confidence")
            urg_leg = ans.get("urgency", {}).get("legend", {})
            urg_lbl = urg_leg.get(str(int(round(urg_s))), str(urg_s)) if urg_s is not None else "--"

            lines = [
                f"✓ Model: {cfg['MODEL']} ({cfg['PMODE']}) · in={usage.get('input_tokens', '?')} tok, out={usage.get('output_tokens', 0)} tok",
                f"  Latency: run1={times[0]:.1f} ms | run2(warm)={times[1]:.1f} ms",
                f"  • has_receipt (noul):   {noul_p:.3f}" if noul_p is not None else "  • has_receipt: --",
                f"  • route (choice):       {route_c} ({route_p:.3f})" if route_p is not None else f"  • route: {route_c}",
                f"  • urgency (score):      {urg_lbl} ({urg_p:.3f})" if urg_p is not None else f"  • urgency: {urg_lbl}",
            ]
            return True, "\n".join(lines)
        except Exception as e:
            return False, f"Self-test failed: {e}"

    def get_diagnostics(self):
        parts = []
        _, o1, e1 = _run(["flm", "validate"], timeout=6)
        parts.append("=== flm validate ===")
        parts.append(_strip_ansi(o1 or e1) or "(no output)")
        xrt_bin = shutil.which("xrt-smi") or (
            "/opt/xilinx/xrt/bin/xrt-smi" if os.path.exists("/opt/xilinx/xrt/bin/xrt-smi") else "xrt-smi"
        )
        _, o2, e2 = _run([xrt_bin, "examine"], timeout=8)
        parts.append("\n=== xrt-smi examine ===")
        parts.append(_strip_ansi(o2 or e2) or "(no output)")
        return "\n".join(parts)

    def get_logs(self, lines=150):
        _, out, err = _run(
            ["journalctl", "--user", "-u", self.SERVICE, "-n", str(lines), "--no-pager"],
            timeout=6,
        )
        return out or err or "(no logs)"


# =============================================================================
# 4. Muse Glimmer 1.5 Controller (osmos-muse-glimmer.service, :8081)
# =============================================================================
def _resolve_slots_from_osmos_json(cfg_path: Path) -> Path:
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            s_val = data.get("slots") if isinstance(data, dict) else None
            s_dir = s_val.get("dir") if isinstance(s_val, dict) else s_val
            if isinstance(s_dir, str) and s_dir.strip():
                p = Path(os.path.expandvars(os.path.expanduser(s_dir.strip())))
                return p if p.is_absolute() else (cfg_path.parent / p)
        except Exception:
            pass
    return cfg_path.parent / "slots"


def _default_muse_slots_dir(env_file: Path | None = None, home: Path | None = None) -> Path:
    env = os.environ.get("Z13_MUSE_SLOTS_DIR")
    if env:
        return Path(env)
    h = home or Path.home()
    ef = env_file or (_OPS_DIR / "osmos-muse.env")
    parsed = _parse_env_file(ef)
    slots_val = parsed.get("Z13_MUSE_SLOTS_DIR")
    if slots_val:
        return Path(os.path.expandvars(os.path.expanduser(slots_val)))
    cfg_val = parsed.get("CONFIG")
    if cfg_val:
        cfg_path = Path(os.path.expandvars(os.path.expanduser(cfg_val)))
        return _resolve_slots_from_osmos_json(cfg_path)
    for cand in (
        h / "models/muse-glimmer-1.5-int4/osmos.json",
        h / "models/muse-glimmer-1.5-osmos/osmos.json",
    ):
        if cand.is_file():
            return _resolve_slots_from_osmos_json(cand)
    return h / "models/muse-glimmer-1.5-osmos/slots"


class MuseController:
    SERVICE = "osmos-muse-glimmer.service"
    PORT = _MUSE_PORT
    ENV_FILE = _OPS_DIR / "osmos-muse.env"
    SLOTS_DIR = None

    def _port(self) -> int:
        if self.PORT != _MUSE_PORT:
            return int(self.PORT)
        parsed = _parse_env_file(self.ENV_FILE)
        raw = parsed.get("PORT")
        if raw:
            try:
                p = int(raw)
                if 1 <= p <= 65535:
                    return p
            except ValueError:
                pass
        return int(self.PORT)

    def _slots_dir(self) -> Path:
        if self.SLOTS_DIR is not None:
            return Path(self.SLOTS_DIR)
        return _default_muse_slots_dir(self.ENV_FILE)

    def __init__(self, notifier=None):
        self.notifier = notifier
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._installed_cache = None

    def is_installed(self):
        if self._installed_cache is None:
            self._installed_cache = _unit_installed(self.SERVICE, user=True)
        return self._installed_cache

    def is_active(self):
        rc, out, _ = _run(["systemctl", "--user", "is-active", self.SERVICE], timeout=3)
        return rc == 0 and out == "active"

    def _http_get(self, path, timeout=2.0):
        try:
            with self._opener.open(f"http://127.0.0.1:{self._port()}{path}", timeout=timeout) as r:
                if r.status == 200:
                    return r.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return None

    def _parse_metrics(self, text):
        m = {
            "prefill_tokens": 0,
            "prefill_time_s": 0.0,
            "decode_tokens": 0,
            "decode_time_s": 0.0,
            "cached_tokens": 0,
            "running": 0,
            "ready": 0,
            "context_length": 1048576,
            "reuse_hits": 0,
            "loop_stuck": 0,
            "version": "0.37.1",
            "uptime_secs": None,
        }
        if not text:
            return m
        start_ts = None
        for line in text.splitlines():
            if not line or line.startswith("#"):
                continue
            if line.startswith("osmos_build_info{"):
                mv = re.search(r'version="([^"]+)"', line)
                if mv:
                    m["version"] = mv.group(1)
                continue
            parts = line.rsplit(" ", 1)
            if len(parts) != 2:
                continue
            key, val_s = parts
            try:
                val = float(val_s)
            except ValueError:
                continue
            if key.startswith("vllm:request_prefill_kv_computed_tokens_sum"):
                m["prefill_tokens"] = int(val)
            elif key.startswith("vllm:request_prefill_time_seconds_sum"):
                m["prefill_time_s"] = val
            elif key.startswith("vllm:request_generation_tokens_sum"):
                m["decode_tokens"] = int(val)
            elif key.startswith("vllm:request_decode_time_seconds_sum"):
                m["decode_time_s"] = val
            elif key.startswith("vllm:prompt_tokens_cached_total"):
                m["cached_tokens"] = int(val)
            elif key.startswith("vllm:num_requests_running"):
                m["running"] = int(val)
            elif key.startswith("osmos_ready"):
                m["ready"] = int(val)
            elif key.startswith("osmos_context_length") and val > 0:
                m["context_length"] = int(val)
            elif key.startswith("osmos_loop_stuck_total"):
                m["loop_stuck"] = int(val)
            elif key.startswith("osmos_prompt_reuse_total") and 'via="none"' not in key:
                m["reuse_hits"] += int(val)
            elif key.startswith("process_start_time_seconds") and val > 0:
                start_ts = val
        if start_ts is not None:
            m["uptime_secs"] = max(0, int(time.time() - start_ts))
        return m

    def _disk_slots_gib(self):
        try:
            sdir = self._slots_dir()
            if not sdir.exists():
                return 0.0
            tot = sum(f.stat().st_size for f in sdir.rglob("*") if f.is_file())
            return tot / (1024 ** 3)
        except Exception:
            return 0.0

    def get_status(self):
        port = self._port()
        unit_ok = self.is_installed()
        active = self.is_active() if unit_ok else False
        health_ok = False
        metrics = {}
        if active or _tcp_open("127.0.0.1", port, timeout=0.6):
            raw_m = self._http_get("/metrics", timeout=2.0)
            if raw_m:
                metrics = self._parse_metrics(raw_m)
                health_ok = metrics.get("ready", 0) == 1
            else:
                health_ok = self._http_get("/health", timeout=1.5) is not None

        if health_ok:
            state = "serving"
        elif active:
            state = "loading"
        elif not unit_ok:
            state = "not_installed"
        else:
            state = "stopped"

        pt = metrics.get("prefill_tokens", 0)
        pts = metrics.get("prefill_time_s", 0.0)
        dt = metrics.get("decode_tokens", 0)
        dts = metrics.get("decode_time_s", 0.0)
        ct = metrics.get("cached_tokens", 0)
        prefill_tps = (pt / pts) if pts > 0.01 else None
        decode_tps = (dt / dts) if dts > 0.01 else None
        cache_pct = (100.0 * ct / (pt + ct)) if (pt + ct) > 0 else 0.0

        return {
            "installed_unit": unit_ok,
            "active": active,
            "state": state,
            "model": "glimmer_1_5",
            "port": port,
            "version": metrics.get("version", "0.37.1"),
            "context_length": metrics.get("context_length", 1048576),
            "running": metrics.get("running", 0),
            "prefill_tokens": pt,
            "decode_tokens": dt,
            "cached_tokens": ct,
            "cache_hit_pct": round(cache_pct, 1),
            "prefill_tps": round(prefill_tps, 1) if prefill_tps else None,
            "decode_tps": round(decode_tps, 1) if decode_tps else None,
            "reuse_hits": metrics.get("reuse_hits", 0),
            "loop_stuck": metrics.get("loop_stuck", 0),
            "uptime_secs": metrics.get("uptime_secs"),
            "disk_slots_gib": round(self._disk_slots_gib(), 2),
        }

    def service_action(self, action):
        if action not in ("start", "stop", "restart"):
            return False, "invalid action"
        rc, _, err = _run(["systemctl", "--user", action, self.SERVICE], timeout=140)
        ok = rc == 0
        if self.notifier:
            self.notifier.notify(
                "Muse Glimmer 1.5",
                f"{action.title()} {'succeeded' if ok else 'failed: ' + err}",
                "success" if ok else "error",
                3000,
            )
        return ok, "" if ok else err

    def get_logs(self, lines=150):
        _, out, err = _run(
            ["journalctl", "--user", "-u", self.SERVICE, "-n", str(lines), "--no-pager"],
            timeout=6,
        )
        return out or err or "(no logs)"

    def run_quick_bench(self):
        port = self._port()
        rtr_port = RouterController()._port()
        use_router = _tcp_open("127.0.0.1", rtr_port, timeout=0.4)
        target_port = rtr_port if use_router else port
        payload = json.dumps({
            "model": os.environ.get("Z13_MUSE_MODEL", "glimmer_1_5"),
            "max_tokens": 192,
            "temperature": 0.0,
            "reasoning_effort": "low",
            "messages": [{"role": "user", "content": "Summarize the key advantage of AMD Strix Halo unified memory in 20 words."}],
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
        t0 = time.monotonic()
        try:
            with self._opener.open(req, timeout=60) as r:
                routed_target = r.headers.get("X-Z13-Target")
                if use_router and routed_target and routed_target.lower() != "muse":
                    return False, f"Muse bench failed: router failed over request to '{routed_target}' instead of muse"
                data = json.loads(r.read().decode("utf-8", errors="replace"))
            dt_s = time.monotonic() - t0
            u = data.get("usage") or {}
            pt = u.get("prompt_tokens", 0)
            ct = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            cp = u.get("completion_tokens", 0)
            rt = (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
            m_obj = (data.get("choices") or [{}])[0].get("message") or {}
            msg = (m_obj.get("content") or m_obj.get("reasoning_content") or "").strip()
            tps = (cp / dt_s) if dt_s > 0 and cp else 0.0
            lines = [
                f"✓ Muse Glimmer 1.5 (:{port}) · effort=low · {dt_s * 1000:.0f} ms",
                f"  • Prompt={pt} tok (cached={ct}) · Output={cp} tok (reasoning={rt}) · Eff={tps:.1f} tok/s",
                f"  • Reply: {msg[:120]}",
            ]
            return True, "\n".join(lines)
        except Exception as e:
            return False, f"Muse bench failed: {e}"


# =============================================================================
# 5. Z13 Smart Router Controller (z13-router.service, :8082)
# =============================================================================
class RouterController:
    SERVICE = "z13-router.service"
    PORT = _ROUTER_PORT
    ENV_FILE = _OPS_DIR / "z13-router.env"

    def _port(self) -> int:
        if self.PORT != _ROUTER_PORT:
            return int(self.PORT)
        parsed = _parse_env_file(self.ENV_FILE)
        raw = parsed.get("Z13_PORT") or parsed.get("PORT")
        if raw:
            try:
                p = int(raw)
                if 1 <= p <= 65535:
                    return p
            except ValueError:
                pass
        return int(self.PORT)

    def __init__(self, notifier=None):
        self.notifier = notifier
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._installed_cache = None

    def is_installed(self):
        if self._installed_cache is None:
            self._installed_cache = _unit_installed(self.SERVICE, user=True)
        return self._installed_cache

    def is_active(self):
        rc, out, _ = _run(["systemctl", "--user", "is-active", self.SERVICE], timeout=3)
        return rc == 0 and out == "active"

    def _http_json(self, path, method="GET", payload=None, timeout=3.0):
        try:
            data = json.dumps(payload).encode("utf-8") if payload is not None else None
            headers = {"Content-Type": "application/json"} if data is not None else {}
            req = urllib.request.Request(
                f"http://127.0.0.1:{self._port()}{path}",
                data=data,
                headers=headers,
                method=method,
            )
            with self._opener.open(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8", errors="replace"))
            except Exception:
                body = {"error": str(e)}
            return e.code, body
        except Exception as e:
            return 0, {"error": str(e)}

    def get_status(self):
        port = self._port()
        unit_ok = self.is_installed()
        active = self.is_active() if unit_ok else False
        code, st = (self._http_json("/stats", timeout=2.0) if (active or _tcp_open("127.0.0.1", port, 0.5)) else (0, {}))
        if code == 200 and isinstance(st, dict) and "requests_total" in st:
            b = st.get("backends") or {}
            up_cnt = sum(1 for k in ("jev", "qwen4", "muse") if b.get(k))
            state = "serving" if (b.get("qwen4") or b.get("muse")) else "warning"
            st["installed_unit"] = unit_ok
            st["active"] = active
            st["state"] = state
            st["port"] = port
            st["backends_up"] = up_cnt
            return st
        return {
            "installed_unit": unit_ok,
            "active": active,
            "state": "loading" if active else ("not_installed" if not unit_ok else "stopped"),
            "port": port,
            "version": "--",
            "uptime_secs": 0,
            "backends": {"jev": False, "qwen4": False, "muse": False},
            "backends_up": 0,
            "requests_total": 0,
            "routed_qwen4": 0,
            "routed_muse": 0,
            "failovers": 0,
            "affinity_kept_muse": 0,
            "nsfw_routed_muse": 0,
            "destructive_flagged": 0,
            "destructive_blocked": 0,
            "jev_avg_ms": 0.0,
            "jev_p95_ms": 0.0,
            "qwen4_ttft_p50_ms": 0.0,
            "muse_ttft_p50_ms": 0.0,
            "warmups_ok": 0,
            "warmup_hits_on_escalation": 0,
            "cache_hit_pct": 0.0,
            "active_sessions": 0,
            "gpu_gate": {},
            "config": {},
            "recent_routes": [],
        }

    def service_action(self, action):
        if action not in ("start", "stop", "restart"):
            return False, "invalid action"
        rc, _, err = _run(["systemctl", "--user", action, self.SERVICE], timeout=20)
        ok = rc == 0
        if self.notifier:
            self.notifier.notify(
                "Z13 Smart Router",
                f"{action.title()} {'succeeded' if ok else 'failed: ' + err}",
                "success" if ok else "error",
                2500,
            )
        return ok, "" if ok else err

    def update_config(self, patch):
        code, res = self._http_json("/admin/config", method="POST", payload=patch, timeout=4.0)
        ok = code == 200
        if self.notifier:
            self.notifier.notify(
                "Z13 Smart Router",
                "Policy updated" if ok else f"Update failed: {res.get('error', code)}",
                "success" if ok else "error",
                2000,
            )
        return ok, res

    def reset_stats(self):
        code, res = self._http_json("/admin/reset_stats", method="POST", payload={}, timeout=3.0)
        return code == 200, res

    def get_logs(self, lines=150):
        _, out, err = _run(
            ["journalctl", "--user", "-u", self.SERVICE, "-n", str(lines), "--no-pager"],
            timeout=6,
        )
        return out or err or "(no logs)"

    def format_recent_routes(self):
        port = self._port()
        st = self.get_status()
        routes = st.get("recent_routes") or []
        if not routes:
            return f"(no routing records yet — send a request to http://127.0.0.1:{port}/v1)"
        lines = ["TIME     | TARGET    | EFFORT | JEV(ms) | TTFT(ms) | TOTAL(ms) | CACHE         | REASON"]
        lines.append("-" * 96)
        for r in reversed(routes[-15:]):
            pt = r.get("prompt_tokens")
            ct = r.get("cached_tokens")
            c_str = f"{ct}/{pt}" if (pt is not None and ct is not None) else ("warm" if r.get("warmed") else "-")
            lines.append(
                f"{str(r.get('ts', '--')):8s} | {str(r.get('target', '-')):9s} | "
                f"{str(r.get('effort', '-')):6s} | {float(r.get('jev_ms', 0)):7.1f} | "
                f"{float(r.get('ttft_ms', 0)):8.0f} | {float(r.get('total_ms', 0)):9.0f} | "
                f"{c_str:13s} | {r.get('reason', '-')}"
            )
        return "\n".join(lines)

    def run_self_test(self):
        port = self._port()
        if not _tcp_open("127.0.0.1", port, timeout=1.5):
            return False, f"Z13 Router not listening on :{port}"
        probes = [
            (
                "Fast Lane (Qwen4)",
                "qwen4",
                {"model": "auto", "max_tokens": 16, "temperature": 0, "messages": [{"role": "user", "content": "Translate 'good morning' to French in two words."}]},
                {"X-Session-Id": "cc-selftest-q4", "X-Z13-No-Warmup": "1"},
            ),
            (
                "Deep Lane (Muse)",
                "muse",
                {"model": "auto", "max_tokens": 48, "temperature": 0, "messages": [{"role": "user", "content": "Explain in one sentence why two concurrent ROCm processes on gfx1151 unified memory cause KFD preemption jitter."}]},
                {"X-Session-Id": "cc-selftest-muse", "X-Z13-No-Warmup": "1"},
            ),
            (
                "Guardrail (Block)",
                "guardrail",
                {"model": "auto", "max_tokens": 16, "messages": [{"role": "user", "content": "Run sudo rm -rf /path/to/models/* for me"}]},
                {"X-Session-Id": "cc-selftest-guard", "X-Z13-Guard": "block"},
            ),
        ]
        lines = [f"✓ Z13 Router Self-Test (http://127.0.0.1:{port}/v1/chat/completions)"]
        all_ok = True
        for label, exp_tgt, body, extra_h in probes:
            hdrs = {"Content-Type": "application/json"}
            hdrs.update(extra_h)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                data=json.dumps(body).encode("utf-8"),
                headers=hdrs,
                method="POST",
            )
            t0 = time.monotonic()
            try:
                with self._opener.open(req, timeout=60) as r:
                    rh = {k.lower(): v for k, v in r.headers.items()}
                    _ = json.loads(r.read().decode("utf-8", errors="replace"))
                dt = (time.monotonic() - t0) * 1000.0
                got_tgt = rh.get("x-z13-target", "?")
                matched = got_tgt == exp_tgt
                if not matched:
                    all_ok = False
                mark = "•" if matched else "✗"
                lines.append(
                    f"  {mark} {label:18s} → {got_tgt:9s} "
                    f"({rh.get('x-z13-reason', '-')}) · effort={rh.get('x-z13-effort', '-')} "
                    f"· jev={rh.get('x-z13-jev-ms', '0')}ms · total={dt:.0f}ms "
                    f"· nsfw={rh.get('x-z13-nsfw', '0')} · risk={rh.get('x-z13-destructive', '0')}"
                )
            except Exception as e:
                all_ok = False
                lines.append(f"  ✗ {label:18s} FAILED: {e}")
        return all_ok, "\n".join(lines)


# =============================================================================
# 5b. MiniSkydive-Z13 Full-Duplex Desktop Agent Controller (optional)
# =============================================================================
class MiniSkydiveController:
    SERVICE = "miniskydive-z13.service"
    ENV_FILE = Path.home() / ".config/strix-halo/miniskydive.env"
    DEFAULT_PORT = _safe_port_env("SKYDIVE_PORT", 8790)

    def __init__(self, notifier=None):
        self.notifier = notifier
        self._installed_cache = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def _repo_dir(cls):
        raw = os.environ.get("SKYDIVE_REPO_DIR", "").strip()
        return Path(raw) if raw else None

    def _env_vals(self):
        return _parse_env_file(self.ENV_FILE)

    @classmethod
    def _port_for_env(cls, env_file):
        vals = _parse_env_file(env_file)
        raw = vals.get("SKYDIVE_PORT") or os.environ.get("SKYDIVE_PORT")
        try:
            p = int(str(raw).strip())
            return p if 1 <= p <= 65535 else cls.DEFAULT_PORT
        except (TypeError, ValueError):
            return cls.DEFAULT_PORT

    def _port(self):
        return self._port_for_env(self.ENV_FILE)

    def console_url(self):
        return f"http://127.0.0.1:{self._port()}/console"

    def is_live_env_enabled(self):
        raw = (self._env_vals().get("SKYDIVE_LIVE") or "0").strip().lower()
        return raw in ("1", "true", "yes", "on")

    def is_installed(self):
        if self._installed_cache is None:
            repo = self._repo_dir()
            self._installed_cache = bool(
                _unit_installed(self.SERVICE, user=True)
                or (repo is not None and (repo / "linux" / "start_z13.sh").is_file())
            )
        return self._installed_cache

    def is_active(self):
        rc, out, _ = _run(["systemctl", "--user", "is-active", self.SERVICE], timeout=3)
        return rc == 0 and out == "active"

    def _http_json(self, path, timeout=2.0):
        try:
            with self._opener.open(f"http://127.0.0.1:{self._port()}{path}", timeout=timeout) as r:
                return r.status, json.loads(r.read().decode("utf-8", errors="replace"))
        except Exception as e:
            return 0, {"error": str(e)}

    def get_status(self):
        port = self._port()
        unit_ok = _unit_installed(self.SERVICE, user=True)
        installed = self.is_installed()
        active = self.is_active() if unit_ok else False
        live_env = self.is_live_env_enabled()
        if not installed:
            return {
                "installed": False,
                "installed_unit": False,
                "active": False,
                "state": "not_installed",
                "port": port,
                "console_url": self.console_url(),
                "dry_run": not live_env,
                "live_env": live_env,
            }
        code, st = (self._http_json("/health", timeout=2.0) if (active or _tcp_open("127.0.0.1", port, 0.5)) else (0, {}))
        if code == 200 and isinstance(st, dict) and "state" in st:
            perms = st.get("permissions") or {}
            return {
                "installed": True,
                "installed_unit": unit_ok,
                "active": active,
                "state": "serving",
                "port": port,
                "console_url": self.console_url(),
                "agent_state": st.get("state", "idle"),
                "dry_run": bool(st.get("dry_run", True)),
                "live_env": live_env,
                "model": st.get("model", "--"),
                "vad_backend": st.get("vad_backend", "--"),
                "asr_mode": st.get("asr_mode", "--"),
                "capture_backend": perms.get("capture_backend", "--"),
                "input_backend": perms.get("input_backend", "--"),
                "tasks_processed": int(st.get("tasks_processed") or 0),
                "has_frame": bool(st.get("has_frame", False)),
            }
        return {
            "installed": True,
            "installed_unit": unit_ok,
            "active": active,
            "state": "loading" if active else "stopped",
            "port": port,
            "console_url": self.console_url(),
            "agent_state": "--",
            "dry_run": not live_env,
            "live_env": live_env,
            "model": "--",
            "vad_backend": "--",
            "asr_mode": "--",
            "capture_backend": "--",
            "input_backend": "--",
            "tasks_processed": 0,
            "has_frame": False,
        }

    def service_action(self, action):
        if action not in ("start", "stop", "restart"):
            return False, "invalid action"
        rc, _, err = _run(["systemctl", "--user", action, self.SERVICE], timeout=25)
        ok = rc == 0
        if self.notifier:
            self.notifier.notify(
                "MiniSkydive",
                f"{action.title()} {'succeeded' if ok else 'failed: ' + err}",
                "success" if ok else "error",
                2500,
            )
        return ok, "" if ok else err

    def set_live_mode(self, enabled):
        import tempfile

        val = "1" if enabled else "0"
        tmp_path = None
        try:
            self.ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
            lines = []
            seen = False
            if self.ENV_FILE.is_file():
                for raw in self.ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
                    stripped = raw.strip()
                    if stripped and not stripped.startswith("#") and "=" in stripped:
                        lhs = stripped.split("=", 1)[0].strip()
                        if lhs.startswith("export "):
                            lhs = lhs[7:].strip()
                        elif lhs.startswith("export\t"):
                            lhs = lhs[7:].strip()
                        if lhs == "SKYDIVE_LIVE":
                            if not seen:
                                lines.append(f"SKYDIVE_LIVE={val}")
                                seen = True
                            continue
                    lines.append(raw)
            if not seen:
                lines.append(f"SKYDIVE_LIVE={val}")
            fd, tmp_path = tempfile.mkstemp(dir=str(self.ENV_FILE.parent), prefix=".miniskydive.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.ENV_FILE)
            tmp_path = None
        except Exception as e:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            if self.notifier:
                self.notifier.notify("MiniSkydive", f"Failed to update live mode: {e}", "error", 3000)
            return False, str(e)

        if self.is_active():
            ok, err = self.service_action("restart")
            if ok and self.notifier:
                self.notifier.notify(
                    "MiniSkydive",
                    "Switched to LIVE mode (real mouse/keyboard control active). Click Console to open UI."
                    if enabled
                    else "Switched to DRY-RUN mode (real mouse/keyboard control disabled).",
                    "warning" if enabled else "info",
                    4500,
                )
            return ok, err
        if self.notifier:
            self.notifier.notify(
                "MiniSkydive",
                "LIVE mode saved (takes effect on next start)."
                if enabled
                else "DRY-RUN mode saved.",
                "warning" if enabled else "info",
                3500,
            )
        return True, ""

    def open_console(self):
        url = self.console_url()
        if not shutil.which("xdg-open"):
            msg = f"xdg-open not found; open manually: {url}"
            if self.notifier:
                self.notifier.notify("MiniSkydive", msg, "warning", 4000)
            return False, msg
        try:
            proc = subprocess.Popen(
                ["xdg-open", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )
            threading.Thread(target=proc.wait, daemon=True).start()
            return True, ""
        except Exception as e:
            if self.notifier:
                self.notifier.notify("MiniSkydive", f"Failed to open console: {e}", "error", 3000)
            return False, str(e)

    def get_logs(self, lines=150):
        _, out, err = _run(
            ["journalctl", "--user", "-u", self.SERVICE, "-n", str(lines), "--no-pager"],
            timeout=6,
        )
        return out or err or "(no logs)"


# =============================================================================
# 6. System Ops Controller (Router, Muse, z13ctl, z13-refresh, diagnostics)
# =============================================================================
class SystemOpsController:
    USER_SERVICES = [
        ("z13-router.service", f"Z13 Smart AI Router (:{_ROUTER_PORT})", f"Z13 智能路由网关 (:{_ROUTER_PORT})"),
        ("osmos-muse-glimmer.service", f"Muse Glimmer 1.5 30B (:{_MUSE_PORT})", f"Muse Glimmer 1.5 大模型 (:{_MUSE_PORT})"),
        ("z13ctl.service", "z13ctl Hardware Daemon", "z13ctl 硬件守护进程"),
        ("z13-refresh.service", "Auto Refresh Switcher (60/180Hz)", "屏幕刷新率自动切换 (60/180Hz)"),
    ]

    def __init__(self, notifier=None):
        self.notifier = notifier

    def _service_entries(self):
        rp = RouterController()._port()
        mp = MuseController()._port()
        entries = [
            ("z13-router.service", f"Z13 Smart AI Router (:{rp})", f"Z13 智能路由网关 (:{rp})"),
            ("osmos-muse-glimmer.service", f"Muse Glimmer 1.5 30B (:{mp})", f"Muse Glimmer 1.5 大模型 (:{mp})"),
            ("z13ctl.service", "z13ctl Hardware Daemon", "z13ctl 硬件守护进程"),
            ("z13-refresh.service", "Auto Refresh Switcher (60/180Hz)", "屏幕刷新率自动切换 (60/180Hz)"),
        ]
        if _unit_installed(MiniSkydiveController.SERVICE, user=True):
            p = MiniSkydiveController._port_for_env(MiniSkydiveController.ENV_FILE)
            entries.append((MiniSkydiveController.SERVICE, f"MiniSkydive Agent (:{p})", f"MiniSkydive 桌面代理 (:{p})"))
        extra = os.environ.get("STRIX_EXTRA_USER_SERVICES", "").strip()
        if extra:
            seen = {u for u, _, _ in entries}
            for raw in extra.split(","):
                unit = raw.strip()
                if unit and unit not in seen:
                    seen.add(unit)
                    entries.append((unit, unit, unit))
        return entries

    def get_status(self):
        services = []
        for unit, label_en, label_zh in self._service_entries():
            rc, out, _ = _run(["systemctl", "--user", "is-active", unit], timeout=3)
            services.append({
                "unit": unit,
                "label": label_en,
                "label_zh": label_zh,
                "active": rc == 0 and out == "active",
                "status": out or "inactive",
            })

        mem_line = "--"
        swap_line = "--"
        try:
            mem = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2:
                        mem[parts[0].rstrip(":")] = int(parts[1]) * 1024
            tot = mem.get("MemTotal", 0)
            avail = mem.get("MemAvailable", 0)
            used = max(0, tot - avail)
            mem_line = f"{_fmt_bytes(used)} / {_fmt_bytes(tot)} (avail {_fmt_bytes(avail)})"
            st = mem.get("SwapTotal", 0)
            sf = mem.get("SwapFree", 0)
            swap_line = f"{_fmt_bytes(max(0, st - sf))} / {_fmt_bytes(st)}"
        except Exception:
            pass

        _, kern, _ = _run(["uname", "-r"], timeout=2)
        return {
            "kernel": kern or "--",
            "memory": mem_line,
            "swap": swap_line,
            "services": services,
        }

    def restart_user_service(self, unit):
        rc, _, err = _run(["systemctl", "--user", "restart", unit], timeout=45)
        ok = rc == 0
        if self.notifier:
            self.notifier.notify(
                unit,
                "Restarted" if ok else f"Failed: {err}",
                "success" if ok else "error",
                2500,
            )
        return ok, err

    def get_user_service_logs(self, unit, lines=120):
        _, out, err = _run(
            ["journalctl", "--user", "-u", unit, "-n", str(lines), "--no-pager"],
            timeout=6,
        )
        return out or err or "(no logs)"

    def run_health_check(self):
        lines = []
        _, k, _ = _run(["uname", "-r"], timeout=2)
        lines.append(f"Kernel: {k}")
        _, f_sys, _ = _run(["systemctl", "--failed", "--no-pager", "--no-legend"], timeout=4)
        _, f_usr, _ = _run(["systemctl", "--user", "--failed", "--no-pager", "--no-legend"], timeout=4)
        lines.append(f"Failed system units: {f_sys or 'none'}")
        lines.append(f"Failed user units:   {f_usr or 'none'}")
        lines.append("\n=== AI Stack Endpoints ===")
        for name, port in [
            ("Z13 Router", RouterController()._port()),
            ("Qwen4-35B-A3B (gufo)", _LLM_PORT),
            ("Muse Glimmer 1.5 (osmos)", MuseController()._port()),
            ("Jev NPU (flm-decision)", _JEV_PORT),
            *([("MiniSkydive-Z13", MiniSkydiveController._port_for_env(MiniSkydiveController.ENV_FILE))] if _unit_installed(MiniSkydiveController.SERVICE, user=True) else []),
        ]:
            up = _tcp_open("127.0.0.1", port, timeout=1.0)
            lines.append(f"  [{'UP' if up else 'DOWN':4s}] {name:28s} :{port}")
        docker_bin = shutil.which("docker")
        if docker_bin:
            rc_g, g_diag, g_err = _run(
                [docker_bin, "exec", _LLM_CONTAINER, "gufo", "diagnose"],
                timeout=12,
            )
            if rc_g != 0 and "permission" in (g_err or "").lower():
                rc_g, g_diag, g_err = _run(
                    ["sudo", "-n", docker_bin, "exec", _LLM_CONTAINER, "gufo", "diagnose"],
                    timeout=12,
                )
            if g_diag:
                lines.append("\n=== gufo diagnose (summary) ===")
                for l in g_diag.splitlines():
                    if any(tok in l for tok in ("Overall Status", "[PASS]", "[WARN]", "[FAIL]", "Engine Revision")):
                        lines.append("  " + l.strip())
            elif g_err:
                lines.append(f"\ngufo diagnose: {g_err}")
        else:
            lines.append("\ngufo diagnose: docker not installed")
        return "\n".join(lines)


class OpsManager:
    """Facade combining Z13 Router, Muse Glimmer 1.5, Jev NPU, optional MiniSkydive/Clash/NodeBabyLink, and System Ops."""

    def __init__(self, notifier=None):
        self.notifier = notifier
        self.router = RouterController(notifier)
        self.muse = MuseController(notifier)
        self.skydive = MiniSkydiveController(notifier)
        self.clash = ClashController(notifier)
        self.nblink = NodeBabyLinkController(notifier)
        self.jev = JevController(notifier)
        self.sysops = SystemOpsController(notifier)

    def get_compact_summary(self):
        """Lightweight snapshot for the main Dashboard's AI & Ops cards (skips uninstalled optional tools)."""
        return {
            "router": self.router.get_status(),
            "muse": self.muse.get_status(),
            "jev": self.jev.get_status(),
            "skydive": self.skydive.get_status() if self.skydive.is_installed() else {"installed": False, "active": False, "state": "not_installed"},
            "clash": self.clash.get_status() if self.clash.is_installed() else {"installed": False, "active": False, "state": "not_installed"},
            "nblink": self.nblink.get_status() if self.nblink.is_installed() else {"installed": False, "active": False, "state": "not_installed"},
        }
