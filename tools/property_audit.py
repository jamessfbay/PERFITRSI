"""Paired contrasts with fixed property capacity. Development only."""
from math import fsum, isfinite


def summarize(rows, interval):
    if [r["month"] for r in rows] != list(range(2016*12+8,2017*12+6)):
        raise ValueError("incomplete ten-month panel")
    result = {}
    for arm in ("baseline","static","recent","long","adaptive","specialist","blend"):
        fixed, shared = [], []
        totals = {}
        for hotel in ("City","Resort"):
            slots, hits = [], []
            for r in rows:
                s = r["arms"][arm]["fixed"][hotel]
                cap = r["arms"]["baseline"]["fixed"][hotel]["slots"]
                if not (isfinite(cap) and 0 <= s["hits"] <= cap+1e-10 and s["slots"] == cap):
                    raise ValueError("unpaired quota")
                slots.append(cap)
                hits.append(s["hits"])
            totals[hotel] = dict(slots=fsum(slots),hits=fsum(hits))
        for r in rows:
            sample = r["arms"][arm]
            if abs(fsum(v["slots"] for v in sample["fixed"].values())-sample["shared"]["slots"])>1e-10:
                raise ValueError("capacity drift")
            fixed.append(fsum(v["hits"] for v in sample["fixed"].values()))
            shared.append(sample["shared"]["hits"])
        slots = [r["arms"][arm]["shared"]["slots"] for r in rows]
        contrasts = {}
        for reference in ("baseline","long","adaptive"):
            diff = [x-fsum(v["hits"] for v in r["arms"][reference]["fixed"].values())
                    for x,r in zip(fixed,rows,strict=True)]
            leave = [(fsum(diff)-d)/(sum(slots)-n) for d,n in zip(diff,slots,strict=True)]
            contrasts[reference] = dict(extra=fsum(diff),wins=sum(d>1e-10 for d in diff),
                interval=interval(diff,slots), leave_one_out=[min(leave),max(leave)])
        brier = fsum(r["cases"]*r["arms"][arm]["brier"] for r in rows)/sum(r["cases"] for r in rows)
        result[arm] = dict(fixed=fsum(fixed),shared=fsum(shared),hotels=totals,slots=sum(slots),
                           precision=fsum(fixed)/sum(slots),brier=brier,vs=contrasts)
    return result
