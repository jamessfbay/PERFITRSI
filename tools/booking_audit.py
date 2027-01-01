"""Descriptive comparison of the ten development cohorts at fixed daily capacity."""
import math


def summarize(rows, interval):
    if len(rows)!=10 or [r["month"] for r in rows]!=list(range(2016*12+8,2017*12+6)):
        raise ValueError("ten consecutive months required")
    slots = [r["daily"]["baseline"]["slots"] for r in rows]
    if any(type(n) is not int or n<=0 for n in slots):
        raise ValueError("capacity")
    total = sum(slots)
    result = {}
    for arm in ("baseline","static","recent","long","adaptive"):
        samples = [r["daily"][arm] for r in rows]
        if any(s["slots"]!=n or not 0<=s["hits"]<=n for s,n in zip(samples,slots,strict=True)):
            raise ValueError("unpaired capacity")
        hits = math.fsum(s["hits"] for s in samples)
        result[arm] = dict(slots=total,hits=hits,precision=hits/total,false_positives=total-hits,
            brier=math.fsum(r["monthly"][arm]["brier"]*r["cases"] for r in rows)/sum(r["cases"] for r in rows),
            hotels={h:{m:math.fsum(s["by_hotel"][h][m] for s in samples) for m in ("hits","slots")}
                    for h in ("City","Resort")})
    for arm in ("baseline","static","recent","long"):
        deltas = [r["daily"]["adaptive"]["hits"]-r["daily"][arm]["hits"] for r in rows]
        result[arm]["adaptive_comparison"] = dict(interval=interval(deltas,slots),
            extra_hits=math.fsum(deltas),wins=sum(d>0 for d in deltas),losses=sum(d<0 for d in deltas))
    return result
