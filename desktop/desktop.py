"""PyWebView entry point. All market and fit work stays off the window thread."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import logging
import os
import sys
import threading

import webview

from market import MarketStore, csv_rows
from research import Research, seal, continue_scenario


ROOT = Path(__file__).resolve().parent
log = logging.getLogger("wave_desktop")


class Bridge:
    def __init__(self, store, research, select_file=None):
        self._store=store
        self._research=research
        self._workers=ThreadPoolExecutor(max_workers=3,thread_name_prefix="行情分析")
        self._lock=threading.Lock()
        self._latest={}
        self._winner=None
        self._window=None
        self._stopped=False
        self._select_file=select_file

    def _dialog(self, kind, **options):
        chooser=self._select_file or self._window.create_file_dialog
        return chooser(kind,**options)

    def _send(self, kind, stamp, task):
        with self._lock:
            prior = self._latest.get(kind)
            if prior and stamp<=prior[0]:
                return
            if prior:
                prior[1].cancel()
            pending=self._workers.submit(task)
            self._latest[kind]=(stamp,pending)
        pending.add_done_callback(lambda answer:self._done(kind,stamp,answer))

    def _done(self, kind, stamp, answer):
        if answer.cancelled():
            return
        try:
            result=answer.result()
            if kind=="fit":
                result,observed=result
            message={"kind":kind,"id":stamp,"value":result}
            encoded=json.dumps(message,ensure_ascii=True,allow_nan=False)
        except Exception as error:
            log.exception("Desktop request failed: %s", kind)
            encoded=json.dumps({"kind":kind,"id":stamp,"error":str(error)},ensure_ascii=True)
            observed=None
        with self._lock:
            if self._stopped or self._latest[kind][0]!=stamp:
                return
            if kind=="fit" and observed is not None:
                self._winner=(stamp,result,observed)
        if self._window:
            try:
                self._window.evaluate_js(f"window.waveResponse({encoded})")
            except Exception:
                log.debug("Window no longer available",exc_info=True)

    def casebook(self):
        from casebook import build
        return build(self._store)

    def catalog(self):
        return self._store.catalog()

    def fit(self, stamp, request):
        with self._lock:
            previous=self._winner[1] if self._winner and self._winner[0]==request.get("predecessor") else None
        def resolve():
            packet,observed=self._research.analyze(request)
            continue_scenario(packet,previous)
            return packet,observed
        self._send("fit",stamp,resolve)

    def compare(self, stamp, request, sources):
        self._send("compare",stamp,lambda:self._research.compare(request,sources))

    def sync(self, stamp, source, symbol, full):
        def synchronize():
            series=self._store.sync(source,symbol,full=full)
            return {"source":source,"symbol":symbol,"count":len(series.rows),"through":str(max(series.rows))}
        self._send("sync",stamp,synchronize)

    def open_file(self, kind):
        filters={"csv":("CSV (*.csv)","所有文件 (*.*)"),"tdx":("通达信日线 (*.day)",),"reference":("标注 JSON (*.json)",)}
        selected=self._dialog(webview.FileDialog.OPEN,file_types=filters[kind])
        return selected[0] if selected else None

    def csv_columns(self, filename):
        return csv_rows(Path(filename).read_bytes()).fieldnames

    def import_data(self, stamp, kind, filename, symbol, name, columns, basis="index_raw"):
        def import_job():
            if kind=="csv":
                result=self._store.import_csv(Path(filename),symbol,name,columns,basis)
            elif kind=="stooq":
                result=self._store.import_stooq(Path(filename),symbol,columns)
            else:
                result=self._store.import_tdx(Path(filename),symbol)
            return {"catalog":self._store.catalog(),"source":result.source,"symbol":result.instrument.symbol}
        self._send("import",stamp,import_job)

    def import_adjustment(self, stamp, filename, symbol):
        self._send("adjustment",stamp,lambda:self._store.import_adjustments(Path(filename),symbol))

    def import_reference(self, filename):
        rows=json.loads(Path(filename).read_bytes())
        if isinstance(rows,dict):
            rows=[{**r,"provisional":key=="tentative_anchors"} for key in ("anchors","tentative_anchors") for r in rows.get(key,[])]
        if not rows or not all({"date","price","label"}<=row.keys() for row in rows):
            raise ValueError("标注需提供 date、price、label。")
        return rows

    def save_snapshot(self, stamp, fit_stamp):
        with self._lock:
            winner=self._winner
        if not winner or winner[0]!=fit_stamp:
            raise ValueError("请等待本次拟合完成再封存。")
        selection=self._dialog(webview.FileDialog.SAVE,save_filename=f"PIT-{winner[1]['symbol']}.zip",file_types=("ZIP (*.zip)",))
        if not selection:
            return False
        path=Path(selection[0])
        def export():
            seal(path,winner[1],winner[2])
            return str(path)
        self._send("seal",stamp,export)
        return True

    def _close(self):
        with self._lock:
            self._stopped=True
        self._workers.shutdown(wait=False,cancel_futures=True)


def html(view):
    result=(view/"index.html").read_text(encoding="utf-8")
    result=result.replace("/*DESKTOP_STYLE*/",(view/"style.css").read_text(encoding="utf-8"))
    for token,name in (("LIGHTWEIGHT","lightweight.js"),("ECHARTS","echarts.js"),("APP","app.js")):
        code=(view/name).read_text(encoding="utf-8").replace("</script","<\\/script")
        result=result.replace(f"/*{token}*/",code)
    return result


def main():
    parser=argparse.ArgumentParser()
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--equity-check",type=Path)
    modes.add_argument("--self-test",type=Path)
    modes.add_argument("--ui-self-test",type=Path)
    parser.add_argument("--data",type=Path, default=Path(os.environ.get("LOCALAPPDATA",Path.cwd()))/"ElliottWaveResearch")
    parser.add_argument("--replay-from")
    parser.add_argument("--replay-through")
    args=parser.parse_args()
    args.data.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(filename=args.data/"desktop.log",level=logging.INFO,encoding="utf-8")
    if args.equity_check:
        store=MarketStore(ROOT/"assets",args.data)
        series=store.sync("equity","603259.SH")
        engine=Research(store)
        spec=dict(source="equity",symbol="603259.SH",period="month")
        result,_=engine.analyze(spec)
        if args.replay_from:
            previous=None
            history=[]
            for day in sorted(series.rows):
                if args.replay_from<=str(day)<=(args.replay_through or str(max(series.rows))):
                    packet,_=engine.analyze(dict(spec,date=str(day)))
                    continue_scenario(packet,previous)
                    history.append(packet["scenario"])
                    previous=packet
            result["history"]=history
        args.equity_check.write_text(json.dumps(result,ensure_ascii=False,allow_nan=False),encoding="utf-8")
        return
    if report:=args.self_test or args.ui_self_test:
        with TemporaryDirectory(dir=args.data,prefix="verification-") as directory:
            store=MarketStore(ROOT/"assets",Path(directory))
            research=Research(store)
            if args.ui_self_test:
                from desktop_ui_check import verify_window
                result=verify_window(store,research,html(ROOT/"ui"),Bridge)
            else:
                from desktop_checks import smoke
                result=smoke(store,research)
        report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
        return
    store=MarketStore(ROOT/"assets",args.data)
    research=Research(store)
    bridge=Bridge(store,research)
    bridge._window=webview.create_window("黄金波浪研究台 · 0.13.0",html=html(ROOT/"ui"),js_api=bridge,
                                        width=1510,height=960,min_size=(1030,690),background_color="#101824")
    bridge._window.events.closed+=bridge._close
    webview.start(gui="edgechromium" if sys.platform=="win32" else None,http_server=False)


if __name__=="__main__":
    main()
