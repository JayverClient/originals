"""Zero-dependency engine-side SDK for Jayver Engine Protocol JEP/1.0."""
from __future__ import annotations
import json, os, queue, sys, threading, time
from typing import Any, Callable, Optional

class JayverError(RuntimeError):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message); self.code = code; self.data = data

class JayverSDK:
    """NDJSON JSON-RPC engine SDK. Register hooks/actions, then call serve()."""
    def __init__(self, input_stream=None, output_stream=None, max_frame_bytes: int = 1_048_576):
        self.input = input_stream or sys.stdin.buffer
        self.output = output_stream or sys.stdout.buffer
        self.max_frame_bytes = max_frame_bytes
        self.engine_id = os.environ.get("JAYVER_ENGINE_ID", "")
        self.session_id = os.environ.get("JAYVER_SESSION_ID", "")
        self.protocol = "jep/1.0"
        self.granted_permissions: set[str] = set()
        self._lock = threading.Lock()
        self._actions: dict[str, Callable[[dict], Any]] = {}
        self._hooks: dict[str, Callable[[dict], Any]] = {}
        self._events: dict[str, Callable[[dict], Any]] = {}
        self._closed = threading.Event()
        self._started = time.monotonic()

    def on_action(self, action_id: str, handler: Callable[[dict], Any]) -> "JayverSDK":
        self._actions[action_id] = handler; return self

    def on_hook(self, hook_name: str, handler: Callable[[dict], Any]) -> "JayverSDK":
        self._hooks[hook_name] = handler; return self

    def on_event(self, event_name: str, handler: Callable[[dict], Any]) -> "JayverSDK":
        self._events[event_name] = handler; return self

    def log(self, level: str, message: str, **fields: Any) -> None:
        self.notify("jayver/log", {"level": level, "message": message, "fields": fields})

    def notify(self, method: str, params: Optional[dict] = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def serve(self) -> None:
        while not self._closed.is_set():
            raw = self.input.readline(self.max_frame_bytes + 1)
            if not raw: break
            if len(raw) > self.max_frame_bytes or not raw.endswith(b"\n"):
                self._send_error(None, -32600, "Invalid or oversized frame"); break
            try:
                message = json.loads(raw.decode("utf-8"))
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise ValueError("Invalid JSON-RPC envelope")
                method = message.get("method")
                if not isinstance(method, str): raise ValueError("Expected host request")
                self._dispatch(message)
            except (UnicodeError, ValueError, json.JSONDecodeError):
                self._send_error(None, -32700, "Parse error"); break
        self._closed.set()

    def _dispatch(self, message: dict) -> None:
        method, params, request_id = message["method"], message.get("params") or {}, message.get("id")
        try:
            if method == "initialize":
                if params.get("protocol") != self.protocol:
                    raise JayverError(-32003, "Unsupported protocol")
                if self.engine_id and params.get("engineId") != self.engine_id:
                    raise JayverError(-32602, "Engine identity mismatch")
                self.engine_id = str(params.get("engineId", self.engine_id))
                self.granted_permissions = set(params.get("grantedPermissions", []))
                result = {"protocol": self.protocol, "engineId": self.engine_id,
                          "engineVersion": os.environ.get("JAYVER_ENGINE_VERSION", "0.0.0"),
                          "capabilities": {"methods": ["health", "hook", "action", "shutdown"]}, "ready": True}
            elif method == "initialized":
                return
            elif method == "health":
                result = {"status": "ok", "uptimeMs": int((time.monotonic()-self._started)*1000)}
            elif method == "hook":
                handler = self._hooks.get(params.get("name"))
                if handler is None: raise JayverError(-32601, "Hook not registered")
                result = {"accepted": True, "data": handler(params.get("context") or {}) or {}}
            elif method == "action":
                handler = self._actions.get(params.get("id"))
                if handler is None: raise JayverError(-32601, "Action not registered")
                result = {"status": "completed", "output": handler(params.get("input") or {}) or {}}
            elif method == "jayver/event":
                handler = self._events.get(params.get("name"))
                if handler: handler(params.get("data") or {})
                return
            elif method == "shutdown":
                result = {"accepted": True}
                if request_id is not None: self._send_result(request_id, result)
                self._closed.set(); return
            else:
                raise JayverError(-32601, "Method not found")
            if request_id is not None: self._send_result(request_id, result)
        except JayverError as exc:
            if request_id is not None: self._send_error(request_id, exc.code, str(exc), exc.data)
        except Exception as exc:
            if request_id is not None: self._send_error(request_id, -32603, "Internal error", {"type": type(exc).__name__})

    def _send(self, message: dict) -> None:
        data = (json.dumps(message, separators=(",", ":"), ensure_ascii=False)+"\n").encode("utf-8")
        if len(data) > self.max_frame_bytes: raise ValueError("Outgoing frame exceeds protocol limit")
        with self._lock:
            self.output.write(data); self.output.flush()

    def _send_result(self, request_id: Any, result: Any) -> None:
        self._send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def _send_error(self, request_id: Any, code: int, message: str, data: Any = None) -> None:
        error = {"code": code, "message": message}
        if data is not None: error["data"] = data
        self._send({"jsonrpc": "2.0", "id": request_id, "error": error})

def main() -> None:
    JayverSDK().serve()

if __name__ == "__main__":
    main()
