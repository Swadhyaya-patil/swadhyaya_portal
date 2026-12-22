# Swadhyaya Trading Platform — Deployment Guide

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                        NGINX (SSL)                          │
│                  Rate limiting + Proxy                      │
└──────────────────────┬──────────────────────────────────────┘
                       │
         ┌─────────────┴─────────────┐
         │      Flask Web App        │
         │   (Gunicorn 4 workers)    │
         └─────────────┬─────────────┘
                       │
    ┌──────────────────┼──────────────────┐
    │                  │                  │
 MySQL 8.0          Redis 7         Celery Beat
 (Trading DB)    (Cache/Queue)    (Scheduler)
                       │
              Celery Worker(s)
           (Trade Execution / TSL)
```

## Folder Structure

```
m-swadhyaya/
├── app/
│   ├── __init__.py          # App factory
│   ├── models/              # SQLAlchemy models
│   │   ├── user.py          # User model
│   │   ├── broker_account.py
│   │   └── trading.py       # Recommendation, Order, Trade, etc.
│   ├── routes/              # Flask blueprints
│   │   ├── landing.py       # Public landing page
│   │   ├── auth.py          # Login/Register/Logout
│   │   ├── user.py          # User dashboard
│   │   ├── admin.py         # Admin portal
│   │   └── api.py           # REST API endpoints
│   ├── brokers/             # Broker integration layer
│   │   ├── base.py          # BrokerInterface (ABC)
│   │   ├── angelone.py      # AngelOne implementation
│   │   └── factory.py       # Broker factory + credential crypto
│   ├── services/
│   │   └── trade_engine.py  # TradeExecutor, RiskManager, OrderManager
│   ├── notifications/
│   │   └── telegram.py      # Telegram notification service
│   └── ai/
│       └── portfolio.py     # AI portfolio analysis
├── tasks/
│   └── celery_tasks.py      # Scheduled tasks (Celery Beat)
├── frontend/
│   ├── templates/           # Jinja2 HTML templates
│   │   ├── base.html
│   │   ├── landing/
│   │   ├── auth/
│   │   ├── user/
│   │   └── admin/
│   └── static/              # CSS, JS, images
├── config/
│   └── settings.py          # Dev/Prod/Test configs
├── docker/
│   ├── nginx/nginx.conf
│   └── mysql/init.sql
├── wsgi.py                  # Gunicorn entry point
├── celery_app.py            # Celery entry point
├── manage.py                # DB management CLI
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

---

## Quick Start — Local Development

### 1. Clone and set up

```bash
git clone https://github.com/Swadhyaya-patil/swadhyaya_portal.git
cd swadhyaya_portal
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env with your values

# Generate encryption key:
python manage.py generate_key
# Paste the output into .env as ENCRYPTION_KEY
```

### 3. Set up MySQL (local)

```bash
# If using local MySQL:
mysql -u root -p -e "CREATE DATABASE trading_db_dev;"
mysql -u root -p -e "CREATE USER 'trading_user'@'localhost' IDENTIFIED BY 'password';"
mysql -u root -p -e "GRANT ALL ON trading_db_dev.* TO 'trading_user'@'localhost';"
```

### 4. Initialize database and create admin

```bash
export FLASK_ENV=development
python manage.py init_db
python manage.py create_admin
```

### 5. Run development server

```bash
flask --app wsgi run --debug
# Visit: http://localhost:5000
```

### 6. Run Celery (separate terminal)

```bash
# Start Redis locally or use Docker:
docker run -d -p 6379:6379 redis:7-alpine

# Worker
celery -A celery_app.celery worker --loglevel=info

# Beat scheduler (another terminal)
celery -A celery_app.celery beat --loglevel=info
```

---

## Docker Deployment (Production)

### 1. Set up environment

```bash
cp .env.example .env
# Fill in ALL values in .env:
# - SECRET_KEY (64+ char random string)
# - MYSQL_ROOT_PASSWORD
# - MYSQL_PASSWORD
# - REDIS_PASSWORD
# - ENCRYPTION_KEY (from: python manage.py generate_key)
# - TELEGRAM_BOT_TOKEN
# - TELEGRAM_GROUP_CHAT_ID
```

### 2. SSL Certificates

```bash
# Using Let's Encrypt (replace with your domain):
certbot certonly --standalone -d swadhyaya.in -d www.swadhyaya.in
cp /etc/letsencrypt/live/swadhyaya.in/fullchain.pem docker/nginx/ssl/
cp /etc/letsencrypt/live/swadhyaya.in/privkey.pem docker/nginx/ssl/

# For local/dev testing (self-signed):
mkdir -p docker/nginx/ssl
openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
  -keyout docker/nginx/ssl/privkey.pem \
  -out docker/nginx/ssl/fullchain.pem \
  -subj "/CN=localhost"
```

### 3. Build and launch

```bash
docker compose up -d --build

# Watch logs:
docker compose logs -f web

# Initialize database (first time only):
docker compose exec web python manage.py init_db
docker compose exec web python manage.py create_admin
```

### 4. Service management

```bash
docker compose ps             # Status
docker compose restart web    # Restart web
docker compose logs worker    # Celery worker logs
docker compose down           # Stop all
docker compose down -v        # Stop + delete volumes
```

---

### 5. Upgrade an existing installation

New columns must exist before the new code starts, so run `upgrade_db` before `up`. It is safe to re-run.

```bash
docker compose build
docker compose run --rm web python manage.py upgrade_db
docker compose up -d
```

---

## Sending Recommendations from Another Machine

1. Run `python manage.py generate_api_key`. Put the hash in the server's `.env` as
   `RECOMMENDATION_API_KEY_HASH`, then run `docker compose up -d`. Keep the key on the sending machine.
2. Send recommendations over HTTPS:

```python
import os, requests

r = requests.post(
    "https://swadhyaya.in/api/v1/recommendations",
    headers={"Authorization": f"Bearer {os.environ['SWADHYAYA_API_KEY']}"},
    json={
        "external_id": "2026-12-21-INFY",   # your unique ID; makes retries safe
        "symbol": "INFY",
        "entry_price": 1445,
        "target_price": 1580,
        "stop_loss": 1380,
        "expiry_date": "2026-12-31",
        # optional: exchange (NSE), trailing_stop_pct (5), risk_category (medium), reasoning
    },
    timeout=15,
)
print(r.status_code, r.json())
```

| Status | Meaning |
|--------|---------|
| 201 | Saved as a draft |
| 200 | `external_id` already exists; the saved recommendation is returned unchanged |
| 400 | Invalid data; see `error` |
| 401 | Missing or wrong key |
| 429 | More than 60 requests in an hour |

Recommendations arrive as **drafts**. Nothing is traded until an admin publishes them.

## Position Sizing

Each trade is for **1 share** until an admin sets the user's capital and % per trade on the Users page.
After that: `quantity = floor(capital × % / live price)`. If one share costs more than the limit, the
trade is skipped and recorded in the audit log.

---

## Adding a New Broker

1. Create `app/brokers/zerodha.py` implementing `BrokerInterface`
2. Add `ZERODHA = 'zerodha'` to `BrokerName` enum in `broker_account.py`
3. Add `elif broker_account.broker_name == BrokerName.ZERODHA:` in `factory.py`
4. Done — the rest of the system (trade engine, UI, scheduler) works automatically.

---

## Telegram Bot Setup

1. Message `@BotFather` on Telegram → `/newbot` → get token
2. Add bot to your group as admin
3. Get group chat ID: `https://api.telegram.org/bot<TOKEN>/getUpdates`
4. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_GROUP_CHAT_ID` in `.env`

---

## Security Notes

- **Broker credentials** are encrypted with Fernet (AES-128-CBC + HMAC) before DB storage
- **Passwords** use PBKDF2-SHA256 with 260,000 iterations
- **CSRF protection** on all forms via Flask-WTF
- **Rate limiting** on login (5/min), API (30/min), general (60/min) via Flask-Limiter + Redis
- **Security headers** set in Nginx (HSTS, CSP, X-Frame-Options)
- **Admin routes** protected by `@admin_required` decorator
- **Audit log** tracks all authentication events and admin actions

---

## Scheduled Tasks (IST)

| Task | Schedule | Description |
|------|----------|-------------|
| `execute_morning_trades` | 09:15 Mon–Fri | Execute all published recommendations |
| `update_all_trailing_stops` | Hourly at :20, 09:20–15:20 Mon–Fri | Update TSL for open trades |
| `run_portfolio_analysis` | 16:00 Mon–Fri | AI portfolio analysis for all users |
| `reconcile_trades` | 18:00 Mon–Fri | Reconcile broker records with DB |

---

## Database Schema

| Table | Purpose |
|-------|---------|
| `users` | Platform users, roles, notification prefs |
| `broker_accounts` | Encrypted broker credentials per user |
| `recommendations` | Stock picks with entry/target/SL/TSL |
| `orders` | All placed orders with broker IDs |
| `trades` | Open/closed trades with TSL tracking |
| `user_positions` | Current holdings snapshot |
| `notifications` | All outbound notification log |
| `audit_logs` | Security and admin action audit trail |
| `portfolio_snapshots` | Daily portfolio value and AI analysis |
| `scheduler_jobs` | Celery task execution log |

---

## Environment Variables Reference

| Variable | Required | Description |
|----------|----------|-------------|
| `SECRET_KEY` | ✅ | Flask session key (64+ chars) |
| `DATABASE_URL` | ✅ | MySQL connection string |
| `REDIS_URL` | ✅ | Redis connection string |
| `ENCRYPTION_KEY` | ✅ | Fernet key for broker creds |
| `TELEGRAM_BOT_TOKEN` | ✅ | Bot token from BotFather |
| `TELEGRAM_GROUP_CHAT_ID` | ✅ | Group chat ID for broadcasts |
| `FLASK_ENV` | ✅ | `production` or `development` |
