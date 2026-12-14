"""Regression tests for the new desktop research layer without network access."""
import sys
from datetime import date
from pathlib import Path

import pytest

DESKTOP=Path(__file__).resolve().parents[1]/"desktop"
sys.path.insert(0,str(DESKTOP))
from equity import aligned, ledger, decode
from forest import Turn, patterns, forests, role
from market import MarketStore
from casebook import build
from elliott_wave.engine.pit_market import freeze_sessions, aggregate
sys.path.pop(0)


@pytest.mark.parametrize("prices,expected",[
    ([10,20,14,30,22,33],{"impulse"}),
    ([10,20,14,30,19,33],set()),
    ([10,20,16,23,21,35],set()),
    ([10,20,13,18,15,17],{"triangle"}),
    ([10,20,14,22],{"zigzag"}),
    ([10,20,9,22],{"flat"}),
    ([10,20,10.5,22],{"flat","zigzag"}),
])
def test_structures_and_mirrors(prices,expected):
    for sign in (1,-1):
        seq=[Turn(str(i),100+sign*x,sign*(-1)**(i+1),i) for i,x in enumerate(prices)]
        assert {k for k,_ in patterns(seq)}==expected


def test_price_basis(tmp_path):
    store=MarketStore(DESKTOP/"assets",tmp_path)
    series=store.load("archive","000001.SH")
    days=sorted(series.rows)[-100:]
    rows=series.sessions(days)
    entries=[dict(date=d,hfq_factor=f) for d,f in zip(days[::40],(1,2,3))]
    events=decode(ledger(entries,days))
    for i in (39,40,79,80,99):
        raw,visible=freeze_sessions(rows,rows[i].end_time,"equity_raw",events)
        tape=aligned(raw,visible)
        assert tape[-1].close==rows[i].close
        assert tape[0].close==pytest.approx(rows[0].close/(1+i//40))
        assert aggregate(raw,"month",rows[i].end_time,visible)[-1].high==aggregate(tape,"month",rows[i].end_time)[-1].high
    with pytest.raises(ValueError):
        ledger(entries+entries,days)


def test_independent_trees(tmp_path):
    series=MarketStore(DESKTOP/"assets",tmp_path).load("archive","000001.SH")
    daily=series.sessions(sorted(series.rows))
    levels,summary=forests(daily,daily[-1].end_time)
    assert all(summary[f]["count"]>0 for f in levels)
    assert summary["month"]["linked"] and summary["week"]["linked"]
    seen=0
    for frame,index in levels.items():
        for (_,count),choices in index.items():
            assert all(choices[i]["quality"]>=choices[i+1]["quality"] for i in range(len(choices)-1))
            for option in choices:
                assert (option["pattern"]=="impulse")==(count==5)
                for child in option["children"]:
                    seen+=1
                    i=child["leg"]-1
                    a,b=option["points"][i:i+2]
                    sub=child["best"]
                    assert sub["frame"]=={"month":"week","week":"day"}[frame]
                    assert (sub["pattern"]=="impulse")==(role(option["pattern"],i)==5)
                    for pt,src in ((sub["points"][0],a),(sub["points"][-1],b)):
                        assert (pt["date"],pt["price"])==(src.day,src.price)
    assert seen>0


def test_notes_and_pit_separation(tmp_path):
    store=MarketStore(DESKTOP/"assets",tmp_path)
    history=build(store)
    assert build(store)==history
    assert len({r["author"] for r in history})>=2
    for row in history:
        assert row["observation"]["last"]<row["published"]<row["outcome"]["end"]
        assert row["observation"]["sources"]
        if row["previous_id"]:
            previous=next(r for r in history if r["id"]==row["previous_id"])
            assert previous["published"]<row["published"]
            assert previous["author"]==row["author"] and previous["symbol"]==row["symbol"]
