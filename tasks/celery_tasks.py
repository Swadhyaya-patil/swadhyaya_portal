"""
Celery Tasks
Scheduled trading operations
"""
from celery import Celery
from celery.schedules import crontab
import logging

logger = logging.getLogger(__name__)


def make_celery(app):
    redis_url = app.config.get('REDIS_URL', 'redis://localhost:6379/0')
    celery = Celery(
        app.import_name,
        broker=redis_url,
        backend=redis_url
    )
    celery.conf.update(
        broker_url=app.config.get('REDIS_URL', 'redis://localhost:6379/0'),
        result_backend=app.config.get('REDIS_URL', 'redis://localhost:6379/0'),
        timezone='Asia/Kolkata',
        enable_utc=False,
    )

    # Beat schedule
    celery.conf.beat_schedule = {
        # Load AngelOne's instrument list (symbol tokens, tick sizes) before the open
        'refresh-instruments': {
            'task': 'tasks.celery_tasks.refresh_instruments',
            'schedule': crontab(hour=8, minute=30, day_of_week='1-5'),
        },
        # Execute recommended trades at 9:15 AM IST on weekdays
        'execute-trades-morning': {
            'task': 'tasks.celery_tasks.execute_morning_trades',
            'schedule': crontab(hour=9, minute=15, day_of_week='1-5'),
        },
        # Update TSL hourly during market hours: 09:20 (just after the 09:15 buys, and when
        # the day's stop-loss orders are renewed) and then 10:20 ... 15:20
        'update-trailing-stoploss': {
            'task': 'tasks.celery_tasks.update_all_trailing_stops',
            'schedule': crontab(minute=20, hour='9-15', day_of_week='1-5'),
        },
        # Daily portfolio analysis at 4 PM
        'daily-portfolio-analysis': {
            'task': 'tasks.celery_tasks.run_portfolio_analysis',
            'schedule': crontab(hour=16, minute=0, day_of_week='1-5'),
        },
        # Daily reconciliation at 6 PM
        'daily-reconciliation': {
            'task': 'tasks.celery_tasks.reconcile_trades',
            'schedule': crontab(hour=18, minute=0, day_of_week='1-5'),
        },
    }

    class ContextTask(celery.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)

    celery.Task = ContextTask
    return celery


# These are registered after celery is created in main app
def register_tasks(celery):

    @celery.task(name='tasks.celery_tasks.refresh_instruments', bind=True, max_retries=5)
    def refresh_instruments(self):
        """Download today's AngelOne scrip master so 09:15 orders don't wait for it or fail on it."""
        from app.brokers import instruments
        try:
            instrument = instruments.lookup('SBIN', 'NSE')
            logger.info(f"Instruments ready for today (SBIN -> {instrument})")
        except Exception as e:
            logger.exception(f"Instrument refresh failed: {e}")
            raise self.retry(exc=e, countdown=300)

    @celery.task(name='tasks.celery_tasks.execute_morning_trades', bind=True, max_retries=3)
    def execute_morning_trades(self):
        """Execute all pending recommendations for active auto-trading users."""
        from app import db
        from app.models import Recommendation, RecommendationStatus, User, BrokerAccount, OrderStatus
        from app.services.trade_engine import TradeExecutor
        from app.models.trading import SchedulerJob
        from datetime import datetime, date

        job = SchedulerJob(job_name='execute_morning_trades', job_type='scheduled', status='running', started_at=datetime.utcnow())
        db.session.add(job)
        db.session.commit()

        try:
            # Get published recommendations active today
            today = date.today()
            recommendations = Recommendation.query.filter(
                Recommendation.status == RecommendationStatus.PUBLISHED,
                Recommendation.expiry_date >= today
            ).all()

            users_processed = 0
            orders_placed = refused = skipped = 0

            for rec in recommendations:
                # Find all auto-trading users with active broker accounts
                users = User.query.filter_by(
                    auto_trading_enabled=True,
                    is_active=True
                ).all()

                for user in users:
                    broker_account = BrokerAccount.query.filter_by(
                        user_id=user.id,
                        is_active=True,
                        is_verified=True
                    ).first()

                    if not broker_account:
                        continue

                    try:
                        executor = TradeExecutor(broker_account)
                        order = executor.execute_recommendation(rec, user)
                        if order is None:
                            skipped += 1
                        elif order.status == OrderStatus.FAILED:
                            refused += 1
                        elif order.placed_at and order.placed_at >= job.started_at:
                            orders_placed += 1  # not an order from an earlier run
                    except Exception as e:
                        logger.exception(f"Trade execution failed for user {user.id}, rec {rec.id}: {e}")

                    users_processed += 1

            job.status = 'completed'
            job.completed_at = datetime.utcnow()
            job.result = {'users_processed': users_processed, 'orders_placed': orders_placed,
                          'refused': refused, 'skipped': skipped}
            db.session.commit()
            logger.info(f"Morning trades completed: {orders_placed} placed, {refused} refused "
                        f"by the broker, {skipped} skipped")

        except Exception as e:
            job.status = 'failed'
            job.error_message = str(e)
            job.completed_at = datetime.utcnow()
            db.session.commit()
            logger.exception(f"Morning trade task failed: {e}")
            raise self.retry(exc=e, countdown=60)

    @celery.task(name='tasks.celery_tasks.update_all_trailing_stops', bind=True)
    def update_all_trailing_stops(self):
        """Update TSL for all open trades during market hours."""
        from app import db
        from app.models import Trade, ACTIVE_TRADE_STATUSES, BrokerAccount
        from app.services.trade_engine import TradeExecutor
        from datetime import datetime

        try:
            open_trades = Trade.query.filter(Trade.status.in_(ACTIVE_TRADE_STATUSES)).all()
            updated = 0

            for trade in open_trades:
                broker_account = BrokerAccount.query.filter_by(
                    user_id=trade.user_id,
                    is_active=True,
                    is_verified=True
                ).first()

                if not broker_account:
                    continue

                try:
                    executor = TradeExecutor(broker_account)
                    if executor.update_trailing_stoploss(trade):
                        updated += 1
                except Exception as e:
                    logger.exception(f"TSL update failed for trade {trade.id}: {e}")

            logger.info(f"TSL update completed: {updated}/{len(open_trades)} updated")

        except Exception as e:
            logger.exception(f"TSL update task failed: {e}")

    @celery.task(name='tasks.celery_tasks.run_portfolio_analysis', bind=True)
    def run_portfolio_analysis(self):
        """Run AI portfolio analysis for all users."""
        from app import db
        from app.models import User, BrokerAccount
        from app.ai.portfolio import analyze_portfolio
        from datetime import datetime, date

        users = User.query.filter_by(is_active=True).all()
        for user in users:
            broker_account = BrokerAccount.query.filter_by(
                user_id=user.id, is_active=True, is_verified=True
            ).first()
            if broker_account:
                try:
                    analyze_portfolio(user, broker_account)
                except Exception as e:
                    logger.exception(f"Portfolio analysis failed for user {user.id}: {e}")

    @celery.task(name='tasks.celery_tasks.reconcile_trades', bind=True)
    def reconcile_trades(self):
        """After the close, record what sold today and which stop-losses expired."""
        from app import db
        from app.models import Trade, ACTIVE_TRADE_STATUSES, BrokerAccount
        from app.services.trade_engine import TradeExecutor

        open_trades = Trade.query.filter(Trade.status.in_(ACTIVE_TRADE_STATUSES)).all()
        still_open = 0
        for trade in open_trades:
            trade_id = trade.id
            try:
                broker_account = BrokerAccount.query.filter_by(
                    user_id=trade.user_id, is_active=True, is_verified=True
                ).first()
                if not broker_account:
                    logger.warning(f"Trade {trade_id} not reconciled: no active broker account")
                elif TradeExecutor(broker_account).sync_trade(trade):
                    still_open += 1
            except Exception as e:
                db.session.rollback()
                logger.exception(f"Reconciliation failed for trade {trade_id}: {e}")

        logger.info(f"Reconciled {len(open_trades)} trades, {still_open} confirmed still open")

    return (refresh_instruments, execute_morning_trades, update_all_trailing_stops,
            run_portfolio_analysis, reconcile_trades)
