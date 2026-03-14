"""
REST API Routes
Used by frontend for dynamic data
"""
from flask import Blueprint, jsonify, request
from flask_login import login_required, current_user
from app import db, limiter
from app.models import Trade, Order, Recommendation, RecommendationStatus, TradeStatus
from app.ai.portfolio import analyze_portfolio
from app.models import BrokerAccount

api_bp = Blueprint('api', __name__)


@api_bp.route('/portfolio/analyze', methods=['POST'])
@login_required
@limiter.limit('50 per hour')
def analyze_portfolio_api():
    broker_account = BrokerAccount.query.filter_by(
        user_id=current_user.id, is_active=True, is_verified=True
    ).first()

    if not broker_account:
        return jsonify({'error': 'No active broker account found'}), 400

    try:
        result = analyze_portfolio(current_user, broker_account)
        return jsonify(result)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api_bp.route('/trades/open')
@login_required
def open_trades():
    trades = Trade.query.filter_by(
        user_id=current_user.id, status=TradeStatus.OPEN
    ).all()
    return jsonify([{
        'id': t.id,
        'symbol': t.symbol,
        'quantity': t.quantity,
        'buy_price': float(t.buy_price),
        'current_tsl': float(t.current_tsl) if t.current_tsl else None,
        'highest_price': float(t.highest_price_seen) if t.highest_price_seen else None,
        'opened_at': t.opened_at.isoformat()
    } for t in trades])


@api_bp.route('/recommendations/active')
@login_required
def active_recommendations():
    recs = Recommendation.query.filter_by(
        status=RecommendationStatus.PUBLISHED
    ).order_by(Recommendation.publish_date.desc()).all()
    return jsonify([{
        'id': r.id,
        'symbol': r.symbol,
        'exchange': r.exchange,
        'entry_price': float(r.entry_price),
        'target_price': float(r.target_price),
        'stop_loss': float(r.stop_loss),
        'trailing_stop_pct': float(r.trailing_stop_pct),
        'risk_category': r.risk_category.value,
        'reasoning': r.reasoning,
        'publish_date': r.publish_date.isoformat() if r.publish_date else None
    } for r in recs])
