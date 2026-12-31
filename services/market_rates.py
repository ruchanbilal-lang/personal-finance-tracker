"""Live FX & Gold market rates fetcher (TCMB official XML + spot XAU/USD).

Features:
- Official TCMB daily FX rates (USD, EUR, GBP, CHF, CAD, AUD, JPY, SAR, etc.)
- Spot Gold (XAU/USD) converted to Turkish Gram Altın (GAU), Çeyrek, Yarım, Tam
- 15-minute in-memory TTL cache to stay fast and polite to upstream endpoints
- Strict Decimal math + graceful offline fallback (never crashes callers)
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import time
import xml.etree.ElementTree as ET
from typing import Dict, Optional

import requests

from models import to_money

TCMB_TODAY_URL = 'https://www.tcmb.gov.tr/kurlar/today.xml'
GOLD_SPOT_URL = 'https://api.gold-api.com/price/XAU'
TROY_OZ_TO_GRAM = Decimal('31.1034768')
_CACHE_TTL_SECONDS = 900  # 15 minutes

_CACHE: Dict[str, object] = {
    'ts': 0.0,
    'payload': None,
}

_TR_FOLD = str.maketrans({
    'ı': 'i', 'İ': 'i', 'I': 'i', 'ş': 's', 'Ş': 's', 'ğ': 'g', 'Ğ': 'g',
    'ü': 'u', 'Ü': 'u', 'ö': 'o', 'Ö': 'o', 'ç': 'c', 'Ç': 'c',
})


def _fold(text: Optional[str]) -> str:
    return (text or '').translate(_TR_FOLD).lower().strip()


def _parse_dec(raw: Optional[str]) -> Optional[Decimal]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if '.' in s and ',' in s:
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        s = s.replace(',', '.')
    try:
        val = Decimal(s)
    except InvalidOperation:
        return None
    if not val.is_finite() or val <= 0:
        return None
    return val


def parse_tcmb_xml(xml_text: str) -> Dict[str, Decimal]:
    """Parse TCMB today.xml into {currency_code: Decimal TRY per 1 unit}."""
    rates: Dict[str, Decimal] = {}
    if not xml_text or not xml_text.strip():
        return rates
    root = ET.fromstring(xml_text)
    for cur in root.findall('Currency'):
        code = (cur.attrib.get('CurrencyCode') or cur.attrib.get('Kod') or '').strip().upper()
        if not code:
            continue
        unit_el = cur.find('Unit')
        unit = _parse_dec(unit_el.text if unit_el is not None else '1') or Decimal('1')
        raw_val = None
        for tag in ('ForexSelling', 'BanknoteSelling', 'ForexBuying', 'BanknoteBuying'):
            el = cur.find(tag)
            if el is not None and (el.text or '').strip():
                raw_val = _parse_dec(el.text)
                if raw_val is not None:
                    break
        if raw_val is not None:
            per_one = raw_val / unit
            rates[code] = to_money(per_one)
    return rates


def compute_gold_rates_try(xau_usd: Decimal, usd_try: Decimal) -> Dict[str, Decimal]:
    """Derive 24K Gram Altın and Turkish minted gold coins in TRY from XAU/USD & USD/TRY."""
    if xau_usd <= 0 or usd_try <= 0:
        return {}
    gram_24k = (xau_usd * usd_try) / TROY_OZ_TO_GRAM
    return {
        'GAU': to_money(gram_24k),
        'XAU': to_money(gram_24k),
        'BILEZIK22': to_money(gram_24k * Decimal('0.9160')),
        'CEYREK': to_money(gram_24k * Decimal('1.6065')),
        'YARIM': to_money(gram_24k * Decimal('3.2130')),
        'TAM': to_money(gram_24k * Decimal('6.4260')),
        'ATA': to_money(gram_24k * Decimal('6.6080')),
        'CUMHURIYET': to_money(gram_24k * Decimal('6.6080')),
        'RESAT': to_money(gram_24k * Decimal('6.6080')),
    }


def fetch_live_rates(force_refresh: bool = False, timeout: float = 6.0) -> dict:
    """Return cached or freshly fetched TCMB FX + Gold TRY prices."""
    now_ts = time.time()
    if (not force_refresh
            and _CACHE['payload'] is not None
            and (now_ts - float(_CACHE['ts'])) < _CACHE_TTL_SECONDS):
        return _CACHE['payload']

    headers = {'User-Agent': 'PersonalFinanceTracker/1.0'}
    rates: Dict[str, Decimal] = {}
    sources = []
    errors = []

    try:
        resp = requests.get(TCMB_TODAY_URL, timeout=timeout, headers=headers)
        resp.raise_for_status()
        resp.encoding = resp.encoding or 'utf-8'
        fx = parse_tcmb_xml(resp.text)
        if fx:
            rates.update(fx)
            sources.append('TCMB')
    except Exception as exc:
        errors.append(f'TCMB erişilemedi ({exc.__class__.__name__})')

    if 'USD' in rates:
        try:
            g_resp = requests.get(GOLD_SPOT_URL, timeout=timeout, headers=headers)
            g_resp.raise_for_status()
            g_json = g_resp.json() or {}
            xau_usd = _parse_dec(g_json.get('price'))
            if xau_usd is not None:
                rates.update(compute_gold_rates_try(xau_usd, rates['USD']))
                sources.append('Spot Altın')
        except Exception:
            # Gold spot is optional — keep TCMB FX rates working cleanly.
            pass

    fetched_at = datetime.now(timezone.utc).replace(tzinfo=None).strftime('%Y-%m-%d %H:%M UTC')
    if not rates:
        return {
            'ok': False,
            'rates': {},
            'source': '',
            'fetched_at': fetched_at,
            'error': 'Güncel kurlar alınamadı; internet bağlantısını kontrol edip tekrar deneyin.'
                     + (f' ({errors[0]})' if errors else ''),
        }

    payload = {
        'ok': True,
        'rates': rates,
        'source': ' + '.join(sources),
        'fetched_at': fetched_at,
        'error': None,
    }
    _CACHE['ts'] = now_ts
    _CACHE['payload'] = payload
    return payload


def clear_rates_cache():
    """Reset the in-memory rates cache (useful for tests)."""
    _CACHE['ts'] = 0.0
    _CACHE['payload'] = None


_SYMBOL_ALIASES = {
    'GAU': 'GAU',
    'XAU': 'GAU',
    'GRAM': 'GAU',
    'GR': 'GAU',
    'ALTIN': 'GAU',
    'CEYREK': 'CEYREK',
    'ÇEYREK': 'CEYREK',
    'YARIM': 'YARIM',
    'TAM': 'TAM',
    'ATA': 'ATA',
    'CUMHURIYET': 'CUMHURIYET',
    'RESAT': 'RESAT',
    'BILEZIK': 'BILEZIK22',
    'BILEZIK22': 'BILEZIK22',
    '22AYAR': 'BILEZIK22',
    'DOLAR': 'USD',
    'EURO': 'EUR',
    'STERLIN': 'GBP',
}


def resolve_asset_rate(asset, rates: Dict[str, Decimal]) -> Optional[Decimal]:
    """Match an Asset's symbol or Turkish name to a live TRY unit price."""
    if not rates:
        return None
    sym = _fold(getattr(asset, 'symbol', None)).upper()
    if sym:
        canonical = _SYMBOL_ALIASES.get(sym, sym)
        if canonical in rates:
            return rates[canonical]

    name = _fold(getattr(asset, 'name', None))
    if not name:
        return None
    if 'bilezik' in name or '22 ayar' in name or '22a' in name:
        return rates.get('BILEZIK22')
    if 'ceyrek' in name:
        return rates.get('CEYREK')
    if 'yarim' in name:
        return rates.get('YARIM')
    if 'resat' in name:
        return rates.get('RESAT')
    if 'ata altin' in name or 'ata lira' in name:
        return rates.get('ATA')
    if 'tam altin' in name or 'cumhuriyet' in name:
        return rates.get('TAM')
    if 'gram altin' in name or (getattr(asset, 'asset_type', '') == 'gold' and 'altin' in name):
        return rates.get('GAU')
    if 'dolar' in name or 'usd' in name:
        return rates.get('USD')
    if 'euro' in name or 'avro' in name or 'eur' in name:
        return rates.get('EUR')
    if 'sterlin' in name or 'gbp' in name or 'pound' in name:
        return rates.get('GBP')
    if 'isvicre' in name or 'frank' in name or 'chf' in name:
        return rates.get('CHF')
    return None
