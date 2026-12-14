"""Independent enumeration, direction mirrors and replay transition gates."""
from itertools import product
from types import SimpleNamespace
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"desktop"))
from scenarios import advance, assignment, ballot, contrast
from research import continue_scenario
sys.path.pop(0)


def test_joint_against_exhaustive():
    groups=[[(.75,"day",1),(.7,"week",2)],[(.85,"week",3),(.6,"day",4)],
            [(.95,"week",5)],[],[(.8,"month",6)]]
    def value(seq):
        cost=sum(.15 for a,b in zip(seq,seq[1:]) if a and b and a[1]!=b[1])
        return (sum(v[0] for v in seq if v)-cost)/len(seq)
    best=max(product(*(g or [None] for g in groups)),key=value)
    score,selected=assignment(groups)
    assert selected==list(best)
    assert selected[0][2]==2  # local winner 1 would force a frame jump
    assert score==pytest.approx(value(best))


def compare(closes,multiplier=1,mirror=False):
    def price(v):
        return multiplier*(1/v if mirror else v)
    series=[SimpleNamespace(day=i,high=price(v),low=price(v),close=price(v)) for i,v in enumerate(closes)]
    points=[dict(date=str(i),price=price(closes[i])) for i in (6,9,11)]
    return contrast(points,series,{str(i):i for i in range(len(series))},"down" if mirror else "up")


@pytest.mark.parametrize("tail,expected",[
    ([108,112,118,123,129],"3"),
    ([118,120,109,106,104],"C"),
    ([104,105,106],"open"),
])
def test_context(tail,expected):
    values=[117,115,113,108,106,104,100,103,105,110,107,103]+tail
    for factor,mirror in product((1,5),(False,True)):
        result=compare(values,factor,mirror)
        assert result["preference"]==expected


A="zigzag/B/down/a/b"
B="impulse/3/up/b/c/d"
C="zigzag/C/up/b/c/d"


def vote(n,values,breakout=None):
    return dict(day=str(n),scores=values,breakout=breakout,close=100.)


def test_persistent_switch_and_reset():
    a=advance(None,vote(1,{A:5,B:4}))
    b=advance(a,vote(2,{B:5.9,A:5}))
    assert b["current"]==A and b["reason"]=="narrow"
    c=advance(b,vote(3,{B:6,A:5}))
    assert c["current"]==A and c["pending"]==B
    d=advance(c,vote(4,{B:6,A:5}))
    assert d["current"]==B and d["reason"]=="confirmed"
    assert advance(c,vote(4,{C:6,A:5}))["current"]==A
    assert advance(d,vote(5,{A:9,B:6},"down"))["reason"]=="breakout"
    assert advance(d,vote(5,{A:9,B:6},"up"))["reason"]=="pending"
    assert advance(d,vote(5,{A:4}))["reason"]=="unavailable"
    assert advance(d,vote(5,{}))["current"] is None
    assert advance(d,vote(5,{A:6,B:6}))["direction"] is None
    assert advance(d,vote(5,{C:6,B:6}))["current"]==B
    with pytest.raises(ValueError):
        advance(d,vote(4,{B:7}))


def test_snapshot_continuity():
    def frame(n,scores):
        v=vote(n,scores)
        return dict(request=dict(period="week"),days=list("123"),file_sha256="test",
                    scenario=advance(None,v),election=v)
    old=frame(1,{A:7})
    for n,extra,expected in [(2,{},A),(3,{},B),(2,dict(file_sha256="changed"),B),
                              (2,dict(request=dict(period="month")),B)]:
        row=frame(n,{A:7,B:7.5})
        row.update(extra)
        continue_scenario(row,old)
        assert row["scenario"]["current"]==expected


def test_close_not_intraday():
    tape=[SimpleNamespace(day=i,high=101,low=98,close=100) for i in range(6)]
    tape[-1].high=120
    assert ballot([],tape)["breakout"] is None
    tape[-1].close=102
    assert ballot([],tape)["breakout"]=="up"
