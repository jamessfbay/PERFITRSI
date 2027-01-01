"""Diagnostic for simultaneous per-case non-regression at fixed review capacity.

A correct baseline decision forces the candidate to agree on that case. A
positive selected by any baseline is mandatory. A negative rejected by any
baseline cannot be selected. These restrictions define an interval of possible
queue sizes. The distance to it is the exact minimum number of distinct cases
on which some baseline must be harmed, even with perfect outcome information.
This function never returns a promotion decision or a proposed assignment.
"""


def capacity_bound(labels, queues, slots):
    if (type(labels) is not list or not labels or any(type(y) is not int or y not in (0,1) for y in labels)
            or type(slots) is not int or not 0 <= slots <= len(labels) or not queues
            or any(type(q) is not set or len(q)!=slots
                   or any(type(i) is not int or not 0<=i<len(labels) for i in q) for q in queues)):
        raise ValueError("expected aligned binary outcomes and fixed-size baseline index sets")
    positive = {i for i,y in enumerate(labels) if y}
    common = set.intersection(*queues)
    mandatory = len(positive & set.union(*queues))
    maximum = len(positive | common)
    return {"slots":slots, "shared_slots":len(common), "mandatory":mandatory, "maximum":maximum,
            "minimum_regressed_cases":max(mandatory-slots, slots-maximum, 0)}
