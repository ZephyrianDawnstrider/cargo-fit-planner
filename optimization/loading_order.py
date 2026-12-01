"""Find bounded, static floor-plane paths without changing a packing result."""
from math import isfinite

MAX_COLLISION_CHECKS = 75_000
NOTICE = ('Geometry preview only: centered end doors and a level staging floor are assumed. '
          'Cargo stays upright and moves straight in or shifts sideways once at its final depth. '
          'Touching faces is allowed. Real access, handling clearance, equipment, '
          'securing and transport safety are not verified.')
MESSAGES = {
    'checked': 'Numbered order found within the geometric model.',
    'stacked': 'No preview: this load contains stacked cargo. Lifting and support during motion are not modeled.',
    'allowances': 'No preview: movement with positive clearance allowances is not checked.',
    'no_path': 'No full route found using straight insertion and one sideways shift. Other routes may exist.',
    'work_limit': 'No preview: the collision-check limit was reached before a full route could be checked.',
    'invalid': 'No preview: the layout or door measurements could not be verified.',
}


class _Limit(Exception):
    pass


def _overlap(a, b):
    return a[0] < b[1] and b[0] < a[1] and a[2] < b[3] and b[2] < a[3]


def _clear(rect, obstacles, budget):
    for other in obstacles:
        if budget[0] == 0:
            raise _Limit
        budget[0] -= 1
        if _overlap(rect, other):
            return False
    return True


def _route(box, obstacles, length, door_lo, door_hi, door_height, budget):
    x, y, dx, dy, dz = (box[k] for k in ('x', 'y', 'dx', 'dy', 'dz'))
    lo, hi = door_lo, door_hi-dy
    if lo > hi or dz > door_height:
        return None
    # For fixed orientation the admissible lane can change only at door
    # boundaries, the target lane or an edge of one of the parked rectangles.
    edges = sorted({lo, hi, y, *(edge for r in obstacles for edge in (r[3], r[2]-dy))},
                   key=lambda lane: (abs(lane-y), lane))
    for lane in edges:
        if (lo <= lane <= hi
                and _clear((x, length, lane, lane+dy), obstacles, budget)
                and (lane == y or _clear((x, x+dx, min(y,lane), max(y,lane)+dy), obstacles, budget))):
            waypoints = [[length, lane], [x, lane]]
            if lane != y:
                waypoints.append([x, y])
            return waypoints
    return None


def loading_order(load, *, check_limit=MAX_COLLISION_CHECKS):
    budget = [check_limit]

    def output(status, **data):
        return dict(status=status, message=MESSAGES[status], notice=NOTICE,
                    collision_checks=check_limit-budget[0], steps=[], **data)

    if load.get('allowances'):
        return output('allowances')
    try:
        placed = load['placed']
        if any(b['z'] != 0 for b in placed):
            return output('stacked')
        inside, door = (load['container'][key] for key in ('inside_mm', 'door_mm'))
        length, width, height = (inside[k] for k in ('length', 'width', 'height'))
        dw, dh = door['width'], door['height']
        if (not placed or len(placed) > 100
                or not all(type(v) in (int,float) and isfinite(v) and 0 < v <= 100_000
                           for v in (length, width, height, dw, dh)) or dw > width or dh > height):
            return output('invalid')
        parked = {}
        for box in placed:
            ident = box['item_id']
            x, y, dx, dy, dz = (box[k] for k in ('x', 'y', 'dx', 'dy', 'dz'))
            if (not isinstance(ident, str) or not ident or ident in parked
                    or not all(type(v) in (int,float) and isfinite(v) for v in (x,y,dx,dy,dz))
                    or min(x,y) < 0 or min(dx,dy,dz) <= 0
                    or x+dx > length or y+dy > width or dz > height):
                return output('invalid')
            rect = (x, x+dx, y, y+dy)
            if not _clear(rect, (v[1] for v in parked.values()), budget):
                return output('invalid')
            parked[ident] = box, rect
        door_lo = (width-dw)/2
        # Work backward: a unit whose removal is clear can always be last.
        # Removing it cannot block any other unit's route. Reverse the steps.
        removed = []
        while parked:
            for ident, (box, _) in sorted(parked.items(), key=lambda p: (-p[1][1][1],p[0])):
                others = [r for k, (_, r) in parked.items() if k != ident]
                points = _route(box, others, length, door_lo, door_lo+dw, dh, budget)
                if points:
                    removed.append(dict(item_id=ident, name=box.get('name', ''), dx=box['dx'], dy=box['dy'], waypoints=points))
                    del parked[ident]
                    break
            else:
                return output('no_path')
        result = output('checked', length=length, width=width, door_lo=door_lo, door_hi=door_lo+dw)
        result['steps'] = [dict(step, number=i) for i, step in enumerate(reversed(removed), 1)]
        return result
    except _Limit:
        return output('work_limit')
    except (KeyError, TypeError, OverflowError, ValueError):
        return output('invalid')
