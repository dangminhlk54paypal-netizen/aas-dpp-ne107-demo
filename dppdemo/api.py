"""Small HTTP API: a read-only subset of the AAS API (Part 2) plus a DPP endpoint.

Identifiers in paths are base64url-encoded (without padding), as in the AAS API.

GET /shells
GET /shells/{aasId}
GET /submodels
GET /submodels/{smId}
GET /submodels/{smId}/$value
GET /submodels/{smId}/submodel-elements/{idShortPath}        (path with dots, list index as number)
GET /submodels/{smId}/submodel-elements/{idShortPath}/$value
GET /dpp/{aasId}?role=public|operator|service
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from basyx.aas import model
from basyx.aas.adapter.json import AASToJsonEncoder

from .dpp import ROLES, build_view, value_only


def b64(identifier: str) -> str:
    return base64.urlsafe_b64encode(identifier.encode()).decode().rstrip("=")


_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")


def unb64(s: str) -> str:
    # urlsafe_b64decode silently drops invalid characters, so check the alphabet first.
    if not _B64URL.match(s):
        raise binascii.Error("not base64url")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode()


class ApiError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status, self.text = status, text


def resolve_path(sm: model.Submodel, path: str):
    el = sm
    for part in path.split("."):
        if isinstance(el, model.SubmodelElementList):
            try:
                el = el.value[int(part)]
            except (ValueError, IndexError):
                raise ApiError(404, f"no list element '{part}'")
        else:
            try:
                el = el.get_referable(part)
            except KeyError:
                raise ApiError(404, f"no element '{part}'")
    return el


class AasApi:
    """Routing logic, independent of the HTTP server (easy to test)."""

    def __init__(self, store: model.DictIdentifiableStore, lock: threading.Lock | None = None):
        self.store = store
        self.lock = lock or threading.Lock()

    def _get(self, b64id: str, cls):
        try:
            ident = unb64(b64id)
        except (binascii.Error, UnicodeDecodeError):
            raise ApiError(400, "identifier is not valid base64url")
        try:
            obj = self.store.get_item(ident)
        except KeyError:
            raise ApiError(404, f"'{ident}' not found")
        if not isinstance(obj, cls):
            raise ApiError(404, f"'{ident}' is not a {cls.__name__}")
        return obj

    def handle(self, path: str, query: dict[str, list[str]]):
        parts = [unquote(p) for p in path.strip("/").split("/") if p]
        with self.lock:
            return self._route(parts, query)

    def _route(self, parts: list[str], query):
        if parts == ["shells"]:
            return {"result": [o for o in self.store if isinstance(o, model.AssetAdministrationShell)]}
        if len(parts) == 2 and parts[0] == "shells":
            return self._get(parts[1], model.AssetAdministrationShell)
        if parts == ["submodels"]:
            return {"result": [o for o in self.store if isinstance(o, model.Submodel)]}
        if len(parts) >= 2 and parts[0] == "submodels":
            sm = self._get(parts[1], model.Submodel)
            rest = parts[2:]
            if not rest:
                return sm
            if rest == ["$value"]:
                return value_only(sm)
            if rest[0] == "submodel-elements" and len(rest) in (2, 3):
                el = resolve_path(sm, rest[1])
                if len(rest) == 3:
                    if rest[2] != "$value":
                        raise ApiError(404, "unknown path")
                    return value_only(el)
                return el
        if len(parts) == 2 and parts[0] == "dpp":
            aas = self._get(parts[1], model.AssetAdministrationShell)
            role = query.get("role", ["public"])[0]
            if role not in ROLES:
                raise ApiError(400, f"role must be one of {ROLES}")
            return build_view(self.store, role) | {"aasId": aas.id}
        raise ApiError(404, "unknown path")

    def to_json(self, obj) -> str:
        return json.dumps(obj, cls=AASToJsonEncoder, ensure_ascii=False, indent=2)


def make_server(api: AasApi, port: int = 8081) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            try:
                status, body = 200, api.to_json(api.handle(url.path, parse_qs(url.query)))
            except ApiError as exc:
                status, body = exc.status, json.dumps({"messages": [{"messageType": "Error", "text": exc.text}]})
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # keep console quiet
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
