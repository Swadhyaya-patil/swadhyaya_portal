"""
m-swadhyaya Trading Platform
Application Factory
"""
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_migrate import Migrate
import redis
import logging
import os

db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()
migrate = Migrate()
limiter = Limiter(key_func=get_remote_address)


def create_app(config_name=None):
    app = Flask(
        __name__,
        template_folder='../frontend/templates',
        static_folder='../frontend/static'
    )

    # Load config
    if config_name is None:
        config_name = os.environ.get('FLASK_ENV', 'development')
    
    from config.settings import config_map
    app.config.from_object(config_map[config_name])

    # Initialize extensions
    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)
    migrate.init_app(app, db)
    limiter.init_app(app)

    login_manager.login_view = 'auth.login'
    login_manager.login_message_category = 'info'

    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s'
    )

    # Register blueprints
    from app.routes.landing import landing_bp
    from app.routes.auth import auth_bp
    from app.routes.user import user_bp
    from app.routes.admin import admin_bp
    from app.routes.api import api_bp

    app.register_blueprint(landing_bp)
    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(user_bp, url_prefix='/dashboard')
    app.register_blueprint(admin_bp, url_prefix='/admin')
    app.register_blueprint(api_bp, url_prefix='/api/v1')

    from app import template_helpers
    template_helpers.register(app)

    # User loader
    from app.models.user import User

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    # Health check endpoint. Exempt from rate limits: Docker calls it every 30 s,
    # which used up the default 50/hour and marked the container unhealthy.
    @app.route('/health')
    @limiter.exempt
    def health():
        from flask import jsonify
        try:
            db.session.execute(db.text('SELECT 1'))
            return jsonify({'status': 'ok'})
        except Exception:
            app.logger.exception('Health check: database unreachable')
            return jsonify({'status': 'error', 'database': 'unreachable'}), 503

    return app
