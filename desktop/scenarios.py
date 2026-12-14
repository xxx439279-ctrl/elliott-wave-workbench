"""PIT joint assignment, 3/C evidence and chronological scenario selection."""
from math import log

from forest import FRAMES, key, role, summarize

VERSION = "0.13.0"


def edge(a,b):
    return tuple(x for p in (a,b) for x in (p["date"],p["price"],1 if p["kind"]=="high" else -1))


def assignment(groups):
    """Exact max-sum chain. Each option is (quality, frame, shape)."""
    states = [(0., [], None)]
    for choices in groups:
        following = []
        for item in choices or [None]:
            frame = item[1] if item else None
            value = item[0] if item else 0.
            best = max(states,key=lambda s:s[0]-(.15 if s[2] and frame and frame!=s[2] else 0))
            cost = .15 if best[2] and frame and frame!=best[2] else 0.
            following.append((best[0]+value-cost,best[1]+[item],frame))
        states = following
    value,items,_ = max(states,key=lambda s:s[0])
    return max(0.,value)/max(len(groups),1),items


def joint(rows,levels,period):
    """For each admissible path optimize all descendants, then sibling choices."""
    cache = {}

    def options(bound,expected,degree):
        memo = bound,expected,degree
        if memo in cache:
            return cache[memo]
        out = []
        for i,frame in enumerate(FRAMES[:degree]):
            for option in levels[frame].get((bound,expected),()):
                seq = option["points"]
                lengths = [b.index-a.index for a,b in zip(seq,seq[1:])]
                balance = (min(lengths)/max(lengths))**.25
                node = summarize(option)
                node["children"]=[]
                score = balance
                if i:
                    groups = [options(key(a,b),role(option["pattern"],j),i)
                              for j,(a,b) in enumerate(zip(seq,seq[1:]))]
                    lower,children = assignment(groups)
                    score = .65*balance+.35*lower
                    node["children"]=[dict(leg=j+1,alternatives=len(groups[j]),best=c[2])
                                      for j,c in enumerate(children) if c]
                node["quality"]=round(score,6)
                out.append((score,frame,node))
        cache[memo]=sorted(out,key=lambda c:-c[0])
        return cache[memo]

    result=[]
    degree=("week","month","quarter").index(period)+1
    for row in rows:
        branches=[b for b in row["subdivisions"] if not b["open"]]
        groups=[options(edge(b["start"],b["end"]),b["expected"],degree) for b in branches]
        quality,selected=assignment(groups)
        links=[]
        for b,group,pick in zip(branches,groups,selected):
            if pick:
                choices=[pick]+[c for c in group if c is not pick]
                links.append(dict(leg=b["label"],count=len(group),alternatives=[c[2] for c in choices[:3]]))
        terms=dict(row["score_terms"],cross_frame=2*quality)
        evidence=dict(row["forest"],links=links,coverage=quality,prior=row["forest"]["coverage"],
                      missing=[b["label"] for b,pick in zip(branches,selected) if not pick])
        result.append(dict(row,forest=evidence,score_terms=terms))
    return result


def contrast(points,daily,lookup,direction,levels=None):
    """Soft observations only. A shared 5-3-5 prefix cannot prove either label."""
    sign=1 if direction=="up" else -1
    a,b,c=points
    i,j,k=[lookup[p["date"]] for p in points]
    price=lambda v: sign*log(v)
    start,one,two=[price(p["price"]) for p in points]
    first=one-start
    tail=daily[k+1:]
    if first<=0 or len(tail)<3 or j<=i or k<=j:
        return dict(preference="open",votes={},margin=0.)
    closes=[price(x.close) for x in tail]
    peak=max(price(x.high if sign>0 else x.low) for x in tail)
    extension=(peak-two)/first
    peak_day=next(x for x in tail if price(x.high if sign>0 else x.low)==peak)
    peak_price=peak_day.high if sign>0 else peak_day.low
    bound=(c["date"],c["price"],-sign,str(peak_day.day),peak_price,sign)
    motive=[f for f,index in (levels or {}).items() if index.get((bound,5))]
    corrective=[f for f,index in (levels or {}).items() if index.get((bound,3))]
    before=daily[max(0,i-2*(k-i)):i]
    prior=max((price(r.high if sign>0 else r.low) for r in before),default=start)
    votes={}
    if prior>one and len(before)>=(k-i)//2:
        if min(closes[-3:])>prior:
            votes["prior_break"]=1
        elif peak>prior and max(closes[-3:])<prior:
            votes["failed_break"]=-1
        elif peak>=one and max(closes[-3:])<prior and (prior-start)>first*1.5:
            votes["countertrend"]=-1
    if extension>=1.618 and min(closes[-3:])>one:
        votes["extension"]=1
    if peak>one and max(closes[-3:])<one:
        votes["overlap"]=-1
    if peak>one and len(tail)>=5:
        speed=(closes[-1]-two)/len(tail)/(first/(j-i))
        if speed>=1.25 and min(closes[-3:])>one:
            votes["acceleration"]=1
        elif speed<.60 and (peak-closes[-1])>.236*first:
            votes["fade"]=-1
    # Completion plus a deep reversal can favor C. A corrective internal
    # structure cannot by itself distinguish two motive interpretations.
    if motive and peak>one and (peak-max(closes[-3:]))/(peak-two)>.5:
        votes["terminal_reversal"]=-1
    total=sum(votes.values())
    preference="3" if total>=2 else "C" if total<=-2 else "open"
    challenged=len(corrective)>=2 and not motive
    if challenged:
        preference="open"
    return dict(preference=preference,votes=votes,challenged=challenged,
                motive=motive,corrective=corrective,peak_day=str(peak_day.day),margin=abs(total)*.5 if preference!="open" else 0.,
                extension=round(extension,5),overlap=round(b["price"],5),
                prior=round((max(r.high for r in before) if sign>0 else min(r.low for r in before)),5)
                if before else None)


def evaluate(rows,daily,levels,period,use_joint=True,use_contrast=True):
    lookup={str(d.day):i for i,d in enumerate(daily)}
    candidates=joint(rows,levels,period) if use_joint else rows
    def signature(r):
        return r["direction"],tuple((p["date"],p["kind"],p["price"]) for p in r["confirmed_points"])
    pairs={}
    for r in candidates:
        if (r["status"]=="ACTIVE" and len(r["confirmed_points"])==3 and
                (r["family"],r["wave"]) in (("impulse","3"),("zigzag","C"))):
            pairs.setdefault(signature(r),set()).add(r["wave"])
    out=[]
    for row in candidates:
        terms=dict(row["score_terms"],third_c=0.)
        test=None
        if row["wave"] in ("3","C") and row["family"] in ("impulse","zigzag") and len(pairs.get(signature(row),()))==2:
            test=contrast(row["confirmed_points"],daily,lookup,row["direction"],levels)
            if use_contrast and test["preference"] not in ("open",row["wave"]):
                terms["third_c"]=-test["margin"]
        score=round(sum(terms.values()),7)
        before=score-sum(terms[k] for k in ("risk_decay","right_edge_buffer","soft_ceiling"))
        out.append(dict(row,contrast=test,score=score,score_terms=terms,score_before_monitor=round(before,7),
                        display_score=score))
    return out


def identity(row):
    return "/".join((row["family"],row["wave"],row["direction"],*(p["date"] for p in row["confirmed_points"])))


def ballot(ordered,daily):
    prior=daily[-6:-1]
    close=daily[-1].close
    breakout=None
    if len(prior)==5:
        breakout="up" if close>max(d.high for d in prior) else "down" if close<min(d.low for d in prior) else None
    return dict(day=str(daily[-1].day),close=close,breakout=breakout,
                scores={identity(r):r["score"] for r in ordered})


def advance(state,tape):
    """Pure transition on successive observed sessions. Never carry a missing path."""
    day=tape["day"]
    if state and day<=state["day"]:
        raise ValueError("Replay requires strictly increasing sessions")
    scores=tape["scores"]
    old=state.get("current") if state else None
    leader=max(scores,key=scores.get,default=None)
    tied=[k for k,v in scores.items() if v==scores[leader]]
    direction=lambda k:k.split("/")[2] if k else None
    if len({direction(k) for k in tied})>1:
        leader=None
    if old in tied and leader:
        leader=old
    current=old
    pending=None
    gap=round(scores[leader]-scores[old],7) if old in scores and leader else None
    if not leader:
        current=None
        reason="ambiguous" if tied else "empty"
    elif old not in scores:
        current=leader
        reason="unavailable" if old else "initial"
    elif leader==old:
        reason="hold"
    elif gap>=3 and tape["breakout"]==direction(leader):
        current=leader
        reason="breakout"
    elif gap>=1 and state.get("pending")==leader:
        current=leader
        reason="confirmed"
    elif gap>=1:
        pending=leader
        reason="pending"
    else:
        reason="narrow"
    return dict(day=day,previous=old,current=current,direction=direction(current),leader=leader,
                pending=pending,reason=reason,gap=gap,breakout=tape["breakout"],close=tape["close"],
                score=scores.get(current),ties=tied if len(tied)>1 else [])
