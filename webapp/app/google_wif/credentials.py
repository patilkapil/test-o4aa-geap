"""Exchanges the signed-in user's Okta token for Google credentials via
Workload Identity Federation -- no service account key file involved.

Flow:
  1. Okta JWT (from the current Flask session) is handed to this module.
  2. google-auth POSTs it to Google's STS (RFC 8693 token exchange) and
     gets back a short-lived federated token.
  3. google-auth immediately uses that federated token to impersonate
     GOOGLE_SERVICE_ACCOUNT_EMAIL via the IAM Credentials API.
  4. The resulting credentials object is what callers use to invoke the agent.
"""

from google.auth import identity_pool
from google.auth.transport.requests import Request as GoogleAuthRequest


class SessionSubjectTokenSupplier(identity_pool.SubjectTokenSupplier):
    def __init__(self, token_getter):
        self._token_getter = token_getter

    def get_subject_token(self, context, request):
        token = self._token_getter()
        if not token:
            raise RuntimeError(
                "No Okta token available for this session -- user must be "
                "signed in before the agent can be invoked."
            )
        print(f"[WIF] Step 1: Okta access_token retrieved from session: {token}")
        print(f"[WIF] Step 2: Sending Okta token to Google STS for exchange...")
        return token


def build_wif_credentials(config, token_getter):
    impersonation_url = (
        "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        f"{config['GOOGLE_SERVICE_ACCOUNT_EMAIL']}:generateAccessToken"
    )

    print(f"[WIF] Building WIF credentials")
    print(f"[WIF]   Audience (pool/provider) : {config['GOOGLE_WIF_AUDIENCE']}")
    print(f"[WIF]   Service account          : {config['GOOGLE_SERVICE_ACCOUNT_EMAIL']}")

    return identity_pool.Credentials(
        audience=config["GOOGLE_WIF_AUDIENCE"],
        subject_token_type=config["GOOGLE_SUBJECT_TOKEN_TYPE"],
        subject_token_supplier=SessionSubjectTokenSupplier(token_getter),
        service_account_impersonation_url=impersonation_url,
        scopes=config["GOOGLE_WIF_SCOPES"],
    )


def get_google_access_token(config, token_getter):
    credentials = build_wif_credentials(config, token_getter)

    print(f"[WIF] Step 3: Calling credentials.refresh() -- triggers STS exchange + SA impersonation...")
    credentials.refresh(GoogleAuthRequest())

    token = credentials.token
    print(f"[WIF] Step 4: Google access_token received: {token}")
    print(f"[WIF]         This token will be used in the Authorization header to call the Reasoning Engine")
    return token
