"""Interactive Financial Calculators blueprint (/tools)."""
from datetime import date
from flask import Blueprint, render_template, session
from sqlalchemy import func
from models import Transaction, db, to_money

tools_bp = Blueprint('tools', __name__)


@tools_bp.route('/')
def index():
    uid = session['user_id']
    today = date.today()
    month_start = today.replace(day=1)
    month_income = to_money(db.session.query(func.sum(Transaction.amount)).filter(
        Transaction.user_id == uid,
        Transaction.type == 'income',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start,
        Transaction.date <= today,
    ).scalar() or 0)
    prefilled_income = float(month_income) if month_income > 0 else 45000.0
    return render_template(
        'tools.html',
        prefilled_income=prefilled_income,
        income_from_data=(month_income > 0),
    )
