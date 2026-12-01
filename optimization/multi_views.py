"""Stateless sequential multi-container planning and authoritative exports."""
import csv
import io
import json
import re
from decimal import Decimal, ROUND_HALF_UP
from datetime import date
from collections import Counter

from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from .loading_order import loading_order
from .packing import CONTAINERS, CSV_HEADERS, OPTIONAL_CSV_HEADERS, parse_csv
from .pricing import RATE_FIELDS, quote_fields, estimate
from . import mvp_views as single

INPUT_FIELDS = ('cargo_csv', 'container_id', 'max_containers', 'custom_profile_json',
                'allowances_json', 'packing_watch', 'measured_equipment_json', *single.SHIPMENT_FIELDS, *RATE_FIELDS)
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
               'sea_display_currency','road_local_per_usd','sea_display_per_usd','lane_fx_date')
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


def _trip_costs(data,catalog):
    scope = data.get('mix_cost_scope','').strip() or 'road'
    if scope not in ('road','sea','both'):
        raise ValueError('Select road, sea, or both for the planning cost comparison.')
    currency = data.get('mix_currency','').strip().upper() or 'INR'
    if not re.fullmatch(r'[A-Z]{3}',currency):
        raise ValueError('Enter one three-letter currency for all comparison rates.')
    reference = data.get('mix_cost_reference','').strip()
    if len(reference)>160:
        raise ValueError('Planning rate reference must be at most 160 characters.')
    rates = {}
    for leg in ('road','sea'):
        for code in COST_CODES:
            raw = data.get(f'cost_{leg}_{code}','').strip()
            if not raw:
                continue
            if code not in catalog:
                raise ValueError('Add the matching measured equipment profile before entering its trip cost.')
            if not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,2})?',raw):
                raise ValueError('Enter nonnegative trip costs with at most two decimal places.')
            rates[leg,code] = int(Decimal(raw)*100)
    selected_legs = ('road','sea') if scope == 'both' else (scope,)
    combined = {code:sum(rates[leg,code] for leg in selected_legs)
                for code in catalog if all((leg,code) in rates for leg in selected_legs)}
    return combined,currency,scope,reference,rates


def _lane_pricing(data,catalog):
    enabled = data.get('lane_pricing')=='yes'
    if enabled and not data.get('mix_currency','').strip():
        raise ValueError('Enter the road quote currency, for example INR for an Indian road quote.')
    rates,currency,scope,reference,legs = _trip_costs(data,catalog)
    meta = {'currency':currency,'scope':scope,'reference':reference,'rates_entered':bool(legs), 'lane_mode':enabled}
    if not enabled:
        return rates,legs,meta,{}
    for key in ('sea_departure','sea_arrival','road_pickup','road_delivery'):
        value = data.get(key,'').strip()
        if len(value)>100:
            raise ValueError('Location names must be at most 100 characters.')
        meta[key] = value
    selected = ('road','sea') if scope=='both' else (scope,)
    endpoints = {'road':('road_pickup','road_delivery'),'sea':('sea_departure','sea_arrival')}
    for leg,endpoint_keys in endpoints.items():
        values = [meta[k] for k in endpoint_keys]
        if leg in selected and any(a==leg for a,_ in legs) and (not all(values) or values[0].casefold()==values[1].casefold()):
            raise ValueError(f'Enter two distinct endpoints to use the {leg} rates.')
    sea_currency = data.get('sea_display_currency','').strip().upper() or 'USD'
    if not re.fullmatch('[A-Z]{3}',sea_currency):
        raise ValueError('Sea display currency must be a three-letter code.')
    chosen = {'road':currency, 'sea':sea_currency}
    fx = {}
    for leg,key in (('road','road_local_per_usd'),('sea','sea_display_per_usd')):
        raw = data.get(key,'').strip()
        if chosen[leg]=='USD':
            fx[leg] = Decimal(1)
        elif raw:
            if not re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,8})?',raw) or not Decimal(raw)>0:
                raise ValueError('Enter a positive exchange rate: currency units for one USD.')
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
            raise ValueError('Add the date for the exchange rate you entered.') from None
    meta.update(currency=currency if scope=='road' else 'USD', road_currency=currency, sea_currency=sea_currency,
                fx_date=rawdate, has_locations=any(meta[key] for pair in endpoints.values() for key in pair))
    if scope=='both':
        if 'road' not in fx:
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


def _select_mixed(data, items, limit, allowances):
    from .allowances import _active, _equipment, _settings, _transform
    from .multi_container import mix_metrics, pack_equipment_mix, select_equipment_mix, TARGET_UTILIZATION, EFFICIENCY_TOLERANCE
    catalog = _equipment_catalog(data)
    rates,leg_rates,price_meta,fx = _lane_pricing(data,catalog)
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
    recommended = select_equipment_mix(items,usable,max_containers=limit,allowances=allowances,trip_rates=rates,goal='' if requested else goal)
    if requested:
        plan = pack_equipment_mix(items,usable,requested,allowances=allowances)
        plan['planning'].update(candidate_budget=100000, candidate_checks_used=(
            recommended['planning']['candidate_checks_used']+25000-plan['planning'].pop('candidate_checks_remaining')))
        plan['planning']['recommended'] = {**_mixed_summary(recommended), **recommended['planning']['efficiency']}
        plan['planning']['efficiency'] = mix_metrics(plan,rates)
        plan['planning']['comparison_options'] = recommended['planning']['comparison_options']
        for item in plan['planning']['comparison_options']:
            item['current'] = False
        plan['planning']['planned_mix'] = list(requested)
    else:
        plan = recommended
        plan['planning']['planned_mix'] = [load['equipment_key'] for load in plan['loads']]
    planning = plan['planning']
    planning['efficiency']['trip_cost'] = _display_cost(planning['efficiency'])
    used = [load['equipment_key'] for load in plan['loads']]
    planning['efficiency']['leg_costs'] = _lane_cost_detail(used,leg_rates,price_meta,fx)
    for load in plan['loads']:
        load['planning_trip_costs'] = _lane_cost_detail([load['equipment_key']],leg_rates,price_meta,fx)
    for option in planning['comparison_options']:
        option['trip_cost'] = _display_cost(option)
    planning.update(equipment_mode='alternative' if requested else 'automatic',
        notice='The search places as many units as it can, then looks for both volume and payload use near 95%. Consolidation must keep the same cargo and cannot move either measure more than two percentage points further from its target. If the efficient plan has a price, consolidation cannot cost more or be unpriced. These are tested dry-box options, not a guaranteed optimum or transport approval.',
        target_pct=TARGET_UTILIZATION, consolidation_tolerance_pp=EFFICIENCY_TOLERANCE,
        mix_pricing=price_meta,
        available_equipment=[{'code':code,'name':_equipment(*profile)['name']} for code,profile in usable.items()],
        excluded_equipment=list(excluded.values()), mix_limit=limit)
    return plan


def _plan(data):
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
        raise ValueError('CSV is too large. Keep uploads under 256 KiB.')
    items = parse_csv(source)
    shipment, quote = single._shipment_data(data), quote_fields(data)
    allowances = single._allowances_data(data)
    from .multi_container import pack_multiple
    from .packing_watch import pack_with_watch
    watch = data.get('packing_watch', '')
    if watch not in ('', 'on'):
        raise ValueError('Invalid packing watcher selection.')
    solver = pack_with_watch if watch == 'on' else pack_multiple
    result = (_select_mixed(data, items, int(limit), allowances) if container_id=='auto' else
              solver(items, container_id=container_id, custom_profile=custom,
                     max_containers=int(limit), allowances=allowances))
    single._with_unverified_floor_checks(result)
    result['shipment'] = shipment
    result['remaining_replan_count'] = sum(
        item['reason'] not in ('manual_compliance_hold','temperature_control_manual_hold') for item in result['unplaced'])
    if result['planning'].get('equipment_mode'):
        result['planning']['current_mix'] = _mixed_summary(result)
        result['totals']['unplaced_volume_m3'] = sum(
            item['length_mm']*item['width_mm']*item['height_mm'] for item in result['unplaced']) / 1e9
    # Validate a supplied quote even when nothing can be placed.
    estimate({'container': result['container'] or CONTAINERS['20std'], 'placed': [], 'totals': {}}, shipment, quote)
    for load in result['loads']:
        order = load['loading_preview'] = loading_order(load)
        numbers = {step['item_id']: step['number'] for step in order['steps']}
        load['placed'].sort(key=lambda item: numbers.get(item['item_id'], 0))
        for item in load['placed']:
            item['loading_order'] = numbers.get(item['item_id'])
            item['loading_path_status'] = order['status']
        single._with_unverified_floor_checks(load)
        load['pricing'] = estimate(load, shipment, quote)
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
    prices = [load['pricing'] for load in result['loads']]
    complete = bool(prices) and all(p['status'] == 'estimate' for p in prices)
    result['pricing'] = {
        'status': 'estimate' if complete else 'unpriced',
        'amount': str(sum((Decimal(p['amount']) for p in prices), Decimal(0))) if complete else None,
        'currency': prices[0]['currency'] if complete else None,
        'quote': quote,
        'notice': 'Sum of per-container estimates for placed cargo only. Remaining/held cargo and excluded charges are not priced. A trip rate applies separately to every used container; this is not a minimum-cost plan, booking or invoice.',
    }
    return result


def _context(data=None):
    snapshot = {field: '' for field in SNAPSHOT_FIELDS}
    snapshot.update(container_id='auto', max_containers='5',mix_currency='INR',mix_cost_scope='road',sea_display_currency='USD')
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
    return {'snapshot': snapshot, 'profiles': CONTAINERS.values(), 'measured_forms':measured,
            'cost_inputs':cost_inputs,'has_costs':any(snapshot[key] for key in (*COST_FIELDS, *LANE_FIELDS) if key not in ('lane_pricing','sea_display_currency')),
            'has_measured':any(snapshot[field] for field in MEASURED_FIELDS),
            'quote_inputs': [{'key': key, 'label': label, 'limit': limit, 'value': snapshot[key]}
                             for key, (label, limit) in RATE_FIELDS.items()],
            'shipment_inputs': [{'key': key, 'label': label, 'limit': limit, 'value': snapshot[key]}
                                for key, (label, limit) in single.SHIPMENT_FIELDS.items()]}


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
    status = 200
    if request.method == 'POST':
        if not single._COMPUTE_SLOT.acquire(blocking=False):
            return single._busy_response()
        try:
            context['result'] = _plan(request.POST)
            planning = context['result']['planning']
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
            status = 400
        finally:
            single._COMPUTE_SLOT.release()
    return render(request, 'optimization/multi.html', context, status=status)


def _export(request, kind):
    if not single._COMPUTE_SLOT.acquire(blocking=False):
        return single._busy_response()
    try:
        result = _plan(request.POST)
        filename = f'cargo-multi-plan.{kind}'
        if kind == 'csv' and request.POST.get('remaining_only') == 'yes':
            filename = 'cargo-remaining-for-replanning.csv'
            output = io.StringIO(newline='')
            fields = (*CSV_HEADERS, *OPTIONAL_CSV_HEADERS)
            writer = csv.DictWriter(output, fieldnames=fields)
            writer.writeheader()
            counts = Counter(item['source_item_id'] for item in result['unplaced']
                             if item['reason'] not in ('manual_compliance_hold','temperature_control_manual_hold'))
            for item in parse_csv(request.POST.get('cargo_csv','')):
                source = item['source_item_id']
                if source not in counts:
                    continue
                row = {key:item.get(key) for key in fields}
                row.update(item_id=source,quantity=counts.pop(source))
                writer.writerow(single._safe_csv_row(row))
            content = output.getvalue()
            mime = 'text/csv; charset=utf-8'
        elif kind == 'json':
            content = json.dumps(result, indent=2, allow_nan=False)
            mime = 'application/json; charset=utf-8'
        elif kind == 'quotes':
            filename = 'cargo-multi-freight-by-container.csv'
            out = io.StringIO(newline='')
            writer = csv.DictWriter(out, fieldnames=('load_number', 'container_id',
                'whole_container_estimate', 'cost_currency', 'cost_status', 'quote_json', 'pricing_notice'))
            writer.writeheader()
            for load in result['loads']:
                price = load['pricing']
                writer.writerow(single._safe_csv_row({'load_number': load['load_number'],
                    'container_id': load['container']['id'], 'whole_container_estimate': price['amount'],
                    'cost_currency': price['currency'], 'cost_status': price['status'],
                    'quote_json': json.dumps(price['quote'], ensure_ascii=False),
                    'pricing_notice': price['notice']}))
            content, mime = out.getvalue(), 'text/csv; charset=utf-8'
        else:
            fields = ['load_number', 'loading_order', 'loading_path_status', 'status', 'reason', 'item_id', 'source_item_id', 'name',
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
                'planning_selected_method': result['planning'].get('equipment_mode') or ('watcher_trial' if watcher.get('status') == 'adopted' else 'baseline'),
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
                        'status': 'placed', 'reason': '', 'container_id': load['container']['id'],
                        'equipment_json':json.dumps(load['container'], ensure_ascii=False),
                        'loading_path_notice': load['loading_preview']['notice'],
                        'planning_envelope_json': json.dumps(item.get('planning_envelope_mm', {})),
                        'allowances_json': json.dumps(load.get('allowances', {}), ensure_ascii=False),
                        'cost_currency': load['pricing']['currency'], 'cost_status': load['pricing']['status']}))
            for item in result['unplaced']:
                writer.writerow(single._safe_csv_row({**item, **common, 'load_number': '', 'status': 'unplaced',
                    'allowances_json': json.dumps(single._allowances_data(request.POST) or {}),
                    'cost_status': 'unpriced', 'loading_path_notice': 'No loading sequence for unassigned cargo.'}))
            content, mime = out.getvalue(), 'text/csv; charset=utf-8'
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
