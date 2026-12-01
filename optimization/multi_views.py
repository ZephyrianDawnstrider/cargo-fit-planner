"""Stateless sequential multi-container planning and authoritative exports."""
import csv
import io
import json
import re
from decimal import Decimal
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
SNAPSHOT_FIELDS = (*INPUT_FIELDS, *MIX_FIELDS, *MEASURED_FIELDS)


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
        profiles = []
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
            profiles.append({'name':values['name'],'inside_mm':{k:dimensions[k] for k in ('length','width','height')},
                             'door_mm':{k:dimensions[f'door_{k}'] for k in ('width','height')},
                             'max_payload_kg':payload,'dimensions_source':{'kind':'user_measurement','reference':values['reference']}})
    elif raw:
        if len(raw)>8192:
            raise ValueError('Measured equipment list is too large.')
        try:
            profiles = json.loads(raw)
        except (ValueError, RecursionError):
            raise ValueError('Measured equipment must be a JSON list of complete profiles.') from None
        if not isinstance(profiles,list) or len(profiles)>3:
            raise ValueError('Enter at most three measured dry-box profiles.')
    else:
        profiles = []
    for index, profile in enumerate(profiles,1):
        _equipment('custom_dry',profile)
        catalog[f'measured_{index}'] = ('custom_dry',profile)
    return catalog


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
    from .multi_container import pack_equipment_mix, select_equipment_mix
    catalog = _equipment_catalog(data)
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
    recommended = select_equipment_mix(items,usable,max_containers=limit,allowances=allowances)
    if requested:
        plan = pack_equipment_mix(items,usable,requested,allowances=allowances)
        plan['planning'].update(candidate_budget=100000, candidate_checks_used=(
            recommended['planning']['candidate_checks_used']+25000-plan['planning'].pop('candidate_checks_remaining')))
        plan['planning']['recommended'] = _mixed_summary(recommended)
        plan['planning']['planned_mix'] = list(requested)
    else:
        plan = recommended
        plan['planning']['planned_mix'] = [load['equipment_key'] for load in plan['loads']]
    plan['planning'].update(equipment_mode='alternative' if requested else 'automatic',
        notice='Best of the tested dry-box schedules: most units placed, then fewer containers, then less nominal inside volume. This bounded search cannot prove an optimum, cheapest freight, or transport approval.',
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
    snapshot.update(container_id='auto', max_containers='5')
    if data is not None:
        snapshot.update(container_id='20std', max_containers='5' if data.get('container_id')=='auto' else '2')
        snapshot.update({field: data.get(field, snapshot[field]) for field in SNAPSHOT_FIELDS})
    measured = [
        [{'name':f'box_{n}_{k}', 'label':label, 'value':snapshot[f'box_{n}_{k}'],
          'numeric':k not in ('name','reference')} for k,label in MEASURED_LABELS.items()]
        for n in range(1,4)
    ]
    return {'snapshot': snapshot, 'profiles': CONTAINERS.values(), 'measured_forms':measured,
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
                context['mix_snapshot'] = {k:v for k,v in context['snapshot'].items() if k not in MIX_FIELDS}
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
