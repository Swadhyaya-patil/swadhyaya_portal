"""Every page renders, empty and with data. Run with: python -m unittest discover tests"""
import os
import unittest
from datetime import date, datetime, timedelta

os.environ['REDIS_URL'] = 'memory://'

from app import create_app, db, limiter
from app.models import (
    AuditLog, BrokerAccount, BrokerName, Order, OrderStatus, OrderType, PortfolioSnapshot,
    Recommendation, RecommendationStatus, RiskCategory, Trade, TradeStatus, User, UserRole
)
from app.template_helpers import inr, ist

PUBLIC = ['/', '/auth/login', '/auth/register']
USER = ['/dashboard/', '/dashboard/recommendations', '/dashboard/trades', '/dashboard/portfolio',
        '/dashboard/settings', '/dashboard/broker/connect']
ADMIN = ['/admin/', '/admin/recommendations', '/admin/recommendations/new', '/admin/users',
         '/admin/orders', '/admin/audit-logs']


def seed(user):
    """Sample data that covers every state the pages can show."""
    db.session.add(BrokerAccount(user_id=user.id, broker_name=BrokerName.ANGELONE, client_id='A123',
                                 is_active=True, is_verified=True))
    user.auto_trading_enabled = True
    user.trading_capital, user.max_trade_pct = 100000, 10
    db.session.add(User(email='b@x.in', username='meera', password_hash='x', is_active=False))
    statuses = [RecommendationStatus.DRAFT, RecommendationStatus.PUBLISHED, RecommendationStatus.PUBLISHED,
                RecommendationStatus.CANCELLED]
    recs = []
    for i, (symbol, status, risk) in enumerate(zip(
            ['SBIN', 'INFY', 'TCS', 'HDFCBANK'], statuses, [*RiskCategory, RiskCategory.LOW])):
        recs.append(Recommendation(
            symbol=symbol, entry_price=1445 + i, target_price=1580, stop_loss=1380, trailing_stop_pct=5,
            risk_category=risk, status=status, created_by=user.id, external_id=f'ext-{i}' if i == 0 else None,
            publish_date=None if i == 0 else datetime.utcnow(), expiry_date=datetime.utcnow() + timedelta(days=9),
            reasoning='Breakout above the 200-day average on rising volume. ' * (1 if i == 1 else 6)))
    db.session.add_all(recs)
    db.session.flush()

    def order(kind, status, **kw):
        o = Order(user_id=user.id, recommendation_id=recs[1].id, broker_account_id=1, symbol='INFY',
                  order_type=kind, quantity=6, status=status, **kw)
        db.session.add(o)
        db.session.flush()
        return o
    buy = order(OrderType.BUY, OrderStatus.COMPLETE, executed_price=1450.5, broker_order_id='24121900012')
    order(OrderType.SELL, OrderStatus.PLACED, trigger_price=1480, is_stoploss=True)
    order(OrderType.BUY, OrderStatus.FAILED, error_message='Insufficient funds in your account')
    for symbol, status, tsl, sell, pnl, pct in [
            ('INFY', TradeStatus.OPEN, 1480, None, None, None),
            ('TCS', TradeStatus.OPEN, 1380, None, None, None),
            ('RELIANCE', TradeStatus.PARTIALLY_CLOSED, None, 1400, -300, -3.4),
            ('SBIN', TradeStatus.CLOSED, 1500, 1500, 297, 3.41),
            ('HDFCBANK', TradeStatus.CLOSED, 1400, 1400, -303, -3.48),
            ('WIPRO', TradeStatus.CLOSED, 1380, None, None, None)]:
        db.session.add(Trade(user_id=user.id, buy_order_id=buy.id, symbol=symbol, quantity=6, buy_price=1450.5,
                             current_tsl=tsl, highest_price_seen=1558, sell_price=sell, pnl=pnl, pnl_pct=pct,
                             status=status, closed_at=datetime.utcnow() if status == TradeStatus.CLOSED else None))
    db.session.add(PortfolioSnapshot(
        user_id=user.id, snapshot_date=date.today(), total_value=1234567, invested_value=1200000, pnl=34567,
        pnl_pct=2.88, analysis_json={'sector_exposure': {'IT': 62.5, 'Banking': 37.5},
                                     'recommendations': ['IT is more than half of your portfolio.']}))
    db.session.add(AuditLog(user_id=user.id, action='RISK_REJECTED', details={'message': 'Insufficient funds'}))
    db.session.add(AuditLog(action='USER_ALLOCATION_UPDATED', entity_type='User', entity_id=1,
                            details={'trading_capital': None}))
    db.session.commit()


class PagesTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app('testing')
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        limiter.reset()
        self.user = User(email='a@x.in', username='admin', password_hash='x', role=UserRole.ADMIN)
        db.session.add(self.user)
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def login(self):
        with self.client.session_transaction() as s:
            s['_user_id'], s['_fresh'] = str(self.user.id), True

    def check(self, urls):
        for url in urls:
            with self.subTest(url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_public_pages(self):
        self.check(PUBLIC)
        self.assertIn(f'© {datetime.now().year}', self.client.get('/').text)

    def test_pages_without_data(self):
        self.login()
        self.check(USER + ADMIN)
        self.assertIn('Connect your broker', self.client.get('/dashboard/').text)

    def test_pages_with_data(self):
        seed(self.user)
        self.login()
        self.check(USER + ADMIN + ['/admin/recommendations/1/edit'])
        trades = self.client.get('/dashboard/trades').text
        self.assertIn('−₹6.00', trades)        # 297 - 303 on sold trades
        self.assertIn('1 of 2', trades)        # the unfilled buy is not counted
        self.assertIn('+₹177.00', trades)      # (1480 - 1450.50) * 6 locked in by the stop-loss
        self.assertIn('₹12,34,567', self.client.get('/dashboard/portfolio').text)

    def test_form_keeps_input_after_an_error(self):
        self.login()
        r = self.client.post('/admin/recommendations/new', data={
            'symbol': 'ITC"><script>', 'entry_price': '10', 'target_price': '5', 'stop_loss': '1',
            'expiry_date': '2030-01-01'})
        self.assertIn('value="ITC&#34;&gt;&lt;script&gt;"', r.text)
        self.assertIn('value="2030-01-01"', r.text)

    def test_formatters(self):
        self.assertEqual([inr(v) for v in (0, 999, 100000, -12345678.905)],
                         ['₹0.00', '₹999.00', '₹1,00,000.00', '−₹1,23,45,678.91'])
        self.assertEqual((inr(None), inr(5, 0, signed=True)), ('—', '+₹5'))
        self.assertEqual(ist(datetime(2026, 1, 1, 20, 0), '%d %H:%M'), '02 01:30')


if __name__ == '__main__':
    unittest.main()
