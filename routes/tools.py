"""Interactive Financial Calculators blueprint (/tools)."""
from flask import Blueprint, render_template

tools_bp = Blueprint('tools', __name__)


@tools_bp.route('/')
def index():
    return render_template('tools.html')
