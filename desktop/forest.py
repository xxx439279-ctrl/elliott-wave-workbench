"""Independent time-frame searches, then bottom-up exact-boundary joins."""
from collections import defaultdict
from dataclasses import dataclass
from math import log, tanh
from statistics import mean
from elliott_wave.engine.pit_market import aggregate

VERSION = "0.12.0"
FRAMES = ("day","week","month")
FEATURES = ("third_expansion","fifth_divergence","alternation","b_retracement","c_drive","contraction")


@dataclass(frozen=True)
class Turn:
    day: str
    price: float
    sign: int
    index: int


def turns(bars, radius):
    # Require a complete right neighbourhood for each local extreme.
    out = []
    for i in range(radius,len(bars)-radius):
        bar = bars[i]
        window = bars[i-radius:i+radius+1]
        high = bar.high==max(b.high for b in window)
        low = bar.low==min(b.low for b in window)
        if high==low:
            continue
        sign = 1 if high else -1
        day = getattr(bar,"high_session" if high else "low_session",None) or getattr(bar,"day")
        p = Turn(str(day),bar.high if high else bar.low,sign,i)
        if out and sign==out[-1].sign:
            if sign*(p.price-out[-1].price)>0:
                out[-1]=p
        elif not out or sign*(p.price-out[-1].price)>0:
            out.append(p)
    return out


def patterns(seq):
    s = seq[1].sign
    z = [p.price*s for p in seq]
    if any((v-u)*(-1)**i<=0 for i,(u,v) in enumerate(zip(z,z[1:]))):
        return
    amplitude = [abs(v-u) for u,v in zip(z,z[1:])]
    length = [v.index-u.index for u,v in zip(seq,seq[1:])]
    velocity = [abs(log(v.price/u.price))/n for u,v,n in zip(seq,seq[1:],length)]
    retrace = amplitude[1]/amplitude[0]
    if len(seq)==4:
        if z[3]<=z[1] or retrace>1.38:
            return
        features = {"b_retracement":1-2*min(1,abs(retrace-.618)/.618),
                    "c_drive":tanh(log(velocity[2]/velocity[1]))}
        if retrace<1:
            yield "zigzag",features
        if retrace>=.90:
            yield "flat",dict(features,b_retracement=1-2*min(1,abs(retrace-1)/.38))
        return
    if (z[2]>z[0] and z[3]>z[1] and z[4]>z[1] and z[5]>z[3]
            and amplitude[2]>=min(amplitude[0],amplitude[4])):
        yield "impulse",dict(third_expansion=tanh(log(velocity[2]/velocity[0])),
                             fifth_divergence=tanh(log(velocity[2]/velocity[4])),
                             alternation=tanh(abs(log(retrace/(amplitude[3]/amplitude[2])))) )
    if z[0]<z[2]<z[4]<z[5]<z[3]<z[1]:
        yield "triangle",dict(contraction=1-amplitude[4]/amplitude[0])


def key(a,b):
    return a.day,a.price,a.sign,b.day,b.price,b.sign


def role(family,i):
    if family=="triangle" or i%2 or (family=="flat" and i==0):
        return 3
    return 5


def summarize(option):
    return dict(frame=option["frame"],pattern=option["pattern"],quality=round(option["quality"],5),
                points=[dict(date=p.day,price=p.price,kind="high" if p.sign==1 else "low")
                        for p in option["points"]],features=option["features"],
                children=option["children"])


def search(bars, frame, lower):
    paths = {}
    for radius in (1,2,3,5,8,13,21,34,55,89):
        if len(bars)<2*radius+4:
            break
        pivots = turns(bars,radius)
        for n in (3,5):
            for i in range(len(pivots)-n):
                seq = tuple(pivots[i:i+n+1])
                for family,features in patterns(seq):
                    signature = family,seq
                    if signature in paths:
                        continue
                    children = []
                    scores = []
                    for j,(a,b) in enumerate(zip(seq,seq[1:])):
                        choices = lower.get((key(a,b),role(family,j)),())
                        if choices:
                            children.append(dict(leg=j+1,alternatives=len(choices),best=summarize(choices[0])))
                        scores.append(choices[0]["quality"] if choices else 0.)
                    # Each parent picks the highest quality compatible subtree
                    # for each disjoint leg. No extra votes for duplicate radii.
                    lengths = [b.index-a.index for a,b in zip(seq,seq[1:])]
                    balance = (min(lengths)/max(lengths))**.25
                    quality = balance if frame=="day" else .65*balance+.35*mean(scores)
                    paths[signature] = dict(frame=frame,points=seq,pattern=family,
                                            features=features,quality=quality,children=children)
    index = defaultdict(list)
    for option in paths.values():
        seq = option["points"]
        # A five-leg triangle is corrective, never a motive five.
        index[key(seq[0],seq[-1]),5 if option["pattern"]=="impulse" else 3].append(option)
    for options in index.values():
        options.sort(key=lambda x:(-x["quality"],x["pattern"],tuple(p.day for p in x["points"])))
    recent = sorted(paths.values(),key=lambda x:(-x["points"][-1].index,-x["quality"]))[:3]
    return index,dict(count=len(paths),linked=sum(bool(x["children"]) for x in paths.values()),
                      recent=[summarize(x) for x in recent])


def forests(daily,known):
    levels = {}
    summary = {}
    lower = {}
    for frame in FRAMES:
        bars = daily if frame=="day" else tuple(b for b in aggregate(daily,frame,known) if b.closed)
        lower,summary[frame] = search(bars,frame,lower)
        levels[frame] = lower
    return levels,summary


def attach(rows,levels,period):
    permitted = FRAMES[:("week","month","quarter").index(period)+1]
    result = []
    for row in rows:
        matches = []
        strengths = []
        signals = defaultdict(list)
        for branch in row["subdivisions"]:
            if branch["open"]:
                continue
            a,b = branch["start"],branch["end"]
            edge = tuple(x for p in (a,b) for x in (p["date"],p["price"],1 if p["kind"]=="high" else -1))
            options = [q for f in permitted for q in levels[f].get((edge,branch["expected"]),())]
            options.sort(key=lambda q:-q["quality"])
            if options:
                chosen = options[0]
                for k,v in chosen["features"].items():
                    signals[k].append(v)
                matches.append(dict(leg=branch["label"],count=len(options),
                                    alternatives=[summarize(x) for x in options[:3]]))
            strengths.append(options[0]["quality"] if options else 0.)
        evidence = dict(links=matches,coverage=mean(strengths) if strengths else 0.,
                        signals={k:mean(v) for k,v in signals.items()})
        result.append(dict(row,forest=evidence))
    return result


def rescore(rows,structure=True,enabled=FEATURES):
    result = []
    for r in rows:
        data = r["forest"]
        terms = dict(r["score_terms"])
        reserve = 2*int(structure) + .5*len(enabled)
        if reserve:
            for k in ("origin_extreme","preceding_swing","first_leg_strength","price_time_fit",
                      "same_degree_balance","bounded_leg_prominence","local_recency","shape_support"):
                terms[k]*=(88-reserve)/88
        if structure:
            terms["cross_frame"] = 2*data["coverage"]
        for k in enabled:
            terms[k] = .5*data["signals"].get(k,0.)
        score = round(sum(terms.values()),7)
        before = score-sum(terms[k] for k in ("risk_decay","right_edge_buffer","soft_ceiling"))
        result.append(dict(r,score_terms=terms,score=score,display_score=score,score_before_monitor=round(before,7)))
    return result
