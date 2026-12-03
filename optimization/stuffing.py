"""Per-container stuffing targets for a bounded planning preview."""
from decimal import Decimal
import re

SHAPE_LOSS = Decimal('3')
FIELDS = {
    'minimum_volume_percent': ('95', 'Minimum volume efficiency', True),
    'minimum_weight_percent': ('95', 'Minimum weight efficiency', True),
    'volume_buffer_percent': ('0', 'Additional volume buffer', False),
}


def settings(data):
    values = {}
    for key, (default, label, allow_hundred) in FIELDS.items():
        raw = data.get(key, default).strip()
        if not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,2})?', raw):
            raise ValueError(f'{label} must be a percentage with up to two decimal places.')
        value = Decimal(raw)
        if value > 100 or (value == 100 and not allow_hundred):
            ceiling = '100%' if allow_hundred else 'less than 100%'
            raise ValueError(f'{label} must be between 0% and {ceiling}.')
        values[key] = value
    return values


def adjusted_volume_mm3(container, config):
    size = container['inside_mm']
    nominal = Decimal(size['length'] * size['width'] * size['height'])
    return nominal * (1 - SHAPE_LOSS/100) * (1 - config['volume_buffer_percent']/100)


def assess(load, config):
    effective = adjusted_volume_mm3(load['container'], config) / 10**9
    payload = Decimal(str(load['container']['max_payload_kg']))
    volume = Decimal(str(load['totals']['placed_volume_m3']))
    weight = Decimal(str(load['totals']['placed_weight_kg']))
    volume_pct, weight_pct = volume/effective*100, weight/payload*100
    reasons = []
    if volume > effective:
        reasons.append('above_adjusted_volume_capacity')
    if volume_pct < config['minimum_volume_percent']:
        reasons.append('below_volume_minimum')
    if weight_pct < config['minimum_weight_percent']:
        reasons.append('below_weight_minimum')
    if weight > payload:
        reasons.append('above_payload_capacity')
    return {
        'status': 'pending' if reasons else 'qualifies', 'reasons': reasons,
        'effective_volume_m3': float(effective),
        'volume_used_percent': float(volume_pct),
        'weight_used_percent': float(weight_pct),
    }


def qualifying_loads(plan, config):
    return [load for load in plan['loads'] if assess(load, config)['status'] == 'qualifies']
