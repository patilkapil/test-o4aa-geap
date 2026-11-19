from flask import Blueprint, current_app, jsonify, request, session

from ..auth.routes import login_required
from .client import AgentClient

agent_bp = Blueprint("agent", __name__, url_prefix="/api/agent")


@agent_bp.route("/invoke", methods=["POST"])
@login_required
def invoke():
    message = (request.get_json(silent=True) or {}).get("message", "").strip()
    if not message:
        return jsonify({"error": "message is required"}), 400

    user = session.get("user", {})
    user_id = user.get("sub") or user.get("email") or "default-user"

    print(f"[ROUTES] Invoking agent -- user_id: {user_id}  message: {message}")

    client = AgentClient(
        config=current_app.config,
        token_getter=lambda: session.get("okta_access_token"),
        id_token_getter=lambda: session.get("okta_id_token"),
    )

    try:
        result = client.invoke(message, user_id=user_id)
    except Exception as exc:
        current_app.logger.exception("Agent invocation failed")
        return jsonify({"error": str(exc)}), 502

    return jsonify(result)
