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
                symbol=request.form['symbol'].upper().strip(),
                exchange=request.form.get('exchange', 'NSE').upper(),
                entry_price=float(request.form['entry_price']),
                target_price=float(request.form['target_price']),
                stop_loss=float(request.form['stop_loss']),
                trailing_stop_pct=float(request.form.get('trailing_stop_pct', 5)),
                quantity_suggested=int(request.form.get('quantity', 1)),
                risk_category=RiskCategory(request.form.get('risk_category', 'medium')),
                reasoning=request.form.get('reasoning', ''),
                expiry_date=datetime.strptime(request.form['expiry_date'], '%Y-%m-%d'),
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

        except Exception as e:
            flash(f'Error creating recommendation: {str(e)}', 'danger')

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
        rec.symbol = request.form['symbol'].upper().strip()
        rec.entry_price = float(request.form['entry_price'])
        rec.target_price = float(request.form['target_price'])
        rec.stop_loss = float(request.form['stop_loss'])
        rec.trailing_stop_pct = float(request.form.get('trailing_stop_pct', 5))
        rec.quantity_suggested = int(request.form.get('quantity', 1))
        rec.risk_category = RiskCategory(request.form.get('risk_category', 'medium'))
        rec.reasoning = request.form.get('reasoning', '')
        rec.expiry_date = datetime.strptime(request.form['expiry_date'], '%Y-%m-%d')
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


@admin_bp.route('/recommendations/<int:rec_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_recommendation(rec_id):
    rec = Recommendation.query.get_or_404(rec_id)

    if rec.status == RecommendationStatus.PUBLISHED:
        flash('Cannot delete a published recommendation. Cancel it first.', 'danger')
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
    user.is_active = not user.is_active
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
