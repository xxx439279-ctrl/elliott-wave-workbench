"""External replay oracle. Run with PYTHONPATH=src and assertions enabled."""
import json
from datetime import date, timedelta
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from statistics import mean

from verify_ranking import (ARCHIVE, ASSETS, DEV, checked, cutoff_time, forecast,
                            freeze_sessions, matches_call, path_key, ranked, sessions, unified_pool)
from subdivision import recursive_pool


def audit(branch, tape, level=0):
    start, end = branch["start"], branch["end"]
    assert level <= 3
    for pt in (start, end):
        if pt:
            assert abs(getattr(tape[pt["date"]], pt["kind"]) - pt["price"]) < .0001
    sub = branch["children"]
    if not sub:
        assert branch["quality"] == 0
        return 1
    assert len(sub) == branch["expected"] and level < 3
    assert sub[0]["start"] == start and sub[-1]["end"] == end
    previous = start
    n = 1
    for i, child in enumerate(sub):
        assert child["start"] == previous and previous["date"] < child["end"]["date"]
        assert previous["kind"] != child["end"]["kind"]
        assert child["open"] == (branch["open"] and i == len(sub)-1)
        expected = 3 if i%2 or (branch["pattern"] == "flat" and i == 0) else 5
        assert child["expected"] == expected
        previous = child["end"]
        n += audit(child, tape, level+1)
    s = 1 if end["kind"] == "high" else -1
    z = [s*p["price"] for p in [start]+[x["end"] for x in sub]]
    assert all((b-a)*(-1)**k > 0 for k,(a,b) in enumerate(zip(z,z[1:])))
    if len(sub) == 5:
        assert z[2]>z[0] and z[3]>z[1] and z[4]>z[1]
        assert z[3]-z[2] >= min(z[1]-z[0], z[5]-z[4])
    if not branch["open"]:
        assert z[-1]>z[-3]
    local = 1 - int(branch["open"])/len(sub)
    expected = local if level == 2 else .7*local+.3*mean(c["quality"] for c in sub)
    assert abs(expected-branch["quality"]) < .000001
    return n


def generate(raw, symbol, stamp, period):
    known = cutoff_time(stamp)
    daily,_ = freeze_sessions(raw, known, "index_raw")
    old,_,base,bars,pool = forecast(daily, symbol, stamp, period)
    rows = recursive_pool(unified_pool(bars, pool), daily)
    tape = {str(d.day):d for d in daily}
    nodes = 0
    best = {}
    for r in rows:
        pts = r["confirmed_points"]
        tree = r["subdivisions"]
        assert len(pts)==len(tree) and tree[-1]["open"]
        for i,b in enumerate(tree):
            for field in ("date","price","kind"):
                assert b["start"][field]==pts[i][field]
                if i+1<len(pts):
                    assert not b["open"] and b["end"][field]==pts[i+1][field]
            nodes += audit(b,tape)
        terms = r["score_terms"]
        assert terms["child_structure"] == 2*mean(b["quality"] for b in tree)
        assert round(sum(terms.values()),7)==r["score"]
        best[path_key(r)] = max(best.get(path_key(r),-1e6),r["score"])
    ordered = ranked(rows)
    assert [r["score"] for r in ordered]==sorted(best.values(),reverse=True)
    return ordered, old, base, bars, pool, daily, nodes


def match(r,t,expand):
    if not matches_call(r,t["main"]):
        return False
    points = r["confirmed_points"][:]
    truth = t["anchors"] + t.get("tentative_anchors",[])
    if expand and truth[-1]["label"]=="大 B 首次反弹高点":
        last = r["subdivisions"][-1]
        if last["label"]!="B" or not last["open"] or not last["children"]:
            return False
        a = last["children"][0]
        if a["label"]!="a" or a["open"]:
            return False
        points.append(a["end"])
    return len(points)==len(truth) and all(
        p["date"]==q["date"] and p["kind"]==q["kind"] and abs(p["price"]-q["price"])<=.01
        for p,q in zip(points,truth))


def development():
    data = {}
    for key in DEV:
        s = ARCHIVE["cases"][key]
        data[key] = generate(sessions(s["market"]),s["symbol"],s["published"],s["period"])
    results = {}
    for key,(new,old,_,bars,pool,daily,nodes) in data.items():
        entry = ARCHIVE["cases"][key]["truth"]
        t = json.loads(checked(ASSETS/entry["file"],entry["sha256"]))
        def pos(rows,expand=True):
            return next((r["rank"] for r in rows if match(r,t,expand)),None)
        assert pos(new) and pos(new)<=3
        reverse = [{**r,"recovery_route":"dummy"} for r in reversed(pool)]
        def signature(rows):
            return [(path_key(r),r["score"],r["subdivisions"]) for r in rows]
        assert signature(ranked(recursive_pool(unified_pool(bars,reverse),daily)))==signature(new)
        # Shift every day and double every price, preserving relative geometry.
        shifted = [replace(d,timestamp=d.timestamp+timedelta(days=37),open=d.open*2,
                           high=d.high*2,low=d.low*2,close=d.close*2) for d in daily]
        def shift(p):
            return dict(p,date=str(date.fromisoformat(p["date"])+timedelta(days=37)),price=p["price"]*2)
        changed = [dict(r,confirmed_points=list(map(shift,r["confirmed_points"])))
                   for r in unified_pool(bars,pool)]
        assert [r["score"] for r in recursive_pool(changed,shifted)] == [
            r["score"] for r in recursive_pool(unified_pool(bars,pool),daily)]
        def position(rows):
            return next(r["rank"] for r in rows if matches_call(r,t["main"]))
        positions = []
        ranks = []
        for knee in (.27,.285,.30,.315,.33):
            rows = recursive_pool(unified_pool(bars,pool,knee),daily)
            for f in (.90,.95,.98,1,1.05,1.10):
                trial = [dict(r,score=r["score"]+(f-1)*r["score_terms"]["preceding_swing"]) for r in rows]
                ordered = ranked(trial)
                ranks.append(pos(ordered))
                positions.append(position(ordered))
        winner = new[pos(new)-1]
        results[key] = dict(old_flat=pos(old,False),new_flat=pos(new,False),expanded=pos(new),
                            wave_rank=position(new),wave_worst=max(positions),worst=max(ranks),trials=len(ranks),nodes_checked=nodes,
                            children_score=winner["score_terms"]["child_structure"],
                            open_children=[c["end"] for c in winner["subdivisions"][-1]["children"]])
    return results


def direction():
    cases = []
    outcomes = []
    for symbol in ("399006.SZ","000905.SH"):
        raw = sessions(ARCHIVE["long"][symbol])
        for year in range(2020,2026):
            end = date(year,3,31)
            prefix = tuple(d for d in raw if d.day<=end)
            new,old,base,*_ = generate(prefix,symbol,f"{end}T15:00:00+08:00","month")
            cases.append(dict(symbol=symbol,end=str(end),**{
                k:rows[0]["direction"] if rows else None for k,rows in
                (("recursive",new),("old",old),("classic",base["baseline"]))}))
            outcomes.append((raw,len(prefix)-1))
    for case,(raw,i) in zip(cases,outcomes):
        delta = raw[i+63].close-raw[i].close
        case["actual"] = "up" if delta>0 else "down" if delta<0 else "flat"
    return dict(cases=cases,hits={k:sum(c[k]==c["actual"] for c in cases)
                                  for k in ("recursive","old","classic")})


if __name__=="__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    print(json.dumps(dict(sha256=sha256(Path(__file__).with_name("subdivision.py").read_bytes()).hexdigest(),
                          development=development(),direction=direction()),indent=2))
