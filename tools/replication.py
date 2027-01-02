"""Offline comparison of frozen learning algorithms. External custody of roots is required."""
from collections import Counter
import fcntl
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from . import meta_gate as gate


def encode(v):
    return json.dumps(v,sort_keys=True,allow_nan=False,separators=(",",":")).encode()


def pin(v):
    return sha256(encode(v)).hexdigest()


def require(ok,why):
    if not ok:
        raise ValueError(why)


def digest(x):
    return type(x) is str and re.fullmatch("[a-f0-9]{64}",x)


def positive(x):
    return type(x) is int and x>0


def gate_id():
    # Include the campaign rules. A journal registered under the old
    # aggregate-only policy cannot be upgraded by replaying its receipts.
    return pin(["replication/v2", sha256(Path(__file__).read_bytes()).hexdigest(),
                sha256(Path(gate.__file__).read_bytes()).hexdigest()])


def identities(rows):
    require(type(rows) is list and rows and all(type(r) is list and len(r)==3
            and all(map(digest,r)) for r in rows),"identity")
    keys = [set(col) for col in zip(*rows)]
    require(len(keys[0]) == len(keys[2]) == len(rows),"duplicate_case_or_source")
    return keys


def validate(plan):
    return _validate(plan, gate_id())


def _validate(plan, required_gate):
    require(all(digest(plan[k]) for k in ("root","objective","evaluator","start_model","learner","cost_meter")),
            "unbound_plan")
    require(plan["gate"]==required_gate and plan["stopping"]=="first_hold","protocol_drift")
    require(positive(plan["registered_at"]) and positive(plan["budget"]),"budget")
    seeds = plan["seeds"]
    require(type(seeds) is list and len(seeds)>=3 and len(set(seeds))==len(seeds)
            and all(map(positive,seeds)),"seeds")
    require(type(plan["families"]) is list and len(plan["families"])==3,"family_limit")
    test, dev, panels = [set() for _ in range(3)], [set() for _ in range(3)], set()
    last = plan["registered_at"]
    for f in plan["families"]:
        require(len(f["panels"])==2 and positive(f["settled"]) and f["settled"]<=last,"data_order")
        for seen,keys in zip(dev,identities(f["train"])):
            seen.update(keys)
        reviewers={plan["learner"]}
        for q in f["panels"]:
            require(positive(q["opens"]) and positive(q["closes"]) and last<q["opens"]<q["closes"],"panel_order")
            last=q["closes"]
            require(digest(q["reviewer"]) and q["reviewer"] not in reviewers,"reviewer")
            reviewers.add(q["reviewer"])
            require(digest(q["id"]) and q["id"] not in panels,"panel_reuse")
            panels.add(q["id"])
            rows=q["rows"]
            for seen,keys in zip(test,identities(rows)):
                require(seen.isdisjoint(keys),"panel_overlap")
                seen.update(keys)
            groups=Counter(r[1] for r in rows)
            require(len(rows)>=gate.MIN_CASES and len(groups)>=gate.MIN_GROUPS
                    and min(groups.values())>=gate.MIN_GROUP_CASES,"support")
    require(all(a.isdisjoint(b) for a,b in zip(dev,test)),"training_overlap")
    # Every summary and its upstream inputs must be accounted for. Unknown
    # dependencies and cycles fail closed. The reviewer authenticates read logs.
    reserved = panels.union(*test)
    for family in plan["families"]:
        for panel in family["panels"]:
            reserved.update((pin(panel),pin(panel["rows"])))
            reserved.update(pin(row) for row in panel["rows"])
    return reserved


def check_reads(event,plan,family,reserved):
    allowed = {plan["start_model"],plan["objective"],event["parent"],pin(family["train"])}
    allowed.update(row[2] for row in family["train"])
    require(allowed.isdisjoint(reserved),"contaminated_origin")
    nodes = event["reads"]
    require(type(nodes) is list and nodes and nodes[-1]["id"]==event["child"],"missing_read_log")
    for node in nodes:
        key,inputs = node["id"],node["inputs"]
        require(digest(key) and key not in allowed and key not in reserved,"contaminated_node")
        require(type(inputs) is list and inputs and all(digest(i) and i in allowed for i in inputs),"untrusted_input")
        allowed.add(key)
    require(event["parent"] in nodes[-1]["inputs"] and pin(family["train"]) in nodes[-1]["inputs"],
            "missing_parent_or_training")
    require(event["reads_sha256"]==pin(nodes),"read_log_drift")


def trial_receipt(event,role,trial):
    """Content commitment only. The external reviewer must authenticate it."""
    scope={k:v for k,v in event.items() if k not in ("parent","child")}
    config={k:v for k,v in event[role].items() if k!="runs"}
    evidence={k:v for k,v in trial.items() if k!="receipt"}
    return pin(["trial/v1",scope,role,config,evidence])


def check_run(event,role,algorithm,plan,family,panel,receipts):
    run=event[role]
    require(run["algorithm"]==algorithm and run["train"]==pin(family["train"])
            and all(run[k]==plan[k] for k in ("start_model","evaluator","cost_meter","objective")),"run_binding")
    require(positive(run["budget"]) and run["budget"]==plan["budget"],"budget")
    require([r["seed"] for r in run["runs"]]==plan["seeds"],"seed_order")
    costs=[]
    for trial in run["runs"]:
        require(positive(trial["seed"]) and positive(trial["fit"]) and positive(trial["evaluation"])
                and all(type(trial[k]) is int and trial[k]>=0 for k in ("search","retries")),"unmetered")
        cost=sum(trial[k] for k in ("fit","evaluation","search","retries"))
        require(cost<=plan["budget"],"compute_budget")
        costs.append(cost)
        proof=trial["receipt"]
        require(digest(proof) and proof not in receipts,"reused_receipt")
        require(proof==trial_receipt(event,role,trial),"receipt_drift")
        receipts.add(proof)
        require(all(type(v) is list and len(v)==2 for v in trial["hits"])
                and [v[0] for v in trial["hits"]]==[row[0] for row in panel["rows"]],"alignment")
    return costs


def _initial(lock, *, diagnostics=True):
    state=dict(decision="hold",production_authorized=False,l5_verified=False,
               head=lock,completed=0)
    if diagnostics:
        state.update(reports=[],seed_efficiency=[])
    return state


def audit(plan,events,lock):
    state=_initial(lock)
    try:
        require(pin(plan)==lock,"plan_drift")
        _replay(state,plan,events,lock,validate(plan))
    except (ValueError,TypeError,KeyError,IndexError,OverflowError,AttributeError) as e:
        state["reason"]=str(e) if type(e) is ValueError else "malformed"
    return state


def _replay(state,plan,events,lock,reserved,accept=None):
    """Shared paired rules. Each protocol verifies its own plan and genesis first."""
    require(type(events) is list and len(events)<=9,"look_limit")
    parent, previous, last = plan["root"],[Fraction(0)]*2,plan["registered_at"]
    visited, receipts = {parent},set()
    by_seed={}
    for index,event in enumerate(events):
        generation, stage = divmod(index,3)
        family = plan["families"][generation]
        prior=state["head"]
        state["head"]=pin(event)
        require(event["previous"]==prior and event["family"]==pin([lock,generation]),"history")
        at=event["at"]
        require(positive(at) and at>last,"event_order")
        last=at
        if stage==0:
            child=event["child"]
            require(event["kind"]=="freeze" and event["parent"]==parent and digest(child)
                    and child not in visited,"inheritance")
            require(family["settled"]<at<family["panels"][0]["opens"],"late_freeze")
            require(all(q["reviewer"] not in (parent,child) for q in family["panels"]),"self_review")
            check_reads(event,plan,family,reserved)
            if accept is not None:
                accept(index)
            visited.add(child)
            continue
        q=family["panels"][stage-1]
        require(event["kind"]=="score" and event["panel"]==pin(q) and event["reviewer"]==q["reviewer"]
                and at>q["closes"],"scope")
        require(stage==2 or at<family["panels"][1]["opens"],"late_first_score")
        before = check_run(event,"parent",parent,plan,family,q,receipts)
        after = check_run(event,"child",child,plan,family,q,receipts)
        require(all(b<=a for a,b in zip(before,after,strict=True)),"higher_seed_cost")
        # A structurally valid look must be durable before judging its hits.
        if accept is not None:
            accept(index)
        groups=[row[1] for row in q["rows"]]
        wins=0
        increasing=True
        for a,b,cost in zip(event["parent"]["runs"],event["child"]["runs"],after,strict=True):
            report=gate.evaluate([v[1] for v in a["hits"]],[v[1] for v in b["hits"]],groups)
            if "reports" in state:
                state["reports"].append(report)
            require(report["decision"]=="replicate","paired_gate")
            # All seeds must succeed. Never count seeds as new independent cases.
            require(6*gate._sign_tail(report["winning_groups"],report["losing_groups"])<=gate.FAMILY_ALPHA,
                    "campaign_significance")
            net=report["wins"]-report["losses"]
            wins+=net
            key=(stage,b["seed"])
            score=Fraction(net,len(groups)*cost)
            prev=by_seed.get(key)
            increased=None if prev is None else score>prev
            increasing = increasing and increased is not False
            if "seed_efficiency" in state:
                state["seed_efficiency"].append(dict(generation=generation+1,panel=stage,seed=b["seed"],
                    score=str(score),increased=increased))
            by_seed[key]=score
        gain=Fraction(wins,len(groups)*sum(after))
        require(gain>previous[stage-1],"efficiency")
        require(increasing,"seed_efficiency")
        previous[stage-1]=gain
        if stage==2:
            parent=child
            state["completed"]+=1
    state["decision"]="offline_replicated" if len(events)==9 else ("freeze","first_panel","independent_panel")[len(events)%3]


def register(path,plan,lock):
    require(audit(plan,[],lock)["decision"]=="freeze","invalid_plan")
    _create(path,lock)


def _append(f,raw):
    start=f.seek(0,2)
    try:
        if f.write(raw+b"\n") != len(raw)+1:
            raise OSError("short journal write")
        f.flush()
        os.fsync(f.fileno())
    except OSError:
        # No new score has been judged. Restore the previous complete prefix
        # if the filesystem still permits it.
        f.truncate(start)
        os.fsync(f.fileno())
        raise


def _create(path,header):
    path=os.fspath(path)
    raw=encode(header)
    with open(path,"xb") as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX)
            _append(f,raw)
        except OSError:
            if os.path.samestat(os.fstat(f.fileno()),os.lstat(path)):
                os.unlink(path)
            raise


def _read(f,header):
    require(f.readline()==encode(header)+b"\n","wrong_journal")
    events=[]
    for line in f:
        row=json.loads(line)
        require(line==encode(row)+b"\n","damaged_journal")
        events.append(row)
    return events


def record(path,plan,lock,expected_head,event=None):
    with open(path,"r+b") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        events=_read(f,lock)
        state=audit(plan,events,lock)
        require(state["head"]==expected_head,"custody_mismatch")
        if event is None or state["decision"] in ("hold","offline_replicated"):
            return state
        require(event["previous"]==expected_head,"stale_submission")
        raw=encode(event)
        canonical=json.loads(raw)
        require(encode(canonical)==raw,"ambiguous_input")
        _append(f,raw)
        return audit(plan,events+[canonical],lock)
