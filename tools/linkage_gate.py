"""Label-free upper bound and paired review for single-predecessor recovery."""


def compare(gate, groups, sizes, controls, candidate, answers=None):
    if not groups or set(controls) != {"latest","sale_date","parent"}:
        raise ValueError("controls")
    for size, choice in zip(sizes,candidate,strict=True):
        if type(size) is not int or not 2 <= size <= 64 or type(choice) is not int or not 0 <= choice < size:
            raise ValueError("invalid choice")
    if answers is not None:
        for size, target in zip(sizes,answers,strict=True):
            if type(target) is not int or not -1 <= target < size:
                raise ValueError("invalid target")
    # In the most favorable outcome each proposed filing is the true one.
    # A shared prediction cannot yield an additional correct answer.
    gold = candidate if answers is None else answers
    if len(groups)!=len(gold):
        raise ValueError("unaligned groups")
    rows = {}
    for name,baseline in controls.items():
        if any(type(i) is not int or not 0 <= i < n for i,n in zip(baseline,sizes,strict=True)):
            raise ValueError("invalid control")
        before = [int(x==y) for x,y in zip(baseline,gold,strict=True)]
        after = [int(x==y) for x,y in zip(candidate,gold,strict=True)]
        report = gate.evaluate(before,after,groups)
        if report["decision"]=="replicate" and 6*gate._sign_tail(
                report["winning_groups"],report["losing_groups"]) > gate.FAMILY_ALPHA:
            report["blockers"].append("campaign_significance")
            report["decision"] = "hold"
        rows[name] = report
    possible = all(r["decision"]=="replicate" for r in rows.values())
    if answers is None:
        # Never serialize synthetic outcomes or significance as measurements.
        rows = {key: dict(max_wins=r["wins"], max_winning_groups=r.get("winning_groups",0),
                          blockers=r["blockers"]) for key,r in rows.items()}
    decision = ("eligible_to_score" if answers is None else "request_replication") if possible else "hold"
    return dict(decision=decision, comparisons=rows, scored=answers is not None,
                production_authorized=False,l5_verified=False)


def capacity(masks, groups, parent, answers):
    """After scoring development only. Upper bounds, never export rule suggestions.

    At every step a conjunction selects the first document satisfying it or
    preserves a previous prediction. If an earlier document matches everything
    the target matches, no sequence of such steps can recover the target.
    """
    blocked = dict(absent=0,dominated=0,too_wide=0)
    reachable = 0
    affected = set()
    for xs,g,old,y in zip(masks,groups,parent,answers,strict=True):
        if (not xs or any(type(m) is not int or not 0<=m<32768 for m in xs)
                or type(old) is not int or type(y) is not int or not 0<=old<len(xs)
                or not -1<=y<len(xs) or not g):
            raise ValueError("invalid development row")
        if y==old:
            continue
        if y==-1:
            blocked["absent"]+=1
            continue
        if y>0:
            target = xs[y]
            if any(m & target == target for m in xs[:y]):
                blocked["dominated"]+=1
                continue
            # Enumerate only subsets present on the actual target.
            subset = target
            while subset:
                if subset.bit_count()<=3 and not any(m & subset == subset for m in xs[:y]):
                    break
                subset = (subset-1) & target
            if not subset:
                blocked["too_wide"]+=1
                continue
        # Returning to the latest filing is allowed in this optimistic bound.
        reachable += 1
        affected.add(g)
    return dict(blocked=blocked,possible_corrections=reachable,possible_groups=len(affected))
