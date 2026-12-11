"""Paired estimate of success difference and total cost per verified success."""
import argparse
import json
import math
import random
from pathlib import Path


def read(path):
    episodes = {}
    for line in Path(path).read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        key = (row["protocol"], row["task"], row["seed"])
        if key in episodes or type(row["success"]) is not bool:
            raise ValueError("duplicate episode or invalid outcome")
        cost = row["cost_usd"]
        if type(cost) not in (int,float) or not math.isfinite(cost) or cost < 0:
            raise ValueError("each episode requires a measured finite cost")
        episodes[key] = (int(row["success"]),cost)
    return episodes


def summarize(candidate,reference,margin,reps=10000):
    if not candidate or candidate.keys()!=reference.keys() or not 0 < margin < 1:
        raise ValueError("provide matched runs and a prespecified noninferiority margin")
    keys = sorted(candidate)
    strata = {}
    for key in keys:
        strata.setdefault(key[:2],[]).append(candidate[key][0]-reference[key][0])
    rng = random.Random(2026)
    def avg(xs): return sum(xs)/len(xs)
    draws = sorted(avg([avg(rng.choices(group,k=len(group))) for group in strata.values()]) for _ in range(reps))
    cost_strata = {}
    for key in keys:
        cost_strata.setdefault(key[:2],[]).append(candidate[key][1]-reference[key][1])
    costs = sorted(avg([avg(rng.choices(group,k=len(group))) for group in cost_strata.values()]) for _ in range(reps))
    def cps(rows):
        successes = sum(outcome for outcome,cost in rows.values())
        return sum(cost for outcome,cost in rows.values())/successes if successes else None
    lower = draws[int(.05*reps)]
    return dict(pairs=len(keys),delta=avg([avg(v) for v in strata.values()]),
                lower_one_sided_95=lower,margin=margin,upper_one_sided_95_cost=costs[int(.95*reps)],
                candidate_cost_per_success=cps(candidate),reference_cost_per_success=cps(reference))


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("candidate");p.add_argument("reference");p.add_argument("--margin",type=float,required=True)
    a=p.parse_args()
    print(json.dumps(summarize(read(a.candidate),read(a.reference),a.margin),indent=2))
