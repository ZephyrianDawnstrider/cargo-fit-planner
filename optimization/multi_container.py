"""Bounded sequential identical-equipment preview, not an optimal fleet plan.

A unit occurs exactly once across loads[].placed and top-level unplaced. Failed
attempts are not duplicated in each load. No global cargo centroid is meaningful
across separate equipment, so centres are reported per load only.
"""
from copy import deepcopy
from decimal import Decimal
from itertools import combinations
from .packing import pack_items, _validate_items, _hold_summary, MAX_CANDIDATE_CHECKS_PER_PACK
from .stuffing import adjusted_payload_kg, adjusted_volume_mm3, assess, qualifying_loads
from .allowances import _settings, _active, _equipment, _transform, _restore

MAX_CONTAINERS = 5
NOTICE = ('Sequential identical-equipment packing heuristic, not a minimum-container or utilization optimum. '
          'At most five nonempty loads and 100 expanded units, sharing one 100000-candidate search budget. '
          'Dangerous goods and temperature-controlled cargo are held once for manual review, never retried. '
          'Customer allocations are not supported in multi-container mode. Existing upright geometry, '
          'declared stacking limits and allowance limitations still apply; no transport-safety approval, live tariff or booking.')


def pack_multiple(items, container_id='20std', *, custom_profile=None, max_containers=2,
                  allocation=None, allowances=None, _item_order="volume",
                  _max_candidate_checks=None, stuffing_config=None):
    if type(max_containers) is not int or not 1 <= max_containers <= MAX_CONTAINERS:
        raise ValueError('max_containers must be an integer from 1 to 5')
    if allocation is not None:
        raise ValueError('Customer allocations are not supported in multi-container planning')
    original = _validate_items(items)
    container = _equipment(container_id, custom_profile)
    config = _settings(allowances)
    positive = _active(config)
    # Validate allowances/equipment even when all units will be held.
    if positive:
        _transform(original, container, config)
    originals = {p['item_id']: p for p in original}
    pending = original
    loads, final_unplaced = [], []
    if _max_candidate_checks is None:
        _max_candidate_checks = MAX_CANDIDATE_CHECKS_PER_PACK
    if type(_max_candidate_checks) is not int or not 0 <= _max_candidate_checks <= MAX_CANDIDATE_CHECKS_PER_PACK:
        raise ValueError('Invalid candidate budget')
    budget = [_max_candidate_checks]
    stop_reason = 'all_eligible_cargo_placed'
    order_options = {} if _item_order == "volume" else {"_item_order": _item_order}
    if stuffing_config is not None:
        order_options["_volume_capacity_mm3"] = int(adjusted_volume_mm3(container, stuffing_config))
        order_options["_payload_capacity_grams"] = int(adjusted_payload_kg(container, stuffing_config) * 1000)
        if positive:
            # Tolerance envelopes govern geometry; volume utilization uses measured cargo.
            order_options["_measured_volume_mm3"] = {
                item["item_id"]: item["length_mm"] * item["width_mm"] * item["height_mm"] for item in original
            }
    def place(cargo):
        if positive:
            transformed, profile = _transform(cargo, container, config)
            packed = pack_items(transformed, 'custom_dry', custom_profile=profile, _candidate_budget=budget, **order_options)
            return _restore(packed, cargo, container, config)
        return pack_items(cargo, container_id, custom_profile=custom_profile, _candidate_budget=budget, **order_options)

    def terminal(unit):
        # Cumulative limits can be resolved in another box; impossible envelope, excess unit weight, or holds cannot.
        return (unit['reason'] in ('manual_compliance_hold', 'temperature_control_manual_hold',
                                   'door_or_container_dimensions') or unit['weight_kg'] > container['max_payload_kg'])

    while pending and len(loads) < max_containers:
        packed = place(pending)
        if (stuffing_config is not None and budget[0] and packed['placed']
                and assess(packed, stuffing_config)['status'] != 'qualifies'
                and any(not terminal(unit)
                        and unit['length_mm'] * unit['width_mm'] * unit['height_mm'] <= order_options['_volume_capacity_mm3']
                        and int(round(unit['weight_kg'] * 1000)) <= order_options['_payload_capacity_grams']
                        for unit in packed['unplaced'])):
            # One alternative per underfilled box, charged to the same geometric search budget.
            # Leave the skipped unit eligible for the next box only if the new layout qualifies.
            skipped = packed['placed'][0]['item_id']
            trial = place([unit for unit in pending if unit['item_id'] != skipped])
            if trial['placed'] and assess(trial, stuffing_config)['status'] == 'qualifies':
                trial['unplaced'].append({**originals[skipped], 'reason': 'deferred_for_qualifying_load'})
                packed = trial
        retry = []
        for unit in packed['unplaced']:
            if terminal(unit):
                final_unplaced.append(unit)
            else:
                retry.append(unit)
        if packed['placed']:
            number = len(loads) + 1
            load = deepcopy(packed)
            load['load_number'] = number
            for unit in load['placed']:
                unit['load_number'] = number
            load['unplaced'] = []
            load['readiness'] = 'packing_preview_only'
            load['totals'].update(input_count=len(load['placed']), unplaced_count=0,
                                  manual_compliance_hold_count=0, temperature_control_manual_hold_count=0,
                                  manual_review_hold_count=0)
            loads.append(load)
        if not retry:
            pending = []
            break
        if not packed['placed']:
            stop_reason = 'no_progress' if budget[0] else 'candidate_budget_exhausted'
            final_unplaced.extend(retry)
            pending = []
            break
        if budget[0] == 0:
            stop_reason = 'candidate_budget_exhausted'
            final_unplaced.extend(retry)
            pending = []
            break
        if len(loads) == max_containers:
            stop_reason = 'container_limit_reached'
            final_unplaced.extend(retry)
            pending = []
            break
        # Restore authoritative allowed orientation/handling, never reuse the
        # chosen orientation or reason metadata as next-load input rules.
        pending = [originals[p['item_id']] for p in retry]
    if final_unplaced and stop_reason == 'all_eligible_cargo_placed':
        stop_reason = 'no_retryable_cargo' if loads else 'no_eligible_cargo_fit'
    hold = _hold_summary(final_unplaced)
    placed = [p for load in loads for p in load['placed']]
    result = {'container': deepcopy(container), 'loads': loads, 'unplaced': final_unplaced,
              'readiness': hold['readiness'],
              'planning': {'notice': NOTICE.replace('100000-candidate', f'{_max_candidate_checks}-candidate'), 'requested_container_limit': max_containers,
                           'used_containers': len(loads), 'candidate_budget': _max_candidate_checks,
                           'candidate_checks_used': _max_candidate_checks-budget[0],
                           'stop_reason': stop_reason},
              'totals': {'input_count': len(original), 'placed_count': len(placed),
                         'unplaced_count': len(final_unplaced),
                         **{k:v for k,v in hold.items() if k!='readiness'},
                         'placed_weight_kg': sum(int(round(p['weight_kg']*1000)) for p in placed)/1000,
                         'placed_volume_m3': sum(p['dx']*p['dy']*p['dz'] for p in placed)/1e9}}
    if positive:
        result['allowances'] = {'config': config, 'notice': 'Each load uses its own floor-only allowance preview.'}
        result['totals']['placed_envelope_volume_m3'] = sum(load['totals']['placed_envelope_volume_m3'] for load in loads)
    return result


def pack_equipment_mix(items, catalog, schedule, *, allowances=None, budget=25000, stuffing_config=None):
    """Repack once through a measured or published dry-box inventory."""
    original = _validate_items(items)
    pending = original
    loads, remaining = [], []
    last_unresolved = {}
    stop = 'all_eligible_cargo_placed'
    for code in schedule:
        if not pending:
            break
        if budget <= 0:
            stop = 'candidate_budget_exhausted'
            break
        container_id, custom = catalog[code]
        result = pack_multiple(pending, container_id, custom_profile=custom, max_containers=1,
                               allowances=allowances, _max_candidate_checks=budget, stuffing_config=stuffing_config)
        budget -= result['planning']['candidate_checks_used']
        if result['loads']:
            load = result['loads'][0]
            number = len(loads)+1
            load.update(load_number=number, equipment_key=code)
            for placed in load['placed']:
                placed['load_number'] = number
            loads.append(load)
        unresolved = {}
        catalog_label = result['container']['name']
        for item in result['unplaced']:
            if item['reason'] in ('manual_compliance_hold','temperature_control_manual_hold'):
                remaining.append(item)
            else:
                unresolved[item['item_id']] = {
                    **item,
                    'last_attempt': {'equipment': catalog_label, 'reason': item['reason']},
                }
        if unresolved and not budget:
            stop = 'candidate_budget_exhausted'
        pending = [p for p in pending if p['item_id'] in unresolved]
        last_unresolved = unresolved
    if pending:
        if stop != 'candidate_budget_exhausted':
            stop = 'equipment_mix_exhausted'
        for item in pending:
            rejected = last_unresolved.get(item['item_id'], item)
            remaining.append({**rejected, 'reason':stop})
    elif remaining:
        stop = 'no_retryable_cargo'
    hold = _hold_summary(remaining)
    placed = [p for load in loads for p in load['placed']]
    return {
        'container': None, 'loads': loads, 'unplaced': remaining, 'readiness': hold['readiness'],
        'planning': {'stop_reason': stop, 'requested_container_limit': len(schedule), 'used_containers': len(loads),
                     'candidate_checks_remaining': budget},
        'totals': {'input_count':len(original),'placed_count':len(placed),'unplaced_count':len(remaining),
                   **{k:v for k,v in hold.items() if k!='readiness'},
                   'placed_weight_kg':sum(int(round(p['weight_kg']*1000)) for p in placed)/1000,
                   'placed_volume_m3':sum(p['dx']*p['dy']*p['dz'] for p in placed)/1e9},
    }


TARGET_UTILIZATION = 95.0
EFFICIENCY_TOLERANCE = 2.0  # percentage points per measure, not an optimization guarantee


def mix_metrics(result, trip_rates=None, stuffing_config=None):
    loads, totals = result['loads'], result['totals']
    volume = sum(_nominal_mm3(load['container']) for load in loads)/1e9
    payload = sum(load['container']['max_payload_kg'] for load in loads)
    volume_pct = totals['placed_volume_m3']/volume*100 if volume else None
    payload_pct = totals['placed_weight_kg']/payload*100 if payload else None
    rates = trip_rates or {}
    eligible = qualifying_loads(result, stuffing_config) if stuffing_config is not None else loads
    known = bool(eligible) and all(load['equipment_key'] in rates for load in eligible)
    cents = int(sum(rates[load['equipment_key']] for load in eligible)+Decimal('0.5')) if known else None
    return {'volume_pct':volume_pct,'payload_pct':payload_pct,'inside_volume_m3':volume,
            'payload_capacity_kg':payload,'unused_volume_m3':max(0,volume-totals['placed_volume_m3']),
            'trip_cost_cents':cents, 'qualifying_units':sum(len(load['placed']) for load in eligible)}


def _nominal_mm3(profile):
    inner = profile['inside_mm']
    return inner['length']*inner['width']*inner['height']


def _rank_mixes(candidates, rates, goal, stuffing_config=None):
    def gaps(m):
        return tuple(abs(m[key]-TARGET_UTILIZATION) if m[key] is not None else 100
                     for key in ('volume_pct','payload_pct'))
    def efficiency(entry):
        diffs = gaps(entry[2])
        return sum(gap*gap for gap in diffs),max(diffs),len(entry[1]['loads']),entry[0]
    qualifying = max(metrics['qualifying_units'] for _,_,metrics in candidates)
    candidates = [entry for entry in candidates if entry[2]['qualifying_units'] == qualifying]
    count = max(r['totals']['placed_count'] for _,r,_ in candidates)
    group = [entry for entry in candidates if entry[1]['totals']['placed_count']==count]
    efficient = min(group,key=efficiency)
    assigned = lambda entry:frozenset(p['item_id'] for load in entry[1]['loads'] for p in load['placed'])
    originals = assigned(efficient)
    def qualified_ids(entry):
        return (frozenset(p['item_id'] for load in qualifying_loads(entry[1], stuffing_config) for p in load['placed'])
                if stuffing_config is not None else assigned(entry))
    original_qualified = qualified_ids(efficient)
    bound = gaps(efficient[2])
    like_for_like = [entry for entry in group if assigned(entry)==originals and qualified_ids(entry)==original_qualified
                     and all(a <= b+EFFICIENCY_TOLERANCE+1e-9 for a,b in zip(gaps(entry[2]),bound))]
    costs = [entry for entry in like_for_like if entry[2]['trip_cost_cents'] is not None]
    least_cost = min(costs,key=lambda entry:(entry[2]['trip_cost_cents'],efficiency(entry))) if costs else None
    base_cost = efficient[2]['trip_cost_cents']
    can_consolidate = [entry for entry in like_for_like if len(entry[1]['loads']) < len(efficient[1]['loads'])
                       and (base_cost is None or (entry[2]['trip_cost_cents'] is not None and entry[2]['trip_cost_cents']<=base_cost))]
    fewer = min(can_consolidate,key=lambda entry:(len(entry[1]['loads']),efficiency(entry))) if can_consolidate else None
    recommended = fewer or efficient
    selected = {'efficiency':efficient,'fewer':fewer,'cost':least_cost}.get(goal) or recommended
    options = [('efficiency',efficient)]
    if fewer: options.append(('fewer',fewer))
    if rates and least_cost: options.append(('cost',least_cost))
    return selected, options


def select_equipment_mix(items, catalog, *, max_containers, allowances=None, budget=75000,
                         trip_rates=None, goal='', stuffing_config=None):
    """Compare bounded dry-box candidates, favoring qualifying cargo first."""
    volumes = {c:_nominal_mm3(_equipment(*profile)) for c,profile in catalog.items()}
    sizes = sorted(catalog, key=lambda c:(volumes[c], c))
    schedules = [(c,)*max_containers for c in sizes]
    if max_containers > 1 and len(sizes)>1:
        pairs = (list(combinations(sizes,2)) if len(items)<=30 else
                 list(dict.fromkeys([*zip(sizes,sizes[1:]),(sizes[0],sizes[-1])])))
        for small,big in pairs:
            for big_count in sorted({1,max_containers-1}):
                schedules.append((big,)*big_count+(small,)*(max_containers-big_count))
    if max_containers >= 3 and len(sizes)>=3:
        triples = (list(combinations(sizes,3)) if len(items)<=30 else
                   list(dict.fromkeys([*zip(sizes,sizes[1:],sizes[2:]),(sizes[0],sizes[len(sizes)//2],sizes[-1])])))
        for small,medium,big in triples:
            schedules.append((big,medium)+(small,)*(max_containers-2))
    schedules = list(dict.fromkeys(schedules))
    share = budget//len(schedules)
    remaining = budget
    candidates = []
    for index, schedule in enumerate(schedules):
        this_budget = min(2*share,remaining) if index == len(schedules)-1 else share
        result = pack_equipment_mix(items,catalog,schedule,allowances=allowances,budget=this_budget,stuffing_config=stuffing_config)
        remaining -= this_budget-result['planning'].pop('candidate_checks_remaining')
        candidates.append((index,result,mix_metrics(result,trip_rates,stuffing_config)))
    selected,options = _rank_mixes(candidates,trip_rates,goal,stuffing_config)
    _,chosen,metrics = selected
    chosen['planning'].update(candidate_budget=budget,candidate_checks_used=budget-remaining,
                              equipment_schedules_tested=len(schedules), goal=goal if any(key==goal for key,_ in options) else '',
                              efficiency=metrics, target_pct=TARGET_UTILIZATION,
                              consolidation_tolerance_pp=EFFICIENCY_TOLERANCE,
                              comparison_options=[{'goal':key,'count':len(result['loads']),
                                  'current':selected[0]==index,
                                  'equipment':[load['container']['name'] for load in result['loads']],
                                  **data} for key,(index,result,data) in options],
                              fully_priced_candidates=sum(meta['trip_cost_cents'] is not None for _,_,meta in candidates))
    return chosen
