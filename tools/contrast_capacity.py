"""Necessary conditions only. No labels, statistical successes or promotion."""


def inspect(gate, windows, signatures):
    if (len(windows)!=6 or not signatures or any(not group for group in windows.values())):
        raise ValueError("expected six nonempty windows and at least one strategy")
    result = {}
    for name,positions in windows.items():
        if any(type(i) is not int or i<0 or not isinstance(g,str) or not g for i,g in positions.items()):
            raise ValueError("invalid position or group")
        result[name] = dict(max_changes=0,union_cases=0,union_groups=0)
    all_indices = {i for window in windows.values() for i in window}
    if len(all_indices)!=sum(map(len,windows.values())):
        raise ValueError("overlapping windows")
    union = set()
    for signature in signatures:
        changes = {i for i,j in signature}
        if (len(signature)!=len(changes) or not changes<=all_indices or any(
                type(i) is not int or type(j) is not int or not 0<=j<64 for i,j in signature)):
            raise ValueError("invalid changes")
        union.update(changes)
        for name,positions in windows.items():
            row = result[name]
            row["max_changes"] = max(row["max_changes"],len(changes.intersection(positions)))
    for name,positions in windows.items():
        changed = union.intersection(positions)
        groups = {positions[i] for i in changed}
        result[name].update(union_cases=len(changed),union_groups=len(groups),
            union_impossible=(len(changed)<gate.MIN_DISCORDANT
                              or 6*gate._sign_tail(len(groups),0)>gate.FAMILY_ALPHA))
    return dict(windows=result,individual_count_insufficient=any(
                v["max_changes"]<gate.MIN_DISCORDANT for v in result.values()),
                union_impossible=any(v["union_impossible"] for v in result.values()),
                scored=False,production_authorized=False,l5_verified=False)
