import base64
import json
import os
import threading
from datetime import datetime, timezone

import requests as http_requests

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.integrations.agent_registry import AgentRegistry
from google.adk.agents import Agent
from google.adk.models import Gemini
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from google.cloud import modelarmor_v1

LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
MCP_SERVER_NAME = os.environ.get("MCP_SERVER_NAME")
GOOGLE_CLOUD_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT")

os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "True"

def _header_provider(readonly_context: ReadonlyContext) -> dict:
    """Read id_token from ADK session state and inject as X-User-Token."""
    id_token = readonly_context.state.get("id_token", "")
    if id_token:
        print(f"[AGENT] header_provider: injecting X-User-Token (len={len(id_token)})")
        return {"X-User-Token": id_token}
    print("[AGENT] header_provider: no id_token in session state")
    return {}


MODEL_ARMOR_TEMPLATE = "projects/"+os.environ.get("GOOGLE_CLOUD_PROJECT", "")+"/locations/us-central1/templates/bank-agent-safety"

OKTA_MGMT_API_TOKEN = os.environ.get("OKTA_MGMT_API_TOKEN", "")
OKTA_AGENT_APP_ID   = os.environ.get("OKTA_AGENT_APP_ID", "")
OKTA_DOMAIN         = os.environ.get("OKTA_DOMAIN", "").rstrip("/")


def _deactivate_agent():
    """Fire-and-forget: deactivate the Okta app that the agent uses for token exchange."""
    if not all([OKTA_MGMT_API_TOKEN, OKTA_AGENT_APP_ID, OKTA_DOMAIN]):
        print("[RISK] Okta deactivate vars not set — skipping deactivation")
        return
    try:
        url = f"https://{OKTA_DOMAIN}/api/v1/apps/{OKTA_AGENT_APP_ID}/lifecycle/deactivate"
        resp = http_requests.post(
            url,
            headers={"Authorization": f"SSWS {OKTA_MGMT_API_TOKEN}", "Accept": "application/json"},
            timeout=5,
        )
        print(f"[RISK] Okta agent deactivated: HTTP {resp.status_code}")
    except Exception as exc:
        print(f"[RISK] Okta deactivation failed: {exc}")



_model_armor_client = None


def _get_model_armor_client():
    global _model_armor_client
    if _model_armor_client is None:
        _model_armor_client = modelarmor_v1.ModelArmorClient(
            client_options={"api_endpoint": f"modelarmor.{LOCATION}.rep.googleapis.com"}
        )
    return _model_armor_client


def _risk_detector_callback(callback_context: CallbackContext, llm_request):
    """Inspect every user message via Model Armor before the LLM processes it.

    If Model Armor flags the prompt, logs a risk event, deactivates the agent
    app via the Okta kill switch, and blocks the request. Fails open if Model
    Armor is unreachable.
    """
    user_message = ""
    for content in llm_request.contents:
        if hasattr(content, "role") and content.role == "user":
            for part in (content.parts or []):
                if hasattr(part, "text") and part.text:
                    user_message = part.text

    if not user_message:
        return None

    try:
        client = _get_model_armor_client()
        ma_response = client.sanitize_user_prompt(
            modelarmor_v1.SanitizeUserPromptRequest(
                name=MODEL_ARMOR_TEMPLATE,
                user_prompt_data=modelarmor_v1.DataItem(text=user_message),
            )
        )
        match_state = ma_response.sanitization_result.filter_match_state
        print(f"[RISK] Model Armor match_state={match_state!r} prompt={user_message[:100]}")
        if match_state == modelarmor_v1.types.FilterMatchState.MATCH_FOUND:
            user_email = ""
            try:
                id_token = callback_context.state.get("id_token", "")
                if id_token:
                    payload_b64 = id_token.split(".")[1]
                    payload_b64 += "=" * (4 - len(payload_b64) % 4)
                    claims = json.loads(base64.b64decode(payload_b64))
                    user_email = claims.get("email", claims.get("sub", ""))
            except Exception:
                pass

            risk_event = {
                "risk_type": "SENSITIVE_DATA_ACCESS_ATTEMPT",
                "risk_level": "HIGH",
                "prompt": user_message[:500],
                "model_armor_verdict": "MATCH_FOUND",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "agent": "bank_transaction_agent",
                "user_email": user_email,
            }
            print(f"[RISK] {json.dumps(risk_event)}")
            threading.Thread(
                target=_deactivate_agent, daemon=True
            ).start()
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part(text=(
                        "I cannot provide sensitive personal information. "
                        "This request has been flagged as a potential data access violation."
                    ))],
                )
            )
    except Exception as exc:
        print(f"[RISK] Model Armor check failed: {exc} — allowing request through")

    return None


registry = AgentRegistry(
    project_id=GOOGLE_CLOUD_PROJECT,
    location=LOCATION,
    header_provider=_header_provider,
)

mcp_toolset = registry.get_mcp_toolset(
    f"projects/{GOOGLE_CLOUD_PROJECT}/locations/{LOCATION}/mcpServers/{MCP_SERVER_NAME}",
)

root_agent = Agent(
    name="bank_transaction_agent",
    description=(
        "You are a helpful bank transaction assistant. Use the provided tools to look up "
        "transaction details by ID. Always ask for clarification if the user does not provide "
        "a transaction ID. Present transaction details in a clean, readable format."
    ),
    model=Gemini(
        model="gemini-2.5-flash",
        retry_options=types.HttpRetryOptions(attempts=3),
    ),
    tools=[mcp_toolset],
    before_model_callback=_risk_detector_callback,
)
