from functools import wraps

from flask import Blueprint, redirect, session, url_for

from .okta import oauth

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("auth.login"))
        return view(*args, **kwargs)

    return wrapped


@auth_bp.route("/login")
def login():
    redirect_uri = url_for("auth.callback", _external=True)
    print(f"[AUTH] Redirecting user to Okta login: {redirect_uri}")
    return oauth.okta.authorize_redirect(redirect_uri)


@auth_bp.route("/callback")
def callback():
    token = oauth.okta.authorize_access_token()

    access_token = token.get("access_token", "")
    id_token     = token.get("id_token", "")
    user         = token.get("userinfo") or {}

    print(f"[AUTH] Okta login successful for: {user.get('email', user.get('sub', 'unknown'))}")
    print(f"[AUTH] Okta access_token: {access_token}")
    print(f"[AUTH] Okta id_token    : {id_token}")
    print(f"[AUTH] This access_token will be used as the WIF subject_token when calling the agent")

    session["user"]              = user
    session["okta_access_token"] = access_token
    session["okta_id_token"]     = id_token

    return redirect(url_for("index"))


@auth_bp.route("/logout")
def logout():
    print("[AUTH] User logged out, session cleared")
    session.clear()
    return redirect(url_for("index"))
