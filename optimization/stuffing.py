"""Per-container stuffing targets for a bounded planning preview."""
from decimal import Decimal
import re

SHAPE_LOSS = Decimal('3')
DEFAULTS = {
    'minimum_volume_percent': '95', 'minimum_weight_percent': '95',
    'volume_buffer_mode': 'percent', 'volume_buffer_percent': '0', 'max_volume_m3': '',
    'weight_buffer_mode': 'percent', 'weight_buffer_percent': '0', 'max_weight_kg': '',
}


def _percent(raw, label, *, allow_hundred):
    if not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,2})?', raw):
        raise ValueError(f'{label} must be a percentage with up to two decimal places.')
    value = Decimal(raw)
    if value > 100 or (value == 100 and not allow_hundred):
        interval = 'from 0% to 100%' if allow_hundred else 'at least 0% and less than 100%'
        raise ValueError(f'{label} must be {interval}.')
    return value


def settings(data):
    raw = {key: data.get(key, default).strip() for key,default in DEFAULTS.items()}
    config = {}
    for dimension, maximum, unit in (('volume', 'max_volume_m3', 'm³'), ('weight', 'max_weight_kg', 'kg')):
        minimum = f'minimum_{dimension}_percent'
        mode_key, percent = f'{dimension}_buffer_mode', f'{dimension}_buffer_percent'
        config[minimum] = _percent(raw[minimum], f'Minimum {dimension} efficiency', allow_hundred=True)
        mode = raw[mode_key]
        if mode not in ('percent', 'absolute'):
            raise ValueError(f'Choose a {dimension} reserve percentage or an absolute maximum.')
        config[mode_key] = mode
        if mode == 'percent':
            config[percent] = _percent(raw[percent], f'{dimension.capitalize()} reserve', allow_hundred=False)
            config[maximum] = None
        else:
            value = raw[maximum]
            if not re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,3})?', value) or Decimal(value) <= 0:
                raise ValueError(f'Maximum {dimension} must be a positive number in {unit}, with up to three decimal places.')
            config[maximum] = Decimal(value)
            config[percent] = None
    return config


def adjusted_volume_mm3(container, config):
    size = container['inside_mm']
    nominal = Decimal(size['length'] * size['width'] * size['height'])
    physical = nominal * (1 - SHAPE_LOSS/100)
    if config['volume_buffer_mode'] == 'absolute':
        return min(physical, config['max_volume_m3'] * 10**9)
    return physical * (1 - config['volume_buffer_percent']/100)


def adjusted_payload_kg(container, config):
    payload = Decimal(str(container['max_payload_kg']))
    if config['weight_buffer_mode'] == 'absolute':
        return min(payload, config['max_weight_kg'])
    return payload * (1 - config['weight_buffer_percent']/100)


def assess(load, config):
    effective = adjusted_volume_mm3(load['container'], config) / 10**9
    payload = adjusted_payload_kg(load['container'], config)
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
        reasons.append('above_adjusted_payload_capacity')
    return {
        'status': 'pending' if reasons else 'qualifies', 'reasons': reasons,
        'effective_volume_m3': float(effective), 'effective_payload_kg': float(payload),
        'volume_used_percent': float(volume_pct),
        'weight_used_percent': float(weight_pct),
    }


def qualifying_loads(plan, config):
    return [load for load in plan['loads'] if assess(load, config)['status'] == 'qualifies']
