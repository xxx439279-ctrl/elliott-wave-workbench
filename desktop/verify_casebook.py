"""One-way author casebook export and chronological pairwise ranking experiment."""
import json
from math import exp
from pathlib import Path
from tempfile import TemporaryDirectory

from casebook import build
from market import MarketStore
from verify_subdivision import match
from verify_ranking import ASSETS, ARCHIVE, sessions, forecast, freeze_sessions, cutoff_time, unified_pool, ranked
from subdivision import recursive_pool
from selection import choose
from forest import forests, attach, rescore, FEATURES


def experiment(store):
    records = sorted(build(store),key=lambda x:x["published"])
    assert len({r["id"] for r in records})==len(records)
    weights = {}
    report = {}
    pairs = []
    for record in records:
        if record["scope"] not in ("anchors","tentative","rounded"):
            continue
        key = record["id"]
        label = record["observation"]
        s = ARCHIVE["cases"].get(key)
        market = s["market"] if s else ARCHIVE["long"][record["symbol"]]
        stamp = record["published"]
        known = cutoff_time(stamp)
        daily,_=freeze_sessions(sessions(market),known,"index_raw")
        _,_,_,bars,pool = forecast(daily,record["symbol"],stamp,label["period"])
        levels,summary=forests(daily,known)
        local=choose(recursive_pool(unified_pool(bars,pool),daily),daily)
        tree=attach(local,levels,label["period"])
        rows=ranked(rescore(tree,enabled=()))
        def matches(r):
            if record["scope"]!="rounded":
                return match(r,label,True)
            pts=r["confirmed_points"]
            return (r["family"] in label["main"]["families"] and r["wave"]==label["main"]["wave"]
                    and r["direction"]==label["main"]["direction"] and len(pts)==len(label["anchors"])
                    and all(p["date"]==q["date"] and p["kind"]==q["kind"] and abs(p["price"]-q["price"])<1
                            for p,q in zip(pts,label["anchors"])))
        def position(group):
            return next((i for i,r in enumerate(group,1) if matches(r)),None)
        def vector(r):
            return {k:v/10 for k,v in r["score_terms"].items()}
        def learned(r):
            return r["score"]+sum(weights.get(k,0)*v for k,v in vector(r).items())
        # Prequential: score this case before fitting its preference pairs.
        result=dict(previous=position(ranked(local)),production=position(rows),
                    all_features=position(ranked(rescore(tree))),
                    shadow=position(sorted(rows,key=learned,reverse=True)),prior_pairs=len(pairs),
                    single={f:position(ranked(rescore(tree,enabled=(f,)))) for f in FEATURES})
        result["first_place"]=[r["family"]+" "+r["wave"] for r in rows if r["score"]==rows[0]["score"]]
        report[key]=result
        if not result["production"] or record["scope"]!="anchors":
            continue
        preferred=rows[result["production"]-1]
        for other in [r for r in rows[:6] if not matches(r)][:5]:
            diff={k:v-vector(other)[k] for k,v in vector(preferred).items()}
            delta=sum(weights.get(k,0)*v for k,v in diff.items())
            for k,v in diff.items():
                weights[k]=weights.get(k,0)+.1*v/(1+exp(delta))
            pairs.append(dict(case=key,preferred=preferred["family"],other=other["family"],
                              other_rank=other["rank"],diff=diff))
    return dict(records=records,experiments=report,pairs=pairs,weights=weights)


if __name__=="__main__":
    with TemporaryDirectory() as d:
        print(json.dumps(experiment(MarketStore(ASSETS,Path(d))),indent=2,ensure_ascii=False))
