"""
Admin Portal Routes
Secured with role-based access control
"""
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from functools import wraps
from app import db
from app.models import (
    Recommendation, User, Order, Trade, AuditLog,
    RecommendationStatus, RiskCategory
)
from app.notifications.telegram import send_group_recommendation
from app.services.recommendations import parse_recommendation
from datetime import datetime
from decimal import Decimal, InvalidOperation

admin_bp = Blueprint('admin', __name__)


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin():
            flash('Admin access required.', 'danger')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated_function


@admin_bp.route('/')
@login_required
@admin_required
def dashboard():
    stats = {
        'total_users': User.query.count(),
        'active_users': User.query.filter_by(is_active=True).count(),
        'auto_trading_users': User.query.filter_by(auto_trading_enabled=True).count(),
        'total_recommendations': Recommendation.query.count(),
        'published_recommendations': Recommendation.query.filter_by(
            status=RecommendationStatus.PUBLISHED).count(),
        'draft_recommendations': Recommendation.query.filter_by(
            status=RecommendationStatus.DRAFT).count(),
        'total_orders': Order.query.count(),
        'total_trades': Trade.query.count(),
    }
    recent_logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(20).all()
    return render_template('admin/dashboard.html', stats=stats, recent_logs=recent_logs)


@admin_bp.route('/recommendations')
@login_required
@admin_required
def recommendations():
    recs = Recommendation.query.order_by(Recommendation.created_at.desc()).all()
    return render_template('admin/recommendations.html', recommendations=recs)


@admin_bp.route('/recommendations/new', methods=['GET', 'POST'])
@login_required
@admin_required
def new_recommendation():
    if request.method == 'POST':
        try:
            rec = Recommendation(
                **parse_recommendation(request.form),
                created_by=current_user.id,
                status=RecommendationStatus.DRAFT
            )
            db.session.add(rec)
            db.session.commit()

            # Audit
            log = AuditLog(user_id=current_user.id, action='RECOMMENDATION_CREATED',
                           entity_type='Recommendation', entity_id=rec.id,
                           ip_address=request.remote_addr)
            db.session.add(log)
            db.session.commit()

            flash(f'Recommendation for {rec.symbol} created.', 'success')
            return redirect(url_for('admin.recommendations'))

        except ValueError as e:
            db.session.rollback()
            flash(f'Error creating recommendation: {e}', 'danger')

    return render_template('admin/new_recommendation.html',
                           risk_categories=[r.value for r in RiskCategory])


@admin_bp.route('/recommendations/<int:rec_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_recommendation(rec_id):
    rec = Recommendation.query.get_or_404(rec_id)

    if rec.status == RecommendationStatus.PUBLISHED:
        flash('Cannot edit a published recommendation.', 'warning')
        return redirect(url_for('admin.recommendations'))

    if request.method == 'POST':
        try:
            fields = parse_recommendation(request.form)
        except ValueError as e:
            flash(f'Error updating recommendation: {e}', 'danger')
            return render_template('admin/edit_recommendation.html',
                                   rec=rec,
                                   risk_categories=[r.value for r in RiskCategory])
        for key, value in fields.items():
            setattr(rec, key, value)
        db.session.commit()

        flash('Recommendation updated.', 'success')
        return redirect(url_for('admin.recommendations'))

    return render_template('admin/edit_recommendation.html',
                           rec=rec,
                           risk_categories=[r.value for r in RiskCategory])


@admin_bp.route('/recommendations/<int:rec_id>/publish', methods=['POST'])
@login_required
@admin_required
def publish_recommendation(rec_id):
    rec = Recommendation.query.get_or_404(rec_id)

    if rec.status == RecommendationStatus.PUBLISHED:
        flash('Already published.', 'warning')
        return redirect(url_for('admin.recommendations'))

    rec.status = RecommendationStatus.PUBLISHED
    rec.publish_date = datetime.utcnow()
    db.session.commit()

    # Send Telegram group notification
    success = send_group_recommendation(rec)
    if success:
        rec.notification_sent = True
        db.session.commit()
        flash(f'Recommendation published and sent to Telegram group!', 'success')
    else:
        flash(f'Recommendation published but Telegram notification failed.', 'warning')

    log = AuditLog(user_id=current_user.id, action='RECOMMENDATION_PUBLISHED',
                   entity_type='Recommendation', entity_id=rec.id,
                   ip_address=request.remote_addr)
    db.session.add(log)
    db.session.commit()

    return redirect(url_for('admin.recommendations'))


@admin_bp.route('/recommendations/<int:rec_id>/cancel', methods=['POST'])
@login_required
@admin_required
def cancel_recommendation(rec_id):
    """Withdraw a published recommendation so the scheduled jobs no longer act on it.
    Trades already open for it are not closed."""
    rec = Recommendation.query.get_or_404(rec_id)

    if rec.status != RecommendationStatus.PUBLISHED:
        flash('Only a published recommendation can be cancelled.', 'warning')
        return redirect(url_for('admin.recommendations'))

    rec.status = RecommendationStatus.CANCELLED
    log = AuditLog(user_id=current_user.id, action='RECOMMENDATION_CANCELLED',
                   entity_type='Recommendation', entity_id=rec.id,
                   ip_address=request.remote_addr)
    db.session.add(log)
    db.session.commit()
    flash(f'Recommendation for {rec.symbol} cancelled. Open trades are not affected.', 'info')
    return redirect(url_for('admin.recommendations'))


@admin_bp.route('/recommendations/<int:rec_id>/unpublish', methods=['POST'])
@login_required
@admin_required
def unpublish_recommendation(rec_id):
    """Move a published recommendation back to draft: the 09:15 run stops buying it, and it can
    be edited and published again later. Trades already open for it keep their stop-loss."""
    rec = Recommendation.query.get_or_404(rec_id)

    if rec.status != RecommendationStatus.PUBLISHED:
        flash('Only a published recommendation can be unpublished.', 'warning')
        return redirect(url_for('admin.recommendations'))

    rec.status = RecommendationStatus.DRAFT
    log = AuditLog(user_id=current_user.id, action='RECOMMENDATION_UNPUBLISHED',
                   entity_type='Recommendation', entity_id=rec.id,
                   ip_address=request.remote_addr)
    db.session.add(log)
    db.session.commit()
    flash(f'{rec.symbol} is back in draft. It will not be bought until you publish it again. '
          f'Open trades are not affected.', 'info')
    return redirect(url_for('admin.recommendations'))


@admin_bp.route('/recommendations/<int:rec_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_recommendation(rec_id):
    rec = Recommendation.query.get_or_404(rec_id)

    if rec.status != RecommendationStatus.DRAFT:
        flash('Only draft recommendations can be deleted. Cancel a published one instead.', 'danger')
        return redirect(url_for('admin.recommendations'))

    db.session.delete(rec)
    db.session.commit()
    flash('Recommendation deleted.', 'info')
    return redirect(url_for('admin.recommendations'))


@admin_bp.route('/users')
@login_required
@admin_required
def users():
    users = User.query.order_by(User.created_at.desc()).all()
    return render_template('admin/users.html', users=users)


@admin_bp.route('/users/<int:user_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('You cannot deactivate your own account.', 'danger')
        return redirect(url_for('admin.users'))
    user.is_active = not user.is_active
    log = AuditLog(user_id=current_user.id,
                   action='USER_ACTIVATED' if user.is_active else 'USER_DEACTIVATED',
                   entity_type='User', entity_id=user.id,
                   ip_address=request.remote_addr)
    db.session.add(log)
    db.session.commit()
    status = 'activated' if user.is_active else 'deactivated'
    flash(f'User {user.email} {status}.', 'info')
    return redirect(url_for('admin.users'))


@admin_bp.route('/users/<int:user_id>/allocation', methods=['POST'])
@login_required
@admin_required
def update_allocation(user_id):
    """Set a user's capital and the % of it one recommendation may use. Both blank = 1 share per trade."""
    user = User.query.get_or_404(user_id)
    capital_raw = request.form.get('trading_capital', '').strip()
    pct_raw = request.form.get('max_trade_pct', '').strip()

    if not capital_raw and not pct_raw:
        capital = pct = None
    else:
        try:
            capital, pct = Decimal(capital_raw), Decimal(pct_raw)
            valid = (capital.is_finite() and pct.is_finite()
                     and 1 <= capital < 10 ** 12 and Decimal('0.01') <= pct <= 100)
        except InvalidOperation:
            valid = False
        if not valid:
            flash('Enter capital of at least ₹1 and a % per trade from 0.01 to 100, '
                  'or leave both blank for 1 share per trade.', 'danger')
            return redirect(url_for('admin.users'))

    user.trading_capital = capital
    user.max_trade_pct = pct
    db.session.add(AuditLog(user_id=current_user.id, action='USER_ALLOCATION_UPDATED',
                            entity_type='User', entity_id=user.id,
                            details={'trading_capital': str(capital) if capital is not None else None,
                                     'max_trade_pct': str(pct) if pct is not None else None},
                            ip_address=request.remote_addr))
    db.session.commit()
    if capital is None:
        flash(f'{user.username} will buy 1 share per recommendation.', 'success')
    else:
        flash(f'{user.username} can spend up to ₹{user.max_trade_amount:,.2f} per recommendation.', 'success')
    return redirect(url_for('admin.users'))


@admin_bp.route('/orders')
@login_required
@admin_required
def orders():
    orders = Order.query.order_by(Order.created_at.desc()).limit(100).all()
    return render_template('admin/orders.html', orders=orders)


@admin_bp.route('/audit-logs')
@login_required
@admin_required
def audit_logs():
    logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(200).all()
    return render_template('admin/audit_logs.html', logs=logs)
