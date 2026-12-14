"""Executable smoke check for the actual assets and frozen desktop path."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zipfile import ZipFile
import json
import os
import struct

from market import stooq_online, tdx_file
from research import seal


def smoke(store,research):
    def spec(case,**changes):
        data=store.archives["cases"][case]
        return {"case_id":case,"source":"archive","symbol":data["symbol"],"date":data["published"][:10],
                "period":data["period"],"scale":"arithmetic","top":15,**changes}

    with ThreadPoolExecutor(max_workers=2) as workers:
        future=workers.submit(research.analyze,spec("sse-2015-06-08-replay"))
        sse,original=research.analyze(spec("sse-2024-02-12"))
        june,_=future.result()
    assert round(sse["last_bar"]["ohlc"][1],2)==2976.27
    assert sse["last_bar"]["closed"] is False
    assert all(row.day.isoformat()<"2024-02-12" for row in original)
    replay,_=research.analyze(spec("sse-2024-02-12",ghost=True))
    assert replay["ghost"] and replay["pit_sha256"]==sse["pit_sha256"] and replay["engine"]==sse["engine"]
    b=next(row for row in june["engine"] if row["wave"]=="B" and row["confirmed_points"][0]["date"]=="2007-10-16")
    assert round(sum(b["score_terms"].values()),7)==b["score"] and b["rank"]==12 and b["without_band_rank"]==1
    assert not june["conditions"] and round(b["score_terms"]["risk_decay"],2)==-18.12
    duplicate={"symbol":"000001.SH","family":b["family"],"origin":"2007-10-16","wave":"B",
               "price":5100,"known_at":"2015-06-08T00:00:00+08:00","basis":"extreme","operator":">","source":"desktop_manual"}
    invalid,_=research.analyze(spec("sse-2015-06-08-replay",conditions=[duplicate]))
    assert any(event["boundary"]["source"]=="desktop_manual" and event["event_day"]=="2015-06-08"
               for event in invalid["hard_veto_events"] if event["boundary"]["scope"]=="author_scenario")
    deep,_=research.analyze(spec("szse-2014-08-16"))
    assert deep["symbol"]!=sse["symbol"] and deep["pit_sha256"]!=sse["pit_sha256"]
    assert deep["engine"][1]["geometry"]=="tilted_converging_research"
    c,_=research.analyze(spec("sse-2015-07-15"))
    assert c["engine"][1]["confirmed_points"][2]["date"]=="2015-06-12"
    assert any(point["provisional"] and round(point["price"])==5178 for point in c["reference"])
    imported=tdx_file(struct.pack("<IIIIIfII",20240208,288000,296500,287900,294000,42000,300,0))
    assert next(iter(imported.values()))==(2880.,2965.,2879.,2940.,300.)
    with TemporaryDirectory(dir=store.directory) as working:
        path=Path(working)/"check.zip"
        seal(path,replay,original)
        with ZipFile(path) as archive:
            for line in archive.read("SHA256SUMS.txt").decode().splitlines():
                expected,name=line.split("  ",1)
                assert sha256(archive.read(name)).hexdigest()==expected
            body=json.loads(archive.read("拟合结果.json"))
            assert not body["ghost"] and max(body["days"])==str(original[-1].day)
        source=store.load("archive","000001.SH")
        copied={day:values for day,values in source.rows.items() if str(day)<="2024-02-12"}
        store.save("csv","000001.SH",copied,"test fixture","上证指数")
        comparisons=research.compare(spec("sse-2024-02-12",date="2024-02-08"),["archive","csv"])
        assert comparisons[0]["same_top3"] and comparisons[0]["missing"]==[0,0]
        time_compare=research.compare(spec("sse-2015-04-29"),["archive","csv"])[0]
        assert time_compare["as_of"]=="2015-04-29T00:00:00+08:00" and time_compare["missing"]==[0,0]
        with patch.dict(os.environ,{"STOOQ_API_KEY":"test-key"}),patch("requests.get") as request:
            request.return_value.ok=True
            request.return_value.text="Date,Open,High,Low,Close\n2024-02-08,500,530,480,520\n"
            rows=list(stooq_online("xauusd",date(2024,2,8),date(2024,2,8)))
            assert request.call_args.kwargs["params"]=={"s":"xauusd","i":"d","d1":"20240208","d2":"20240208","apikey":"test-key"}
            assert rows==[{"date":"2024-02-08","open":"500","high":"530","low":"480","close":"520"}]
        with patch.dict(os.environ,{"STOOQ_API_KEY":"  test-key  "}),patch("requests.get") as request:
            header="Date,Open,High,Low,Close\n"
            request.side_effect=[Mock(ok=True,text=header),
                                 Mock(ok=True,text=header+"2024-02-08,500,530,480,520\n")]
            assert list(stooq_online("xauusd",date(2024,2,8),date(2024,2,8)))==rows
            assert [call.args[0] for call in request.call_args_list]==[
                "https://stooq.com/q/d/l/","https://stooq.pl/q/d/l/"]
            assert all(call.kwargs["params"]["apikey"]=="test-key" for call in request.call_args_list)
    return {"quarter_high":sse["last_bar"]["ohlc"][1],"june8_ranks":[b["without_band_rank"],b["rank"]],
            "june8_penalty":b["score_terms"]["risk_decay"],"ghost_isolation":True,"triangles_and_recovery":True,
            "hard_condition":True,"tdx_decode":True,"compare_and_snapshot":True,"exact_publication_cutoff":True,
            "stooq_mock_transport":True,"stooq_empty_csv_fallback":True,"frozen_policy":research.policy.fingerprint}
