"""
REST API Routes
Used by frontend for dynamic data
"""
import hashlib
import hmac
from datetime import date

from flask import Blueprint, current_app, jsonify, request
from flask_login import login_required, current_user
from flask_limiter.util import get_remote_address
from sqlalchemy.exc import IntegrityError
from app import csrf, db, limiter
from app.models import (
    AuditLog, Order, Recommendation, RecommendationStatus, Trade, ACTIVE_TRADE_STATUSES,
    User, UserRole
)
from app.ai.portfolio import analyze_portfolio
from app.models import BrokerAccount
from app.services.recommendations import parse_recommendation

api_bp = Blueprint('api', __name__)


def _has_valid_api_key():
    """Check 'Authorization: Bearer <key>' against the SHA-256 hash in the config."""
    expected = current_app.config['RECOMMENDATION_API_KEY_HASH'].strip().lower()
    scheme, _, key = request.headers.get('Authorization', '').partition(' ')
    if not expected or scheme.lower() != 'bearer':
        return False
    actual = hashlib.sha256(key.strip().encode()).hexdigest()
    return hmac.compare_digest(actual.encode(), expected.encode())


def _recommendation_limit_key():
    # Separate bucket for the real sender, so requests without the key can't use up its limit
    return 'recommendation-api' if _has_valid_api_key() else get_remote_address()


def _recommendation_result(rec, created):
    return jsonify({
        'id': rec.id,
        'external_id': rec.external_id,
        'symbol': rec.symbol,
        'status': rec.status.value,
        'created': created,
    }), 201 if created else 200


@api_bp.route('/recommendations', methods=['POST'])
@csrf.exempt  # authenticated by API key, not by a session cookie
@limiter.limit('60 per hour', key_func=_recommendation_limit_key)
def create_recommendation():
    """Save a recommendation from an external system as a DRAFT. An admin publishes it.

    Sending the same external_id again returns the saved recommendation unchanged.
    """
    if not _has_valid_api_key():
        return jsonify({'error': 'Missing or invalid API key'}), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Body must be a JSON object'}), 400

    external_id = str(data.get('external_id') or '').strip()
    if not external_id or len(external_id) > 100:
        return jsonify({'error': 'external_id is required (100 characters at most).'}), 400
    existing = Recommendation.query.filter_by(external_id=external_id).first()
    if existing:
        return _recommendation_result(existing, created=False)

    try:
        fields = parse_recommendation(data)
        if fields['expiry_date'].date() < date.today():
            raise ValueError('Expiry date is in the past.')
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

    # created_by is mandatory, so API recommendations belong to the first active admin
    owner = User.query.filter(
        User.role.in_([UserRole.ADMIN, UserRole.SUPERADMIN]), User.is_active.is_(True)
    ).order_by(User.id).first()
    if not owner:
        return jsonify({'error': 'No active admin user exists'}), 503

    rec = Recommendation(**fields, external_id=external_id, created_by=owner.id,
                         status=RecommendationStatus.DRAFT)
    db.session.add(rec)
    try:
        db.session.flush()
    except IntegrityError:
        # The same external_id arrived twice at once
        db.session.rollback()
        existing = Recommendation.query.filter_by(external_id=external_id).first()
        if not existing:
            raise
        return _recommendation_result(existing, created=False)
    db.session.add(AuditLog(action='RECOMMENDATION_CREATED', entity_type='Recommendation',
                            entity_id=rec.id, details={'source': 'api', 'external_id': external_id},
                            ip_address=request.remote_addr))
    db.session.commit()
    return _recommendation_result(rec, created=True)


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
    trades = Trade.query.filter(
        Trade.user_id == current_user.id, Trade.status.in_(ACTIVE_TRADE_STATUSES)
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
