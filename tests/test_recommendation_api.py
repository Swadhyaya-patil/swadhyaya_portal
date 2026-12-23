"""Run with: python -m unittest discover tests"""
import hashlib
import os
import unittest
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ['REDIS_URL'] = 'memory://'  # rate limits in memory, no Redis needed

from app import create_app, db, limiter
from app.brokers.base import OrderResponse, OrderState
from app.models import (
    AuditLog, Order, Recommendation, RecommendationStatus, User, UserRole
)
from app.services.trade_engine import RiskManager, TradeExecutor

KEY = 'test-key'


class Base(unittest.TestCase):
    def setUp(self):
        self.app = create_app('testing')
        self.app.config['RECOMMENDATION_API_KEY_HASH'] = hashlib.sha256(KEY.encode()).hexdigest()
        self.app.config['WTF_CSRF_ENABLED'] = True  # prove the endpoint works with CSRF on
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        limiter.reset()
        self.admin = User(email='a@x.in', username='admin', role=UserRole.ADMIN)
        self.admin.set_password('password')
        db.session.add(self.admin)
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def payload(self, **changes):
        return {'external_id': 'r1', 'symbol': 'infy', 'entry_price': 1445, 'target_price': 1580,
                'stop_loss': 1380, 'expiry_date': str(date.today() + timedelta(days=7)), **changes}

    def post(self, body, key=KEY):
        headers = {'Authorization': f'Bearer {key}'} if key else {}
        return self.client.post('/api/v1/recommendations', json=body, headers=headers)


class RecommendationApiTest(Base):
    def test_creates_draft_with_audit_log(self):
        r = self.post(self.payload())
        self.assertEqual(r.status_code, 201, r.text)
        rec = Recommendation.query.one()
        self.assertEqual((rec.symbol, rec.status), ('INFY', RecommendationStatus.DRAFT))
        self.assertEqual(AuditLog.query.one().entity_id, rec.id)

    def test_rejects_bad_keys(self):
        self.assertEqual(self.post(self.payload(), key=None).status_code, 401)
        self.assertEqual(self.post(self.payload(), key='wrong').status_code, 401)
        self.app.config['RECOMMENDATION_API_KEY_HASH'] = ''
        self.assertEqual(self.post(self.payload()).status_code, 401)
        self.assertEqual(self.post(self.payload(), key='').status_code, 401)
        self.assertEqual(Recommendation.query.count(), 0)

    def test_retry_does_not_duplicate(self):
        first = self.post(self.payload())
        second = self.post(self.payload())
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json['id'], second.json['id'])
        self.assertEqual(Recommendation.query.count(), 1)

    def test_rejects_bad_data(self):
        bad = [{'stop_loss': 1500}, {'entry_price': 'abc'}, {'entry_price': None},
               {'entry_price': 'nan'}, {'target_price': 1e300}, {'symbol': ''},
               {'external_id': ''}, {'exchange': 'NYSE'}, {'expiry_date': '2020-01-01'},
               {'expiry_date': 5}, {'risk_category': 'extreme'}, {'risk_category': ['low']}]
        for change in bad:
            with self.subTest(change):
                self.assertEqual(self.post(self.payload(**change)).status_code, 400)
        self.assertEqual(self.post([1]).status_code, 400)

    def test_bad_keys_do_not_use_up_the_senders_limit(self):
        codes = [self.post(self.payload(), key='wrong').status_code for _ in range(61)]
        self.assertEqual(codes[-1], 429)
        self.assertEqual(self.post(self.payload()).status_code, 201)


class AllocationTest(Base):
    def setUp(self):
        super().setUp()
        self.app.config['WTF_CSRF_ENABLED'] = False
        with self.client.session_transaction() as s:
            s['_user_id'] = str(self.admin.id)
            s['_fresh'] = True

    def save(self, capital, pct):
        return self.client.post(f'/admin/users/{self.admin.id}/allocation',
                                data={'trading_capital': capital, 'max_trade_pct': pct})

    def test_admin_sets_and_clears_allocation(self):
        self.save('100000', '10')
        self.assertEqual(self.admin.max_trade_amount, Decimal('10000'))
        self.assertIn('Max ₹10,000.00 per trade', self.client.get('/admin/users').text)
        for capital, pct in [('100000', '101'), ('100000', ''), ('nan', '10'), ('-5', '10')]:
            self.save(capital, pct)
            self.assertEqual(self.admin.max_trade_amount, Decimal('10000'))
        self.save('', '')
        self.assertIsNone(self.admin.max_trade_amount)
        self.assertIn('1 share per trade', self.client.get('/admin/users').text)

    def test_admin_recommendation_forms(self):
        self.assertEqual(self.client.get('/admin/recommendations/new').status_code, 200)
        self.client.post('/admin/recommendations/new', data=self.payload())
        rec = Recommendation.query.one()
        url = f'/admin/recommendations/{rec.id}/edit'
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, data=self.payload(exchange='BSE', target_price=1600))
        self.assertEqual((rec.exchange, float(rec.target_price)), ('BSE', 1600))

    def test_unpublish_returns_to_draft(self):
        self.client.post('/admin/recommendations/new', data=self.payload())
        rec = Recommendation.query.one()
        url = f'/admin/recommendations/{rec.id}/unpublish'
        self.client.post(url)
        self.assertEqual(rec.status, RecommendationStatus.DRAFT)  # a draft can't be unpublished
        with patch('app.routes.admin.send_group_recommendation', return_value=True):
            self.client.post(f'/admin/recommendations/{rec.id}/publish')
        self.assertEqual(rec.status, RecommendationStatus.PUBLISHED)
        self.assertIn('Unpublish', self.client.get('/admin/recommendations').text)
        r = self.client.post(url, follow_redirects=True)
        self.assertEqual(rec.status, RecommendationStatus.DRAFT)
        self.assertIn('back in draft', r.text)
        self.assertEqual(AuditLog.query.filter_by(action='RECOMMENDATION_UNPUBLISHED').count(), 1)
        self.assertEqual(self.client.get(f'/admin/recommendations/{rec.id}/edit').status_code, 200)


class PositionSizeTest(Base):
    def test_size(self):
        def size(limit, price):
            return RiskManager.position_size(SimpleNamespace(max_trade_amount=limit), price)
        self.assertEqual(size(None, 1445), 1)
        self.assertEqual(size(Decimal(10000), 1445), 6)
        self.assertEqual(size(Decimal(20000), 1445), 13)
        self.assertEqual(size(Decimal(1000), 1445), 0)

    def buy(self, capital, pct, ltp):
        """Run execute_recommendation against a fake broker; return quantities sent to it."""
        self.post(self.payload())
        self.admin.trading_capital, self.admin.max_trade_pct = capital, pct
        db.session.commit()
        broker = MagicMock()
        broker.get_ltp.return_value = ltp
        broker.tick_size.return_value = 0.05
        broker.get_funds.return_value = {'available_cash': 1_000_000}
        broker.place_order.return_value = OrderResponse(True, 'B1', 'PLACED', 'ok')
        broker.get_order_status.return_value = OrderState('COMPLETE', 6 if capital else 1, ltp)
        with patch('app.services.trade_engine.get_broker', return_value=broker):
            TradeExecutor(SimpleNamespace(id=1)).execute_recommendation(
                Recommendation.query.one(), self.admin)
        return [c.args[0].quantity for c in broker.place_order.call_args_list]

    def test_orders_use_the_limit_at_the_live_price(self):
        self.assertEqual(self.buy(100000, 10, ltp=1470), [6, 6])  # buy, then stop-loss

    def test_default_is_one_share(self):
        self.assertEqual(self.buy(None, None, ltp=1470), [1, 1])

    def test_skips_when_one_share_is_over_the_limit(self):
        self.assertEqual(self.buy(10000, 10, ltp=1470), [])
        self.assertEqual(Order.query.count(), 0)


class FundsCheckTest(unittest.TestCase):
    """RiskManager.can_place_order: reads 'net' funds, buffer from MIN_FUNDS_BUFFER."""

    def check(self, funds, buffer=None, qty=1, price=226.5):
        broker = MagicMock()
        broker.get_funds.return_value = funds
        env = {} if buffer is None else {'MIN_FUNDS_BUFFER': buffer}
        with patch.dict(os.environ, env):
            if buffer is None:
                os.environ.pop('MIN_FUNDS_BUFFER', None)
            return RiskManager(broker).can_place_order('CROMPTON', qty, price)

    def test_fresh_pay_in_counts(self):
        # AngelOne after a same-day top-up: availablecash 0, net 1000
        ok, _ = self.check({'available_cash': 0.0, 'net': 1000.0})
        self.assertTrue(ok)

    def test_default_buffer_is_zero(self):
        self.assertTrue(self.check({'net': 226.5})[0])
        self.assertFalse(self.check({'net': 226.4})[0])

    def test_buffer_from_env(self):
        ok, reason = self.check({'net': 1000.0}, buffer='5000')
        self.assertFalse(ok)
        self.assertIn('Required: ₹5226.50', reason)
        self.assertIn('buffer ₹5000.00', reason)
        self.assertTrue(self.check({'net': 6000.0}, buffer='5000')[0])

    def test_bad_buffer_means_zero(self):
        self.assertTrue(self.check({'net': 1000.0}, buffer='abc')[0])

    def test_falls_back_to_available_cash(self):
        self.assertTrue(self.check({'available_cash': 1000.0})[0])
        ok, reason = self.check({})  # broker call failed
        self.assertFalse(ok)
        self.assertIn('Could not read funds', reason)


class HealthRateLimitTest(Base):
    def test_health_not_rate_limited(self):
        codes = {self.client.get('/health').status_code for _ in range(60)}
        self.assertEqual(codes, {200})


if __name__ == '__main__':
    unittest.main()
