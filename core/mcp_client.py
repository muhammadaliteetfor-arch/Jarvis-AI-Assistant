"""MCP (Model Context Protocol) JSON-RPC 2.0 client supporting stdio & HTTP/SSE with health checks and reconnect."""
import json
import os
import subprocess
import threading
import time
import requests


class _StdioMCPServer:
    transport = "stdio"

    def __init__(self, name, cfg):
        self.name = name
        self.cfg = cfg
        self.proc = None
        self.tools = []
        self._id = 0
        self._lock = threading.Lock()
        self.healthy = False

    def start(self):
        self.stop()
        cmd = [self.cfg["command"]] + list(self.cfg.get("args", []))
        env = os.environ.copy()
        env.update({str(k): str(v) for k, v in (self.cfg.get("env") or {}).items()})
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            env=env,
        )
        res = self._request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "jarvis-hud", "version": "2.0"},
        })
        if res is None:
            self.stop()
            return False
        self._notify("notifications/initialized", {})
        listed = self._request("tools/list", {})
        self.tools = (listed or {}).get("tools", [])
        self.healthy = True
        return True

    def is_alive(self):
        return bool(self.proc and self.proc.poll() is None and self.healthy)

    def _notify(self, method, params):
        if not self.proc or self.proc.poll() is not None:
            return
        msg = json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n"
        self.proc.stdin.write(msg)
        self.proc.stdin.flush()

    def _request(self, method, params, timeout=12.0):
        if not self.proc or self.proc.poll() is not None:
            return None
        with self._lock:
            self._id += 1
            req_id = self._id
            msg = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n"
            try:
                self.proc.stdin.write(msg)
                self.proc.stdin.flush()
            except Exception:
                self.healthy = False
                return None

            out = {}
            done = threading.Event()

            def _read():
                while not done.is_set():
                    line = self.proc.stdout.readline()
                    if not line:
                        break
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if obj.get("id") == req_id:
                        out["res"] = obj
                        break
                done.set()

            t = threading.Thread(target=_read, daemon=True)
            t.start()
            done.wait(timeout)
            if "res" not in out:
                self.healthy = False
                return None
            return out["res"].get("result")

    def call_tool(self, tool_name, arguments):
        if not self.is_alive():
            if not self.start():
                return "MCP server unavailable after reconnect."
        res = self._request("tools/call", {"name": tool_name, "arguments": arguments or {}}, timeout=20.0)
        if res is None:
            # Bounded auto-reconnect retry once
            if self.start():
                res = self._request("tools/call", {"name": tool_name, "arguments": arguments or {}}, timeout=20.0)
        if not res:
            self.healthy = False
            return "MCP tool did not respond."
        parts = [c.get("text", "") for c in res.get("content", []) if isinstance(c, dict) and c.get("text")]
        return "\n".join(parts) or json.dumps(res)

    def stop(self):
        self.healthy = False
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.proc = None


class _HttpSseMCPServer:
    """MCP Streamable HTTP / SSE JSON-RPC 2.0 client."""

    def __init__(self, name, cfg):
        self.name = name
        self.cfg = cfg
        self.transport = str(cfg.get("transport") or "http").lower()
        self.url = str(cfg.get("url") or "").strip()
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        for k, v in (cfg.get("headers") or {}).items():
            self.headers[str(k)] = str(v)
        self.timeout = float(cfg.get("timeout", 15.0))
        self.tools = []
        self._id = 0
        self._lock = threading.Lock()
        self.session_id = ""
        self.healthy = False

    def start(self):
        if not self.url:
            return False
        res = self._request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "jarvis-hud", "version": "2.0"},
        })
        if res is None:
            self.healthy = False
            return False
        self._notify("notifications/initialized", {})
        listed = self._request("tools/list", {})
        self.tools = (listed or {}).get("tools", [])
        self.healthy = True
        return True

    def is_alive(self):
        return bool(self.url and self.healthy)

    def _parse_response(self, resp):
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in ctype or resp.text.lstrip().startswith("data:"):
            last_obj = None
            for line in resp.text.splitlines():
                s = line.strip()
                if s.startswith("data:"):
                    payload = s[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    try:
                        obj = json.loads(payload)
                        if "result" in obj or "error" in obj:
                            last_obj = obj
                    except json.JSONDecodeError:
                        continue
            return last_obj
        return resp.json()

    def _notify(self, method, params):
        headers = dict(self.headers)
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        try:
            requests.post(
                self.url,
                headers=headers,
                json={"jsonrpc": "2.0", "method": method, "params": params},
                timeout=min(5.0, self.timeout),
            )
        except Exception:
            pass

    def _request(self, method, params):
        with self._lock:
            self._id += 1
            req_id = self._id
            headers = dict(self.headers)
            if self.session_id:
                headers["Mcp-Session-Id"] = self.session_id
            try:
                resp = requests.post(
                    self.url,
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
                    timeout=self.timeout,
                )
                if resp.headers.get("Mcp-Session-Id"):
                    self.session_id = resp.headers["Mcp-Session-Id"]
                if resp.status_code not in (200, 202):
                    self.healthy = False
                    return None
                obj = self._parse_response(resp)
                return (obj or {}).get("result")
            except Exception:
                self.healthy = False
                return None

    def call_tool(self, tool_name, arguments):
        if not self.is_alive():
            if not self.start():
                return "HTTP/SSE MCP server unavailable."
        res = self._request("tools/call", {"name": tool_name, "arguments": arguments or {}})
        if res is None and self.start():
            res = self._request("tools/call", {"name": tool_name, "arguments": arguments or {}})
        if not res:
            self.healthy = False
            return "MCP HTTP/SSE tool did not respond."
        parts = [c.get("text", "") for c in res.get("content", []) if isinstance(c, dict) and c.get("text")]
        return "\n".join(parts) or json.dumps(res)

    def stop(self):
        self.healthy = False


class MCPManager:
    """Loads mcp_servers.json (stdio + http/sse) and exposes MCP tools with health & auto-reconnect."""

    def __init__(self, config_path):
        self.config_path = config_path
        self.servers = {}
        self.tool_map = {}

    def ensure_config(self):
        if not os.path.exists(self.config_path):
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump({"mcpServers": {}}, f, indent=2)

    def _register_server_tools(self, name, srv):
        for t in srv.tools:
            tname = f"mcp__{name}__{t['name']}"[:64]
            self.tool_map[tname] = (
                srv,
                t["name"],
                t.get("description", ""),
                t.get("inputSchema", {"type": "object", "properties": {}}),
            )

    def load(self):
        self.stop_all()
        self.ensure_config()
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            return []
        loaded = []
        for name, scfg in (cfg.get("mcpServers") or {}).items():
            if not isinstance(scfg, dict) or scfg.get("disabled"):
                continue
            transport = str(scfg.get("transport") or ("http" if scfg.get("url") else "stdio")).lower()
            if transport in ("http", "sse") and scfg.get("url"):
                srv = _HttpSseMCPServer(name, scfg)
            elif scfg.get("command"):
                srv = _StdioMCPServer(name, scfg)
            else:
                continue
            try:
                if srv.start():
                    self.servers[name] = srv
                    self._register_server_tools(name, srv)
                    loaded.append(name)
            except Exception as e:
                print("MCP load error:", name, repr(e))
        return loaded

    def health_check(self, reconnect=True):
        """Inspect all configured servers; reconnect any dropped server if reconnect=True."""
        report = {}
        for name, srv in list(self.servers.items()):
            alive = srv.is_alive()
            if not alive and reconnect:
                alive = srv.start()
                if alive:
                    self._register_server_tools(name, srv)
            report[name] = {
                "transport": getattr(srv, "transport", "stdio"),
                "ok": bool(alive),
                "healthy": bool(alive),
                "status": "ok" if alive else "disconnected",
                "tools": len(getattr(srv, "tools", [])),
                "checked_at": time.time(),
            }
        return report

    def openai_tools(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": fname,
                    "description": desc or f"MCP tool {orig} from {srv.name}",
                    "parameters": schema or {"type": "object", "properties": {}},
                },
            }
            for fname, (srv, orig, desc, schema) in self.tool_map.items()
        ]

    def call_tool(self, fname, arguments):
        if fname not in self.tool_map:
            return None
        srv, orig, _, _ = self.tool_map[fname]
        return srv.call_tool(orig, arguments)

    def stop_all(self):
        for srv in self.servers.values():
            srv.stop()
        self.servers.clear()
        self.tool_map.clear()
