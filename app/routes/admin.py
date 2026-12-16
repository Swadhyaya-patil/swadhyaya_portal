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
from datetime import datetime

admin_bp = Blueprint('admin', __name__)


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin():
            flash('Admin access required.', 'danger')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated_function


def _parse_recommendation_form(form):
    """Parse and validate the recommendation form. Raises ValueError with a readable message."""
    symbol = form.get('symbol', '').upper().strip()
    if not symbol:
        raise ValueError('Symbol is required.')
    try:
        entry = float(form['entry_price'])
        target = float(form['target_price'])
        stop_loss = float(form['stop_loss'])
        tsl_pct = float(form.get('trailing_stop_pct') or 5)
        quantity = int(form.get('quantity') or 1)
    except (KeyError, ValueError):
        raise ValueError('Prices, trailing stop % and quantity must be numbers.')
    try:
        expiry = datetime.strptime(form.get('expiry_date', ''), '%Y-%m-%d')
    except ValueError:
        raise ValueError('Expiry date must be a valid date (YYYY-MM-DD).')
    try:
        risk = RiskCategory(form.get('risk_category', 'medium'))
    except ValueError:
        raise ValueError('Invalid risk category.')

    if min(entry, target, stop_loss) <= 0:
        raise ValueError('Prices must be greater than zero.')
    if not stop_loss < entry < target:
        raise ValueError('Stop-loss must be below the entry price, and the target above it.')
    if not 0 < tsl_pct < 100:
        raise ValueError('Trailing stop % must be between 0 and 100.')
    if quantity < 1:
        raise ValueError('Quantity must be at least 1.')

    return dict(symbol=symbol, entry_price=entry, target_price=target, stop_loss=stop_loss,
                trailing_stop_pct=tsl_pct, quantity_suggested=quantity, risk_category=risk,
                reasoning=form.get('reasoning', ''), expiry_date=expiry)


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
                **_parse_recommendation_form(request.form),
                exchange=request.form.get('exchange', 'NSE').upper(),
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
            fields = _parse_recommendation_form(request.form)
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
