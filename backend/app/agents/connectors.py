"""External Agent Integration Hub: REST, OpenAI-compatible, Ollama, MCP (HTTP) and whitelisted internal agents.

Everything an external agent returns is UNTRUSTED DATA: it is size-capped, schema-validated, sanitised and reported
separately as `external_findings`. It is never used as verified evidence, never placed into a system prompt and
never able to change permissions. Secrets live in environment variables; config stores only the variable's name.
"""
import ipaddress
import json
import os
import re
import time
from typing import Any, Callable, Dict, List
from urllib.parse import urlparse

import httpx
import jsonschema

from app.agents import registry
from app.agents.schemas import ConnectorConfig
from app.agents.store import update_json

MAX_BYTES = 200_000
MAX_STR = 4000
_INJECTION = re.compile(r"ignore (all |any )?(previous|prior|above)|system prompt|you are now|disregard .{0,30}instructions|"
                        r"override|new instructions", re.I)


# ---- internal (in-process) agents: an explicit whitelist, no dynamic imports ------------------------------------

def _law_mapping(payload: Dict[str, Any]) -> Dict[str, Any]:
    from app.rag.law_mapping_service import get_law_mapping_service
    res = get_law_mapping_service().lookup_section(str(payload.get("act", "")), str(payload.get("section", "")))
    return {"found": bool(res), "mapping": res}


INTERNAL_AGENTS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {"law_mapping_lookup": _law_mapping}


# ---- config CRUD ---------------------------------------------------------------------------------------------

def list_connectors() -> List[ConnectorConfig]:
    return [ConnectorConfig(**c) for c in registry.get_state()["connectors"].values()]


def get_connector(cid: str) -> ConnectorConfig:
    c = registry.get_state()["connectors"].get(cid)
    if not c:
        raise KeyError(cid)
    return ConnectorConfig(**c)


def _check_endpoint(c: ConnectorConfig) -> None:
    if c.type == "internal_python":
        if c.endpoint not in INTERNAL_AGENTS:
            raise ValueError(f"internal agent '{c.endpoint}' is not whitelisted; available: {sorted(INTERNAL_AGENTS)}")
        return
    u = urlparse(c.endpoint)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("endpoint must be an http(s) URL")
    try:
        ip = ipaddress.ip_address(u.hostname)
        if ip.is_link_local:
            raise ValueError("link-local addresses (cloud metadata) are not allowed")
    except ValueError as e:
        if "link-local" in str(e):
            raise
    for s in (c.input_schema, c.output_schema):
        if s:
            jsonschema.Draft202012Validator.check_schema(s)


def save_connector(c: ConnectorConfig) -> ConnectorConfig:
    _check_endpoint(c)
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", c.id):
        raise ValueError("id must be 1-40 chars of letters, digits, _ or -")
    if c.auth_env and not re.fullmatch(r"[A-Z_][A-Z0-9_]*", c.auth_env):
        raise ValueError("auth_env must be an environment variable NAME (e.g. MY_AGENT_KEY), not the secret itself")
    update_json(registry.STATE, registry._default_state(), lambda st: (st["connectors"].__setitem__(c.id, c.model_dump()) or st))
    return c


def delete_connector(cid: str) -> None:
    update_json(registry.STATE, registry._default_state(), lambda st: (st["connectors"].pop(cid, None) and None) or st)


# ---- calling -------------------------------------------------------------------------------------------------

def _headers(c: ConnectorConfig) -> Dict[str, str]:
    h = {"Content-Type": "application/json"}
    if c.auth_type != "none":
        secret = os.environ.get(c.auth_env or "")
        if not secret:
            raise PermissionError(f"environment variable {c.auth_env or '(unset)'} is not set")
        h[c.auth_header] = f"Bearer {secret}" if c.auth_type == "bearer" else secret
    return h


def sanitize(obj: Any, flags: List[str], depth: int = 0) -> Any:
    """Cap string/collection sizes, drop control characters, flag instruction-like text."""
    if depth > 6:
        return None
    if isinstance(obj, str):
        s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", obj)[:MAX_STR]
        if _INJECTION.search(s):
            flags.append("instruction-like text")
        return s
    if isinstance(obj, dict):
        return {str(k)[:80]: sanitize(v, flags, depth + 1) for k, v in list(obj.items())[:50]}
    if isinstance(obj, list):
        return [sanitize(v, flags, depth + 1) for v in obj[:50]]
    return obj if isinstance(obj, (int, float, bool)) or obj is None else str(obj)[:MAX_STR]


def _parse_sse_or_json(r: httpx.Response) -> Any:
    if len(r.content) > MAX_BYTES:
        raise ValueError("response too large")
    if "text/event-stream" in r.headers.get("content-type", ""):
        for ln in r.text.splitlines():
            if ln.startswith("data:"):
                return json.loads(ln[5:].strip())
        raise ValueError("empty event stream")
    return r.json()


def _call_raw(c: ConnectorConfig, payload: Dict[str, Any]) -> Any:
    if c.type == "internal_python":
        return INTERNAL_AGENTS[c.endpoint](payload)
    h, t = _headers(c), c.timeout_s
    q = str(payload.get("question", json.dumps(payload)))
    if c.type == "rest":
        r = httpx.post(c.endpoint, json=payload, headers=h, timeout=t)
    elif c.type == "openai_compatible":
        r = httpx.post(c.endpoint.rstrip("/") + "/chat/completions", headers=h, timeout=t,
                       json={"model": c.model, "messages": [{"role": "user", "content": q}], "temperature": 0.1})
    elif c.type == "ollama":
        r = httpx.post(c.endpoint.rstrip("/") + "/api/chat", headers=h, timeout=t,
                       json={"model": c.model, "stream": False, "messages": [{"role": "user", "content": q}]})
    else:  # mcp over HTTP JSON-RPC (stdio servers are not supported)
        r = httpx.post(c.endpoint, headers={**h, "Accept": "application/json, text/event-stream"}, timeout=t,
                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": c.mcp_tool, "arguments": payload}})
    r.raise_for_status()
    data = _parse_sse_or_json(r)
    if c.type == "openai_compatible":
        text = data["choices"][0]["message"]["content"]
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}
    if c.type == "ollama":
        return {"text": data["message"]["content"]}
    if c.type == "mcp":
        if "error" in data:
            raise ValueError(f"MCP error: {str(data['error'])[:150]}")
        return data.get("result", {})
    return data


def call_connector(c: ConnectorConfig, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Returns {ok, data, error, suspicious, ms}. Never raises."""
    t0, last = time.time(), None
    for _ in range(c.retries + 1):
        try:
            if c.input_schema:
                jsonschema.validate(payload, c.input_schema)
            raw = _call_raw(c, payload)
            if c.output_schema:
                jsonschema.validate(raw, c.output_schema)
            flags: List[str] = []
            data = sanitize(raw, flags)
            return {"ok": True, "data": data, "error": None, "suspicious": sorted(set(flags)),
                    "ms": round((time.time() - t0) * 1000)}
        except jsonschema.ValidationError as e:
            last = f"response failed schema validation: {e.message[:150]}"
            break                                                   # a bad response will not improve on retry
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:150]}"
    return {"ok": False, "data": None, "error": last, "suspicious": [], "ms": round((time.time() - t0) * 1000)}


def health_check(cid: str) -> Dict[str, Any]:
    c = get_connector(cid)
    t0 = time.time()
    try:
        if c.type == "internal_python":
            ok, detail = c.endpoint in INTERNAL_AGENTS, "whitelisted"
        else:
            h = _headers(c)
            if c.type == "ollama":
                r = httpx.get(c.endpoint.rstrip("/") + "/api/tags", timeout=min(c.timeout_s, 8), headers=h)
            elif c.type == "openai_compatible":
                r = httpx.get(c.endpoint.rstrip("/") + "/models", timeout=min(c.timeout_s, 8), headers=h)
            elif c.type == "mcp":
                r = httpx.post(c.endpoint, timeout=min(c.timeout_s, 8), headers={**h, "Accept": "application/json, text/event-stream"},
                               json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            else:
                r = httpx.get(c.endpoint, timeout=min(c.timeout_s, 8), headers=h)
            ok, detail = r.status_code < 500, f"HTTP {r.status_code}"
        health = {"status": "healthy" if ok else "unhealthy", "detail": detail}
    except Exception as e:
        health = {"status": "unreachable", "detail": f"{type(e).__name__}: {str(e)[:120]}"}
    health.update(ms=round((time.time() - t0) * 1000), checked_at=time.time())
    update_json(registry.STATE, registry._default_state(),
                lambda st: (st["connectors"].get(cid, {}).__setitem__("health", health) or st))
    return health


def run_enabled(question: str) -> List[Dict[str, Any]]:
    """Calls every enabled connector in turn; results are findings for display, not evidence."""
    out = []
    for c in list_connectors():
        if not c.enabled:
            continue
        res = call_connector(c, {"question": question})
        out.append({"connector": c.id, "name": c.name, "speciality": c.speciality, "type": c.type,
                    "trust": "untrusted-unverified", **res})
    return out
