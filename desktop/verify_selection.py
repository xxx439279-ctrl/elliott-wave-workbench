"""PIT choice audit. Freeze predictions before opening labels or forward prices."""
from datetime import date
from hashlib import sha256
from pathlib import Path
import json

from verify_subdivision import (ASSETS, ARCHIVE, DEV, checked, generate, match,
                                ranked, recursive_pool, sessions, unified_pool, path_key)
from selection import choose


def replay(raw, symbol, stamp, period):
    previous, _, base, bars, pool, daily, _ = generate(raw, symbol, stamp, period)
    candidates = recursive_pool(unified_pool(bars, pool), daily)
    chosen = choose(candidates, daily)
    ordered = ranked(chosen)
    best = {}
    for r, old in zip(chosen, candidates):
        terms = r["score_terms"]
        assert round(sum(terms.values()),7)==r["score"]
        assert terms["risk_decay"]==old["score_terms"]["risk_decay"]
        assert 0<=terms["nested_support"]<=10
        assert sum(max(v,0) for v in terms.values())<=100.000001
        assert r["score"] <= 100
        key = path_key(r)
        best[key] = max(best.get(key,-1e6),r["score"])
    assert [r["score"] for r in ordered]==sorted(best.values(), reverse=True)
    def signature(rows):
        return [(path_key(r),r["score"],r["support"]) for r in ranked(rows)]
    repeated = [dict(r,recovery_route="changed") for r in reversed(candidates)]*2
    assert signature(choose(repeated,daily))==signature(chosen)
    # Confirm that the support lookup really needs another active path.
    isolated = next((a for a,b in zip(candidates,chosen) if b["support"]),None)
    if isolated:
        assert choose([isolated],daily)[0]["support"] is None
        inactive = [dict(r,status="SOFT_INVALIDATED") for r in candidates]
        assert choose([isolated]+inactive,daily)[0]["support"] is None
        shifted = [dict(r,confirmed_points=[dict(p,price=p["price"]*2)
                                           for p in r["confirmed_points"]]) for r in candidates]
        assert choose([isolated]+shifted,daily)[0]["support"] is None
    return ordered,previous,base,bars,pool,daily,chosen


def development():
    predictions = {}
    for key in DEV:
        s = ARCHIVE["cases"][key]
        predictions[key] = replay(sessions(s["market"]),s["symbol"],s["published"],s["period"])
    report = {}
    for key,(ordered,previous,_,bars,pool,daily,chosen) in predictions.items():
        ref = ARCHIVE["cases"][key]["truth"]
        label = json.loads(checked(ASSETS/ref["file"],ref["sha256"]))
        def rank(rows):
            return next((r["rank"] for r in rows if match(r,label,True)),None)
        winner = ordered[rank(ordered)-1]
        competitor = ordered[1 if winner["rank"]==1 else 0]
        ablation = {}
        for name in ("nested_support","duration_conflict","peer_timing","extra_links"):
            ablation[name] = rank(ranked([dict(r,score=round(r["score"]-r["score_terms"][name],7))
                                          for r in chosen]))
        trials = []
        for knee in (.27,.285,.30,.315,.33):
            cases = recursive_pool(unified_pool(bars,pool,knee),daily)
            for w in (.90,.95,.98,1,1.05,1.10):
                varied = []
                for r in cases:
                    delta = (w-1)*r["score_terms"]["preceding_swing"]
                    terms = {**r["score_terms"],"preceding_swing":w*r["score_terms"]["preceding_swing"]}
                    varied.append(dict(r,score_terms=terms,score=r["score"]+delta,
                                       score_before_monitor=r["score_before_monitor"]+delta))
                trials.append(rank(ranked(choose(varied,daily))))
        report[key] = dict(previous=rank(previous),selected=winner["rank"],
                           winner_score=winner["score"],other=competitor["family"]+" "+competitor["wave"],
                           gap=round(winner["score"]-competitor["score"],7),support=winner["support"],
                           differences={k:round(v-competitor["score_terms"][k],6)
                                        for k,v in winner["score_terms"].items()},
                           without=ablation,worst=max(trials),first=trials.count(1),trials=len(trials))
    return report


def benchmark():
    forecasts = []
    truth = []
    for symbol in ("399006.SZ","000905.SH"):
        raw = sessions(ARCHIVE["long"][symbol])
        for year in range(2020,2026):
            for month,day in ((3,31),(9,30)):
                end = date(year,month,day)
                prefix = tuple(d for d in raw if d.day<=end)
                new,old,base,*_ = replay(prefix,symbol,f"{end}T15:00:00+08:00","month")
                forecasts.append(dict(symbol=symbol,cutoff=str(end),month=month,**{
                    k:rows[0]["direction"] if rows else None for k,rows in
                    (("selected",new),("previous",old),("classic",base["baseline"]))}))
                truth.append((raw,len(prefix)-1))
    for item,(raw,i) in zip(forecasts,truth):
        change = raw[i+63].close-raw[i].close
        item.update(actual="up" if change>0 else "down" if change<0 else "flat",
                    end=str(raw[i+63].day))
    hits = {month:{k:sum(c[k]==c["actual"] for c in forecasts if c["month"]==month)
                   for k in ("selected","previous","classic")} for month in (3,9)}
    return dict(hits=hits,cases=forecasts)


if __name__=="__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    print(json.dumps(dict(sha256=sha256(Path(__file__).with_name("selection.py").read_bytes()).hexdigest(),
                          development=development(),direction=benchmark()),indent=2))
