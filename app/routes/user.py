"""
User Dashboard Routes
"""
from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify
from flask_login import login_required, current_user
from app import db
from app.models import (
    BrokerAccount, Recommendation, Order, Trade, PortfolioSnapshot,
    RecommendationStatus, ACTIVE_TRADE_STATUSES, BrokerName
)
from app.brokers.factory import encrypt_credential, get_broker, SUPPORTED_BROKERS
from datetime import datetime, date
import logging

logger = logging.getLogger(__name__)

user_bp = Blueprint('user', __name__)


@user_bp.route('/')
@login_required
def dashboard():
    # Recent recommendations
    recommendations = Recommendation.query.filter_by(
        status=RecommendationStatus.PUBLISHED
    ).order_by(Recommendation.publish_date.desc()).limit(5).all()

    # User's open trades
    open_trades = Trade.query.filter(
        Trade.user_id == current_user.id,
        Trade.status.in_(ACTIVE_TRADE_STATUSES)
    ).order_by(Trade.opened_at.desc()).limit(10).all()

    # Recent orders
    recent_orders = Order.query.filter_by(
        user_id=current_user.id
    ).order_by(Order.created_at.desc()).limit(10).all()

    # Broker accounts
    broker_accounts = BrokerAccount.query.filter_by(
        user_id=current_user.id
    ).all()

    # Portfolio snapshot
    snapshot = PortfolioSnapshot.query.filter_by(
        user_id=current_user.id,
        snapshot_date=date.today()
    ).first()

    return render_template('user/dashboard.html',
                           recommendations=recommendations,
                           open_trades=open_trades,
                           recent_orders=recent_orders,
                           broker_accounts=broker_accounts,
                           snapshot=snapshot)


@user_bp.route('/recommendations')
@login_required
def recommendations():
    recs = Recommendation.query.filter_by(
        status=RecommendationStatus.PUBLISHED
    ).order_by(Recommendation.publish_date.desc()).all()
    return render_template('user/recommendations.html', recommendations=recs)


@user_bp.route('/trades')
@login_required
def trades():
    trades = Trade.query.filter_by(
        user_id=current_user.id
    ).order_by(Trade.created_at.desc()).all()
    return render_template('user/trades.html', trades=trades)


@user_bp.route('/portfolio')
@login_required
def portfolio():
    snapshot = PortfolioSnapshot.query.filter_by(
        user_id=current_user.id
    ).order_by(PortfolioSnapshot.snapshot_date.desc()).first()
    return render_template('user/portfolio.html', snapshot=snapshot)


@user_bp.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'update_profile':
            current_user.full_name = request.form.get('full_name', '').strip()
            current_user.phone = request.form.get('phone', '').strip()
            current_user.telegram_chat_id = request.form.get('telegram_chat_id', '').strip()
            current_user.notify_telegram = bool(request.form.get('notify_telegram'))
            current_user.notify_email = bool(request.form.get('notify_email'))
            db.session.commit()
            flash('Profile updated successfully.', 'success')

        elif action == 'toggle_autotrading':
            current_user.auto_trading_enabled = not current_user.auto_trading_enabled
            db.session.commit()
            status = 'enabled' if current_user.auto_trading_enabled else 'disabled'
            flash(f'Auto-trading {status}.', 'success')

        elif action == 'change_password':
            current_pass = request.form.get('current_password') or ''
            new_pass = request.form.get('new_password') or ''
            confirm = request.form.get('confirm_password') or ''

            if not current_user.check_password(current_pass):
                flash('Current password is incorrect.', 'danger')
            elif new_pass != confirm:
                flash('New passwords do not match.', 'danger')
            elif len(new_pass) < 8:
                flash('Password must be at least 8 characters.', 'danger')
            else:
                current_user.set_password(new_pass)
                db.session.commit()
                flash('Password changed successfully.', 'success')

        return redirect(url_for('user.settings'))

    return render_template('user/settings.html')


@user_bp.route('/broker/connect', methods=['GET', 'POST'])
@login_required
def connect_broker():
    if request.method == 'POST':
        broker_name_str = request.form.get('broker_name', '').lower()
        client_id = request.form.get('client_id', '').strip()
        api_key = request.form.get('api_key', '').strip()
        password = request.form.get('password', '').strip()
        totp_secret = request.form.get('totp_secret', '').strip()

        try:
            broker_name = BrokerName(broker_name_str)
        except ValueError:
            broker_name = None
        if broker_name not in SUPPORTED_BROKERS:
            flash('Invalid or unsupported broker selected.', 'danger')
            return redirect(url_for('user.connect_broker'))

        if not client_id:
            flash('Client ID is required.', 'danger')
            return redirect(url_for('user.connect_broker'))

        account = BrokerAccount.query.filter_by(
            user_id=current_user.id,
            broker_name=broker_name
        ).first()
        if account and account.is_active:
            flash(f'Already connected to {broker_name_str.title()}. Disconnect it first to change credentials.', 'warning')
            return redirect(url_for('user.settings'))

        if account is None:
            # A disconnected account is reused, because (user_id, broker_name) is unique.
            account = BrokerAccount(user_id=current_user.id, broker_name=broker_name)
            db.session.add(account)

        account.client_id = client_id
        account.encrypted_api_key = encrypt_credential(api_key) if api_key else None
        account.encrypted_password = encrypt_credential(password) if password else None
        account.encrypted_totp_secret = encrypt_credential(totp_secret) if totp_secret else None
        account.encrypted_access_token = None
        account.token_expiry = None
        account.is_active = True
        account.is_verified = False
        db.session.commit()

        # Log in to the broker once, so that scheduled jobs (which require a
        # verified account) will trade for this user.
        try:
            get_broker(account)
            account.is_verified = True
            db.session.commit()
            flash(f'{broker_name_str.title()} broker connected and verified.', 'success')
        except Exception as e:
            logger.warning(f'Broker verification failed for user {current_user.id}: {e}')
            flash(f'{broker_name_str.title()} credentials saved, but login to the broker failed. '
                  'Auto-trading will not run until the account is verified. '
                  'Check your credentials, then disconnect and connect again.', 'warning')
        return redirect(url_for('user.settings'))

    return render_template('user/connect_broker.html', brokers=[b.value for b in BrokerName if b in SUPPORTED_BROKERS])


@user_bp.route('/broker/<int:account_id>/disconnect', methods=['POST'])
@login_required
def disconnect_broker(account_id):
    account = BrokerAccount.query.filter_by(
        id=account_id, user_id=current_user.id
    ).first_or_404()
    account.is_active = False
    db.session.commit()
    flash('Broker disconnected.', 'info')
    return redirect(url_for('user.settings'))
