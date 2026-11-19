import os


def _get(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


class Config:
    SECRET_KEY = _get("FLASK_SECRET_KEY", "dev-secret-change-me")

    # --- Okta OIDC (user sign-in) ---
    OKTA_ISSUER = _get("OKTA_ISSUER")
    OKTA_CLIENT_ID = _get("OKTA_CLIENT_ID")
    OKTA_CLIENT_SECRET = _get("OKTA_CLIENT_SECRET")
    OKTA_REDIRECT_URI = _get("OKTA_REDIRECT_URI", "http://localhost:5000/auth/callback")

    # --- Google Workload Identity Federation ---
    # Full resource name of the WIF provider, e.g.:
    # //iam.googleapis.com/projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/okta-pool/providers/okta-provider
    GOOGLE_WIF_AUDIENCE = _get("GOOGLE_WIF_AUDIENCE")
    GOOGLE_SUBJECT_TOKEN_TYPE = _get(
        "GOOGLE_SUBJECT_TOKEN_TYPE", "urn:ietf:params:oauth:token-type:jwt"
    )
    GOOGLE_SERVICE_ACCOUNT_EMAIL = _get("GOOGLE_SERVICE_ACCOUNT_EMAIL")
    GOOGLE_WIF_SCOPES = _get(
        "GOOGLE_WIF_SCOPES", "https://www.googleapis.com/auth/cloud-platform"
    ).split(",")

    # --- Gemini ADK Agent (Vertex AI Agent Engine) ---
    # Full resource name written back by agent/deploy.sh after deployment, e.g.:
    # projects/123456789/locations/us-central1/reasoningEngines/1122334455
    GEMINI_AGENT_RESOURCE_NAME = _get("GEMINI_AGENT_RESOURCE_NAME", "")
    GEMINI_AGENT_LOCATION = _get("GEMINI_AGENT_LOCATION", "us-central1")
