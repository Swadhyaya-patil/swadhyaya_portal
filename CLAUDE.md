# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Swadhyaya is a Flask stock-trading platform for Indian markets (NSE). Admins publish stock recommendations; Celery Beat jobs automatically place broker orders for users who have turned on auto-trading, then manage trailing stop-losses (TSL). Stack: Flask 3 + SQLAlchemy 2 on MySQL 8, Redis for the Celery broker and rate-limit storage, server-rendered Jinja templates.

## Commands

```bash
pip install -r requirements.txt
cp .env.example .env                 # then fill in values
python manage.py generate_key        # Fernet key -> ENCRYPTION_KEY in .env
python manage.py init_db             # db.create_all()
python manage.py upgrade_db           # add newer columns to an existing DB (no migrations here)
python manage.py create_admin        # interactive prompt
python manage.py generate_api_key     # key + hash for POST /api/v1/recommendations
python -m unittest discover tests     # SQLite + in-memory rate limits; no services needed

flask --app wsgi run --debug         # dev server on :5000
celery -A celery_app.celery worker --loglevel=info
celery -A celery_app.celery beat --loglevel=info

docker compose up -d --build         # db, redis, web (host port 5002), worker, beat
docker compose exec web python manage.py init_db
```

There is no linter config or CI. `TestingConfig` (`config/settings.py`) uses in-memory SQLite with CSRF off, so tests can call `create_app('testing')`. Rate-limit storage still points at Redis in that config, so tests set `REDIS_URL=memory://` before importing the app.

## Configuration gotchas

- `create_app(config_name)` falls back to `FLASK_ENV` (default `development`). `manage.py` always uses `'development'`, which reads `DATABASE_URL` or defaults to the `trading_db_dev` database. `celery_app.py` always uses `'production'`.
- Flask-Migrate is set up, but there is no `migrations/` directory and `migrations/versions/*.py` is gitignored. Tables are created with `db.create_all()` in `manage.py init_db`. When adding a column to an existing table, also add it to `upgrade_db` in `manage.py`.
- `docker-compose.yml` has no nginx service, though `docker/nginx/nginx.conf` exists and the README describes Nginx in front of the app.
- Celery runs in the `Asia/Kolkata` timezone with `enable_utc=False`. Model timestamps use `datetime.utcnow()`.
- The funds check (`RiskManager.can_place_order`) uses the broker's `net` balance, because AngelOne's `availablecash` is 0 for same-day pay-ins. It keeps `MIN_FUNDS_BUFFER` rupees free (env var, default 0), read on each check. Changing it in `.env` needs only `docker compose up -d --force-recreate worker beat`, not a rebuild.
- Before buying, `RiskManager.entry_check` needs a live price that is above the stop-loss, below the target, and at most `MAX_ENTRY_PREMIUM_PCT` (env, default 2) above the entry; otherwise it logs `ENTRY_SKIPPED` and the 09:15 run tries again the next day. The first stop-loss is `RiskManager.initial_stop`: the recommendation's risk % applied to the actual fill price, never below the recommendation's stop. It is set in `_place_stoploss` when the trade has no exit orders and hasn't trailed yet.
- Broker refusals: `OrderResponse.retryable=False` (AngelOne `PERMANENT_REFUSALS`: AB4036 cautionary stock, AG7002 unregistered IP, AG8004 bad API key; or an unknown symbol) stops `place_with_retry` after one attempt. A refused or unconfirmed buy sends the user a Telegram alert. AngelOne error replies may carry `success`/`errorCode` instead of `status`/`errorcode`.
- Admin can **Unpublish** a published recommendation (back to DRAFT: no more 09:15 buys, editable, can be republished) or **Cancel** it (final). Neither touches open trades.
- `/health` is `@limiter.exempt`: Docker's 30-second health check used to exhaust the default 50/hour limit and mark `trading_web` unhealthy.

## Deploying to production

Production is the Hostinger VPS (`root@srv1411128`, checkout at `~/m-swadhyaya`). Despite the folder name, the VPS pulls from `github.com/Swadhyaya-patil/swadhyaya_portal`, branch `main`. In this local clone that repo is the remote `portal` and the branch `portal-main`; the remote `origin` (`m-swadhyaya`) is not deployed. Make changes on `portal-main`, run the tests, commit, then `git push portal portal-main:main`. The user runs these on the VPS:

```bash
cd ~/m-swadhyaya
git pull                              # then check git log --oneline -1 matches the pushed commit
docker compose up -d --build          # rebuilds web, worker, beat
docker compose ps                     # trading_web should become (healthy) within about a minute
docker compose logs --tail=30 web worker beat
```

If a change adds a database column, also run `docker compose run --rm web python manage.py upgrade_db` before `up -d`. Logs are only in Docker (`docker compose logs worker`), not journalctl or `logs/`. The 09:15 IST order run logs `Executing recommendation`, `Risk check failed` and `Morning trades completed: N orders placed`.

## Architecture

**App factory** (`app/__init__.py`): the extensions (`db`, `login_manager`, `csrf`, `migrate`, `limiter`) are module-level singletons, imported as `from app import db, limiter`. Templates live outside the package, in `frontend/templates`. There is no `frontend/static` yet: the stylesheet is `_app.css`, inlined by `base.html`. Use the `inr` and `ist` filters (`app/template_helpers.py`) for money and stored UTC times, and the macros in `_macros.html` for price rails and status tags. Marigold is reserved for the stop-loss. Blueprints: `landing` (`/`), `auth` (`/auth`), `user` (`/dashboard`), `admin` (`/admin`, guarded by the `admin_required` decorator in `routes/admin.py`), `api` (`/api/v1`, JSON).

**Models** (`app/models/`): import from the `app.models` package, which re-exports every model and enum. `trading.py` holds Recommendation, Order, Trade, UserPosition, Notification, AuditLog, PortfolioSnapshot and SchedulerJob. Status fields use Python `enum.Enum` with `db.Enum`.

**Broker layer** (`app/brokers/`): `BrokerInterface` (ABC in `base.py`) takes and returns the dataclasses `OrderRequest`, `OrderResponse`, `Position` and `Holding`. `factory.get_broker(broker_account)` decrypts the Fernet-encrypted credentials stored on `BrokerAccount`, builds the broker class for `broker_account.broker_name`, calls `authenticate()`, and returns an authenticated instance. It needs a Flask app context because it reads `ENCRYPTION_KEY` from `current_app`. AngelOne (`angelone.py`, SmartAPI + TOTP) is the only broker implemented so far. It resolves symbols through `instruments.py`: AngelOne's public scrip master is downloaded at most once a day (08:30 job, else on first use), reduced to NSE/BSE cash equities in `$INSTRUMENTS_CACHE_DIR` (default the temp dir), and maps `CROMPTON` to `CROMPTON-EQ` with token `17094` and its tick size (the master gives paise). An unknown symbol makes `place_order` return FAILED without sending anything. Stop-loss trigger and limit prices, and the trailing stop, are rounded down to the tick with `floor_to_tick`, because the exchange rejects other prices. To add a broker:
1. Implement `BrokerInterface`.
2. Add a value to the `BrokerName` enum in `models/broker_account.py`.
3. Add a branch in `factory.get_broker`.

**Trade engine** (`app/services/trade_engine.py`): `TradeExecutor(broker_account)` combines `MarketDataHandler` (in-memory LTP cache, 30 s TTL), `RiskManager` (funds check, TSL math), and `OrderManager` (retry with exponential backoff; commits order status to the DB on every attempt). The two entry points:
- `execute_recommendation(rec, user)`: an idempotency check (an existing PENDING/PLACED/COMPLETE BUY order for the same user and recommendation), then the risk check, then a market BUY, then a `Trade` row, then (once the buy is confirmed filled) a stop-loss SELL order, then a Telegram notification.
- `update_trailing_stoploss(trade)`: first calls `sync_trade`, then keeps one live SL order per trade. The TSL only moves up: it cancels the old SL order, waits for the broker to confirm, and places a new one. SL orders are valid for one day, so this also re-places them each morning.

`sync_trade(trade)` copies order state from the broker and is the only place that closes trades (`sell_price`, `pnl`, `closed_at`). A CLOSED trade with no `sell_price` is a buy that never filled. Rules that prevent double orders: never retry an order whose outcome is unknown (`OrderResponse.status == 'ERROR'`), never place an SL while another may be live, and SL idempotency keys (`sl_<trade>_<n>`) are unique so concurrent workers can't both place one. Problems that need a person go through `_flag` (audit log + Telegram).

**Position sizing**: `RiskManager.position_size(user, price)` returns 1 share unless an admin has set `User.trading_capital` and `User.max_trade_pct`; then it is the whole shares that fit that limit at the live price. `Recommendation.quantity_suggested` is unused.

**Recommendation API**: `POST /api/v1/recommendations` (Bearer key, CSRF-exempt) saves a DRAFT, idempotent on `external_id`. It shares `services/recommendations.parse_recommendation` with the admin form.

**Scheduled jobs** (`tasks/celery_tasks.py`): `make_celery(app)` sets the beat schedule and a `ContextTask` that wraps each task in `app.app_context()`. Tasks are defined inside `register_tasks(celery)` with explicit `name='tasks.celery_tasks.<fn>'`, and the beat schedule refers to them by those names. Schedule, Mon–Fri IST:

| Time | Task |
|------|------|
| 08:30 | load AngelOne instrument list |
| 09:15 | morning trade execution |
| hourly at :20, 09:20–15:20 | TSL updates |
| 16:00 | portfolio analysis |
| 18:00 | reconciliation |

Task runs are logged to the `SchedulerJob` table.

**Other services**:
- `app/notifications/telegram.py`: `send_telegram_message`, and `send_group_recommendation`, which admin routes call when a recommendation is published.
- `app/ai/portfolio.py`: rule-based concentration and sector analysis that uses a hard-coded `SECTOR_MAP` and saves `PortfolioSnapshot` rows. It is a placeholder meant to be replaced by ML or LLM models later.
