"""Second round. Daily strict-prefix elections, then month-end horizon scoring."""
import json
import os
from concurrent.futures import ProcessPoolExecutor
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_equity import (END,SYMBOL,MarketStore,ASSETS,aligned,freeze_sessions,aggregate,
    trace_engine,POLICY,choose,recursive_pool,unified_pool,forests,attach,rescore,ranked,score,top,csv_bytes)
from scenarios import evaluate,advance,ballot,identity

ROOT=Path(__file__).resolve().parents[1]
FOCUS="2026-03-31"
PRIOR=json.loads((ROOT/"docs/0.12.0-stock.json").read_bytes())


def compute(raw,events,period,levels,daily,detail=False):
    known=raw[-1].end_time
    bars=aggregate(raw,period,known,events)
    _,_,pool=trace_engine(bars,raw,events,25,POLICY,SYMBOL,known,())
    local=choose(recursive_pool(unified_pool(bars,pool),daily),daily)
    old=rescore(attach(local,levels,period),enabled=())
    active=[r for r in old if r["status"]=="ACTIVE"]
    new=evaluate(active,daily,levels,period)
    ordered=ranked(new)
    assert all(r["score"]==round(sum(r["score_terms"].values()),7) for r in new)
    assert all(r["score_terms"]["risk_decay"]==o["score_terms"]["risk_decay"] for r,o in zip(new,active))
    b=ballot(ordered,daily)
    oldtop=top(active)
    joint=top(evaluate(active,daily,levels,period,use_contrast=False)) if detail else None
    third=top(evaluate(active,daily,levels,period,use_joint=False)) if detail else None
    leader=ordered[0] if ordered else {}
    return dict(ballot=b,old=oldtop,joint=joint,contrast_only=third,contrast=leader.get("contrast"),
                changed=sum(abs(x["score_terms"]["cross_frame"]-y["score_terms"]["cross_frame"])>1e-6
                            for x,y in zip(active,new)),resolved=sum(r["score_terms"]["third_c"]<0 for r in ordered),
                explanations=[dict(id=identity(r),score=r["score"],terms=r["score_terms"],test=r["contrast"])
                              for r in ordered[:4]] if detail else [])


def init(tape,ledger):
    global RAW,EVENTS
    RAW,EVENTS=tape,ledger


def worker(task):
    index,end_month=task
    raw=RAW[:index+1]
    day=str(raw[-1].day)
    known=raw[-1].end_time
    raw,events=freeze_sessions(raw,known,"equity_raw",EVENTS)
    daily=aligned(raw,events)
    levels,_=forests(daily,known)
    detail=end_month or "2026-03-20"<=day<="2026-04-15" or day==str(END)
    return {p:compute(raw,events,p,levels,daily,detail) for p in ("month","week")}


def generate(store,folder):
    series=store.load("equity",SYMBOL)
    days=sorted(d for d in series.rows if d<=END)
    assert sha256(csv_bytes({d:series.rows[d] for d in days})).hexdigest()==PRIOR["primary_sha"]
    tape=series.sessions(days)
    events=tuple(e for e in series.ledger if e.effective<=END)
    assert [[str(a.effective),a.historical_multiplier] for a in events]==PRIOR["events"]
    tasks=[(i,i+1<len(days) and d.month!=days[i+1].month) for i,d in enumerate(days) if d.year>=2020]
    with ProcessPoolExecutor(max_workers=min(6,os.cpu_count() or 1),initializer=init,
                             initargs=(tape,events)) as pool, (folder/"votes.jsonl").open("w") as f:
        for n,row in enumerate(pool.map(worker,tasks,chunksize=3)):
            f.write(json.dumps(row,separators=(",",":"))+"\n")
            if n%25==0:
                f.flush()
                print(n+1,len(tasks),flush=True)
    return tape,events


def audit(tape,events,folder):
    raw=(folder/"votes.jsonl").read_bytes()
    records=[json.loads(line) for line in raw.splitlines()]
    ref={(r["period"],r["day"]):r for r in PRIOR["cases"]}
    results={}
    for p in ("month","week"):
        state=None
        history=[]
        sample=[]
        changes=Counter()
        for r in records:
            entry=r[p]
            b=entry["ballot"]
            state=advance(state,b)
            day=state["day"]
            votes=b["scores"]
            lead=state["leader"]
            changes[state["reason"]]+=1
            history.append(dict(state,old=entry["old"]["id"] if entry["old"] else None,
                                changed=entry["changed"],resolved=entry["resolved"],contrast=entry["contrast"]))
            if (p,day) not in ref:
                continue
            previous=ref[p,day]
            assert entry["old"]==previous["choice"], (day,p)
            direction=lambda name:entry[name]["direction"] if entry[name] else None
            predictions=dict(old=direction("old"),joint=direction("joint"),contrast=direction("contrast_only"),
                             static=lead.split("/")[2] if lead else None,production=state["direction"],
                             momentum=previous["predictions"]["momentum"],classic=previous["predictions"]["classic"])
            sample.append(dict(day=day,predictions=predictions,selected=state["current"]))
        assert len(sample)==83
        assert [r["day"] for r in history]==[str(d.day) for d in tape if d.day.year>=2020]
        metrics=score(sample,tape,events)
        for row in sample:
            assert {str(k):v for k,v in row["outcomes"].items()}==ref[p,row["day"]]["outcomes"]
        results[p]=dict(metrics=metrics,month_ends=sample,history_days=len(history),reasons=changes,
                        joint_changes=sum(bool(r["changed"]) for r in history),
                        contrast_days=sum(bool(r["resolved"]) for r in history),
                        leader_tests=Counter(r["contrast"]["preference"] for r in history if r["contrast"]),
                        switches=sum(a["current"]!=b["current"] for a,b in zip(history,history[1:])),
                        static_switches=sum(a["leader"]!=b["leader"] for a,b in zip(history,history[1:])),
                        latest=history[-1])
        (folder/(p+".json")).write_text(json.dumps(history,indent=1))
        if p=="month":
            start=next(i for i,h in enumerate(history) if h["day"]==FOCUS)
            original=history[start]["leader"]
            segment=[]
            reset=None
            for i in range(start,len(history)):
                entry=records[i][p]
                b=entry["ballot"]
                reset=advance(reset,b)
                segment.append(dict(history[i],restart=reset["current"],original_score=b["scores"].get(original),
                                    original_rank=list(b["scores"]).index(original)+1 if original in b["scores"] else None))
            results[p]["focus"]=segment[:24]
            results[p]["explanations"]={x[p]["ballot"]["day"]:x[p]["explanations"] for x in records[start:start+4]}
            results[p]["first"]={field:next((r["day"] for r in segment if r[field] and r[field].split("/")[2]=="up"),None)
                                  for field in ("current","old","restart","leader")}
            results[p]["first_absent"]=next((r["day"] for r in segment if not r["original_rank"]),None)
            results[p]["first_two"]=next((b["day"] for a,b in zip(segment,segment[1:])
                                          if a["current"]==b["current"] and b["direction"]=="up"),None)
    return dict(vote_sha256=sha256(raw).hexdigest(),results=results)


if __name__=="__main__":
    import argparse
    cli=argparse.ArgumentParser()
    cli.add_argument("directory",type=Path)
    cli.add_argument("--cache",type=Path)
    args=cli.parse_args()
    if not __debug__:
        raise RuntimeError("Enable assertions")
    args.directory.mkdir(exist_ok=True,parents=True)
    with TemporaryDirectory() as d:
        store=MarketStore(ASSETS,args.cache or Path(d))
        if not args.cache:
            store.sync("equity",SYMBOL)
        tape,events=generate(store,args.directory)
        result=audit(tape,events,args.directory)
        (args.directory/"audit.json").write_text(json.dumps(result,indent=2))
