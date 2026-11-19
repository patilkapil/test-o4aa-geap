from authlib.integrations.flask_client import OAuth

oauth = OAuth()


def init_okta(app):
    """Registers Okta as an OIDC client (Authorization Code + PKCE).

    Uses Okta's discovery document so we never have to hand-maintain the
    authorize/token/jwks URLs -- Authlib fetches
    {OKTA_ISSUER}/.well-known/openid-configuration on first use.
    """
    oauth.init_app(app)
    oauth.register(
        name="okta",
        client_id=app.config["OKTA_CLIENT_ID"],
        client_secret=app.config["OKTA_CLIENT_SECRET"],
        server_metadata_url=f"{app.config['OKTA_ISSUER']}/.well-known/openid-configuration",
        client_kwargs={
            "scope": "openid profile email offline_access",
            "code_challenge_method": "S256",
        },
    )
    return oauth
