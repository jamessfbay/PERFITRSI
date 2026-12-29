"""Generate label-free inputs, freeze predictions, then score in a separate process."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import random
import secrets
import subprocess
from urllib.request import Request, urlopen

from native_rsi import verified_native

ROOT = Path(__file__).resolve().parents[1]
REV = "9ee07bd481feebf959a6b59d61ea57bdcf30964d"
SOURCE = "https://raw.githubusercontent.com/suzgunmirac/BIG-Bench-Hard/" + REV + "/bbh/"
FILES = {
    "boolean_expressions": "ea6c754ec005e2d3f2d085d349a740f593b5764f32ea4638ffed4cfc0061b12a",
    "causal_judgement": "6e8bca44dd402008ed41c07a3d0a1d5e7b03db7001a7e002fcdf4c60985ea081",
    "dyck_languages": "3f9badedf15c2be1ce53d94fdf016299bb30ba231ef087ab9f51a7ed6d0bdc25",
    "multistep_arithmetic_two": "c9d5a6433c9b78256422a15c78463949c8bec8d85607aa28b52d7234ad4a8595",
    "sports_understanding": "63ca262858f6176864515cd8cf53cdaa40839ebecc155b726d77930855d167bf",
    "word_sorting": "2a6132d2c99f00d0d2eb1113ac6b4a918bd969d863c48749210d969713db8d43",
}
RULES = {
    "boolean_expressions": ("boolean/v1", "", "True or False"),
    "multistep_arithmetic_two": ("integer/v1", "", "one integer"),
    "dyck_languages": ("brackets/v1", "Complete the rest of the sequence, making sure that the parentheses are closed properly. Input: ", "the missing closing brackets separated by spaces"),
    "word_sorting": ("ascii-sort/v1", "Sort the following words alphabetically: List: ", "the sorted words separated by spaces"),
    "sports_understanding": ("general/v1", "", "yes or no"),
    "causal_judgement": ("general/v1", "", "yes or no"),
}
MODEL = "9ed150d4367e68df0ac8e1540f6ddc65b42d0ee26378329d1ecbca60f93fc5f8"
PARAMS = dict(temperature=0, seed=42, max_tokens=160, cache_prompt=False)


def digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def new_cases(seed):
    rng = random.Random(seed)
    for i in range(25):
        a, b, c, d, e = (rng.randrange(-99, 100) for _ in range(5))
        yield "multistep_arithmetic_two", f"({a} - {b} * {c}) + ({d} * {e}) =", str(a-b*c+d*e)
        x, y, z = [bool(rng.getrandbits(1)) for _ in range(3)]
        expr, value = f"not ({x} and {y}) or {z}", not (x and y) or z
        for _ in range(i+2):
            operand = bool(rng.getrandbits(1))
            if rng.getrandbits(1):
                expr, value = f"not ({expr}) and {operand}", not value and operand
            else:
                expr, value = f"({expr}) or not {operand}", value or not operand
        yield "boolean_expressions", expr+" is", str(value)
        pairs = [rng.choice(["()", "[]", "<>", "{}"]) for _ in range(i+4)]
        prompt = " ".join([p[0] for p in pairs]+[p[1] for p in pairs[-2:][::-1]])
        yield "dyck_languages", RULES["dyck_languages"][1]+prompt, " ".join(p[1] for p in pairs[:-2][::-1])
        words = ["".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=6)) for _ in range(9)]
        yield "word_sorting", RULES["word_sorting"][1]+" ".join(words), " ".join(sorted(words))


def dataset(root, seed, labels=False, fetch=False):
    rows = {}
    for subject, expected in FILES.items():
        path = root / "raw" / (subject+".json")
        if not path.exists() and fetch:
            with urlopen(SOURCE + path.name, timeout=60) as response:
                raw = response.read(1000000)
            check(sha256(raw).hexdigest() == expected, "download mismatch")
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(raw)
        raw = path.read_bytes()
        check(sha256(raw).hexdigest() == expected, "dataset changed")
        pool = json.loads(raw)["examples"]
        # First two examples were used for format inspection. Exclude matching inputs.
        excluded = {r["input"] for r in pool[:2]}
        indices = sorted(range(2,len(pool)), key=lambda i: digest([seed, subject, i]))
        count = 30 if RULES[subject][0] == "general/v1" else 60
        for i in indices:
            row = pool[i]
            if row["input"] in excluded:
                continue
            excluded.add(row["input"])
            rows[f"bbh/{subject}/{i}"] = row["target"] if labels else row["input"]
            count -= 1
            if not count:
                break
        check(count == 0, "short sample")
    for i, (subject, prompt, target) in enumerate(new_cases(seed)):
        rows[f"fresh/{subject}/{i}"] = target if labels else prompt
    check(len(rows)==400, "unexpected input count")
    return rows


def route(binary, inputs, seed):
    tasks = {}
    for k, prompt in inputs.items():
        contract, prefix, _ = RULES[k.split("/")[1]]
        if not prompt.startswith(prefix):
            contract, prefix = "general/v1", ""
        tasks[k] = dict(contract=contract, input=prompt[len(prefix):])
    doc = dict(schema="perfit-rsi-exact-route/v1", session_id=seed, tasks=tasks,
               fallback_sha256=digest([MODEL,PARAMS,inputs,RULES,sha256(Path(__file__).read_bytes()).hexdigest()]))
    out = json.loads(subprocess.check_output([binary, "exact-route", "-"], input=json.dumps(doc), text=True))
    local = {item["task"]:item["answer"] for item in out["answered"]}
    check(set(local).isdisjoint(t["task"] for t in out["next"]) and
          set(local).union(t["task"] for t in out["next"]) == inputs.keys(), "incomplete plan")
    return out["plan_sha256"], local


def predict(key, text, auth):
    form = RULES[key.split("/")[1]][2]
    prompt = f"Return only the final answer ({form}), with no explanation.\n{text}"
    body = dict(messages=[dict(role="user",content=prompt)], **PARAMS)
    req = Request("http://127.0.0.1:18546/v1/chat/completions",
                  headers={"Authorization": "Bearer "+auth,"Content-Type":"application/json"},
                  data=json.dumps(body).encode())
    with urlopen(req,timeout=120) as response:
        out = json.load(response)
    usage = out["usage"]
    check(usage["prompt_tokens"]>0 and usage["completion_tokens"]>=0, "missing usage")
    return dict(answer=out["choices"][0]["message"]["content"], prompt=usage["prompt_tokens"],
                completion=usage["completion_tokens"])


def collect(root, binary, model, seed, fetch):
    check(sha256(model.read_bytes()).hexdigest()==MODEL, "wrong GGUF")
    inputs = dataset(root, seed, fetch=fetch)
    plan, local = route(binary, inputs, seed)
    auth = (root/"local.key").read_text().strip()
    path = root/(seed+".jsonl")
    header = dict(seed=seed, plan=plan, inputs=digest(inputs), local=digest(local))
    if not path.exists():
        path.write_text(json.dumps(header)+"\n")
    lines = path.read_text().splitlines()
    check(json.loads(lines[0])==header,"plan changed")
    seen = set()
    for line in lines[1:]:
        k, _ = json.loads(line)
        check(k in inputs and k not in seen,"duplicate or unknown case")
        seen.add(k)
    # All local decisions are fixed before the first model output. Shared fallback draw.
    with path.open("a") as file:
        for k in sorted(inputs):
            if k not in seen:
                record = predict(k,inputs[k],auth)
                file.write(json.dumps([k,record])+"\n")
                file.flush()
                seen.add(k)
                if len(seen)%25 == 0:
                    print("completed",len(seen),flush=True)
    print("prediction_sha256",sha256(path.read_bytes()).hexdigest())


def summary(records):
    n = len(records)
    paid = [r for r in records if not r["local"]]
    out = dict(n=n, local=n-len(paid), calls=len(paid),
               direct_correct=sum(r["a"] for r in records), routed_correct=sum(r["b"] for r in records),
               overrides=sum(r["a"] and not r["b"] for r in records),
               fixes=sum(r["b"] and not r["a"] for r in records))
    for metric in ("prompt","completion"):
        out[metric]=[sum(r[metric] for r in rows) for rows in [records,paid]]
    direct,routed = [sum(pair) for pair in zip(out["prompt"],out["completion"])]
    out["token_savings_pct"]=round(100*(1-routed/direct),4)
    out["met"]=out["overrides"]==0 and 2*routed<=direct and 2*len(paid)<=n
    return out


def score(root,binary,seed,expected):
    path=root/(seed+".jsonl")
    raw=path.read_bytes()
    check(sha256(raw).hexdigest()==expected,"predictions must match frozen hash")
    lines=raw.splitlines()
    inputs=dataset(root,seed)
    plan,local=route(binary,inputs,seed)
    check(json.loads(lines[0])==dict(seed=seed,plan=plan,inputs=digest(inputs),local=digest(local)),"plan mismatch")
    refs=dict(json.loads(line) for line in lines[1:])
    check(refs.keys()==inputs.keys() and len(lines)==len(inputs)+1,"missing or repeated predictions")
    keys=dataset(root,seed,labels=True)
    records={}
    for k,v in refs.items():
        def norm(text):
            return ("".join(text.split()) if "/dyck_languages/" in k else " ".join(text.split())).lower()
        a=norm(v["answer"])==norm(keys[k])
        b=norm(local.get(k,v["answer"]))==norm(keys[k])
        records[k]=dict(a=a,b=b,local=k in local,prompt=v["prompt"],completion=v["completion"])
    groups={grp:summary([v for k,v in records.items() if k.startswith(grp+"/")])
            for grp in ["bbh","fresh"]+sorted({k.rsplit("/",1)[0] for k in records})}
    balanced=[]
    for subject in FILES:
        balanced.extend([records[k] for k in inputs if k.startswith("bbh/"+subject+"/")][:30])
    groups["balanced"]=summary(balanced)
    print(json.dumps(dict(source=SOURCE, model=MODEL, seed=seed, predictions_sha256=expected,
                          plan_sha256=plan,groups=groups,records=records),indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary",type=Path)
    parser.add_argument("mode",choices=["seed","collect","score"])
    parser.add_argument("--seed")
    parser.add_argument("--fetch",action="store_true")
    parser.add_argument("--model",type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--root",type=Path,default=ROOT/"target/blind")
    args=parser.parse_args()
    binary=verified_native(args.binary)
    if args.mode=="seed":
        print(secrets.token_hex(16))
    else:
        check(args.seed and len(args.seed)==32 and all(c in "0123456789abcdef" for c in args.seed),"invalid seed")
        if args.mode=="collect":
            collect(args.root,binary,args.model,args.seed,args.fetch)
        else:
            score(args.root,binary,args.seed,args.sha256)
