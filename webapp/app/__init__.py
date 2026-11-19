from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    # Trust X-Forwarded-Proto from Cloud Run's load balancer so
    # url_for(..., _external=True) generates https:// not http://
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

    from .auth.okta import init_okta

    init_okta(app)

    from .auth.routes import auth_bp
    from .agent.routes import agent_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(agent_bp)

    from flask import render_template, session

    @app.route("/")
    def index():
        return render_template("index.html", user=session.get("user"))

    return app
