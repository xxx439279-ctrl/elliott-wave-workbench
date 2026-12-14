"""Exercise bundled UI and bridge together in a private WebView2 window."""

from datetime import date
from hashlib import sha256
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch
from zipfile import ZipFile
import json
import logging
import sys

import webview

def verify_window(store, research, page, bridge_type):
    directory=store.directory
    export=directory/"ui-export.zip"
    sample=directory/"mapped.csv"
    reference=directory/"reference.json"
    original=store.load("archive","000001.SH")
    fixture=dict(original.rows)
    shock=date(2015,6,12)
    op,_,lo,close,volume=fixture[shock]
    fixture[shock]=(op,5168,lo,close,volume)
    with sample.open("w",encoding="utf-8",newline="") as stream:
        from csv import writer
        rows=writer(stream)
        rows.writerow(("日期","开盘","高点列","最低","收盘","成交量"))
        rows.writerows((day,*values) for day,values in sorted(fixture.items()))
    reference.write_text(json.dumps([{"date":"2015-06-08","price":5146.949,"label":"QA 参考"}]),encoding="utf-8")

    def choose(kind,**options):
        if kind==webview.FileDialog.SAVE:
            return (str(export),)
        suffix="*.json" if "*.json" in options["file_types"][0] else "*.csv"
        return (str(reference if suffix=="*.json" else sample),)

    started,release,finished=Event(),Event(),Event()
    blocked=Event()
    real_analyze=research.analyze
    def delay_forecast(request):
        is_old=request["symbol"]=="399001.SZ" and request["date"]=="2024-02-12"
        if is_old:
            started.set()
            if not release.wait(45):
                raise TimeoutError("测试门闩未释放")
        try:
            return real_analyze(request)
        finally:
            if is_old:
                finished.set()

    def deny(*args,**kwargs):
        blocked.set()
        raise OSError("UI 验收禁用行情同步")

    research.analyze=delay_forecast
    bridge=bridge_type(store,research,choose)
    window=webview.create_window("黄金波浪研究台 · 交付复验",html=page,js_api=bridge,
                                 width=1480,height=960,hidden=True,background_color="#101824")
    bridge._window=window
    window.events.closed+=bridge._close
    result={}
    failure=[]
    js=window.evaluate_js

    def wait(expression, label):
        deadline=monotonic()+30
        while monotonic()<deadline:
            if js(expression):
                return
            sleep(.07)
        detail=js("({status:$('busy').textContent,date:state.view?.as_of,symbol:state.symbol,tab:state.nav,"
                  "modal:{open:$('modal').open,value:$('modal').returnValue,invalid:[...$('modalBody').querySelectorAll(':invalid')].map(n=>n.validationMessage)},"
                  "conditions:state.conditions})")
        raise AssertionError(f"{label} · {detail}")

    def ready(symbol, day):
        wait(f"state.fittedId && state.view?.symbol==='{symbol}' && state.view.as_of.startsWith('{day}')",f"载入 {symbol} {day}")

    def case(identifier):
        js(f"document.querySelector('[data-case=\"{identifier}\"]').click()")

    def run():
        try:
            assert window.events.loaded.wait(25)
            wait("state.fittedId && candle.data().length > 8", "首次离线拟合")
            assert not webview.http.global_server
            assert js("location.protocol==='about:' && !performance.getEntriesByType('resource').some(r=>r.name.startsWith('http'))")
            js("$('source').value='equity';$('source').dispatchEvent(new Event('change'))")
            wait("state.symbol==='603259.SH' && $('empty').textContent.includes('同步')","个股数据入口")
            js("document.querySelector('#navTabs [data-value=cases]').click()")
            js("document.querySelector('.decisions').click()")
            wait("document.querySelectorAll('.caseHistory details').length>=10","历史决策库")
            js("$('modalOk').click()")
            case("sse-2024-02-12")
            ready("000001.SH","2024-02-12")
            assert js("document.querySelectorAll('.forest > details').length>=3")
            assert js("state.view.last_bar.ohlc[1]===2976.268 && $('ohlc').textContent.includes('2,976.27') && !!document.querySelector('#metadata .hot')")
            assert js("document.querySelector('#chart canvas').width>0 && $('overlay').width>0 && candle.data().at(-1).high===2976.268")
            baseline=js("state.view.pit_sha256")
            js("$('ghost').click()")
            wait("state.fittedId && ghost.data().length>0","幽灵 K 线渲染")
            assert js("state.view.pit_sha256")==baseline
            js("$('ghost').click(); $('latest').click();")
            wait("state.fittedId && state.view.as_of.slice(0,10)>'2024-02-12'","回到最新")
            js("$('symbol').value='399001.SZ'; $('asof').value='2024-02-12'; $('asof').dispatchEvent(new Event('change')); $('symbol').dispatchEvent(new Event('change'))")
            assert started.wait(10)
            case("sse-2024-02-12")
            ready("000001.SH","2024-02-12")
            release.set()
            assert finished.wait(30)
            assert js("state.view.symbol==='000001.SH' && $('instrumentSymbol').textContent==='000001.SH' && candle.data().at(-1).high===2976.268")
            js("$('timeline').value=1000; $('timeline').dispatchEvent(new Event('input')); document.querySelector('[data-case=\"sse-2015-06-08-replay\"]').click()")
            ready("000001.SH","2015-06-08")
            assert js("state.view.engine[10].risk_deduction>18.11 && state.view.engine[10].without_band_rank===1")
            js("document.querySelectorAll('#candidates .candidate')[10].click(); document.querySelectorAll('#candidates input')[10].click(); document.querySelectorAll('#candidates input')[0].click()")
            assert js("selected().rank===11 && $('targets').textContent.includes('18.12') && pairPlot.getOption().series[0].data.length>3")
            assert js("pairPlot.getOption().series[0].data.every((d,i,a)=>!i||Math.abs(a[i-1].value)>=Math.abs(d.value))")
            js("document.querySelector('#dockTabs [data-value=play]').click(); $('track').click(); $('timeline').value=state.timeline.indexOf('2015-06-05'); $('timeline').dispatchEvent(new Event('input'))")
            ready("000001.SH","2015-06-05")
            js("$('playButton').click()")
            ready("000001.SH","2015-06-08")
            js("$('playButton').click()")
            assert js("state.view.scenario.previous && state.switches.length>=2 && $('followScenario').checked")
            js("$('switchLog').click()")
            wait("$('modal').open && document.querySelectorAll('.caseHistory details').length>=2","动态记录")
            js("$('modalOk').click()")
            assert js("timelinePlot.getOption().series[1].data.includes(11) && timelinePlot.getOption().series[2].data.includes(1)")
            js("$('referenceImport').click()")
            wait("state.manualRef?.[0].label==='QA 参考' && $('reference').checked","参考真值导入")
            js("document.querySelectorAll('#candidates .candidate')[10].click(); $('line').click(); showInvalidation({point:{y:candle.priceToCoordinate(5100)}})")
            wait("$('modal').open && $('modalTitle').textContent.includes('外挂')","图上外挂条件")
            js("$('modalBody').querySelector('input[type=number]').value='5100'; $('modalBody').querySelector('select').value='>'; $('modalOk').click()")
            wait("state.fittedId && state.view.hard_veto_events.some(e=>e.boundary.source==='desktop_manual' && e.event_day==='2015-06-08')","外挂失效响应")
            js("document.querySelector('#dockTabs [data-value=trial]').click(); $('ruleRows').querySelector('button').click()")
            wait("state.fittedId && !state.view.conditions.length","移除外挂恢复独立自动轨")
            js("$('import').click()")
            wait("$('modal').open && $('modalTitle').textContent.includes('CSV')","CSV 列映射")
            js("[...$('modalBody').querySelectorAll('select')][3].value='高点列'; $('modalOk').click()")
            wait("state.fittedId && state.view.request.source==='csv'","导入后自动拟合")
            case("sse-2015-04-29")
            ready("000001.SH","2015-04-29")
            js("document.querySelectorAll('#candidates .candidate')[0].click()")
            assert js("document.querySelector('.choice').textContent.includes('端点一致') && selected().rank===1")
            js("document.querySelectorAll('.waveTree > details > summary')[1].click()")
            assert js("document.querySelector('.waveTree details[open] details').textContent.includes('2009-08-04')")
            js("document.querySelector('.waveTree details[open] details summary').click()")
            assert js("document.querySelectorAll('.waveTree details[open]').length===2")
            js("document.querySelector('#scale [data-value=log]').click()")
            wait("state.fittedId && state.view.scale==='log'","对数坐标拟合")
            js("$('source').value='csv';$('source').dispatchEvent(new Event('change'))")
            wait("state.fittedId && state.view.request.source==='csv'","同标的切换行情源")
            assert js("state.view.request.period==='month' && state.view.scale==='log' && state.view.as_of==='2015-04-29T00:00:00+08:00' && candle.data().length===state.view.bars.length")
            js("document.querySelector('#scale [data-value=arithmetic]').click()")
            case("sse-2015-06-08-replay")
            ready("000001.SH","2015-06-08")
            toggle="k=>document.querySelector('#modalBody input[value='+k+']')"
            js("$('asof').value='2015-06-12';$('asof').dispatchEvent(new Event('change'))")
            ready("000001.SH","2015-06-12")
            js(f"$('compare').click(); ({toggle})('csv').checked=true; $('modalOk').click()")
            wait("document.querySelector('#crossResults table') && $('alerts').textContent.includes('数据告警')","跨源盘中阈值告警")
            assert js("$('crossResults').textContent.includes('2015-06-12')")
            js("document.querySelector('#dockTabs [data-value=trial]').click(); $('flat_floor').value='0.81'; $('amplitude_knee').value='0.4'; $('enumeration_weight').value='0'; $('start_skip').value='20'; $('trialRun').click()")
            wait("state.fittedId && state.view.request.trial.start_skip===20","四参数试算")
            assert js("$('metadata').textContent.includes('临时试算')")
            js("$('trialReset').click();")
            wait("state.fittedId && !Object.keys(state.view.request.trial).length","冻结参数恢复")
            js("$('ghost').click();")
            wait("state.fittedId && ghost.data().length>0","导出前幽灵图层")
            js("$('seal').click()")
            wait("$('busy').textContent.includes('已封存')","窗口封存导出")
            with ZipFile(export) as archive:
                for row in archive.read("SHA256SUMS.txt").decode().splitlines():
                    expected,name=row.split("  ",1)
                    assert sha256(archive.read(name)).hexdigest()==expected
                output=json.loads(archive.read("拟合结果.json"))
                assert not output["ghost"] and max(output["days"])=="2015-06-12"
            assert not blocked.is_set()
            result.update({"no_local_http_server":True,"no_network_sources_called":True,"quarter_high":2976.268,
                           "stale_reply_and_slider_cancelled":True,"source_switch_keeps_pit_and_scale":True,"june8_ranks":[1,11],"pairwise_order":True,"nested_expansion":True,"forests":True,"casebook":True,"switch_history":True,
                           "pit_playback":True,"reference_import":True,"chart_condition":True,"csv_mapping":True,"cross_source_alert":True,
                           "trial_and_reset":True,"seal_hashes":True,"ghost_isolation":True})
        except Exception as error:
            failure.append(error)
        finally:
            release.set()
            window.destroy()

    with patch.object(store,"sync",deny):
        webview.start(run,gui="edgechromium" if sys.platform=="win32" else None,http_server=False)
    if failure:
        logging.getLogger(__name__).error("WebView2 verification failed",exc_info=failure[0])
        raise failure[0]
    return result
