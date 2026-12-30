"""Hybrid offline AI fallback via local Ollama with structured tool calling and vision support."""
import json
import os
import re
import time
import uuid
import requests


_VISION_HINTS = ("vision", "llava", "moondream", "minicpm-v", "bakllava", "qwen2.5vl", "qwen2-vl", "llama3.2-vision")
_ORIG_REQUESTS_GET = requests.get
_ORIG_REQUESTS_POST = requests.post


def _extract_json_payload(text):
    """Extract a JSON dict/list from raw model output if present."""
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, flags=re.IGNORECASE)
    cand = m.group(1).strip() if m else raw
    for opener, closer in (("{", "}"), ("[", "]")):
        s = cand.find(opener)
        e = cand.rfind(closer)
        if s >= 0 and e > s:
            try:
                return json.loads(cand[s:e + 1])
            except json.JSONDecodeError:
                pass
    return None


class OfflineLLM:
    """Zero-footprint until Ollama is running locally on http://127.0.0.1:11434."""

    def __init__(self, base_url=None, model=None, vision_model=None, tags_cache_ttl: float = 15.0):
        self.base_url = (base_url or os.getenv("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
        self.preferred_model = model or os.getenv("OLLAMA_MODEL") or ""
        self.preferred_vision_model = vision_model or os.getenv("OLLAMA_VISION_MODEL") or ""
        self._cached_model = None
        self._cached_models = []
        self._tags_cache_ttl = max(0.0, float(tags_cache_ttl))
        self._tags_cache_ts = 0.0
        self._session = requests.Session()
        self.last_error = ""

    def _http_get(self, url, **kwargs):
        if requests.get is not _ORIG_REQUESTS_GET:
            return requests.get(url, **kwargs)
        return self._session.get(url, **kwargs)

    def _http_post(self, url, **kwargs):
        if requests.post is not _ORIG_REQUESTS_POST:
            return requests.post(url, **kwargs)
        return self._session.post(url, **kwargs)

    def list_models(self, force_refresh: bool = False):
        now = time.monotonic()
        if not force_refresh and self._tags_cache_ttl > 0 and self._tags_cache_ts > 0:
            if (now - self._tags_cache_ts) < self._tags_cache_ttl:
                return list(self._cached_models)
        try:
            r = self._http_get(self.base_url + "/api/tags", timeout=0.6)
            self._tags_cache_ts = now
            if r.status_code != 200:
                self._cached_models = []
                self.last_error = f"Ollama /api/tags HTTP {r.status_code}"
                return []
            models = [m.get("name") for m in r.json().get("models", []) if m.get("name")]
            self._cached_models = models
            self.last_error = ""
            return list(models)
        except Exception as exc:
            self._tags_cache_ts = now
            self._cached_models = []
            self.last_error = f"Ollama unreachable: {exc}"
            return []

    def available_model(self):
        models = self.list_models()
        if not models:
            return None
        if self.preferred_model and self.preferred_model in models:
            return self.preferred_model
        if self.preferred_model:
            return self.preferred_model
        self._cached_model = models[0]
        return self._cached_model

    def available_vision_model(self):
        models = self.list_models()
        if not models:
            return None
        if self.preferred_vision_model:
            return self.preferred_vision_model
        for m in models:
            low = m.lower()
            if any(h in low for h in _VISION_HINTS):
                return m
        return None

    def status(self):
        model = self.available_model()
        vmodel = self.available_vision_model()
        return {"available": bool(model), "model": model, "vision_model": vmodel}

    def chat(self, messages, timeout=45, model=None):
        chosen = model or self.available_model()
        if not chosen:
            return None
        try:
            r = self._http_post(
                self.base_url + "/api/chat",
                json={"model": chosen, "messages": messages, "stream": False},
                timeout=timeout,
            )
            if r.status_code != 200:
                self.last_error = f"Ollama /api/chat HTTP {r.status_code}"
                return None
            self.last_error = ""
            return (r.json().get("message") or {}).get("content", "").strip() or None
        except Exception as exc:
            self.last_error = f"Ollama chat error: {exc}"
            return None

    def chat_with_tools(self, messages, tools=None, timeout=60, model=None):
        """Call Ollama /api/chat with tools and normalize native or JSON-fallback tool calls."""
        chosen = model or self.available_model()
        if not chosen:
            return None

        payload = {"model": chosen, "messages": messages, "stream": False}
        if tools:
            payload["tools"] = tools

        try:
            r = self._http_post(self.base_url + "/api/chat", json=payload, timeout=timeout)
            if r.status_code == 200:
                data = r.json()
                msg = data.get("message") or {}
                raw_tcs = msg.get("tool_calls") or []
                norm_tcs = self._normalize_tool_calls(raw_tcs)
                content = (msg.get("content") or "").strip()
                if not norm_tcs and tools and content:
                    norm_tcs = self._extract_fallback_tool_calls(content, tools)
                    if norm_tcs:
                        content = ""
                self.last_error = ""
                return {
                    "content": content,
                    "tool_calls": norm_tcs,
                    "model": chosen,
                    "usage": {
                        "prompt_tokens": int(data.get("prompt_eval_count") or 0),
                        "completion_tokens": int(data.get("eval_count") or 0),
                    },
                }
            self.last_error = f"Ollama /api/chat HTTP {r.status_code}"
        except Exception as exc:
            self.last_error = f"Ollama chat_with_tools error: {exc}"

        # Fallback for older Ollama servers/models that reject the `tools` parameter
        if tools:
            tool_desc = "\n".join(
                f"- {t['function']['name']}: {t['function'].get('description', '')} "
                f"params={json.dumps(t['function'].get('parameters', {}))}"
                for t in tools[:16]
            )
            prompt_addon = (
                "\n\nIf a tool is needed, respond ONLY with JSON: "
                '{"tool_calls":[{"name":"tool_name","arguments":{...}}]}'
                "\nAvailable tools:\n" + tool_desc
            )
            aug_msgs = list(messages)
            if aug_msgs and aug_msgs[0].get("role") == "system":
                aug_msgs[0] = dict(aug_msgs[0], content=str(aug_msgs[0].get("content", "")) + prompt_addon)
            else:
                aug_msgs.insert(0, {"role": "system", "content": prompt_addon.strip()})
            txt = self.chat(aug_msgs, timeout=timeout, model=chosen)
            if txt:
                norm_tcs = self._extract_fallback_tool_calls(txt, tools)
                return {
                    "content": "" if norm_tcs else txt,
                    "tool_calls": norm_tcs,
                    "model": chosen,
                    "usage": {},
                }
        return None

    @staticmethod
    def _normalize_tool_calls(raw_tcs):
        norm = []
        for tc in raw_tcs or []:
            fn_obj = tc.get("function") or {}
            name = str(fn_obj.get("name") or tc.get("name") or "").strip()
            if not name:
                continue
            args = fn_obj.get("arguments")
            if isinstance(args, dict):
                args_str = json.dumps(args)
            elif isinstance(args, str):
                args_str = args
            else:
                args_str = "{}"
            norm.append({
                "id": str(tc.get("id") or f"ollama_{uuid.uuid4().hex[:8]}"),
                "type": "function",
                "function": {"name": name, "arguments": args_str},
            })
        return norm

    @staticmethod
    def _extract_fallback_tool_calls(text, tools):
        valid_names = {t["function"]["name"] for t in (tools or []) if isinstance(t, dict) and t.get("function")}
        parsed = _extract_json_payload(text)
        if not parsed:
            return []
        candidates = []
        if isinstance(parsed, dict):
            if isinstance(parsed.get("tool_calls"), list):
                candidates = parsed["tool_calls"]
            elif parsed.get("tool") or parsed.get("name"):
                candidates = [parsed]
        elif isinstance(parsed, list):
            candidates = parsed

        out = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            fn_obj = item.get("function") if isinstance(item.get("function"), dict) else item
            name = str(fn_obj.get("name") or fn_obj.get("tool") or "").strip()
            if name not in valid_names:
                continue
            args = fn_obj.get("arguments") if "arguments" in fn_obj else fn_obj.get("args", {})
            if not isinstance(args, (dict, str)):
                args = {}
            out.append({
                "id": f"ollama_{uuid.uuid4().hex[:8]}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": args if isinstance(args, str) else json.dumps(args),
                },
            })
        return out

    def chat_vision(self, prompt, image_b64, timeout=90):
        """Run local multimodal vision inference via Ollama when a vision model is installed."""
        vmodel = self.available_vision_model()
        if not vmodel or not image_b64:
            return None
        clean_b64 = image_b64.split(",", 1)[-1] if "," in image_b64 else image_b64
        try:
            r = self._http_post(
                self.base_url + "/api/chat",
                json={
                    "model": vmodel,
                    "messages": [{"role": "user", "content": prompt, "images": [clean_b64]}],
                    "stream": False,
                },
                timeout=timeout,
            )
            if r.status_code != 200:
                self.last_error = f"Ollama vision HTTP {r.status_code}"
                return None
            self.last_error = ""
            return (r.json().get("message") or {}).get("content", "").strip() or None
        except Exception as exc:
            self.last_error = f"Ollama vision error: {exc}"
            return None

    def stream_chat(self, messages, on_token, stop_check=None, timeout=60, model=None):
        chosen = model or self.available_model()
        if not chosen:
            return None
        full = []
        try:
            with self._http_post(
                self.base_url + "/api/chat",
                json={"model": chosen, "messages": messages, "stream": True},
                stream=True,
                timeout=timeout,
            ) as r:
                if r.status_code != 200:
                    self.last_error = f"Ollama stream HTTP {r.status_code}"
                    return None
                for line in r.iter_lines(decode_unicode=True):
                    if stop_check and stop_check():
                        break
                    if not line:
                        continue
                    data = json.loads(line)
                    tok = (data.get("message") or {}).get("content", "")
                    if tok:
                        full.append(tok)
                        on_token(tok)
                    if data.get("done"):
                        break
            self.last_error = ""
            return "".join(full).strip() or None
        except Exception as exc:
            self.last_error = f"Ollama stream error: {exc}"
            return None
