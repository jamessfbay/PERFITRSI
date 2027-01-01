from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from tools.replication import audit, gate_id, pin, register, record, trial_receipt


def seal(event):
    for role in ("parent","child"):
        for trial in event[role]["runs"]:
            trial["receipt"]=trial_receipt(event,role,trial)


def fixture():
    plan=dict(root=pin("root"),learner=pin("KEE"),start_model=pin("start"),objective=pin("task"),
              evaluator=pin("review"),cost_meter=pin("meter"),gate=gate_id(),stopping="first_hold",
              budget=100,seeds=[7,17,27],registered_at=10,families=[])
    for g in range(3):
        panels=[]
        for j in range(2):
            t=20+g*30+j*10
            rows=[[pin([t,i]),pin(["week",t,i%10]),pin(["doc",t,i])] for i in range(100)]
            panels.append(dict(id=pin(t),opens=t,closes=t+3,reviewer=pin(["review",j]),rows=rows))
        plan["families"].append(dict(train=[[pin("a"),pin("b"),pin("c")]],settled=5,panels=panels))
    lock=pin(plan)
    events=[]
    parent=plan["root"]
    for g,f in enumerate(plan["families"]):
        child=pin(["child",g])
        family=pin([lock,g])
        reads=[dict(id=child,inputs=[parent,pin(f["train"])])]
        events.append(dict(kind="freeze",reads=reads,reads_sha256=pin(reads),at=15+g*30,previous=pin(events[-1]) if events else lock,
                           family=family,parent=parent,child=child))
        for q in f["panels"]:
            def arm(algo,wins):
                runs=[dict(seed=seed,fit=70,evaluation=10,search=15,retries=0,
                           hits=[[r[0],int(i<50+wins)] for i,r in enumerate(q["rows"])]) for seed in plan["seeds"]]
                return dict(algorithm=algo,train=pin(f["train"]),evaluator=plan["evaluator"],objective=plan["objective"],
                            cost_meter=plan["cost_meter"],budget=100,start_model=plan["start_model"],runs=runs)
            events.append(dict(kind="score",at=q["closes"]+1,previous=pin(events[-1]),family=family,
                               panel=pin(q),reviewer=q["reviewer"],parent=arm(parent,0),child=arm(child,10+g)))
            seal(events[-1])
        parent=child
    return plan,events,lock


class ReplicationTests(unittest.TestCase):
    def test_synthetic_lineage(self):
        p,e,k=fixture()
        self.assertEqual(audit(p,e[:2],k)["completed"],0)
        self.assertEqual(audit(p,e[:3],k)["completed"],1)
        self.assertEqual(audit(p,e,k)["decision"],"offline_replicated")
        self.assertFalse(audit(p,e,k)["production_authorized"])
        self.assertEqual(audit(p,e+e[:1],k)["reason"],"look_limit")

    def test_reject(self):
        p,e,k=fixture()
        for field,value in (("fit",101),("seed",8),("search",16),("hits",[]),("retries",-1)):
            sample=e[1]["child"]["runs"][0]
            original=sample[field]
            sample[field]=value
            self.assertEqual(audit(p,e[:2],k)["decision"],"hold")
            sample[field]=original
        for trial in e[8]["child"]["runs"]:
            trial["hits"][61][1]=0
        seal(e[8])
        self.assertEqual(audit(p,e,k)["reason"],"efficiency")
        p["families"][2]["train"][0]=p["families"][0]["panels"][0]["rows"][0]
        self.assertEqual(audit(p,[],pin(p))["reason"],"training_overlap")

    def test_seed_regression_and_receipt_reuse(self):
        p,e,k=fixture()
        trial=e[1]["child"]["runs"][2]
        trial["hits"][0][1]=0
        seal(e[1])
        self.assertEqual(audit(p,e,k)["reason"],"paired_gate")
        trial["receipt"]=e[1]["parent"]["runs"][0]["receipt"]
        self.assertEqual(audit(p,e,k)["reason"],"reused_receipt")

    def test_indirect_exposure(self):
        p,e,k=fixture()
        for source in (p["families"][2]["panels"][1]["rows"][77][2],pin("unaccounted")):
            summary=dict(id=pin("summary"),inputs=[source])
            child=dict(id=e[0]["child"],inputs=[p["root"],pin(p["families"][0]["train"]),summary["id"]])
            reads=[summary,child]
            e[0].update(reads=reads,reads_sha256=pin(reads))
            self.assertEqual(audit(p,e,k)["reason"],"untrusted_input")

    def test_cost_and_summary_leaks(self):
        p,e,k=fixture()
        runs=e[1]["child"]["runs"]
        runs[0]["search"]+=5
        runs[1]["search"]-=5
        seal(e[1])
        self.assertEqual(audit(p,e,k)["reason"],"higher_seed_cost")
        rows=p["families"][2]["panels"][1]["rows"]
        for key in (pin(rows),pin(rows[0])):
            nodes=[dict(id=key,inputs=[p["root"]]),e[0]["reads"][-1]]
            e[0].update(reads=nodes,reads_sha256=pin(nodes))
            self.assertEqual(audit(p,e,k)["reason"],"contaminated_node")
        p["families"][0]["panels"][0]["reviewer"]=e[0]["child"]
        lock=pin(p)
        e[0].update(previous=lock,family=pin([lock,0]))
        self.assertEqual(audit(p,e[:1],lock)["reason"],"self_review")

    def test_replay_canonical_and_bad_family_head(self):
        p,e,k=fixture()
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"log"
            register(path,p,k)
            head=k
            hits=e[-1]["child"]["runs"][0]["hits"]
            hits[0]=tuple(hits[0])
            for event in e:
                state=record(path,p,k,head,event)
                head=state["head"]
            self.assertEqual(state,record(path,p,k,head))
            self.assertEqual(state["decision"],"offline_replicated")
            path=Path(tmp)/"bad"
            register(path,p,k)
            bad=dict(e[0],family=pin("unexpected"))
            state=record(path,p,k,k,bad)
            self.assertEqual(state["decision"],"hold")
            self.assertEqual(state["head"],pin(bad))
            path.write_bytes(path.read_bytes().splitlines(keepends=True)[0])
            with self.assertRaisesRegex(ValueError,"custody"):
                record(path,p,k,state["head"])

    def test_receipt_binds_every_charge_and_hit(self):
        for role in ("parent","child"):
            for key in ("search","fit","evaluation","retries","hits"):
                p,e,k=fixture()
                trial=e[-1][role]["runs"][0]
                if key=="hits":
                    trial[key][62][1]=1
                else:
                    trial[key]+=1
                self.assertEqual(audit(p,e,k)["reason"],"receipt_drift")
        p,e,k=fixture()
        e[-1]["at"]+=1
        self.assertEqual(audit(p,e,k)["reason"],"receipt_drift")

    def test_seed_decline_blocks_rising_aggregate(self):
        p,e,k=fixture()
        for i,event in enumerate(e):
            event["previous"]=pin(e[i-1]) if i else k
            if event["kind"]=="score":
                for r,wins in zip(event["child"]["runs"],[(14,10,10),(12,12,12),(10,14,14)][i//3]):
                    for j,hit in enumerate(r["hits"]):
                        hit[1]=int(j<50+wins)
                seal(event)
        state=audit(p,e,k)
        self.assertEqual(state["decision"],"hold")
        self.assertEqual(state["reason"],"seed_efficiency")
        self.assertEqual(state["completed"],1)
        trend=[r["increased"] for r in state["seed_efficiency"] if r["seed"]==7 and r["panel"]==1]
        self.assertEqual(trend,[None,False])

    def test_equal_seed_efficiency_is_not_growth(self):
        p,e,k=fixture()
        for trial in e[5]["child"]["runs"][:1]:
            trial["hits"][60][1]=0
        seal(e[5])
        state=audit(p,e[:6],k)
        self.assertEqual(state["reason"],"seed_efficiency")
        self.assertEqual(state["completed"],1)

    def test_legacy_policy_pin_rejected(self):
        from hashlib import sha256
        from tools import meta_gate
        p,_,_=fixture()
        p["gate"]=sha256(Path(meta_gate.__file__).read_bytes()).hexdigest()
        self.assertEqual(audit(p,[],pin(p))["reason"],"protocol_drift")

    def test_no_retry(self):
        p,e,k=fixture()
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"log"
            register(path,p,k)
            with self.assertRaises(FileExistsError):
                register(path,p,k)
            head=record(path,p,k,k,e[0])["head"]
            with self.assertRaisesRegex(ValueError,"custody"):
                record(path,p,k,k)
            bad={**e[1],"child":e[1]["parent"]}
            result=record(path,p,k,head,bad)
            self.assertEqual(result["decision"],"hold")
            self.assertEqual(record(path,p,k,result["head"],e[1])["decision"],"hold")
            self.assertEqual(len(path.read_bytes().splitlines()),3)
