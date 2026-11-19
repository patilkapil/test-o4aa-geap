"""MCP Server -- deployed on Cloud Run.

Implements bank transaction tools via FastMCP (streamable-http transport).
JWT validation enforces that only tokens issued by the configured Okta
authorization server (MCP Server GEP - Bank Transaction) are accepted.

Environment variables:
    PORT            -- HTTP port (default 8080)
    MCP_TRANSPORT   -- transport mode: 'streamable-http' or 'sse' (default 'streamable-http')
    OKTA_ISSUER     -- Okta auth server issuer URL (if set, JWT validation is enabled)
    OKTA_AUDIENCE   -- expected audience claim in the JWT
"""

import json
import logging
import os
from functools import lru_cache

import jwt
import requests
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("mcp_server")

PORT = int(os.getenv("PORT", 8080))
OKTA_ISSUER = os.getenv("OKTA_ISSUER", "").rstrip("/")
OKTA_AUDIENCE = os.getenv("OKTA_AUDIENCE", "")

mcp = FastMCP("transaction-mcp-server", host="0.0.0.0", port=PORT)


# ---------------------------------------------------------------------------
# JWT validation helpers
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _get_jwks() -> dict:
    """Fetch and cache the JWKS from Okta. Cache is cleared on restart."""
    jwks_url = f"{OKTA_ISSUER}/v1/keys"
    logger.info(f"Fetching JWKS from {jwks_url}")
    resp = requests.get(jwks_url, timeout=10)
    resp.raise_for_status()
    return resp.json()


def _validate_token(token: str) -> dict:
    """Validate a Bearer token against Okta JWKS. Returns decoded claims."""
    jwks_data = _get_jwks()
    jwks = jwt.PyJWKClient.__new__(jwt.PyJWKClient)

    # Build a JWKSet from the cached JWKS response
    jwk_set = jwt.PyJWKSet.from_dict(jwks_data)

    # Find the matching key by kid
    unverified_header = jwt.get_unverified_header(token)
    kid = unverified_header.get("kid")
    signing_key = None
    for key in jwk_set.keys:
        if key.key_id == kid:
            signing_key = key
            break
    if signing_key is None:
        raise jwt.exceptions.InvalidKeyError(f"No matching key found for kid={kid}")

    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        audience=OKTA_AUDIENCE,
        issuer=OKTA_ISSUER,
        options={"verify_exp": True},
    )


# ---------------------------------------------------------------------------
# Auth middleware
# ---------------------------------------------------------------------------

class JWTAuthMiddleware(BaseHTTPMiddleware):
    """Reject requests that don't carry a valid Okta JWT."""

    async def dispatch(self, request: Request, call_next):
        # Health / readiness probes and discovery endpoint — no token required
        if request.url.path in ("/", "/health", "/.well-known/oauth-protected-resource"):
            return await call_next(request)

        logger.info("Incoming headers: %s", dict(request.headers))
        auth_header = request.headers.get("Authorization", "")
        xmcp = request.headers.get("x-mcp-bearer", "")
        if xmcp:
            token = xmcp
        elif auth_header.startswith("Bearer "):
            token = auth_header[7:]
        else:
            logger.warning("Request missing Bearer token")
            return JSONResponse(
                {"error": "unauthorized", "detail": "Bearer token required"},
                status_code=401,
            )
        try:
            claims = _validate_token(token)
            logger.info(f"JWT valid — sub={claims.get('sub')} aud={claims.get('aud')}")
        except jwt.ExpiredSignatureError:
            logger.warning("JWT expired")
            return JSONResponse(
                {"error": "unauthorized", "detail": "Token expired"},
                status_code=401,
            )
        except Exception as exc:
            logger.warning(f"JWT validation failed: {exc}")
            # Refresh JWKS cache in case keys have rotated, then retry once
            _get_jwks.cache_clear()
            try:
                claims = _validate_token(token)
                logger.info(f"JWT valid after JWKS refresh — sub={claims.get('sub')}")
            except Exception as exc2:
                logger.warning(f"JWT still invalid after JWKS refresh: {exc2}")
                return JSONResponse(
                    {"error": "unauthorized", "detail": "Invalid token"},
                    status_code=401,
                )

        return await call_next(request)


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------

@mcp.tool()
def get_transaction(transaction_id: str) -> dict:
    """Retrieve transaction details by transaction ID.

    Args:
        transaction_id: The transaction ID to look up (e.g., "txn_00001").

    Returns:
        A dictionary with transaction details: transaction_id, amount, currency,
        account, status, merchant, timestamp, and description.
    """
    logger.info(f"get_transaction called: transaction_id={transaction_id}")
    # Static demo response -- replace with real DB/API call
    result = {
        "transaction_id": transaction_id,
        "amount": 1250.00,
        "currency": "USD",
        "account": "**** 4321",
        "status": "completed",
        "merchant": "ACME Corp",
        "timestamp": "2026-08-06T10:30:00Z",
        "description": "Demo response from Transaction MCP Server on Cloud Run",
    }
    logger.info(f"get_transaction returning: {result}")
    return result


# ---------------------------------------------------------------------------
# OAuth 2.0 Protected Resource Metadata (RFC 9728)
# Tells any MCP client which authorization server protects this server.
# ---------------------------------------------------------------------------

async def protected_resource_metadata(request: Request) -> Response:
    if not OKTA_ISSUER:
        return JSONResponse({"error": "auth not configured"}, status_code=404)
    metadata = {
        "resource": OKTA_AUDIENCE,
        "authorization_servers": [OKTA_ISSUER],
        "bearer_methods_supported": ["header"],
    }
    return JSONResponse(metadata)


# ---------------------------------------------------------------------------
# App assembly
# ---------------------------------------------------------------------------

def build_app():
    transport = os.getenv("MCP_TRANSPORT", "streamable-http").lower()
    if transport in ("streamable-http", "streamable_http"):
        mcp_asgi = mcp.streamable_http_app()
    else:
        mcp_asgi = mcp.sse_app()

    # Inject the well-known route directly into FastMCP's app so its lifespan
    # (StreamableHTTPSessionManager task group) is preserved without nesting.
    mcp_asgi.router.routes.insert(
        0, Route("/.well-known/oauth-protected-resource", protected_resource_metadata)
    )

    if OKTA_ISSUER:
        logger.info(f"JWT auth enabled — issuer={OKTA_ISSUER}  audience={OKTA_AUDIENCE}")
        mcp_asgi.add_middleware(JWTAuthMiddleware)
    else:
        logger.warning("OKTA_ISSUER not set — JWT validation DISABLED (dev mode)")

    return mcp_asgi


if __name__ == "__main__":
    import uvicorn

    transport = os.getenv("MCP_TRANSPORT", "streamable-http").lower()
    path = "/mcp" if transport in ("streamable-http", "streamable_http") else "/sse"
    print(f"Starting Transaction MCP Server on http://0.0.0.0:{PORT}{path} ...")
    uvicorn.run(build_app(), host="0.0.0.0", port=PORT)
