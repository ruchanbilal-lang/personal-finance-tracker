"""Portfolio & Non-Cash Assets blueprint (/assets): Gold, FX, Stocks, Funds, Crypto."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from models import Account, Asset, db, to_money, to_quantity
from routes._helpers import parse_money

assets_bp = Blueprint('assets', __name__)

ASSET_TYPES = [
    ('gold', 'Altın / Kıymetli Maden'),
    ('fx', 'Döviz (USD / EUR / GBP)'),
    ('stock', 'Hisse Senedi (BIST / Yabancı)'),
    ('fund', 'Yatırım Fonu / BES'),
    ('crypto', 'Kripto Varlık'),
    ('other', 'Diğer Yatırım'),
]
VALID_ASSET_TYPES = {k for k, _ in ASSET_TYPES}
_MAX_QTY = Decimal('999999999999.9999')


def parse_quantity(value):
    """Parse a positive finite quantity into exact 4-decimal Decimal."""
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).replace(',', '.').strip()
    if not raw:
        return None
    try:
        dec = Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or dec <= 0 or dec > _MAX_QTY:
        return None
    return to_quantity(dec)


def compute_portfolio_summary(uid: int) -> dict:
    """Compute portfolio totals, P/L, and combined net wealth for a user."""
    assets = Asset.query.filter_by(user_id=uid).order_by(Asset.id.asc()).all()
    total_value = sum((a.current_value for a in assets), Decimal('0.00'))
    total_cost = sum((a.total_cost for a in assets), Decimal('0.00'))
    profit_loss = total_value - total_cost
    profit_loss_pct = float((profit_loss / total_cost) * 100) if total_cost > 0 else None

    accounts_net = sum(
        (to_money(a.current_balance) for a in Account.query.filter_by(user_id=uid).all()),
        Decimal('0.00'),
    )
    by_type = {}
    for a in assets:
        entry = by_type.setdefault(a.asset_type, {'type': a.asset_type, 'count': 0, 'value': Decimal('0.00')})
        entry['count'] += 1
        entry['value'] += a.current_value
    type_breakdown = []
    for entry in sorted(by_type.values(), key=lambda x: x['value'], reverse=True):
        entry['share'] = float((entry['value'] / total_value) * 100) if total_value > 0 else 0.0
        type_breakdown.append(entry)

    return {
        'assets': assets,
        'count': len(assets),
        'total_value': total_value,
        'total_cost': total_cost,
        'profit_loss': profit_loss,
        'profit_loss_pct': profit_loss_pct,
        'accounts_net': accounts_net,
        'combined_net_worth': accounts_net + total_value,
        'type_breakdown': type_breakdown,
    }


@assets_bp.route('/')
def list_assets():
    uid = session['user_id']
    summary = compute_portfolio_summary(uid)
    return render_template('assets.html', summary=summary, asset_types=ASSET_TYPES)


@assets_bp.route('/add', methods=['GET', 'POST'])
def add_asset():
    if request.method == 'POST':
        uid = session['user_id']
        name = (request.form.get('name') or '').strip()
        asset_type = (request.form.get('asset_type') or 'gold').strip().lower()
        symbol = (request.form.get('symbol') or '').strip().upper()[:20] or None
        qty = parse_quantity(request.form.get('quantity'))
        unit_cost = parse_money(request.form.get('unit_cost'), allow_zero=True)
        current_price = parse_money(request.form.get('current_price'), allow_zero=True)
        storage_type = (request.form.get('storage_type') or 'bank').strip().lower()
        if storage_type not in ('bank', 'physical'):
            storage_type = 'bank'
        notes = (request.form.get('notes') or '').strip()[:240] or None

        if asset_type not in VALID_ASSET_TYPES:
            asset_type = 'other'
        if not name:
            flash('Varlık adı zorunludur.', 'error')
            return render_template('add_asset.html', asset_types=ASSET_TYPES), 400
        if qty is None:
            flash('Miktar/adet sıfırdan büyük geçerli bir sayı olmalıdır.', 'error')
            return render_template('add_asset.html', asset_types=ASSET_TYPES), 400
        if unit_cost is None or current_price is None:
            flash('Maliyet ve güncel birim fiyat geçerli TL tutarı olmalıdır.', 'error')
            return render_template('add_asset.html', asset_types=ASSET_TYPES), 400

        asset = Asset(
            user_id=uid,
            name=name[:120],
            asset_type=asset_type,
            symbol=symbol,
            quantity=qty,
            unit_cost=unit_cost,
            current_price=current_price,
            storage_type=storage_type,
            notes=notes,
        )
        db.session.add(asset)
        db.session.commit()
        flash(f'"{asset.name}" portföyünüze eklendi.', 'success')
        return redirect(url_for('assets.list_assets'))
    return render_template('add_asset.html', asset_types=ASSET_TYPES)


@assets_bp.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit_asset(id):
    uid = session['user_id']
    asset = Asset.query.filter_by(id=id, user_id=uid).first()
    if asset is None:
        flash('Varlık bulunamadı.', 'error')
        return redirect(url_for('assets.list_assets'))

    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        asset_type = (request.form.get('asset_type') or asset.asset_type).strip().lower()
        symbol = (request.form.get('symbol') or '').strip().upper()[:20] or None
        qty = parse_quantity(request.form.get('quantity'))
        unit_cost = parse_money(request.form.get('unit_cost'), allow_zero=True)
        current_price = parse_money(request.form.get('current_price'), allow_zero=True)
        storage_type = (request.form.get('storage_type') or 'bank').strip().lower()
        if storage_type not in ('bank', 'physical'):
            storage_type = 'bank'
        notes = (request.form.get('notes') or '').strip()[:240] or None

        if asset_type not in VALID_ASSET_TYPES:
            asset_type = 'other'
        if not name or qty is None or unit_cost is None or current_price is None:
            flash('Geçerli ad, miktar, maliyet ve güncel fiyat girin.', 'error')
            return render_template('edit_asset.html', asset=asset, asset_types=ASSET_TYPES), 400

        asset.name = name[:120]
        asset.asset_type = asset_type
        asset.symbol = symbol
        asset.quantity = qty
        asset.unit_cost = unit_cost
        asset.current_price = current_price
        storage_type = (request.form.get('storage_type') or asset.storage_type or 'bank').strip().lower()
        if storage_type in ('bank', 'physical'):
            asset.storage_type = storage_type
        asset.notes = notes
        asset.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.commit()
        flash(f'"{asset.name}" güncellendi.', 'success')
        return redirect(url_for('assets.list_assets'))

    return render_template('edit_asset.html', asset=asset, asset_types=ASSET_TYPES)


@assets_bp.route('/price/<int:id>', methods=['POST'])
def update_price(id):
    """Inline 1-click current unit price update (e.g. today's USD or Gram Gold rate)."""
    uid = session['user_id']
    asset = Asset.query.filter_by(id=id, user_id=uid).first()
    if asset is None:
        flash('Varlık bulunamadı.', 'error')
        return redirect(url_for('assets.list_assets'))
    price = parse_money(request.form.get('current_price'), allow_zero=True)
    if price is None:
        flash('Geçersiz birim fiyat.', 'error')
        return redirect(url_for('assets.list_assets'))
    asset.current_price = price
    asset.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.session.commit()
    flash(f'"{asset.name}" güncel birim fiyatı güncellendi.', 'success')
    return redirect(url_for('assets.list_assets'))


@assets_bp.route('/sync-rates', methods=['POST'])
def sync_rates():
    """Fetch live TCMB FX & Spot Gold rates and update matching assets in one click."""
    from services.market_rates import fetch_live_rates, resolve_asset_rate

    uid = session['user_id']
    assets = Asset.query.filter_by(user_id=uid).all()
    if not assets:
        flash('Güncellenecek portföy varlığı bulunamadı.', 'warning')
        return redirect(url_for('assets.list_assets'))

    force = request.form.get('force') == '1'
    res = fetch_live_rates(force_refresh=force)
    if not res.get('ok'):
        flash(res.get('error') or 'Güncel kurlar alınamadı.', 'error')
        return redirect(url_for('assets.list_assets'))

    rates = res['rates']
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    updated_names = []
    for asset in assets:
        live_price = resolve_asset_rate(asset, rates)
        if live_price is not None and live_price > 0:
            asset.current_price = live_price
            asset.updated_at = now_naive
            updated_names.append(asset.name)

    if not updated_names:
        flash(
            f"Kurlar alındı ({res['source']}), ancak eşleşen döviz/altın varlığı bulunamadı. "
            "Sembol olarak USD, EUR, GBP, GAU veya CEYREK yazabilirsiniz.",
            'warning',
        )
        return redirect(url_for('assets.list_assets'))

    db.session.commit()
    preview_names = ', '.join(updated_names[:4]) + ('…' if len(updated_names) > 4 else '')
    flash(f"{len(updated_names)} varlık güncellendi ({preview_names}) — Kaynak: {res['source']}.", 'success')
    return redirect(url_for('assets.list_assets'))


@assets_bp.route('/delete/<int:id>', methods=['POST'])
def delete_asset(id):
    uid = session['user_id']
    asset = Asset.query.filter_by(id=id, user_id=uid).first()
    if asset is None:
        flash('Varlık bulunamadı.', 'error')
        return redirect(url_for('assets.list_assets'))
    name = asset.name
    db.session.delete(asset)
    db.session.commit()
    flash(f'"{name}" portföyden silindi.', 'success')
    return redirect(url_for('assets.list_assets'))
