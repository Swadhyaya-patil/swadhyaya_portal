"""Landing page route"""
from flask import Blueprint, render_template
landing_bp = Blueprint('landing', __name__)

@landing_bp.route('/')
def index():
    return render_template('landing/index.html')

@landing_bp.route('/about')
def about():
    return render_template('landing/index.html')
