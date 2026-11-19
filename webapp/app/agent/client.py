"""Client for the ADK agent deployed on Vertex AI Agent Engine.

Auth flow:
  Okta JWT (session) → Google STS (WIF) → impersonate webapp-gemini-invoker SA
  → Bearer token in Authorization header → Agent Engine :streamQuery

ADK 2.x agents require the request body to include "classMethod": "stream_query"
to identify the method to invoke.  Agent Engine returns newline-delimited JSON
events; each line is a complete JSON object (SSE "data: " prefix stripped if
present).
"""

import json

import requests

from ..google_wif.credentials import get_google_access_token


class AgentClient:
    def __init__(self, config, token_getter, id_token_getter=None):
        self._config = config
        self._token_getter = token_getter
        self._id_token_getter = id_token_getter

    def invoke(self, message: str, user_id: str = "default-user") -> dict:
        if not self._config.get("GEMINI_AGENT_RESOURCE_NAME"):
            print("[AGENT] No GEMINI_AGENT_RESOURCE_NAME set -- returning mock response")
            return self._mock_response(message)
        return self._call_real_agent(message, user_id)

    def _mock_response(self, message: str) -> dict:
        return {
            "mode": "mock",
            "note": (
                "GEMINI_AGENT_RESOURCE_NAME is not set. Deploy the agent via "
                "agent/deploy.sh and set the env var to go live."
            ),
            "echo": message,
        }

    def _call_real_agent(self, message: str, user_id: str) -> dict:
        google_access_token = get_google_access_token(self._config, self._token_getter)

        location = self._config.get("GEMINI_AGENT_LOCATION", "us-central1")
        resource_name = self._config["GEMINI_AGENT_RESOURCE_NAME"]
        url = (
            f"https://{location}-aiplatform.googleapis.com"
            f"/v1beta1/{resource_name}:streamQuery"
        )

        print(f"[AGENT] Calling Agent Engine: {url}")
        print(f"[AGENT] user_id: {user_id}  message: {message}")

        headers = {
            "Authorization": f"Bearer {google_access_token}",
            "Content-Type": "application/json",
        }

        id_token = self._id_token_getter() if self._id_token_getter else None
        input_data = {"user_id": user_id, "message": message}
        if id_token:
            # id_token goes in state_delta → merged into ADK session state by Runner.run() →
            # read by header_provider(ReadonlyContext) → injected as X-User-Token
            # on outbound MCP calls. Never touches LLM message context.
            input_data["state_delta"] = {"id_token": id_token}
            print(f"[AGENT] id_token added to state_delta (len={len(id_token)})")
        else:
            print("[AGENT] WARNING: no okta_id_token in session — id_token not set")

        response = requests.post(
            url,
            headers=headers,
            # classMethod is required by ADK 2.x to identify which method to invoke
            json={
                "classMethod": "stream_query",
                "input": input_data,
            },
            timeout=120,
            stream=True,
        )

        if not response.ok:
            print(f"[AGENT] HTTP {response.status_code} error: {response.text[:1000]}")
        response.raise_for_status()

        # Parse response: Agent Engine returns newline-delimited JSON.
        # Strip optional "data: " SSE framing if present.
        events = []
        for line in response.iter_lines():
            if not line:
                continue
            if isinstance(line, bytes):
                line = line.decode("utf-8")
            if line.startswith("data: "):
                line = line[6:]
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                print(f"[AGENT] Non-JSON line: {line[:200]}")

        print(f"[AGENT] Got {len(events)} events")

        response_text = _extract_response_text(events)
        print(f"[AGENT] Response: {str(response_text)[:200]}")
        return {"mode": "live", "response": response_text}


def _extract_response_text(events: list) -> str:
    """Extract the final model text from ADK stream_query events."""
    text_parts = []
    for event in events:
        if not isinstance(event, dict):
            continue
        content = event.get("content", {})
        if not isinstance(content, dict):
            continue
        if content.get("role") != "model":
            continue
        for part in content.get("parts", []):
            if isinstance(part, dict) and part.get("text"):
                text_parts.append(part["text"])

    if text_parts:
        return text_parts[-1]

    # Check for agent error events before falling back to raw dump
    for event in events:
        if isinstance(event, dict) and event.get("error_code"):
            return f"Agent error: {event.get('error_message', event.get('error_code'))}"

    # Fallback: return raw events for debugging so we can see the structure
    return str(events)
