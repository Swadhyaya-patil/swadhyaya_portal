"""Trade lifecycle against a fake broker. Run with: python -m unittest discover tests"""
import itertools
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

os.environ['REDIS_URL'] = 'memory://'

from app import create_app, db
from app.brokers.angelone import AngelOneBroker
from app.brokers.base import Holding, OrderRequest, OrderResponse, OrderState
from app.brokers.instruments import Instrument
from app.models import (
    AuditLog, BrokerAccount, BrokerName, Notification, NotificationStatus, Order, OrderStatus,
    Recommendation, Trade, TradeStatus, User, UserRole
)
from app.services import trade_engine
from app.services.trade_engine import IST, TradeExecutor


class FakeBroker:
    def __init__(self):
        self.book, self.requests, self.ltp, self.holdings = {}, {}, 100.0, 0
        self.tick = 0.05
        self.fill_price = None
        self.buy_state = 'COMPLETE'
        self.next_response = None
        self.cancel_works = True
        self.ids = itertools.count(1)

    def place_order(self, req):
        if self.next_response:
            return self.next_response
        oid = f'B{next(self.ids)}'
        self.requests[oid] = req
        if req.order_type == 'BUY':
            filled = req.quantity if self.buy_state == 'COMPLETE' else 0
            self.book[oid] = OrderState(self.buy_state, filled, self.fill_price or self.ltp)
        else:
            self.book[oid] = OrderState('OPEN', 0, None)
        return OrderResponse(True, oid, 'PLACED', 'ok')

    def cancel_order(self, oid, order_variety='NORMAL'):
        assert order_variety == 'STOPLOSS'
        if not self.cancel_works or self.book[oid].status != 'OPEN':
            return OrderResponse(False, oid, 'FAILED', 'cannot cancel')
        self.book[oid].status = 'CANCELLED'
        return OrderResponse(True, oid, 'CANCELLED', 'ok')

    def get_order_status(self, oid):
        return self.book.get(oid)

    def get_ltp(self, symbol, exchange):
        return self.ltp

    def tick_size(self, symbol, exchange):
        return self.tick

    def get_funds(self):
        return {'available_cash': 1_000_000}

    def get_holdings(self):
        return [Holding('INFY-EQ', 'NSE', self.holdings, 100, 0, 0)]

    def sells(self):
        return [o for o, r in self.requests.items() if r.order_type == 'SELL']

    def live_sells(self):
        return [o for o in self.sells() if o in self.book and self.book[o].status == 'OPEN']


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.ctx = create_app('testing').app_context()
        self.ctx.push()
        db.create_all()
        self.user = User(email='a@x.in', username='a', password_hash='x', role=UserRole.ADMIN,
                         trading_capital=10000, max_trade_pct=10)  # 10 shares at 100
        db.session.add(self.user)
        db.session.commit()
        self.rec = Recommendation(symbol='INFY', entry_price=100, target_price=150, stop_loss=90,
                                  trailing_stop_pct=5, created_by=self.user.id)
        db.session.add(self.rec)
        db.session.commit()
        self.broker = FakeBroker()
        self.now = datetime.now(IST).replace(hour=11, minute=0)
        for p in (patch.object(trade_engine, 'get_broker', return_value=self.broker),
                  patch.object(trade_engine, 'ist_now', lambda: self.now),
                  patch.object(trade_engine, 'market_is_open', lambda: self.now.hour < 15),
                  patch.object(trade_engine.time, 'sleep')):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def executor(self):
        return TradeExecutor(SimpleNamespace(id=1))

    def buy(self):
        self.executor().execute_recommendation(self.rec, self.user)
        return Trade.query.first()

    def tick(self, trade, price=None):
        if price:
            self.broker.ltp = price
        return self.executor().update_trailing_stoploss(trade)

    def age_orders(self):
        """Pretend all orders are from yesterday: the broker's book only lists today's."""
        yesterday = self.now.astimezone(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
        for o in Order.query.all():
            o.created_at = yesterday
        db.session.commit()
        self.broker.book.clear()

    def actions(self):
        return [a.action for a in AuditLog.query.all()]

    def test_sold_trade_closes_and_never_sells_again(self):
        trade = self.buy()
        self.broker.book[self.broker.sells()[0]] = OrderState('COMPLETE', 10, 89.5)
        self.tick(trade, 200)
        self.assertEqual(trade.status, TradeStatus.CLOSED)
        self.assertEqual((float(trade.sell_price), float(trade.pnl), float(trade.pnl_pct)),
                         (89.5, -105, -10.5))
        self.assertIsNotNone(trade.closed_at)
        self.tick(trade, 300)
        self.assertEqual(len(self.broker.sells()), 1)
        self.executor().execute_recommendation(self.rec, self.user)
        self.assertEqual(len(self.broker.requests), 2)  # not bought again either

    def entry_skipped(self, ltp):
        self.broker.ltp = ltp
        self.assertIsNone(self.executor().execute_recommendation(self.rec, self.user))
        self.assertEqual(self.broker.requests, {})
        self.assertIn('ENTRY_SKIPPED', self.actions())

    def test_no_buy_at_or_below_stop(self):
        self.entry_skipped(90)

    def test_no_buy_too_far_above_entry(self):
        self.entry_skipped(102.5)  # entry 100, default limit 2%

    def test_entry_limit_from_env(self):
        with patch.dict(os.environ, {'MAX_ENTRY_PREMIUM_PCT': '5'}):
            self.broker.ltp = 104
            self.assertIsNotNone(self.buy())

    def test_no_buy_without_live_price(self):
        self.entry_skipped(None)

    def test_skip_note_carries_the_broker_reason(self):
        self.broker.last_error = 'Invalid API Key (AG8004)'
        self.entry_skipped(None)
        note = AuditLog.query.filter_by(action='ENTRY_SKIPPED').one().details['message']
        self.assertIn('no live price', note)
        self.assertIn('AngelOne: Invalid API Key (AG8004)', note)

    def test_price_is_retried_before_skipping(self):
        replies = iter([None, None, 101.0])
        with patch.object(self.broker, 'get_ltp', lambda s, e: next(replies)):
            self.assertIsNotNone(self.buy())

    def test_skipped_entry_is_bought_next_time(self):
        self.entry_skipped(103)
        self.broker.ltp = 101
        self.assertEqual(self.buy().quantity, 9)  # 10000 * 10% / 101

    def test_first_stop_follows_the_buy_price(self):
        self.broker.ltp = 101.5  # entry 100, stop 90: 10% risk
        trade = self.buy()
        sl = self.broker.requests[self.broker.sells()[0]]
        self.assertEqual(sl.trigger_price, 91.35)  # 101.5 * 0.9, not 90
        self.assertEqual(float(trade.current_tsl), 91.35)

    def test_first_stop_never_below_recommendation_stop(self):
        self.broker.ltp = 95
        self.buy()
        sl = self.broker.requests[self.broker.sells()[0]]
        self.assertEqual(sl.trigger_price, 90.0)  # 95 * 0.9 = 85.5 is below the stop

    def test_first_stop_uses_the_fill_not_the_quote(self):
        self.broker.ltp = 100
        self.broker.fill_price = 101  # market order filled above the quote
        trade = self.buy()
        self.assertEqual(float(trade.buy_price), 101)
        self.assertEqual(float(trade.current_tsl), 90.9)

    def test_stoploss_prices_are_whole_ticks(self):
        self.broker.tick = 1.0
        self.rec.stop_loss = 91.37
        db.session.commit()
        self.buy()
        sl = self.broker.requests[self.broker.sells()[0]]
        self.assertEqual((sl.trigger_price, sl.price), (91.0, 90.0))  # 91.37 -> 91; 90.09 -> 90

    def test_trailing_stop_moves_in_whole_ticks(self):
        self.broker.tick = 5.0
        trade = self.buy()
        self.assertTrue(self.tick(trade, 120))      # 120 * 0.95 = 114 -> 110
        self.assertEqual(float(trade.current_tsl), 110)
        self.assertFalse(self.tick(trade, 121))     # 114.95 -> still 110: no new order
        self.assertEqual(len(self.broker.sells()), 2)
        sl = self.broker.requests[self.broker.live_sells()[0]]
        self.assertEqual((sl.trigger_price, sl.price), (110.0, 105.0))

    def test_trailing_stop_replaces_order(self):
        trade = self.buy()
        self.assertTrue(self.tick(trade, 120))
        self.assertEqual(float(trade.current_tsl), 114)
        self.assertEqual((len(self.broker.sells()), len(self.broker.live_sells())), (2, 1))
        self.assertFalse(self.tick(trade, 116))
        self.assertEqual(len(self.broker.sells()), 2)

    def test_no_second_order_if_cancel_fails(self):
        trade = self.buy()
        self.broker.cancel_works = False
        self.assertFalse(self.tick(trade, 120))
        self.assertEqual(len(self.broker.sells()), 1)

    def test_shares_sold_while_cancelling(self):
        trade = self.buy()
        sl = self.broker.sells()[0]

        def cancel(oid, order_variety):
            self.broker.book[oid] = OrderState('COMPLETE', 10, 90)
            return OrderResponse(True, oid, 'CANCELLED', 'ok')
        self.broker.cancel_order = cancel
        self.tick(trade, 120)
        self.assertEqual((trade.status, self.broker.sells()), (TradeStatus.CLOSED, [sl]))

    def test_partial_sale_protects_only_the_rest(self):
        trade = self.buy()
        self.broker.book[self.broker.sells()[0]] = OrderState('CANCELLED', 4, 90)
        self.tick(trade)
        self.assertEqual(trade.status, TradeStatus.PARTIALLY_CLOSED)
        self.assertEqual(self.broker.requests[self.broker.sells()[1]].quantity, 6)
        self.broker.book[self.broker.sells()[1]] = OrderState('COMPLETE', 6, 80)
        self.tick(trade)
        self.assertEqual((trade.status, float(trade.sell_price), float(trade.pnl)),
                         (TradeStatus.CLOSED, 84, -160))

    def test_day_order_expires_and_is_replaced_next_morning(self):
        trade = self.buy()
        self.now = self.now.replace(hour=18)
        self.assertTrue(self.executor().sync_trade(trade))
        self.assertEqual(Order.query.filter_by(is_stoploss=True).one().status, OrderStatus.CANCELLED)
        self.assertFalse(self.tick(trade))  # market closed: nothing placed
        self.assertEqual(len(self.broker.sells()), 1)
        self.now = self.now.replace(hour=11)
        self.broker.book.clear()
        self.tick(trade)
        self.assertEqual(len(self.broker.live_sells()), 1)

    def test_missed_reconciliation_uses_holdings(self):
        trade = self.buy()
        self.age_orders()
        self.tick(trade)
        self.tick(trade)
        self.assertEqual(len(self.broker.sells()), 1)  # not held any more: do not sell
        self.assertEqual(self.actions().count('TRADE_NEEDS_REVIEW'), 1)
        self.broker.holdings = 10
        self.tick(trade)
        self.assertEqual(len(self.broker.live_sells()), 1)

    def test_broker_outage_changes_nothing(self):
        trade = self.buy()
        with patch.object(self.broker, 'get_order_status', side_effect=RuntimeError('down')):
            self.assertFalse(self.tick(trade, 200))
        self.assertEqual((trade.status, len(self.broker.sells())), (TradeStatus.OPEN, 1))

    def test_rejected_buy_places_no_stoploss(self):
        self.broker.buy_state = 'REJECTED'
        trade = self.buy()
        self.assertEqual((trade.status, trade.sell_price), (TradeStatus.CLOSED, None))
        self.assertEqual(self.broker.sells(), [])

    def test_slow_buy_gets_stoploss_later(self):
        self.broker.buy_state = 'OPEN'
        trade = self.buy()
        self.assertEqual(self.broker.sells(), [])
        self.broker.book['B1'] = OrderState('COMPLETE', 10, 101)
        self.tick(trade)
        self.assertEqual((float(trade.buy_price), len(self.broker.live_sells())), (101, 1))

    def test_unconfirmed_order_is_not_retried(self):
        calls = []

        def timeout(req):
            calls.append(req)
            return OrderResponse(False, None, 'ERROR', 'timeout')
        self.broker.place_order = timeout
        self.buy()
        self.buy()
        self.assertEqual(len(calls), 1)
        self.assertIn('ORDER_UNCONFIRMED', self.actions())

    def test_permanent_refusal_is_not_retried_and_alerts(self):
        self.broker.next_response = OrderResponse(
            False, None, 'FAILED', 'cautionary listing (AB4036)', retryable=False)
        order = self.executor().execute_recommendation(self.rec, self.user)
        self.assertEqual((order.status, order.retry_count), (OrderStatus.FAILED, 1))
        note = Notification.query.one().message
        self.assertIn('Buy refused', note)
        self.assertIn('AB4036', note)
        self.assertIsNone(Trade.query.first())

    def test_other_refusals_are_retried(self):
        self.broker.next_response = OrderResponse(False, None, 'FAILED', 'try later')
        order = self.executor().execute_recommendation(self.rec, self.user)
        self.assertEqual((order.status, order.retry_count), (OrderStatus.FAILED, 3))

    def test_morning_run_counts_only_new_orders(self):
        from celery import Celery
        from tasks.celery_tasks import register_tasks
        from app.models import RecommendationStatus
        from app.models.trading import SchedulerJob
        db.session.add(BrokerAccount(user_id=self.user.id, broker_name=BrokerName.ANGELONE,
                                     client_id='x', is_active=True, is_verified=True))
        self.user.auto_trading_enabled = True
        self.rec.status = RecommendationStatus.PUBLISHED
        self.rec.expiry_date = datetime.now() + timedelta(days=3)
        db.session.commit()
        _, morning, _, _, _ = register_tasks(Celery(set_as_current=False))

        def result():
            return SchedulerJob.query.order_by(SchedulerJob.id.desc()).first().result
        self.broker.next_response = OrderResponse(False, None, 'FAILED', 'x (AB4036)', retryable=False)
        morning.run()
        self.assertEqual(result(), {'users_processed': 1, 'orders_placed': 0, 'refused': 1, 'skipped': 0})
        self.broker.next_response = None
        morning.run()
        self.assertEqual(result()['orders_placed'], 1)
        morning.run()  # already bought: not counted again
        self.assertEqual(result()['orders_placed'], 0)

    def test_refused_stoploss_gives_up_and_alerts(self):
        trade = self.buy()
        self.broker.book[self.broker.sells()[0]].status = 'REJECTED'
        self.broker.next_response = OrderResponse(False, None, 'FAILED', 'bad price')
        for _ in range(6):
            self.tick(trade)
        self.assertEqual(Order.query.filter_by(is_stoploss=True).count(), 3)
        self.assertEqual(self.actions().count('STOPLOSS_FAILED'), 1)

    def test_price_gapped_below_stop_alerts(self):
        trade = self.buy()
        self.broker.book[self.broker.sells()[0]].status = 'CANCELLED'
        self.tick(trade, 80)
        self.assertEqual(len(self.broker.sells()), 1)
        self.assertIn('STOPLOSS_BREACHED', self.actions())

    def test_concurrent_worker_cannot_place_a_second_stoploss(self):
        trade = self.buy()
        self.broker.book[self.broker.sells()[0]].status = 'CANCELLED'
        ex = self.executor()
        ex.sync_trade(trade)
        stale = ex._exit_orders(trade)
        self.assertIsNotNone(ex._place_stoploss(trade))
        with patch.object(ex, '_exit_orders', return_value=stale):  # what a racing worker saw
            self.assertIsNone(ex._place_stoploss(trade))
        self.assertEqual(len(self.broker.live_sells()), 1)

    def test_telegram_status_is_saved(self):
        self.user.telegram_chat_id = '1'
        with patch.object(trade_engine, 'send_telegram_message', return_value=True):
            self.buy()
        self.assertEqual(Notification.query.one().status, NotificationStatus.SENT)

    def test_scheduled_tasks_close_sold_trades(self):
        from celery import Celery
        from tasks.celery_tasks import register_tasks
        db.session.add(BrokerAccount(user_id=self.user.id, broker_name=BrokerName.ANGELONE,
                                     client_id='x', is_active=True, is_verified=True))
        db.session.commit()
        trade = self.buy()
        _, _, trailing, _, reconcile = register_tasks(Celery(set_as_current=False))
        trailing.run()
        self.assertEqual(trade.status, TradeStatus.OPEN)
        self.broker.book[self.broker.live_sells()[0]] = OrderState('COMPLETE', 10, 90)
        reconcile.run()
        self.assertEqual(trade.status, TradeStatus.CLOSED)


class AngelOneTest(unittest.TestCase):
    """The real SmartAPI client with only its HTTP call replaced."""

    def setUp(self):
        from SmartApi import SmartConnect
        self.broker = AngelOneBroker('k', 'c', 'p', 't')
        self.broker._authenticated = True
        self.broker.smart_api = SmartConnect.__new__(SmartConnect)
        self.calls = []
        known = {('INFY', 'NSE'): Instrument('INFY-EQ', '1594', 0.1)}
        lookup = patch('app.brokers.instruments.lookup', lambda s, e: known.get((s, e)))
        lookup.start()
        self.addCleanup(lookup.stop)

    def reply(self, data):
        from SmartApi import SmartConnect

        def request(_self, route, method, params=None):
            self.calls.append((route, params))
            if isinstance(data, Exception):
                raise data
            return data
        return patch.object(SmartConnect, '_request', request)

    def place(self, **kw):
        return self.broker.place_order(OrderRequest('INFY', 'NSE', 'SELL', 1, 99, 100, **kw))

    def test_place_order(self):
        with self.reply({'status': True, 'data': {'orderid': '123'}}):
            r = self.place(order_variety='STOPLOSS')
        self.assertEqual((r.success, r.broker_order_id), (True, '123'))
        self.assertEqual(self.calls[0][1]['ordertype'], 'STOPLOSS_LIMIT')
        self.assertEqual((self.calls[0][1]['tradingsymbol'], self.calls[0][1]['symboltoken']),
                         ('INFY-EQ', '1594'))
        with self.reply({'status': False, 'message': 'no funds', 'data': None}):
            r = self.place()
        self.assertEqual((r.success, r.status, r.message, r.retryable), (False, 'FAILED', 'no funds', True))
        for code in ('AB4036', 'AG7002', 'AG8004'):
            with self.reply({'success': False, 'message': 'refused', 'errorCode': code, 'data': ''}):
                r = self.place()
            self.assertEqual((r.status, r.message, r.retryable), ('FAILED', f'refused ({code})', False))
        with self.reply(TimeoutError('slow')):
            self.assertEqual(self.place().status, 'ERROR')

    def test_unknown_symbol_is_refused_without_sending(self):
        with self.reply({'status': True, 'data': {'orderid': '123'}}):
            r = self.broker.place_order(OrderRequest('NOSUCH', 'NSE', 'BUY', 1, None))
        self.assertEqual((r.success, r.status), (False, 'FAILED'))
        self.assertIn('NOSUCH', r.message)
        self.assertEqual(self.calls, [])

    def test_refused_data_call_keeps_the_reason(self):
        # AngelOne's error replies say success: false and have no status key
        with self.reply({'success': False, 'message': 'Invalid API Key', 'errorCode': 'AG8004', 'data': ''}):
            self.assertIsNone(self.broker.get_ltp('INFY', 'NSE'))
            self.assertEqual(self.broker.last_error, 'Invalid API Key (AG8004)')
            self.assertEqual(self.broker.get_funds(), {})
        with self.reply({'status': True, 'data': {'ltp': 10.0}}):
            self.assertEqual(self.broker.get_ltp('INFY', 'NSE'), 10.0)
        self.assertIsNone(self.broker.last_error)

    def test_ltp_and_tick_use_the_instrument(self):
        with self.reply({'status': True, 'data': {'ltp': 1450.5}}):
            self.assertEqual(self.broker.get_ltp('INFY', 'NSE'), 1450.5)
        self.assertEqual(self.calls[0][1]['tradingsymbol'], 'INFY-EQ')
        self.assertEqual(self.calls[0][1]['symboltoken'], '1594')
        self.assertEqual(self.broker.tick_size('INFY', 'NSE'), 0.1)

    def test_order_status(self):
        rows = [{'orderid': '1', 'orderstatus': 'complete', 'filledshares': '5', 'averageprice': 101.5},
                {'orderid': '2', 'orderstatus': 'trigger pending', 'filledshares': '0', 'averageprice': 0}]
        with self.reply({'status': True, 'data': rows}):
            self.assertEqual(self.broker.get_order_status('1'), OrderState('COMPLETE', 5, 101.5))
            self.assertEqual(self.broker.get_order_status('2'), OrderState('OPEN', 0, None))
            self.assertIsNone(self.broker.get_order_status('3'))
        with self.reply({'status': True, 'data': None}):
            self.assertIsNone(self.broker.get_order_status('1'))
        with self.reply({'status': False, 'message': 'down'}), self.assertRaises(RuntimeError):
            self.broker.get_order_status('1')


if __name__ == '__main__':
    unittest.main()
