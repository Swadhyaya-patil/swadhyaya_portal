"""
Configuration Settings
Production, Development, Testing
"""
import os
from datetime import timedelta


class BaseConfig:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'change-me-in-production-use-strong-random-key')
    
    # Database
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL',
        'mysql+pymysql://trading_user:trading_pass@localhost/trading_db'
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_POOL_SIZE = 10
    SQLALCHEMY_POOL_TIMEOUT = 20
    SQLALCHEMY_POOL_RECYCLE = 3600
    SQLALCHEMY_MAX_OVERFLOW = 20

    # Redis
    REDIS_URL = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
    
    # Celery
    broker_url = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
    result_backend = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
    timezone = 'Asia/Kolkata'
    enable_utc = False

    # Session
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    # CSRF
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600

    # Rate Limiting
    RATELIMIT_DEFAULT = '200 per day;50 per hour'
    RATELIMIT_STORAGE_URL = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
    RATELIMIT_STORAGE_URI = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
    # Encryption key for broker credentials (Fernet)
    ENCRYPTION_KEY = os.environ.get('ENCRYPTION_KEY', '')

    # SHA-256 of the key for POST /api/v1/recommendations. Empty = endpoint rejects everything.
    RECOMMENDATION_API_KEY_HASH = os.environ.get('RECOMMENDATION_API_KEY_HASH', '')

    # Telegram
    TELEGRAM_BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '')
    TELEGRAM_GROUP_CHAT_ID = os.environ.get('TELEGRAM_GROUP_CHAT_ID', '')

    # AngelOne
    ANGELONE_API_KEY = os.environ.get('ANGELONE_API_KEY', '')
    ANGELONE_CLIENT_ID = os.environ.get('ANGELONE_CLIENT_ID', '')
    ANGELONE_PASSWORD = os.environ.get('ANGELONE_PASSWORD', '')
    ANGELONE_TOTP_SECRET = os.environ.get('ANGELONE_TOTP_SECRET', '')

    # Trading Settings
    MAX_ORDER_RETRY = 3
    ORDER_RETRY_DELAY = 5  # seconds
    TSL_UPDATE_INTERVAL = 3600  # informational; the schedule is in tasks/celery_tasks.py
    MARKET_OPEN_HOUR = 9
    MARKET_OPEN_MINUTE = 15
    MARKET_CLOSE_HOUR = 15
    MARKET_CLOSE_MINUTE = 30

    # File uploads
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16MB


class DevelopmentConfig(BaseConfig):
    DEBUG = True
    SESSION_COOKIE_SECURE = False
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL',
        'mysql+pymysql://trading_user:trading_pass@localhost/trading_db_dev'
    )


class ProductionConfig(BaseConfig):
    DEBUG = False
    TESTING = False


class TestingConfig(BaseConfig):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    WTF_CSRF_ENABLED = False
    SESSION_COOKIE_SECURE = False


config_map = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': DevelopmentConfig,
}
