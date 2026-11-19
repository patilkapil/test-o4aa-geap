"""Generic XAA Extension — Envoy ExternalProcessor gRPC service.

Sits between the Agent Gateway and any upstream (MCP server, sub-agent, etc.).
For every request:
  1. Reads the upstream hostname from the Envoy :authority header
  2. Looks up the matching XAA route config for that upstream
  3. Step 1 XAA: RFC 8693 Token Exchange — exchanges the subject token for an
     ID-JAG (Identity Assertion JWT Authorization Grant) at the org AS
  4. Step 2 XAA: RFC 7523 JWT Bearer — exchanges the ID-JAG for an
     upstream-scoped access token at the upstream's Okta auth server
  5. Injects the access token into the configured header before forwarding

Routing (priority order):
  1. XAA_ROUTES   — env var JSON array, one deployment handles multiple upstreams
  2. Single-target env vars — backward-compat fallback (matches all upstreams)

XAA_ROUTES JSON format (array of route objects):
  [
    {
      "upstream_host":        "my-mcp-server-xxx.run.app",
      "okta_default_issuer":  "https://your-org.okta.com",
      "upstream_okta_issuer": "https://your-org.okta.com/oauth2/<as-id>",
      "upstream_resource":    "https://my-mcp-server-xxx.run.app/mcp",
      "client_id":            "<okta-client-id>",
      "client_secret":        "<okta-client-secret>",
      "scope":                "mcp:read",           (optional, default: mcp:read)
      "subject_token_header": "x-user-token",       (optional, default: x-user-token)
      "subject_token_type":   "id_token",           (optional, default: id_token)
      "inject_header":        "x-mcp-bearer"        (optional, default: x-mcp-bearer)
    }
  ]

Single-target env vars (fallback when XAA_ROUTES is not set):
  OKTA_DEFAULT_ISSUER       -- Okta org base URL (Step 1 at /oauth2/v1/token)
  UPSTREAM_OKTA_ISSUER      -- Upstream's Okta AS issuer (Step 2 JWT Bearer)
  UPSTREAM_RESOURCE         -- Upstream resource URI used as 'resource' in Step 1
  XAA_CLIENT_ID             -- Okta client ID for the token exchange
  XAA_CLIENT_SECRET         -- Okta client secret for the token exchange
  XAA_SCOPE                 -- Scope to request (default: mcp:read)
  XAA_SUBJECT_TOKEN_HEADER  -- Header to read the subject token from (default: x-user-token)
  XAA_SUBJECT_TOKEN_TYPE    -- Token type hint for Step 1 (default: id_token)
  XAA_INJECT_HEADER         -- Header to inject the upstream token into (default: x-mcp-bearer)

Deployed to Cloud Run with --use-http2 --port=50051 (gRPC over HTTP/2).
Registered as a CONTENT_AUTHZ extension on the Agent Gateway.
failOpen=true in the authz-policy so traffic flows even if this service
is unavailable.

IMPORTANT: CONTENT_AUTHZ requires FULL_DUPLEX_STREAMED mode.
Body responses MUST use streamed_response with end_of_stream flag —
NOT BodyMutation(body=...).  Using body= causes the Agent Gateway to
strip the body, resulting in HTTP 400 from the MCP server.
"""

import gzip
import json
import logging
import os
import sys
from concurrent import futures

import grpc
import requests as http_requests
from envoy.config.core.v3 import base_pb2 as core_base
from envoy.service.ext_proc.v3 import external_processor_pb2 as ext_proc
from envoy.service.ext_proc.v3 import external_processor_pb2_grpc as ext_proc_grpc

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [XAA] %(levelname)s: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("xaa_extension")

PORT = int(os.getenv("PORT", 50051))

# Okta org base URL — e.g. https://kapil.oktapreview.com (no path)
# Step 1 calls: {OKTA_DEFAULT_ISSUER}/oauth2/v1/token  (org auth server)
OKTA_DEFAULT_ISSUER = os.getenv("OKTA_DEFAULT_ISSUER", "").rstrip("/")

# Upstream-specific config (single-target fallback when XAA_ROUTES is not set)
UPSTREAM_OKTA_ISSUER     = os.getenv("UPSTREAM_OKTA_ISSUER", "").rstrip("/")
UPSTREAM_RESOURCE        = os.getenv("UPSTREAM_RESOURCE", "")
XAA_CLIENT_ID            = os.getenv("XAA_CLIENT_ID", "")
XAA_CLIENT_SECRET        = os.getenv("XAA_CLIENT_SECRET", "")
XAA_SCOPE                = os.getenv("XAA_SCOPE", "mcp:read")
XAA_SUBJECT_TOKEN_HEADER = os.getenv("XAA_SUBJECT_TOKEN_HEADER", "x-user-token")
XAA_SUBJECT_TOKEN_TYPE   = os.getenv("XAA_SUBJECT_TOKEN_TYPE", "id_token")
XAA_INJECT_HEADER        = os.getenv("XAA_INJECT_HEADER", "x-mcp-bearer")

# Multi-target routing table (JSON array) — takes precedence over single-target vars
XAA_ROUTES_JSON          = os.getenv("XAA_ROUTES", "")


# ---------------------------------------------------------------------------
# XAA: Two-step Okta Cross App Access flow
#   Step 1 — RFC 8693 Token Exchange: ID token → ID-JAG (5 min)
#   Step 2 — RFC 7523 JWT Bearer:     ID-JAG   → MCP Bearer token (1 h)
# ---------------------------------------------------------------------------

def _normalize_route(r: dict) -> dict:
    """Normalize a raw route dict (from JSON or env vars) into a resolved config."""
    okta_default  = r["okta_default_issuer"].rstrip("/")
    upstream_as   = r["upstream_okta_issuer"].rstrip("/")
    token_type    = r.get("subject_token_type", "id_token")
    return {
        "upstream_host":      r.get("upstream_host", "*").lower(),
        "step1_url":          f"{okta_default}/oauth2/v1/token",
        "step2_url":          f"{upstream_as}/v1/token",
        "resource":           r["upstream_resource"],
        "audience":           upstream_as,
        "client_id":          r["client_id"],
        "client_secret":      r["client_secret"],
        "scope":              r.get("scope", "mcp:read"),
        "subject_token_type": f"urn:ietf:params:oauth:token-type:{token_type}",
        "subject_token_header": r.get("subject_token_header", "x-user-token").lower(),
        "inject_header":      r.get("inject_header", "x-mcp-bearer"),
    }


def _load_routes() -> list:
    """Load XAA route configs.

    Priority:
      1. XAA_ROUTES env var (JSON array) — set in Cloud Console, no rebuild needed
      2. Single-target env vars — backward-compat fallback (matches all upstreams)
    """
    if XAA_ROUTES_JSON:
        try:
            raw_routes = json.loads(XAA_ROUTES_JSON)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"XAA_ROUTES is not valid JSON: {e}")
        routes = [_normalize_route(r) for r in raw_routes]
        logger.info(f"Loaded {len(routes)} route(s) from XAA_ROUTES env var")
        return routes

    # Single-target fallback
    missing = []
    if not OKTA_DEFAULT_ISSUER:  missing.append("OKTA_DEFAULT_ISSUER")
    if not UPSTREAM_OKTA_ISSUER: missing.append("UPSTREAM_OKTA_ISSUER")
    if not UPSTREAM_RESOURCE:    missing.append("UPSTREAM_RESOURCE")
    if not XAA_CLIENT_ID:        missing.append("XAA_CLIENT_ID")
    if not XAA_CLIENT_SECRET:    missing.append("XAA_CLIENT_SECRET")
    if missing:
        raise RuntimeError(f"Missing required env vars: {', '.join(missing)}")

    route = _normalize_route({
        "upstream_host":        "*",
        "okta_default_issuer":  OKTA_DEFAULT_ISSUER,
        "upstream_okta_issuer": UPSTREAM_OKTA_ISSUER,
        "upstream_resource":    UPSTREAM_RESOURCE,
        "client_id":            XAA_CLIENT_ID,
        "client_secret":        XAA_CLIENT_SECRET,
        "scope":                XAA_SCOPE,
        "subject_token_header": XAA_SUBJECT_TOKEN_HEADER,
        "subject_token_type":   XAA_SUBJECT_TOKEN_TYPE,
        "inject_header":        XAA_INJECT_HEADER,
    })
    logger.info("Loaded 1 route from single-target env vars (matches all upstreams)")
    return [route]


def _match_route(routes: list, authority: str) -> dict | None:
    """Find the matching route config for the given upstream :authority header.

    Strips port from authority (e.g. 'host:443' → 'host').
    A route with upstream_host='*' matches any authority (wildcard/fallback).
    """
    host = authority.split(":")[0].lower()
    for route in routes:
        if route["upstream_host"] == "*" or route["upstream_host"] == host:
            return route
    return None


def _perform_xaa(subject_token: str, cfg: dict) -> str:
    """Okta XAA two-step flow: exchange subject token for upstream Bearer token.

    Step 1 (RFC 8693): Exchange the subject token for an Identity Assertion
    JWT Authorization Grant (ID-JAG) at the Okta org token endpoint.

    Step 2 (RFC 7523): Present the ID-JAG as a jwt-bearer assertion to the
    upstream's Okta AS and receive a standard Bearer access token.
    """
    hdr = {"Content-Type": "application/x-www-form-urlencoded"}

    # ── Step 1: RFC 8693 Token Exchange → ID-JAG ──────────────────────────
    print(f"[XAA STEP 1] RFC 8693 Token Exchange → {cfg['step1_url']}")
    print(f"[XAA STEP 1] subject_token_type={cfg['subject_token_type']}  len={len(subject_token)}")
    print(f"[XAA STEP 1] audience: {cfg['audience']}  resource: {cfg['resource']}")

    r1 = http_requests.post(
        cfg["step1_url"],
        data={
            "grant_type":           "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token":        subject_token,
            "subject_token_type":   cfg["subject_token_type"],
            "requested_token_type": "urn:ietf:params:oauth:token-type:id-jag",
            "audience":             cfg["audience"],
            "resource":             cfg["resource"],
            "scope":                cfg["scope"],
            "client_id":            cfg["client_id"],
            "client_secret":        cfg["client_secret"],
        },
        headers=hdr,
        timeout=10,
    )

    print(f"[XAA STEP 1] Response status: {r1.status_code}")
    print(f"[XAA STEP 1] Response body: {r1.text[:300]}")

    if not r1.ok:
        raise RuntimeError(f"XAA Step 1 (ID-JAG) failed: HTTP {r1.status_code} — {r1.text[:300]}")

    jag = r1.json().get("access_token")
    if not jag:
        raise RuntimeError("XAA Step 1 response missing access_token (ID-JAG)")
    print(f"[XAA STEP 1] ID-JAG obtained (len={len(jag)}, expires_in={r1.json().get('expires_in')}s) ✅")

    # ── Step 2: RFC 7523 JWT Bearer → upstream access token ───────────────
    print(f"[XAA STEP 2] RFC 7523 JWT Bearer → {cfg['step2_url']}")
    print(f"[XAA STEP 2] assertion (ID-JAG) len={len(jag)}")

    r2 = http_requests.post(
        cfg["step2_url"],
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion":  jag,
            "scope":      cfg["scope"],
            "client_id":  cfg["client_id"],
            "client_secret": cfg["client_secret"],
        },
        headers=hdr,
        timeout=10,
    )

    print(f"[XAA STEP 2] Response status: {r2.status_code}")
    print(f"[XAA STEP 2] Response body: {r2.text[:300]}")

    if not r2.ok:
        raise RuntimeError(f"XAA Step 2 (upstream token) failed: HTTP {r2.status_code} — {r2.text[:300]}")

    upstream_token = r2.json().get("access_token")
    if not upstream_token:
        raise RuntimeError(f"XAA Step 2 response missing access_token: {r2.json()}")

    print(f"[XAA STEP 2] Upstream access token obtained (len={len(upstream_token)}) ✅")
    return upstream_token


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _decode_body(data: bytes, headers: dict) -> str:
    """Decode body bytes to a readable string, decompressing gzip if needed."""
    if not data:
        return "<empty>"
    norm = {k.lower(): v for k, v in headers.items()}
    if norm.get("content-encoding") == "gzip":
        try:
            data = gzip.decompress(data)
        except Exception:
            return "<gzip decompression failed>"
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return f"<binary {len(data)} bytes>"


def _header_value(header) -> str:
    """Extract header value, checking raw_value (bytes) before value (string)."""
    if hasattr(header, "raw_value") and header.raw_value:
        raw = header.raw_value
        return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    if hasattr(header, "value") and header.value:
        raw = header.value
        return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    return ""


def _headers_to_dict(header_map) -> dict:
    """Convert Envoy HeaderMap to a plain dict for logging."""
    return {h.key: _header_value(h) for h in header_map.headers}


# ---------------------------------------------------------------------------
# gRPC ExternalProcessor
# ---------------------------------------------------------------------------

class XAAProcessor(ext_proc_grpc.ExternalProcessorServicer):
    """Generic XAA + logging Envoy ExternalProcessor."""

    def __init__(self):
        self._routes = _load_routes()
        for i, r in enumerate(self._routes):
            logger.info(f"Route [{i}]: upstream_host={r['upstream_host']}  "
                        f"resource={r['resource']}  scope={r['scope']}  "
                        f"subject_token_header={r['subject_token_header']}  "
                        f"inject_header={r['inject_header']}")

    def Process(self, request_iterator, context):
        logger.info("=" * 60)
        logger.info("NEW REQUEST intercepted by XAA Extension")
        logger.info("=" * 60)

        req_headers: dict = {}
        resp_headers: dict = {}

        for phase in request_iterator:
            phase_type = phase.WhichOneof("request")

            # ── 1. REQUEST HEADERS ────────────────────────────────────────
            if phase_type == "request_headers":
                req_headers = _headers_to_dict(phase.request_headers.headers)

                logger.info("PHASE 1 — REQUEST HEADERS:")
                for k, v in req_headers.items():
                    display = v[:80] + "..." if len(v) > 80 else v
                    logger.info(f"  {k}: {display}")

                # Match route by upstream :authority header
                authority = req_headers.get(":authority", "")
                cfg = _match_route(self._routes, authority)

                if cfg is None:
                    print(f"[XAA] No route found for authority='{authority}' — forwarding without token")
                    yield ext_proc.ProcessingResponse(
                        request_headers=ext_proc.HeadersResponse(
                            response=ext_proc.CommonResponse()
                        )
                    )
                    continue

                print(f"[XAA] Matched route for '{authority}' → resource={cfg['resource']}")

                # Extract subject token from configured header
                subject_token = req_headers.get(cfg["subject_token_header"], "")
                if subject_token.lower().startswith("bearer "):
                    subject_token = subject_token[7:]

                if subject_token:
                    print(f"[XAA] Subject token found in '{cfg['subject_token_header']}' (len={len(subject_token)})")
                    print("[XAA] Starting two-step XAA flow...")
                    try:
                        upstream_token = _perform_xaa(subject_token, cfg)
                        print(f"[XAA] Injecting token into '{cfg['inject_header']}'")

                        header_mutation = ext_proc.HeaderMutation()
                        header_mutation.set_headers.append(
                            core_base.HeaderValueOption(
                                header=core_base.HeaderValue(
                                    key=cfg["inject_header"],
                                    raw_value=upstream_token.encode("utf-8"),
                                )
                            )
                        )
                        header_mutation.remove_headers.append(cfg["subject_token_header"])

                        yield ext_proc.ProcessingResponse(
                            request_headers=ext_proc.HeadersResponse(
                                response=ext_proc.CommonResponse(
                                    header_mutation=header_mutation
                                )
                            )
                        )
                        print("[XAA] PHASE 1 response sent with injected upstream token ✅")

                    except Exception as exc:
                        print(f"[XAA] ERROR during XAA token exchange: {exc}")
                        print("[XAA] Forwarding request WITHOUT token (upstream will reject with 401)")
                        yield ext_proc.ProcessingResponse(
                            request_headers=ext_proc.HeadersResponse(
                                response=ext_proc.CommonResponse()
                            )
                        )
                else:
                    print(f"[XAA] WARNING: '{cfg['subject_token_header']}' header NOT present — forwarding without token")
                    yield ext_proc.ProcessingResponse(
                        request_headers=ext_proc.HeadersResponse(
                            response=ext_proc.CommonResponse()
                        )
                    )

            # ── 2. REQUEST BODY ───────────────────────────────────────────
            elif phase_type == "request_body":
                http_body = phase.request_body
                body_bytes = http_body.body if (http_body and http_body.body) else b""
                end_of_stream = getattr(http_body, "end_of_stream", False) if http_body else True

                body_str = _decode_body(body_bytes, req_headers)
                logger.info("PHASE 2 — REQUEST BODY:")
                logger.info(f"  end_of_stream={end_of_stream}  size={len(body_bytes)} bytes")
                logger.info(f"  {body_str[:2000]}")

                resp = ext_proc.ProcessingResponse()
                resp.request_body.response.body_mutation.streamed_response.body = body_bytes
                resp.request_body.response.body_mutation.streamed_response.end_of_stream = end_of_stream
                yield resp

            # ── 3. RESPONSE HEADERS ───────────────────────────────────────
            elif phase_type == "response_headers":
                resp_headers = _headers_to_dict(phase.response_headers.headers)
                logger.info("PHASE 3 — RESPONSE HEADERS (from MCP Server):")
                for k, v in resp_headers.items():
                    logger.info(f"  {k}: {v}")
                resp = ext_proc.ProcessingResponse()
                resp.response_headers.response.status = ext_proc.CommonResponse.ResponseStatus.CONTINUE
                yield resp

            # ── 4. RESPONSE BODY ──────────────────────────────────────────
            elif phase_type == "response_body":
                http_body = phase.response_body
                body_bytes = http_body.body if (http_body and http_body.body) else b""
                end_of_stream = getattr(http_body, "end_of_stream", False) if http_body else True

                body_str = _decode_body(body_bytes, resp_headers)
                logger.info("PHASE 4 — RESPONSE BODY (from MCP Server):")
                logger.info(f"  end_of_stream={end_of_stream}  size={len(body_bytes)} bytes")
                logger.info(f"  {body_str[:2000]}")
                logger.info("=" * 60)
                logger.info("REQUEST COMPLETE")
                logger.info("=" * 60)

                resp = ext_proc.ProcessingResponse()
                resp.response_body.response.body_mutation.streamed_response.body = body_bytes
                resp.response_body.response.body_mutation.streamed_response.end_of_stream = end_of_stream
                yield resp

            else:
                logger.warning(f"Unknown phase type: {phase_type} — skipping")

        logger.info("gRPC transaction stream closed cleanly.")


def serve():
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    ext_proc_grpc.add_ExternalProcessorServicer_to_server(XAAProcessor(), server)
    server.add_insecure_port(f"[::]:{PORT}")
    server.start()
    logger.info(f"XAA Extension listening on port {PORT} (gRPC)")
    logger.info(f"Routing mode: {'XAA_ROUTES (multi-target)' if XAA_ROUTES_JSON else 'single-target env vars'}")
    server.wait_for_termination()


if __name__ == "__main__":
    serve()
