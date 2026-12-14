"""First equity replay, month-end forecasts sealed before scoring future returns."""
import json
from collections import Counter
from datetime import date
from pathlib import Path
from hashlib import sha256
from tempfile import TemporaryDirectory
from statistics import mean

from equity import aligned, download, ledger, decode
from forest import FEATURES, forests, attach, rescore
from market import MarketStore, normalized, csv_bytes
from research import Research, candidate_id, trace_engine
from selection import choose
from subdivision import recursive_pool
from ranking import ranked, unified_pool
from verify_ranking import ASSETS, POLICY, cutoff_time, freeze_sessions, aggregate

SYMBOL = "603259.SH"
END = date(2026,12,14)
HORIZONS = (20,63,126)


def top(rows):
    best = ranked(rows)
    if not best:
        return None
    first = best[0]
    tied = [x for x in best if x["score"]==first["score"]]
    return dict(id=candidate_id(first),direction=first["direction"] if len({x["direction"] for x in tied})==1 else None,
                score=first["score"],ties=len(tied),other=candidate_id(best[1]) if len(best)>1 else None,
                gap=round(first["score"]-best[1]["score"],7) if len(best)>1 else None)


def predict(prefix,events,period):
    known = prefix[-1].end_time
    raw,actions = freeze_sessions(prefix,known,"equity_raw",events)
    adjusted = aligned(raw,actions)
    bars = aggregate(raw,period,known,actions)
    for bar in bars:
        assert bar.high==max(d.high for d in adjusted if bar.first_session<=d.day<=bar.last_session)
        assert bar.low==min(d.low for d in adjusted if bar.first_session<=d.day<=bar.last_session)
    base,_,pool = trace_engine(bars,raw,actions,25,POLICY,SYMBOL,known,())
    local = unified_pool(bars,pool)
    def before(tape):
        return [r for r in choose(recursive_pool(local,tape),tape) if r["status"]=="ACTIVE"]
    legacy = before(raw)
    fixed = before(adjusted)
    levels,summary = forests(adjusted,known)
    tree = attach(fixed,levels,period)
    scored = rescore(tree,enabled=())
    assert all(round(sum(x["score_terms"].values()),7)==x["score"] for x in scored)
    assert top(fixed)==top(rescore(tree,False,()))
    assert all(r["score"]<=100 for r in scored)
    calls = dict(old=top(legacy),aligned=top(fixed),production=top(scored),all_features=top(rescore(tree)))
    for k in FEATURES:
        calls[k]=top(rescore(tree,enabled=(k,)))
    result = dict(day=str(raw[-1].day),period=period,n=len(scored),events=len(actions),
                  predictions={k:v["direction"] if v else None for k,v in calls.items()},
                  choice=calls["production"],old=calls["old"],
                  evidence={k:sum(k in r["forest"]["signals"] for r in tree) for k in FEATURES})
    result["predictions"]["classic"]=base["baseline"][0]["direction"] if base["baseline"] else None
    result["predictions"]["momentum"]= "up" if adjusted[-1].close>adjusted[-64].close else "down"
    result["predictions"]["always_up"]="up"
    return result


def score(cases,raw,events):
    loc = {str(x.day):i for i,x in enumerate(raw)}
    for case in cases:
        i=loc[case["day"]]
        case["outcomes"]={}
        for h in HORIZONS:
            if i+h>=len(raw):
                continue
            j=i+h
            _,observed=freeze_sessions(raw[:j+1],raw[j].end_time,"equity_raw",events)
            start=aligned(raw[i:j+1],observed)[0].close
            change=raw[j].close/start-1
            case["outcomes"][h]=dict(end=str(raw[j].day),change=round(change,7),
                                      direction="up" if change>0 else "down" if change<0 else "flat")
    return {h:dict(n=sum(h in x["outcomes"] for x in cases),
                   hits={k:sum(x["predictions"][k]==x["outcomes"][h]["direction"]
                               for x in cases if h in x["outcomes"]) for k in cases[0]["predictions"]},
                   missing=sum(not x["predictions"]["production"] for x in cases if h in x["outcomes"]))
            for h in HORIZONS}


def run(store):
    series = store.load("equity",SYMBOL)
    days = sorted(d for d in series.rows if d<=END)
    assert days[-1]==END
    raw = series.sessions(days)
    events = tuple(e for e in series.ledger if e.effective<=END)
    tx,_=download("sh603259",END,"tx","20180501")
    secondary=normalized(tx)
    assert days==sorted(secondary)
    diffs=[str(d) for d in days if secondary[d][:4]!=series.rows[d][:4]]
    assert not diffs
    report=dict(symbol=SYMBOL,start=str(days[0]),end=str(END),size=len(days),price_mismatches=diffs,
                volume_differences=sum(secondary[d][4]!=series.rows[d][4] for d in days),
                primary_sha=sha256(csv_bytes({d:series.rows[d] for d in days})).hexdigest(),
                secondary_sha=sha256(csv_bytes(secondary)).hexdigest(),
                events=[(str(a.effective),a.historical_multiplier) for a in events])
    engine=Research(store)
    cases=[]
    latest={}
    for period in ("week","month","quarter"):
        spec=dict(source="equity",symbol=SYMBOL,period=period,top=25,date=str(END))
        packet,_=engine.analyze(spec)
        direct=predict(raw,events,period)
        assert top(packet["engine"])==direct["choice"]
        check,_=engine.analyze(dict(spec,top=3))
        assert packet["engine"][:3]==check["engine"]
        latest[period]=dict(choice=direct["choice"],frames=packet["frames"],alternatives=[
            {k:r[k] for k in ("key","score","confirmed_points","forming_point","risk_state","forest","projection")}
            for r in packet["engine"][:3]])
        for scale in ("log","arithmetic"):
            sample,_=engine.analyze(dict(spec,scale=scale,ghost=True,date="2024-12-31"))
            replay,_=engine.analyze(dict(spec,scale=scale,date="2024-12-31"))
            assert sample["engine"]==replay["engine"] and sample["ghost"]
            assert all(a["effective"]<="2024-12-31" for a in sample["applied_adjustments"])
            if scale=="arithmetic":
                prefix=tuple(x for x in raw if x.day<=date(2024,12,31))
                # Month end can differ from a last-session cutoff on holidays.
                assert prefix[-1].day==date(2024,12,31)
                observed=tuple(e for e in events if e.effective<=prefix[-1].day)
                assert predict(prefix,observed,period)["choice"]==top(replay["engine"])
    for i,d in enumerate(days[:-1]):
        if d.year>=2020 and d.month!=days[i+1].month:
            for period in ("month","week"):
                cases.append(predict(raw[:i+1],events,period))
    report["prediction_sha"]=sha256(json.dumps(cases,sort_keys=True).encode()).hexdigest()
    report["latest"]=latest
    report["results"]={}
    for period in ("month","week"):
        sample=[x for x in cases if x["period"]==period]
        report["results"][period]=dict(size=len(sample),metrics=score(sample,raw,events),
                                      ties=sum(bool(x["choice"] and x["choice"]["ties"]>1) for x in sample),
                                      evidence={k:sum(bool(x["evidence"][k]) for x in sample) for k in FEATURES})
    report["cases"]=cases
    return report


if __name__=="__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    with TemporaryDirectory() as directory:
        store=MarketStore(ASSETS,Path(directory))
        store.sync("equity",SYMBOL)
        print(json.dumps(run(store),indent=2))
