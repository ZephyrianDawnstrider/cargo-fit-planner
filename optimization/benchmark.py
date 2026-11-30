"""Fixed synthetic packing comparisons. No booking or dispatch claims."""
from functools import lru_cache
from time import perf_counter_ns

from .manual_layout import validate_manual_layout
from .multi_container import pack_multiple
from .packing_watch import pack_with_watch

METHODS = (("volume", "Volume-first (current)"),
           ("footprint", "Footprint-first (trial)"))
# Regression examples deliberately select a win, a loss, and a tie; not a sample.
CASES = (
    ("Wide crates", ((1300,1700,400),(2000,1100,2000),(1000,900,1600),(1700,1300,1800),
                      (800,1500,1300),(2600,1400,900),(2100,1500,400),(2100,1200,700),
                      (1000,1800,600),(1800,1100,600))),
    ("Tall and wide mix", ((2500,1300,500),(2200,1800,1000),(3100,1200,400),(1500,1700,600),
                           (1200,1900,900),(3000,1300,400),(1100,1500,400),(900,2000,1300),
                           (2400,1500,1900),(2500,700,800))),
    ("Mixed crates", ((3100,1000,500),(1800,2100,2100),(2400,1900,1300),(1700,1400,1100),
                       (2300,800,800),(800,700,600),(1900,700,700),(2100,900,2000))),
)


def fixture(dimensions):
    return [dict(item_id=f"D{i}", name=f"Crate {i}", length_mm=l, width_mm=w,
                 height_mm=h, weight_kg=80, orientation="yaw", floor_only=True, stackable=False)
            for i, (l, w, h) in enumerate(dimensions, 1)]


def run_method(items, method):
    start = perf_counter_ns()
    plan = pack_multiple(items, "20std", max_containers=2, _item_order=method)
    elapsed = (perf_counter_ns() - start) / 1_000_000
    source = {item["item_id"]: item for item in items}
    identities = []
    for load in plan["loads"]:
        edits = [{k: unit[k] for k in ("item_id", "x", "y", "z", "rotation_deg")} for unit in load["placed"]]
        for edit in edits:
            for axis in ("x", "y", "z"):
                if int(edit[axis]) != edit[axis]:
                    raise ValueError("Nonintegral packing coordinate")
                edit[axis] = int(edit[axis])
        # Revalidate emitted placements through the existing manual-layout validator.
        validate_manual_layout(load, edits, source_items=[source[e["item_id"]] for e in edits])
        identities.extend(e["item_id"] for e in edits)
    identities.extend(item["item_id"] for item in plan["unplaced"])
    if sorted(identities) != sorted(source):
        raise ValueError("Planner did not account for each source unit exactly once")
    return dict(placed=plan["totals"]["placed_count"], remaining=plan["totals"]["unplaced_count"],
                containers=plan["planning"]["used_containers"], checks=plan["planning"]["candidate_checks_used"],
                packing_ms=round(elapsed, 2))


def run_examples():
    return [dict(name=name, total=len(dims), dimensions=dims,
                 results=[dict(label=label, **run_method(fixture(dims), method)) for method, label in METHODS],
                 watcher=pack_with_watch(fixture(dims))["watcher"])
            for name, dims in CASES]


@lru_cache(maxsize=1)
def fixed_examples():
    return run_examples()


if __name__ == "__main__":
    import json
    print(json.dumps(run_examples(), indent=2))
