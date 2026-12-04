"""Stateless sequential multi-container planning and authoritative exports."""
import csv
import io
import json
import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP
from datetime import date
from collections import defaultdict

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from .loading_order import loading_order
from .packing import CONTAINERS, CSV_HEADERS, OPTIONAL_CSV_HEADERS, CsvValidationError, parse_csv
from .pricing import RATE_FIELDS, quote_fields, estimate
from .stuffing import DEFAULTS as STUFFING_DEFAULTS, SHAPE_LOSS, assess, qualifying_loads, settings as stuffing_settings
from . import mvp_views as single

INPUT_FIELDS = ('cargo_csv', 'container_id', 'max_containers', 'custom_profile_json',
                'allowances_json', 'packing_watch', 'measured_equipment_json', *STUFFING_DEFAULTS, *single.SHIPMENT_FIELDS, *RATE_FIELDS)
MIX_FIELDS = tuple(f'mix_{n}' for n in range(1, 6))
MEASURED_LABELS = {
    'name':'Equipment name', 'length':'Inside length (mm)', 'width':'Inside width (mm)',
    'height':'Inside height (mm)', 'door_width':'Door width (mm)', 'door_height':'Door height (mm)',
    'payload':'Net cargo payload (kg)', 'reference':'Measurement or equipment reference',
}
MEASURED_FIELDS = tuple(f'box_{n}_{key}' for n in range(1,4) for key in MEASURED_LABELS)
COST_CODES = (*CONTAINERS, 'measured_1', 'measured_2', 'measured_3')
COST_FIELDS = tuple(f'cost_{leg}_{code}' for leg in ('road','sea') for code in COST_CODES)
COST_SETTINGS = ('mix_currency', 'mix_cost_scope', 'mix_cost_reference')
LANE_FIELDS = ('lane_pricing','sea_departure','sea_arrival','road_pickup','road_delivery',
               'sea_display_currency','road_local_per_usd','sea_display_per_usd','lane_fx_date',
               'lane_transfer_direction','lane_transfer_confirmed','lane_example',
               'road_quote_rate_currency','road_quote_currency_confirm','fx_mode','ecb_snapshot')
SNAPSHOT_FIELDS = (*INPUT_FIELDS, *MIX_FIELDS, *MEASURED_FIELDS, *COST_FIELDS, *COST_SETTINGS, *LANE_FIELDS, 'mix_goal')


PLANNING_STOP_TEXT = {
    'equipment_mix_exhausted': 'The tested mix left cargo unassigned. Check the remaining cargo or try another mix.',
    'all_eligible_cargo_placed': 'All eligible cargo was placed.',
    'candidate_budget_exhausted': 'The search limit was reached; more cargo might fit.',
    'container_limit_reached': 'The selected container limit was reached; review the remaining items.',
    'no_progress': 'The planner found no additional placement in this container type.',
    'no_retryable_cargo': 'The remaining cargo needs review or does not fit this equipment.',
    'no_eligible_cargo_fit': 'No eligible cargo was placed; see the remaining-item reasons.',
}

MULTI_CSV_PLANNING_FIELDS = (
    'planning_stop_reason', 'planning_selected_method', 'watcher_status',
    'watcher_baseline_placed', 'watcher_baseline_containers',
    'watcher_trial_placed', 'watcher_trial_containers', 'watcher_selected_containers',
)


def _equipment_catalog(data):
    from .allowances import _equipment
    catalog = {code:(code,None) for code in CONTAINERS}
    raw = data.get('measured_equipment_json','').strip()
    forms = any(data.get(field,'').strip() for field in MEASURED_FIELDS)
    if raw and forms:
        raise ValueError('Provide measured equipment from only one source.')
    if forms:
        profiles = {}
        for n in range(1,4):
            values = {key:data.get(f'box_{n}_{key}','').strip() for key in MEASURED_LABELS}
            if not any(values.values()):
                continue
            if not all(values.values()):
                raise ValueError(f'Measured equipment {n}: fill every measurement, payload and source field, or leave this profile blank.')
            try:
                dimensions = {key:int(values[key]) for key in ('length','width','height','door_width','door_height')}
                payload = float(values['payload'])
            except (ValueError, OverflowError):
                raise ValueError(f'Measured equipment {n}: use whole millimetres and a valid cargo payload in kilograms.') from None
            profiles[n] = {'name':values['name'],'inside_mm':{k:dimensions[k] for k in ('length','width','height')},
                             'door_mm':{k:dimensions[f'door_{k}'] for k in ('width','height')},
                             'max_payload_kg':payload,'dimensions_source':{'kind':'user_measurement','reference':values['reference']}}
    elif raw:
        if len(raw)>8192:
            raise ValueError('Measured equipment list is too large.')
        try:
            profiles = json.loads(raw)
        except (ValueError, RecursionError):
            raise ValueError('Measured equipment must be a JSON list of complete profiles.') from None
        if not isinstance(profiles,list) or len(profiles)>3:
            raise ValueError('Enter at most three measured dry-box profiles.')
        profiles = dict(enumerate(profiles,1))
    else:
        profiles = {}
    for index, profile in profiles.items():
        _equipment('custom_dry',profile)
        catalog[f'measured_{index}'] = ('custom_dry',profile)
    return catalog


class LaneInputError(ValueError):
    def __init__(self,message,field):
        super().__init__(message)
        self.field=field


def _trip_costs(data,catalog):
    scope = data.get('mix_cost_scope','').strip() or 'road'
    if scope not in ('road','sea','both'):
        raise ValueError('Select road, sea, or both for the planning cost comparison.')
    currency = data.get('mix_currency','').strip().upper()
    if scope!='sea' and currency and not re.fullmatch(r'[A-Z]{3}',currency):
        raise LaneInputError('Enter the three-letter billing currency from the road quote, such as TRY, EUR, USD or INR.','mix_currency')
    reference = data.get('mix_cost_reference','').strip()
    if len(reference)>160:
        raise ValueError('Planning rate reference must be at most 160 characters.')
    selected_legs = ('road','sea') if scope == 'both' else (scope,)
    rates = {}
    for leg in selected_legs:
        for code in COST_CODES:
            raw = data.get(f'cost_{leg}_{code}','').strip()
            if not raw:
                continue
            if code not in catalog:
                raise ValueError('Add the matching measured equipment profile before entering its trip cost.')
            if not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,2})?',raw):
                raise LaneInputError('Enter nonnegative trip costs with at most two decimal places.',f'cost_{leg}_{code}')
            rates[leg,code] = int(Decimal(raw)*100)
    if scope in ('road','both') and any(leg=='road' for leg,_ in rates) and not currency:
        raise LaneInputError('Choose the billing currency from the road quote before using its rates.','mix_currency')
    combined = {code:sum(rates[leg,code] for leg in selected_legs)
                for code in catalog if all((leg,code) in rates for leg in selected_legs)}
    return combined,currency,scope,reference,rates


def _location_key(value):
    value = ' '.join(unicodedata.normalize('NFKC', value).casefold().split())
    locode = re.match(r'^([a-z]{2} ?[a-z0-9]{3})(?:\s*[·–—:]|$)',value)
    return locode.group(1).replace(' ','') if locode else value


def _lane_pricing(data,catalog,*,fetch_ecb=True):
    enabled = data.get('lane_pricing')=='yes'
    rates,currency,scope,reference,legs = _trip_costs(data,catalog)
    meta = {'currency':('USD' if scope=='sea' else currency),'scope':scope,'reference':reference,'rates_entered':bool(legs), 'lane_mode':enabled,
            'road_rates_entered':any(leg=='road' for leg,_ in legs)}
    if not enabled:
        # Old one-leg submissions remain valid; without locations there is no combined itinerary.
        return ({} if scope=='both' else rates),legs,meta,{}
    previous = data.get('road_quote_rate_currency','').strip().upper()
    if scope in ('road','both') and previous and previous!=currency and any(leg=='road' for leg,_ in legs):
        if data.get('road_quote_currency_confirm')!='yes':
            raise LaneInputError('The road billing currency changed. Review your existing road amounts before using them in the new currency.','road_quote_currency_confirm')
    selected = ('road','sea') if scope=='both' else (scope,)
    endpoints = {'road':('road_pickup','road_delivery'),'sea':('sea_departure','sea_arrival')}
    for leg, keys in endpoints.items():
        for key in keys:
            value = data.get(key,'').strip() if leg in selected else ''
            if len(value)>100:
                raise LaneInputError('Location names must be at most 100 characters.',key)
            meta[key] = value
    for leg,endpoint_keys in endpoints.items():
        values = [meta[k] for k in endpoint_keys]
        if leg in selected and any(a==leg for a,_ in legs) and (not all(values) or _location_key(values[0])==_location_key(values[1])):
            raise LaneInputError(f'Enter two distinct endpoints to use the {leg} rates.',
                                 next((key for key in endpoint_keys if not meta[key]),endpoint_keys[1]))
    sea_currency = data.get('sea_display_currency','').strip().upper() or 'USD'
    if 'sea' in selected and not re.fullmatch('[A-Z]{3}',sea_currency):
        raise LaneInputError('Sea display currency must be a three-letter code.','sea_display_currency')
    chosen = {'road':currency if 'road' in selected else '', 'sea':sea_currency if 'sea' in selected else ''}
    fx = {}
    for leg,key in (('road','road_local_per_usd'),('sea','sea_display_per_usd')):
        raw = data.get(key,'').strip()
        if not chosen[leg]:
            continue
        if chosen[leg]=='USD':
            fx[leg] = Decimal(1)
        elif raw:
            if not re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,8})?',raw) or not Decimal(raw)>0:
                raise LaneInputError('Enter a positive exchange rate: currency units for one USD.',key)
            fx[leg] = Decimal(raw)
    if meta['scope']=='both' and sea_currency==currency and 'sea' not in fx and 'road' in fx:
        fx['sea'] = fx['road']
    rawdate=data.get('lane_fx_date','').strip()
    if any(code!='USD' and leg in fx for leg,code in chosen.items()):
        try:
            if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',rawdate):
                raise ValueError
            date.fromisoformat(rawdate)
        except ValueError:
            raise LaneInputError('Add the date for the exchange rate you entered.','lane_fx_date') from None
    sources = {leg:{'source':'USD (no conversion)' if chosen[leg]=='USD' else 'Manual override',
                    'date':None if chosen[leg]=='USD' else rawdate,'rate':str(rate)}
               for leg,rate in fx.items()}
    wanted = {leg:chosen[leg] for leg in selected if leg not in fx and chosen[leg]
              and any(a==leg for a,_ in legs)}
    mode = data.get('fx_mode','').strip() or 'manual'
    if mode not in ('manual','ecb'):
        raise LaneInputError('Choose an exchange-rate source.','fx_mode')
    if mode=='ecb' and wanted and data.get('lane_example')!='yes':
        from .ecb_fx import snapshot_for, units_per_usd
        snapshot, signed = snapshot_for(data.get('ecb_snapshot',''),fetch_ecb,strict_replay=not fetch_ecb)
        meta['ecb_snapshot'] = signed
        meta['ecb_unavailable'] = []
        for leg,code in wanted.items():
            rate = units_per_usd(snapshot,code)
            if rate is None:
                meta['ecb_unavailable'].append(code)
                continue
            fx[leg] = rate
            sources[leg] = {'source':'ECB daily reference','date':snapshot['date'],
                            'rate':str(rate.quantize(Decimal('0.00000001')))}
    meta['fx_sources']=sources
    meta.update(currency=currency if scope=='road' else 'USD', road_currency=currency, sea_currency=sea_currency,
                fx_date=rawdate, has_locations=any(meta[key] for pair in endpoints.values() for key in pair))
    direction = data.get('lane_transfer_direction','').strip()
    confirmation = data.get('lane_transfer_confirmed','')=='yes'
    handoffs = {'road_sea':('road_delivery','sea_departure'),'sea_road':('sea_arrival','road_pickup')}
    pair = handoffs.get(direction)
    point = ''
    if pair and all(meta[key] for key in pair) and _location_key(meta[pair[0]])==_location_key(meta[pair[1]]):
        point = meta[pair[1]]
    meta.update(transfer_direction=direction,transfer_point=point,transfer_confirmed=bool(point and confirmation),
                provenance='illustrative_example' if data.get('lane_example')=='yes' else 'user_entered',
                selected_legs=selected)
    if scope=='both':
        if 'road' not in fx or not meta['transfer_confirmed']:
            rates = {}
        else:
            rates = {key:legs['sea',key]+Decimal(legs['road',key])/fx['road']
                     for key in catalog if ('road',key) in legs and ('sea',key) in legs}
    return rates,legs,meta,fx


def _lane_cost_detail(used,legs,meta,fx):
    selected=('road','sea') if meta['scope']=='both' else (meta['scope'],)
    detail={}
    for leg in selected:
        if not used or any((leg,code) not in legs for code in used):
            continue
        total = sum(legs[leg,code] for code in used)
        if not meta['lane_mode']:
            detail[leg]={'amount':_display_cost({'trip_cost_cents':total}),'currency':meta['currency']}
            continue
        native = Decimal(total)/100
        if leg=='road':
            detail[leg]={'amount':str(native.quantize(Decimal('0.01'))),'currency':meta['road_currency'],
                         'usd':str((native/fx['road']).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)) if 'road' in fx else None}
        else:
            detail[leg]={'usd':str(native.quantize(Decimal('0.01'))),'currency':meta['sea_currency'],
                         'amount':str((native*fx['sea']).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)) if 'sea' in fx else None}
    return detail


def _display_cost(metrics):
    minor = metrics.get('trip_cost_cents')
    return str((Decimal(minor)/100).quantize(Decimal('0.01'))) if minor is not None else None


def _mixed_summary(result):
    return {
        'count':len(result['loads']),
        'placed':result['totals']['placed_count'],
        'remaining':result['totals']['unplaced_count'],
        'volume':sum(l['container']['inside_mm']['length']*l['container']['inside_mm']['width']*
                     l['container']['inside_mm']['height'] for l in result['loads'])/1e9,
        'equipment':', '.join(l['container']['name'] for l in result['loads']) or 'No containers used',
        'remaining_ids':[item['item_id'] for item in result['unplaced']],
    }


def _attach_lane_pricing(plan, rates, leg_rates, meta, fx, stuffing):
    from .multi_container import mix_metrics
    planning = plan['planning']
    loads = qualifying_loads(plan, stuffing)
    metrics = planning.setdefault('efficiency',mix_metrics(plan,rates,stuffing))
    metrics['trip_cost'] = _display_cost(metrics)
    used = list(dict.fromkeys(load['equipment_key'] for load in loads))
    metrics['leg_costs'] = _lane_cost_detail([load['equipment_key'] for load in loads],leg_rates,meta,fx)
    if meta.get('lane_mode') and loads:
        metrics['partial_leg_costs'] = {'road':None, 'sea':None}
        keys = [load['equipment_key'] for load in loads]
        for leg in meta['selected_legs']:
            priced = [code for code in keys if (leg,code) in leg_rates]
            if 0 < len(priced) < len(keys):
                partial = _lane_cost_detail(priced,leg_rates,meta,fx)[leg]
                metrics.setdefault('partial_leg_costs',{})[leg] = {
                    **partial, 'priced_count': len(priced), 'total_count': len(keys),
                }
    pricing_missing = {}
    figure = lambda key, label: pricing_missing.setdefault(key,label)
    if meta.get('lane_mode') and (meta['rates_entered'] or meta['has_locations']) and used:
        by_code = {load['equipment_key']:load['container']['name'] for load in loads}
        for leg in meta['selected_legs']:
            for code in used:
                if (leg,code) not in leg_rates:
                    figure(f'cost_{leg}_{code}',f'Enter the {leg} rate for {by_code[code]}')
        if meta['scope'] in ('road','both') and not meta['road_currency']:
            figure('mix_currency','Choose the billing currency for the road quote')
        if meta['scope'] in ('road','both') and meta['road_currency'] and 'road' not in fx:
            figure('road_local_per_usd',f"Enter the {meta['road_currency']}/USD exchange rate")
            if not meta['fx_date']: figure('lane_fx_date','Enter the date for the exchange rate')
        if meta['scope'] in ('sea','both') and 'sea' not in fx:
            figure('sea_display_per_usd',f"Enter the {meta['sea_currency']}/USD display exchange rate")
            if not meta['fx_date']: figure('lane_fx_date','Enter the date for the exchange rate')
        if meta['scope']=='both' and not meta['transfer_confirmed']:
            figure('lane_transfer_direction','Choose the transfer direction, match the transfer endpoint on both legs, and confirm the handoff')
    planning['mix_pricing'] = {**meta, 'missing_fields':[{'field':k,'message':v} for k,v in pricing_missing.items()]}
    for load in loads:
        code=load['equipment_key']
        load['planning_trip_costs'] = _lane_cost_detail([code],leg_rates,meta,fx)
        load['planning_trip_amount'] = _display_cost({'trip_cost_cents':int(rates[code]+Decimal('0.5')) if code in rates else None})


def _select_mixed(data, items, limit, allowances, stuffing, *, fetch_ecb=True):
    from .allowances import _active, _equipment, _settings, _transform
    from .multi_container import mix_metrics, pack_equipment_mix, select_equipment_mix, TARGET_UTILIZATION, EFFICIENCY_TOLERANCE
    catalog = _equipment_catalog(data)
    rates,leg_rates,price_meta,fx = _lane_pricing(data,catalog,fetch_ecb=fetch_ecb)
    goal = data.get('mix_goal','').strip()
    if goal not in ('','efficiency','fewer','cost'):
        raise ValueError('Choose a valid comparison option.')
    requested = tuple(data.get(key,'').strip() for key in MIX_FIELDS if data.get(key,'').strip())
    if len(requested)>limit or any(code not in catalog for code in requested):
        raise ValueError('The alternative mix exceeds the container limit or includes unsupported equipment.')
    config = _settings(allowances)
    usable, excluded = {}, {}
    for key, profile in catalog.items():
        equipment = _equipment(*profile)
        try:
            if _active(config):
                _transform([],equipment,config)
        except ValueError:
            excluded[key] = equipment['name']
        else:
            usable[key] = profile
    if any(code in excluded for code in requested):
        names = ', '.join(dict.fromkeys(excluded[code] for code in requested if code in excluded))
        raise ValueError(f'The current clearances leave no usable envelope for: {names}. Remove that slot or edit the clearances.')
    if not usable:
        raise ValueError('The current clearances leave no usable envelope for any equipment.')
    recommended = select_equipment_mix(items,usable,max_containers=limit,allowances=allowances,trip_rates=rates,goal='' if requested else goal,stuffing_config=stuffing)
    if requested:
        plan = pack_equipment_mix(items,usable,requested,allowances=allowances,stuffing_config=stuffing)
        plan['planning'].update(candidate_budget=100000, candidate_checks_used=(
            recommended['planning']['candidate_checks_used']+25000-plan['planning'].pop('candidate_checks_remaining')))
        plan['planning']['recommended'] = {**_mixed_summary(recommended), **recommended['planning']['efficiency']}
        plan['planning']['efficiency'] = mix_metrics(plan,rates,stuffing)
        plan['planning']['comparison_options'] = recommended['planning']['comparison_options']
        for item in plan['planning']['comparison_options']:
            item['current'] = False
        plan['planning']['planned_mix'] = list(requested)
    else:
        plan = recommended
        plan['planning']['planned_mix'] = [load['equipment_key'] for load in plan['loads']]
    planning = plan['planning']
    _attach_lane_pricing(plan,rates,leg_rates,price_meta,fx,stuffing)
    for option in planning['comparison_options']:
        option['trip_cost'] = _display_cost(option)
    planning.update(equipment_mode='alternative' if requested else 'automatic',
        notice='Among the bounded equipment candidates, the planner favors more cargo in qualifying boxes before comparing total candidate placements. It does not try every cargo grouping or guarantee an optimum or transport approval.',
        target_pct=TARGET_UTILIZATION, consolidation_tolerance_pp=EFFICIENCY_TOLERANCE,
        available_equipment=[{'code':code,'name':_equipment(*profile)['name']} for code,profile in usable.items()],
        excluded_equipment=list(excluded.values()), mix_limit=limit)
    return plan


def _plan(data, *, fetch_ecb=True):
    # Never silently reinterpret a single-load allocation or edited placement.
    if data.get('allocation_json', '').strip():
        raise ValueError('Customer allocations are not supported in multi-container mode. Use the single-container workspace.')
    if data.get('manual_layout_json', '').strip():
        raise ValueError('Manual placement snapshots are not supported in multi-container mode. Export a freshly generated plan.')
    container_id = data.get('container_id', '20std').strip()
    limit = data.get('max_containers', '5' if container_id=='auto' else '2')
    if not isinstance(limit, str) or not re.fullmatch('[1-5]', limit):
        raise ValueError('Choose a maximum of 1 to 5 containers.')
    if container_id not in CONTAINERS and container_id not in ('auto','custom_dry'):
        raise ValueError('Choose a supported dry-container profile.')
    if container_id != 'custom_dry' and data.get('custom_profile_json', '').strip():
        raise ValueError('Custom measurements require the custom dry-box selection; clear them for a published profile.')
    if container_id!='auto' and (data.get('measured_equipment_json','').strip() or any(data.get(key,'').strip() for key in (*MIX_FIELDS, *MEASURED_FIELDS))):
        raise ValueError('Measured equipment lists and alternative mixes require automatic equipment mode.')
    custom = single._custom_profile_data(data, container_id)
    source = data.get('cargo_csv', '')
    if single._source_too_large(source):
        raise LaneInputError('CSV is too large. Keep uploads under 256 KiB.', 'multi-copy-csv')
    items = parse_csv(source)
    shipment = single._shipment_data(data)
    try:
        quote = quote_fields(data)
    except ValueError as exc:
        raise LaneInputError(str(exc), 'scoped-quote') from exc
    allowances = single._allowances_data(data)
    from .multi_container import pack_multiple
    from .packing_watch import pack_with_watch
    watch = data.get('packing_watch', '')
    if watch not in ('', 'on'):
        raise ValueError('Invalid packing watcher selection.')
    try:
        stuffing = stuffing_settings(data)
    except ValueError as exc:
        raise LaneInputError(str(exc), 'advanced-options') from exc
    solver = pack_with_watch if watch == 'on' else pack_multiple
    result = (_select_mixed(data, items, int(limit), allowances, stuffing, fetch_ecb=fetch_ecb) if container_id=='auto' else
              solver(items, container_id=container_id, custom_profile=custom,
                     max_containers=int(limit), allowances=allowances, stuffing_config=stuffing))
    if container_id in CONTAINERS and data.get('lane_pricing')=='yes':
        rates,leg_rates,meta,fx = _lane_pricing(data,{code:(code,None) for code in CONTAINERS},fetch_ecb=fetch_ecb)
        for load in result['loads']:
            load['equipment_key']=container_id
        _attach_lane_pricing(result,rates,leg_rates,meta,fx,stuffing)
    elif container_id=='custom_dry' and data.get('lane_pricing')=='yes' and any(data.get(key,'').strip() for key in COST_FIELDS):
        raise ValueError('Lane pricing for a measured box requires adding it to Automatic mix equipment settings first.')
    result['is_lane_example'] = data.get('lane_example')=='yes'
    single._with_unverified_floor_checks(result)
    result['shipment'] = shipment
    totals = result['totals']
    for load in result['loads']:
        load['stuffing'] = assess(load, stuffing)
        for item in load['placed']:
            item['stuffing_status'] = load['stuffing']['status']
    qualified = [load for load in result['loads'] if load['stuffing']['status'] == 'qualifies']
    stuffed_units = sum(len(load['placed']) for load in qualified)
    unpriced = totals['input_count'] - stuffed_units
    result['stuffing'] = {
        **{key: float(value) if isinstance(value, Decimal) else value for key,value in stuffing.items()},
        'shape_loss_percent': float(SHAPE_LOSS), 'stuffed_containers': len(qualified),
        'stuffed_units': stuffed_units, 'pending_units': totals['placed_count'] - stuffed_units,
    }
    result['freight_cargo_coverage'] = {
        'placed_units': stuffed_units, 'total_units': totals['input_count'], 'excluded_units': unpriced,
        'status': 'placed_cargo_only' if unpriced else 'all_cargo_placed',
    }
    result['remaining_replan_count'] = result['stuffing']['pending_units'] + sum(
        item['reason'] not in ('manual_compliance_hold','temperature_control_manual_hold') for item in result['unplaced'])
    if result['planning'].get('equipment_mode'):
        result['planning']['current_mix'] = _mixed_summary(result)
        result['totals']['unplaced_volume_m3'] = sum(
            item['length_mm']*item['width_mm']*item['height_mm'] for item in result['unplaced']) / 1e9
    # Validate a supplied quote even when nothing can be placed.
    try:
        estimate({'container': result['container'] or CONTAINERS['20std'], 'placed': [], 'totals': {}}, shipment, quote)
    except ValueError as exc:
        raise LaneInputError(str(exc), 'scoped-quote') from exc
    for load in result['loads']:
        order = load['loading_preview'] = loading_order(load)
        numbers = {step['item_id']: step['number'] for step in order['steps']}
        load['placed'].sort(key=lambda item: numbers.get(item['item_id'], 0))
        for item in load['placed']:
            item['loading_order'] = numbers.get(item['item_id'])
            item['loading_path_status'] = order['status']
        single._with_unverified_floor_checks(load)
        load['pricing'] = (estimate(load, shipment, quote) if load['stuffing']['status'] == 'qualifies' else {
            'amount': None, 'currency': None, 'status': 'unpriced', 'quote': {},
            'reason': 'The box does not meet the stuffing settings.',
            'notice': 'Provisional cargo is not included in freight estimates.',
        })
        inner = load['container']['inside_mm']
        volume = inner['length'] * inner['width'] * inner['height'] / 1e9
        payload = load['container']['max_payload_kg']
        load['capacity'] = {
            'payload_limit_kg': payload,
            'payload_remaining_kg': round(max(0, payload-load['totals']['placed_weight_kg']), 3),
            'payload_used_percent': round(load['totals']['placed_weight_kg']/payload*100, 1),
            'nominal_volume_m3': round(volume, 6),
            'nominal_volume_remaining_m3': round(max(0, volume-load['totals']['placed_volume_m3']), 6),
            'nominal_volume_used_percent': round(load['totals']['placed_volume_m3']/volume*100, 1),
            'notice': 'Nominal remaining volume is not necessarily usable space; dimensions, fragmentation, allowances and handling constraints still govern fit.',
        }
    prices = [load['pricing'] for load in qualified]
    complete = bool(prices) and all(p['status'] == 'estimate' for p in prices)
    result['pricing'] = {
        'status': 'estimate' if complete else 'unpriced',
        'amount': str(sum((Decimal(p['amount']) for p in prices), Decimal(0))) if complete else None,
        'currency': prices[0]['currency'] if complete else None,
        'quote': quote,
        'notice': 'Sum of per-container estimates for qualifying cargo only. Pending, remaining and held cargo and excluded charges are not priced. A trip rate applies separately to every qualifying container; this is not a minimum-cost plan, booking or invoice.',
    }
    return result


def _context(data=None):
    snapshot = {field: '' for field in SNAPSHOT_FIELDS}
    snapshot.update(STUFFING_DEFAULTS)
    snapshot.update(container_id='auto', max_containers='5',mix_cost_scope='road',sea_display_currency='USD',fx_mode='ecb')
    if data is not None:
        snapshot.update(container_id='20std', max_containers='5' if data.get('container_id')=='auto' else '2')
        snapshot.update({field: data.get(field, snapshot[field]) for field in SNAPSHOT_FIELDS})
    measured = [
        [{'name':f'box_{n}_{k}', 'label':label, 'value':snapshot[f'box_{n}_{k}'],
          'numeric':k not in ('name','reference')} for k,label in MEASURED_LABELS.items()]
        for n in range(1,4)
    ]
    cost_inputs = [
        {'name':CONTAINERS[code]['name'] if code in CONTAINERS else
                snapshot.get(f'box_{code[-1]}_name') or f'Measured equipment {code[-1]}',
         'road_key':f'cost_road_{code}', 'road':snapshot[f'cost_road_{code}'],
         'sea_key':f'cost_sea_{code}', 'sea':snapshot[f'cost_sea_{code}']}
        for code in COST_CODES
    ]
    quote_choices = {
        'rate_basis': [('trip', 'Per container (trip)'), ('tonne', 'Per tonne'), ('m3', 'Per cubic metre')],
        'rate_container_id': [(key, profile['name']) for key, profile in CONTAINERS.items()],
    }
    quote_inputs = []
    for key, (label, limit) in RATE_FIELDS.items():
        value = snapshot[key]
        choices = quote_choices.get(key, [])
        # Keep a previously submitted unknown value visible for correction rather than silently dropping it.
        if choices and value and value not in {code for code, _ in choices}:
            choices = [*choices, (value, 'Previous entry (not a listed option): ' + value)]
        quote_inputs.append({'key': key, 'label': 'Rate basis' if key == 'rate_basis' else
                             'Quoted equipment' if key == 'rate_container_id' else label,
                             'limit': limit, 'value': value, 'choices': choices})
    return {'snapshot': snapshot, 'profiles': CONTAINERS.values(), 'measured_forms':measured,
            'cost_inputs':cost_inputs,'has_costs':any(snapshot[key] for key in (*COST_FIELDS, *LANE_FIELDS) if key not in ('lane_pricing','sea_display_currency','fx_mode','ecb_snapshot')),
            'has_measured':any(snapshot[field] for field in MEASURED_FIELDS),
            'quote_inputs': quote_inputs,
            'shipment_inputs': [{'key': key, 'label': label, 'limit': limit, 'value': snapshot[key]}
                                for key, (label, limit) in single.SHIPMENT_FIELDS.items()]}


@require_http_methods(['GET'])
def ecb_reference(request):
    """Small public rates-only response; no cargo or quote values are accepted."""
    from .ecb_fx import snapshot_for, units_per_usd
    snapshot, token = snapshot_for('',True)
    if not snapshot:
        response = JsonResponse({'available':False,'rates':{}},status=503)
        response['Cache-Control']='no-store'
        return response
    rates = {code:str(units_per_usd(snapshot,code).quantize(Decimal('0.00000001')))
             for code in snapshot['rates']}
    response = JsonResponse({'available':True,'date':snapshot['date'],'rates':rates,'snapshot':token})
    response['Cache-Control']='public, max-age=120'
    return response


@never_cache
@require_http_methods(['GET', 'POST'])
def index(request):
    context = _context(request.POST if request.method == 'POST' else None)
    if request.method == 'GET' and request.GET.get('demo') == 'loading':
        from .benchmark import CASES, fixture
        output = io.StringIO()
        fields = ('item_id', 'name', 'length_mm', 'width_mm', 'height_mm', 'weight_kg',
                  'quantity', 'orientation', 'floor_only', 'stackable')
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerows(dict(row, quantity=1) for row in fixture(CASES[0][1]))
        context['snapshot'].update(cargo_csv=output.getvalue(), packing_watch='on',container_id='20std',max_containers='2')
        context['loading_demo'] = True
    demo=request.GET.get('demo')
    if request.method=='GET' and demo in ('lanes','lanes-road','lanes-sea'):
        context['snapshot'].update(
            cargo_csv=(
                'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,load_unit_type\n'
                'PEL,Polymer pellet sacks on pallet frames,2400,1170,2260,2800,2,false,fixed,palletized\n'
                'MACH,Dense machinery in transport crates,2395,1165,2255,3300,2,false,fixed,carton_crate\n'
                'BALE,Strapped fabric-bale pallet packs,2390,1160,2260,1700,2,false,fixed,palletized\n'
                'CART,Wrapped carton pallet units,2385,1155,2250,1850,2,false,fixed,palletized\n'
                'SUP,Palletized mixed consumables,2380,1150,2255,2750,2,false,fixed,palletized\n'
            ),
            container_id='40std', max_containers='1', lane_pricing='yes',lane_example='yes',mix_currency='INR',fx_mode='manual',
            volume_buffer_mode='percent', volume_buffer_percent='0',
            weight_buffer_mode='absolute', max_weight_kg='26000',
            mix_cost_scope='both',road_pickup='Delhi, India',road_delivery='INNSA · Nhava Sheva',
            sea_departure='INNSA · Nhava Sheva',sea_arrival='AEJEA · Jebel Ali',
            lane_transfer_direction='road_sea',lane_transfer_confirmed='yes',
            road_local_per_usd='80',lane_fx_date='2026-12-01',
            cost_road_40std='80000',cost_sea_40std='2500.25',mix_cost_reference='Synthetic example; not a market rate')
        if demo=='lanes-road':
            context['snapshot'].update(
                container_id='20std',mix_cost_scope='road',volume_buffer_mode='absolute',max_volume_m3='4.2',max_weight_kg='1450',
                cargo_csv='item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\nROAD,Example crate,1400,900,800,350,4,false,fixed\n',
                road_pickup='Ankara, Türkiye',road_delivery='Istanbul, Türkiye',mix_currency='TRY',
                cost_road_20std='18000',cost_road_40std='',road_local_per_usd='40',
                sea_departure='',sea_arrival='',cost_sea_40std='',
                lane_transfer_direction='',lane_transfer_confirmed='')
        elif demo=='lanes-sea':
            context['snapshot'].update(
                container_id='20std',mix_cost_scope='sea',volume_buffer_mode='percent',volume_buffer_percent='2',max_weight_kg='12000',
                cargo_csv=(
                    'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,load_unit_type\n'
                    'PEL,Polymer pellet sacks on pallet frames,2910,1170,2240,3900,1,false,fixed,palletized\n'
                    'CART,Wrapped carton pallet units,2910,1160,2230,1700,1,false,fixed,palletized\n'
                    'BALE,Strapped fabric-bale pallet packs,2910,1165,2240,2300,1,false,fixed,palletized\n'
                    'MACH,Dense replacement machinery crate,2910,1150,2230,3800,1,false,fixed,carton_crate\n'
                    'SPARE,Compact dense spares crate,700,600,500,600,1,false,fixed,carton_crate\n'
                ),
                sea_departure='Yokohama, Japan',sea_arrival='Hamburg, Germany',
                sea_display_currency='JPY',sea_display_per_usd='150',cost_sea_20std='1100',cost_sea_40std='',
                road_pickup='',road_delivery='',mix_currency='',cost_road_40std='',road_local_per_usd='',
                lane_transfer_direction='',lane_transfer_confirmed='')
        context['snapshot']['road_quote_rate_currency'] = context['snapshot']['mix_currency']
        context = _context(context['snapshot'])
    status = 200
    if request.method == 'POST':
        if not single._COMPUTE_SLOT.acquire(blocking=False):
            return single._busy_response()
        try:
            context['result'] = _plan(request.POST)
            saved = context['snapshot']
            planning = context['result']['planning']
            price = planning.get('mix_pricing', {})
            if price.get('lane_mode') and price.get('road_rates_entered'):
                saved['road_quote_rate_currency'] = price['road_currency']
            saved['road_quote_currency_confirm'] = ''
            saved['ecb_snapshot'] = price.get('ecb_snapshot','')
            if planning.get('equipment_mode'):
                context['mix_slots'] = [
                    {'field': field,'selected': selected}
                    for field,selected in zip(MIX_FIELDS, planning['planned_mix']+['']*5)
                ][:planning['mix_limit']]
                context['mix_snapshot'] = {k:v for k,v in context['snapshot'].items() if k not in (*MIX_FIELDS,'mix_goal')}
            stop = context['result']['planning']['stop_reason']
            context['planning_stop_text'] = PLANNING_STOP_TEXT.get(stop, 'See the remaining-item reasons.')
        except (ValueError, TypeError, UnicodeError) as exc:
            context['error'] = str(exc)
            if isinstance(exc,LaneInputError):
                context['error_field'] = exc.field
            elif isinstance(exc,CsvValidationError):
                context['error_field'] = 'multi-copy-csv'
                context['cargo_csv_errors'] = exc.errors
                context['cargo_csv_truncated'] = exc.truncated
            status = 400
        finally:
            single._COMPUTE_SLOT.release()
    return render(request, 'optimization/multi.html', context, status=status)


def _export(request, kind):
    if not single._COMPUTE_SLOT.acquire(blocking=False):
        return single._busy_response()
    try:
        result = _plan(request.POST,fetch_ecb=False)
        filename = f'cargo-multi-plan.{kind}'
        if kind == 'csv' and request.POST.get('remaining_only') == 'yes':
            filename = 'cargo-remaining-for-replanning.csv'
            output = io.StringIO(newline='')
            fields = (*CSV_HEADERS, *OPTIONAL_CSV_HEADERS)
            writer = csv.DictWriter(output, fieldnames=fields)
            writer.writeheader()
            remaining = defaultdict(list)
            pending = [item for load in result['loads'] if load['stuffing']['status'] == 'pending' for item in load['placed']]
            for item in [*result['unplaced'], *pending]:
                if item.get('reason') not in ('manual_compliance_hold','temperature_control_manual_hold'):
                    remaining[item['source_item_id']].append(int(item['item_id'].rsplit('-', 1)[1]))
            for item in parse_csv(request.POST.get('cargo_csv','')):
                source = item['source_item_id']
                if source not in remaining:
                    continue
                indices = remaining.pop(source)
                row = {key:item.get(key) for key in fields}
                # Quote literal leading apostrophes distinctly from formula escaping.
                row.update(item_id="'"+source if source.startswith("'") else source,
                           quantity=len(indices),unit_indices='|'.join(map(str, sorted(indices))))
                writer.writerow(single._safe_csv_row(row))
            content = output.getvalue()
            mime = 'text/csv; charset=utf-8'
        elif kind == 'json':
            content = json.dumps(result, indent=2, allow_nan=False)
            mime = 'application/json; charset=utf-8'
        elif kind == 'quotes' and request.POST.get('lane_only')=='yes':
            filename = 'cargo-lane-estimates.csv'
            meta = result['planning'].get('mix_pricing') or {}
            if not meta.get('lane_mode'):
                raise ValueError('This plan has no lane estimate to export.')
            out = io.StringIO(newline='')
            fields=('load_number','equipment','scope','provenance','road_pickup','road_delivery',
                    'sea_departure','sea_arrival','transfer_confirmed','transfer_direction','transfer_point',
                    'road_currency','road_amount','road_usd','sea_usd','sea_display_currency','sea_display_amount',
                    'combined_usd','exchange_rate_date','road_fx_source','road_fx_date','road_fx_units_per_usd',
                    'sea_fx_source','sea_fx_date','sea_fx_units_per_usd','quote_source',
                    'placed_units','total_units','excluded_units','cargo_coverage','notice')
            writer=csv.DictWriter(out,fieldnames=fields)
            writer.writeheader()
            coverage = result['freight_cargo_coverage']
            coverage_notice = (
                f" Qualifying cargo only: {coverage['placed_units']} of {coverage['total_units']} units; full shipment not priced."
                if coverage['excluded_units'] else ''
            )
            for load in result['loads']:
                if load['stuffing']['status'] != 'qualifies':
                    continue
                legs=load.get('planning_trip_costs',{})
                road,sea=legs.get('road',{}),legs.get('sea',{})
                fs=meta.get('fx_sources',{})
                row={key:meta.get(key) for key in ('scope','provenance','road_pickup','road_delivery','sea_departure',
                                                   'sea_arrival','transfer_confirmed','transfer_direction','transfer_point')}
                writer.writerow(single._safe_csv_row({
                    **row,'load_number':load['load_number'],'equipment':load['container']['name'],
                    'road_currency':road.get('currency'),'road_amount':road.get('amount'),'road_usd':road.get('usd'),
                    'sea_usd':sea.get('usd'),'sea_display_currency':sea.get('currency'),'sea_display_amount':sea.get('amount'),
                    'combined_usd':load.get('planning_trip_amount') if meta.get('scope')=='both' and meta.get('transfer_confirmed') else None,
                    'exchange_rate_date':meta.get('fx_date'),'quote_source':meta.get('reference'),
                    'road_fx_source':fs.get('road',{}).get('source'),'road_fx_date':fs.get('road',{}).get('date'),'road_fx_units_per_usd':fs.get('road',{}).get('rate'),
                    'sea_fx_source':fs.get('sea',{}).get('source'),'sea_fx_date':fs.get('sea',{}).get('date'),'sea_fx_units_per_usd':fs.get('sea',{}).get('rate'),
                    **{key:coverage[key] for key in ('placed_units','total_units','excluded_units')},
                    'cargo_coverage':coverage['status'],
                    'notice':('Illustrative example with example operating caps, not a carrier quote.' if result['is_lane_example'] else
                              'User-entered planning estimate. Verify charges and validity with your carrier or forwarder.')+coverage_notice,
                }))
            content,mime=out.getvalue(),'text/csv; charset=utf-8'
        elif kind == 'quotes':
            filename = 'cargo-multi-freight-by-container.csv'
            out = io.StringIO(newline='')
            writer = csv.DictWriter(out, fieldnames=('load_number', 'container_id',
                'whole_container_estimate', 'cost_currency', 'cost_status', 'quote_json', 'pricing_notice'))
            writer.writeheader()
            for load in result['loads']:
                if load['stuffing']['status'] != 'qualifies':
                    continue
                price = load['pricing']
                writer.writerow(single._safe_csv_row({'load_number': load['load_number'],
                    'container_id': load['container']['id'], 'whole_container_estimate': price['amount'],
                    'cost_currency': price['currency'], 'cost_status': price['status'],
                    'quote_json': json.dumps(price['quote'], ensure_ascii=False),
                    'pricing_notice': ('Illustrative example with example operating caps. ' if result['is_lane_example'] else '')+price['notice']}))
            content, mime = out.getvalue(), 'text/csv; charset=utf-8'
        else:
            fields = ['load_number', 'loading_order', 'loading_path_status', 'status', 'stuffing_status', 'reason', 'item_id', 'source_item_id', 'name',
                      'x', 'y', 'z', 'dx', 'dy', 'dz', 'length_mm', 'width_mm', 'height_mm',
                      'weight_kg', 'orientation', 'rotation_deg', 'load_unit_type', 'stackable', 'floor_only',
                      'max_supported_load_kg', 'stacking_rating_source', 'supported_cargo_kg',
                      'is_dg', 'un_number', 'imdg_class', 'packing_group',
                      'requires_temperature_control', 'temperature_min_c', 'temperature_max_c',
                      'handling_source', 'dg_declaration_reference', 'container_id',
                      'equipment_json', 'planning_envelope_json', 'allowances_json', 'planning_notice',
                      'floor_concentrated_load_check', 'forklift_axle_load_check', 'unverified_checks_notice',
                      'special_handling_review_notice', 'whole_container_estimate', 'cost_currency', 'cost_status',
                      'quote_json', 'pricing_notice', *single.SHIPMENT_FIELDS, 'hs_code', *MULTI_CSV_PLANNING_FIELDS, 'loading_path_notice']
            out = io.StringIO(newline='')
            writer = csv.DictWriter(out, fieldnames=fields, extrasaction='ignore')
            writer.writeheader()
            watcher = result.get('watcher') or {}
            planning_fields = {
                'planning_stop_reason': result['planning']['stop_reason'],
                'planning_selected_method': result['planning'].get('equipment_mode') or ('watcher_trial' if watcher.get('status') in ('adopted', 'adopted_qualifying') else 'baseline'),
                'watcher_status': watcher.get('status', 'not_requested'),
                'watcher_baseline_placed': watcher.get('baseline_placed', result['totals']['placed_count']),
                'watcher_baseline_containers': watcher.get('baseline_containers', len(result['loads'])),
                'watcher_trial_placed': watcher.get('trial_placed'),
                'watcher_trial_containers': watcher.get('trial_containers'),
                'watcher_selected_containers': len(result['loads']),
            }
            common = {'container_id': result['container']['id'] if result['container'] else '',
                      'equipment_json': json.dumps(result['container'], ensure_ascii=False) if result['container'] else '',
                      'planning_notice': result['planning']['notice'],
                      'pricing_notice': 'Freight is not an item charge. Use the freight-by-container CSV for amounts and quote details. '+result['pricing']['notice'],
                      'floor_concentrated_load_check': 'UNVERIFIED', 'forklift_axle_load_check': 'UNVERIFIED',
                      'unverified_checks_notice': result['unverified_checks']['notice'],
                      'special_handling_review_notice': result['special_handling_review']['notice'],
                      **result['shipment'], **planning_fields}
            for load in result['loads']:
                for item in load['placed']:
                    writer.writerow(single._safe_csv_row({**item, **common, 'load_number': load['load_number'],
                        'status': 'placed' if load['stuffing']['status'] == 'qualifies' else 'provisional',
                        'reason': '|'.join(load['stuffing']['reasons']), 'container_id': load['container']['id'],
                        'equipment_json':json.dumps(load['container'], ensure_ascii=False),
                        'loading_path_notice': load['loading_preview']['notice'],
                        'planning_envelope_json': json.dumps(item.get('planning_envelope_mm', {})),
                        'allowances_json': json.dumps(load.get('allowances', {}), ensure_ascii=False),
                        'cost_currency': load['pricing']['currency'], 'cost_status': load['pricing']['status']}))
            for item in result['unplaced']:
                writer.writerow(single._safe_csv_row({**item, **common, 'load_number': '', 'status': 'unplaced',
                    'stuffing_status': 'manual_hold' if item['reason'] in ('manual_compliance_hold','temperature_control_manual_hold') else 'unassigned',
                    'allowances_json': json.dumps(single._allowances_data(request.POST) or {}),
                    'cost_status': 'unpriced', 'loading_path_notice': 'No loading sequence for unassigned cargo.'}))
            content, mime = out.getvalue(), 'text/csv; charset=utf-8'
        if result['is_lane_example']:
            filename='illustrative-'+filename
        response = HttpResponse(content, content_type=mime)
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response
    except (ValueError, TypeError, UnicodeError) as exc:
        return HttpResponse(str(exc), status=400, content_type='text/plain; charset=utf-8')
    finally:
        single._COMPUTE_SLOT.release()


@never_cache
@require_POST
def export_json(request):
    return _export(request, 'json')


@never_cache
@require_POST
def export_csv(request):
    return _export(request, 'csv')


@never_cache
@require_POST
def export_quotes(request):
    return _export(request, 'quotes')
