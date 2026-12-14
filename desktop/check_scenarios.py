"""Independent transition oracle, calendar control and sensitivity checks."""
from collections import Counter
from datetime import date
from dataclasses import replace
from pathlib import Path
import json
from unittest.mock import patch
from verify_stability import run,trials,ASSETS,MarketStore,SYMBOL,aligned,freeze_sessions
from scenarios import evaluate
from research import Research,continue_scenario


def validate(directory,store):
    series=store.load("equity",SYMBOL)
    days=sorted(series.rows)
    tape=series.sessions(days)
    loc={str(day):i for i,day in enumerate(days)}
    audit=json.loads((directory/"audit.json").read_bytes())
    records=[json.loads(line) for line in (directory/"votes.jsonl").read_bytes().splitlines()]
    results={}
    for period in ("month","week"):
        history=json.loads((directory/(period+".json")).read_bytes())
        prior=None
        last_bid=None
        grid={}
        for row,frame in zip(history,records,strict=True):
            b=frame[period]["ballot"]
            prices=b["scores"]
            assert row["day"]==b["day"] and row["previous"]==prior
            i=loc[row["day"]]
            _,events=freeze_sessions(tape[i-5:i+1],tape[i].end_time,"equity_raw",series.ledger)
            sample=aligned(tape[i-5:i+1],events)
            high=max(d.high for d in sample[:-1])
            low=min(d.low for d in sample[:-1])
            bid=None
            pick=None
            if period=="month" and b["day"]>="2026-03-31" and prices:
                # Replay the focus from its original leader under alternative close gates.
                for lookback in (3,5,10):
                    boundary=max(x.high for x in aligned(tape[i-lookback:i+1],events)[:-1])
                    for hurdle in (2,3,4,5,6):
                        for minimum in (.5,1.,1.5):
                            name=f"{lookback}/{hurdle}/{minimum}"
                            winner=max(prices,key=prices.get)
                            if name not in grid:
                                grid[name]=dict(held=winner,pending=None,first=None)
                                continue
                            g=grid[name]
                            if g["first"]:
                                continue
                            delta=prices[winner]-prices.get(g["held"],float("-inf"))
                            up=winner.split("/")[2]=="up"
                            if (g["held"] not in prices or
                                (delta>=hurdle and up and tape[i].close>boundary) or
                                (delta>=minimum and winner==g["pending"])):
                                g.update(held=winner,pending=None,first=b["day"] if up else None)
                            else:
                                g["pending"]=winner if delta>=minimum else None
            if prices:
                choices=[k for k in prices if prices[k]==max(prices.values())]
                directions={k.split("/")[2] for k in choices}
                if len(directions)==1:
                    challenger=prior if prior in choices else choices[0]
                    move=sample[-1].close>high if "up" in directions else sample[-1].close<low
                    if prior not in prices:
                        pick=challenger
                    else:
                        gain=round(prices[challenger]-prices[prior],7)
                        qualifies=gain>=1
                        replace_now=(move and gain>=3) or (qualifies and challenger==last_bid)
                        pick=challenger if replace_now else prior
                        if qualifies and not replace_now:
                            bid=challenger
            assert row["current"]==pick and row["pending"]==bid
            last_bid=bid
            prior=pick
        # Recompute horizons independently from raw closes and event ratios.
        for item in audit["results"][period]["month_ends"]:
            i=loc[item["day"]]
            for h,outcome in item["outcomes"].items():
                j=i+int(h)
                start=tape[i].close
                for event in series.ledger:
                    if days[i]<event.effective<=days[j]:
                        start*=event.historical_multiplier
                assert abs((tape[j].close/start-1)-outcome["change"])<1e-7
        if grid:
            results["focus_gate_grid"]={k:v["first"] for k,v in grid.items()}
        results[period]=len(history)
    engine=Research(store)
    previous=None
    controls=[]
    for stamp in ("2026-03-30","2026-03-31","2026-04-01","2026-04-02","2026-04-03"):
        day=date.fromisoformat(stamp)
        spec=dict(source="equity",symbol=SYMBOL,period="month",date=stamp)
        sample=replace(series,rows={d:v for d,v in series.rows.items() if d<=day},
                       ledger=tuple(e for e in series.ledger if e.effective<=day))
        with patch.object(store,"load",return_value=sample):
            p,_=engine.analyze(dict(spec,top=1))
        ghost,_=engine.analyze(dict(spec,top=25,ghost=True))
        assert p["election"]==ghost["election"] and p["engine"][0]==ghost["engine"][0]
        entry=next(x["month"] for x in records if x["month"]["ballot"]["day"]==stamp)
        assert p["election"]==entry["ballot"]
        continue_scenario(p,previous)
        controls.append(p["scenario"])
        previous=p
    day=date(2026,4,1)
    price=tape[loc[str(day)]-1].close
    no_move=replace(series,rows={**series.rows,day:(price,price,price,price,0.)})
    with patch.object(store,"load",return_value=no_move):
        neutral,_=engine.analyze(dict(spec,date=str(day)))
    results["control"]=dict(no_move=neutral["scenario"],daily=controls)
    sensitivity=run(store,upgrade=evaluate)
    for stamp in ("2026-03-31","2026-04-01","2026-04-02"):
        i=loc[stamp]
        sensitivity[stamp]=trials(tape[:i+1],tape[i].end_time,"month",SYMBOL,series.basis,
                                  series.ledger,upgrade=evaluate)
    results["sensitivity"]={k:dict(top=Counter("|".join(r["leaders"]) for r in rows),
                                   rank=Counter(str(r["rank"]) for r in rows)) for k,rows in sensitivity.items()}
    return results


if __name__=="__main__":
    import sys
    if not __debug__:
        raise RuntimeError("Enable assertions")
    path=Path(sys.argv[1])
    store=MarketStore(ASSETS,Path(sys.argv[2]) if len(sys.argv)>2 else path/"cache")
    if len(sys.argv)<=2:
        store.sync("equity",SYMBOL)
    (path/"checks.json").write_text(json.dumps(validate(path,store),indent=2))
