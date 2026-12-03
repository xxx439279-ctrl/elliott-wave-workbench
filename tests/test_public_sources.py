from datetime import datetime, timezone

import pytest
import requests

from elliott_wave.data.databento_provider import ProviderError
from elliott_wave.data.public_providers import SinaGoldProvider
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore


def fake_response(text):
    class Response:
        def raise_for_status(self): pass
    result=Response()
    result.text=text
    return result


def test_sina_parses_jsonp_preserves_vendor_identity_and_dates(monkeypatch,tmp_path):
    text='var _gold=([{"date":"2024-01-02","open":"2000","high":"2005","low":"1990","close":"2002","volume":"0"},{"date":"2024-01-03","open":"2002","high":"2008","low":"2000","close":"2006","volume":"10"}]);'
    monkeypatch.setattr(requests,"get",lambda *a,**k:fake_response(text))
    service=WorkbenchService(SQLiteStore(tmp_path/"feed.db"),None)
    result=service.fetch_market_data("sina","GC.SINA","1d",datetime(2024,1,2,tzinfo=timezone.utc),datetime(2024,1,3,tzinfo=timezone.utc))
    assert result["stored"]==1 and result["symbol"]=="GC.SINA"
    assert result["source"]=="sina:GC"
    bars=service.store.get_bars("GC.SINA","1d",source="sina:GC")
    assert bars[0].contract_id is None and bars[0].adjustment==0
    assert "volume_not_provided" in bars[0].quality_flags
    assert service.store.get_bars("GC.v.0","1d")==[]


def test_public_source_transport_failure_is_actionable(monkeypatch):
    def unavailable(*a,**k): raise requests.Timeout("test")
    monkeypatch.setattr(requests,"get",unavailable)
    with pytest.raises(ProviderError,match="新浪行情暂不可用"):
        SinaGoldProvider().fetch_bars("GC.SINA","1d",datetime(2024,1,1,tzinfo=timezone.utc),datetime(2024,2,1,tzinfo=timezone.utc))


def test_sina_does_not_mislabel_hourly_or_databento_symbols():
    with pytest.raises(ProviderError,match="仅支持"):
        SinaGoldProvider().fetch_bars("GC.v.0","1h",None,None)


def test_empty_feed_is_not_replaced_by_demo_data(monkeypatch,tmp_path):
    monkeypatch.setattr(requests,"get",lambda *a,**k:fake_response("var _gold=([]);"))
    service=WorkbenchService(SQLiteStore(tmp_path/"empty.db"),None)
    with pytest.raises(ValueError,match="没有可用"):
        service.fetch_market_data("sina","GC.SINA","1d",datetime(2024,1,1,tzinfo=timezone.utc),datetime(2024,2,1,tzinfo=timezone.utc))
    assert service.store.list_series()==[]


def test_schema_change_returns_provider_error(monkeypatch):
    monkeypatch.setattr(requests,"get",lambda *a,**k:fake_response('var _gold=([{"date":"2024-01-02","close":"2000"}]);'))
    with pytest.raises(ProviderError,match="响应字段"):
        SinaGoldProvider().fetch_bars("GC.SINA","1d",datetime(2024,1,1,tzinfo=timezone.utc),datetime(2024,2,1,tzinfo=timezone.utc))
