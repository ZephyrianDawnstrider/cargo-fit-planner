"""An opt-in, bounded comparison of two deterministic packing orders."""
from collections import Counter

from .manual_layout import validate_manual_layout
from .multi_container import pack_multiple
from .packing import _hold_summary, _validate_items
from .stuffing import qualifying_loads

WATCH_CHECKS = 20_000
MESSAGES = {
    'adopted': 'Footprint-first placed more units and passed independent layout checks.',
    'adopted_qualifying': 'Footprint-first put more units into boxes meeting both targets and passed independent layout checks.',
    'no_gain': 'Footprint-first did not improve the qualifying-first packing result. Kept the original plan.',
    'nothing_to_retry': 'No packing leftovers to retry. Special-handling holds stay on hold.',
    'allowances_not_supported': 'Kept the original plan. This comparison does not yet independently verify positive clearance allowances.',
    'budget_exhausted': 'The trial reached its search limit. Kept the original plan.',
    'time_limit': 'The trial did not finish. Kept the original plan.',
    'invalid_trial': 'The trial did not pass independent checks. Kept the original plan.',
}


def validate_plan(plan, items, max_containers, equipment):
    source = {p['item_id']: p for p in _validate_items(items)}
    if plan['container'] != equipment or len(plan['loads']) > max_containers:
        raise ValueError('Equipment or container cap changed')
    seen = Counter()
    for number, load in enumerate(plan['loads'], 1):
        if (load['container'] != equipment or load['load_number'] != number
                or not load['placed'] or load['unplaced']):
            raise ValueError('Invalid load envelope or numbering')
        edits = []
        for unit in load['placed']:
            ident = unit['item_id']
            seen[ident] += 1
            if unit['load_number'] != number:
                raise ValueError('Invalid unit load number')
            edit = {key: unit[key] for key in ('item_id', 'x', 'y', 'z', 'rotation_deg')}
            for axis in ('x', 'y', 'z'):
                if type(edit[axis]) not in (int, float) or int(edit[axis]) != edit[axis]:
                    raise ValueError('Invalid coordinate')
                edit[axis] = int(edit[axis])
            edits.append(edit)
        validated = validate_manual_layout(load, edits, source_items=[source[e['item_id']] for e in edits])
        if (any(any(unit[k] != checked[k] for k in ('dx', 'dy', 'dz', 'supported_cargo_kg'))
                for unit, checked in zip(load['placed'], validated['placed']))
                or validated['totals'] != load['totals']):
            raise ValueError('Derived placement data does not match validation')
    placed = sum(seen.values())
    for unit in plan['unplaced']:
        ident = unit['item_id']
        seen[ident] += 1
        rules = source[ident]
        expected = ('manual_compliance_hold' if rules['is_dg'] else
                    'temperature_control_manual_hold' if rules['requires_temperature_control'] else None)
        if (any(unit.get(key) != value for key, value in rules.items()) or
                (expected is not None and unit['reason'] != expected)):
            raise ValueError('Leftover eligibility or cargo metadata changed')
    hold_summary = _hold_summary(plan['unplaced'])
    if (plan['readiness'] != hold_summary.pop('readiness') or
            any(plan['totals'][k] != v for k, v in hold_summary.items())):
        raise ValueError('Hold totals do not match')
    if (seen != Counter(source.keys()) or plan['totals']['input_count'] != len(source)
            or plan['totals']['placed_count'] != placed
            or plan['totals']['unplaced_count'] != len(plan['unplaced'])
            or plan['planning']['used_containers'] != len(plan['loads'])):
        raise ValueError('Cargo units not accounted for exactly once')
    return placed


def pack_with_watch(items, container_id='20std', *, max_containers=2, **options):
    items = list(items)
    baseline = pack_multiple(items, container_id, max_containers=max_containers, **options)
    result = baseline
    meta = dict(baseline_placed=baseline['totals']['placed_count'], baseline_containers=len(baseline['loads']),
                trial_placed=None, trial_containers=None, trial_checks=None, trial_budget=WATCH_CHECKS)
    if baseline.get('allowances'):
        status = 'allowances_not_supported'
    elif not any(p['reason'] not in ('manual_compliance_hold', 'temperature_control_manual_hold',
                                  'door_or_container_dimensions') and
                 p['weight_kg'] <= baseline['container']['max_payload_kg'] for p in baseline['unplaced']):
        status = 'nothing_to_retry'
    else:
        try:
            trial = pack_multiple(items, container_id, max_containers=max_containers, **options,
                                  _item_order='footprint', _max_candidate_checks=WATCH_CHECKS)
            checks = trial['planning']['candidate_checks_used']
            meta['trial_checks'] = checks
            if checks >= WATCH_CHECKS or trial['planning']['stop_reason'] == 'candidate_budget_exhausted':
                status = 'budget_exhausted'
            else:
                count = validate_plan(trial, items, max_containers, baseline['container'])
                meta.update(trial_placed=count, trial_containers=len(trial['loads']))
                config = options.get('stuffing_config')
                gain = 0
                if config is not None:
                    gain = (sum(len(load['placed']) for load in qualifying_loads(trial, config))
                            - sum(len(load['placed']) for load in qualifying_loads(baseline, config)))
                status = ('adopted_qualifying' if gain > 0 else
                          'adopted' if gain == 0 and count > meta['baseline_placed'] else 'no_gain')
                if status in ('adopted', 'adopted_qualifying'):
                    result = trial
        except TimeoutError:
            status = 'time_limit'
        except (ValueError, TypeError, KeyError, OverflowError):
            status = 'invalid_trial'
    meta.update(status=status, message=MESSAGES[status], added_units=result['totals']['placed_count']-meta['baseline_placed'],
                selected_containers=len(result['loads']))
    result['watcher'] = meta
    return result
