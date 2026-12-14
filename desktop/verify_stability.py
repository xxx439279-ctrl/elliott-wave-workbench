"""Cross-check rankings under the same 5 x 6 perturbations as prior releases."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from verify_equity import END,SYMBOL,ASSETS,MarketStore,freeze_sessions,aligned,aggregate,trace_engine,POLICY
from verify_subdivision import match,ARCHIVE,DEV,cutoff_time,sessions,checked
from ranking import ranked,unified_pool
from selection import choose
from subdivision import recursive_pool
from forest import forests,attach,rescore
from research import candidate_id


def trials(raw,known,period,symbol,basis,ledger=(),reference=None,upgrade=None):
    prefix,events=freeze_sessions(raw,known,basis,ledger)
    daily=aligned(prefix,events)
    levels,_=forests(daily,known)
    bars=aggregate(prefix,period,known,events)
    _,_,pool=trace_engine(bars,prefix,events,25,POLICY,symbol,known,())
    result=[]
    for knee in (.27,.285,.30,.315,.33):
        candidates=recursive_pool(unified_pool(bars,pool,knee),daily)
        for factor in (.9,.95,.98,1.,1.05,1.1):
            perturbed=[]
            for r in candidates:
                term=r["score_terms"]["preceding_swing"]
                delta=term*(factor-1)
                perturbed.append(dict(r,score_terms=dict(r["score_terms"],preceding_swing=term*factor),
                                      score=r["score"]+delta,score_before_monitor=r["score_before_monitor"]+delta))
            active=[r for r in choose(perturbed,daily) if r["status"]=="ACTIVE"]
            scored=rescore(attach(active,levels,period),enabled=())
            rows=ranked(upgrade(scored,daily,levels,period) if upgrade else scored)
            tied=[candidate_id(x) for x in rows if x["score"]==rows[0]["score"]]
            pos=next((r["rank"] for r in rows if reference and match(r,reference,True)),None)
            result.append(dict(knee=knee,factor=factor,leaders=tied,rank=pos))
    return result


def run(store,upgrade=None):
    out={}
    for key in DEV:
        s=ARCHIVE["cases"][key]
        ref=s["truth"]
        out[key]=trials(sessions(s["market"]),cutoff_time(s["published"]),s["period"],s["symbol"],
                        "index_raw",reference=json.loads(checked(ASSETS/ref["file"],ref["sha256"])),upgrade=upgrade)
    series=store.load("equity",SYMBOL)
    tape=series.sessions(sorted(d for d in series.rows if d<=END))
    assert tape[-1].day==END
    for period in ("week","month","quarter"):
        out[period]=trials(tape,tape[-1].end_time,period,SYMBOL,series.basis,series.ledger,upgrade=upgrade)
    return out


if __name__=="__main__":
    with TemporaryDirectory() as directory:
        store=MarketStore(ASSETS,Path(directory))
        store.sync("equity",SYMBOL)
        print(json.dumps(run(store),indent=2))
