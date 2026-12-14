"""Daily adapters, local cache, and loading of immutable research archives."""

from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from io import RawIOBase, StringIO
from itertools import chain
from math import isfinite
from pathlib import Path
from zoneinfo import ZoneInfo
from zipfile import BadZipFile, ZipFile
import csv
import json
import sqlite3
import struct
import threading

import equity
from catalog import Instrument, SOURCES, SYMBOLS, describe
from elliott_wave.engine.pit_market import Adjustment, Session, load_adjustments
from elliott_wave.engine.reference_cases import MARKET_TZ


FIELDS = ("date", "open", "high", "low", "close", "volume")
CN_KEYS = dict(zip(FIELDS, ("日期", "开盘", "最高", "最低", "收盘", "成交量"), strict=True))
BAO_LOCK = threading.Lock()


def digest(data):
    return sha256(data).hexdigest()


def checked(path, expected):
    data = path.read_bytes()
    if digest(data) != expected:
        raise ValueError(f"归档校验失败 · {path.name}")
    return data


def normalized(frames):
    rows = {}
    for item in frames:
        day = date.fromisoformat(str(item["date"]).strip()[:10].replace("/","-"))
        if day.weekday() > 4:
            raise ValueError(f"日线包含周末日期 {day}，请核对交易日标签。")
        op, hi, lo, cl = (float(item[name]) for name in FIELDS[1:5])
        vol = float(item.get("volume") or 0)
        values = (op, hi, lo, cl, vol)
        if not all(map(isfinite, values)) or not lo <= min(op, cl) <= max(op, cl) <= hi or vol < 0:
            raise ValueError(f"{day} 的开高低收或成交量无效。")
        if day in rows and rows[day] != values:
            raise ValueError(f"{day} 存在相互冲突的重复日线。")
        rows[day] = values
    if not rows:
        raise ValueError("数据源没有返回可用的日线。")
    return rows


def normalized_provider(frames):
    """Exclude malformed vendor rows and record the exact trade dates in provenance."""
    rows,omitted={},[]
    for row in frames:
        try:
            accepted=normalized((row,))
        except (ValueError, TypeError, KeyError):
            omitted.append(str(row.get("date","")))
            continue
        day,values=next(iter(accepted.items()))
        if day in rows and values!=rows[day]:
            raise ValueError(f"{day} 有相互冲突的多条行情")
        rows[day]=values
    return rows,omitted


def csv_bytes(rows):
    content = StringIO(newline="")
    writer = csv.writer(content, lineterminator="\n")
    writer.writerow(FIELDS)
    writer.writerows((day, *values) for day, values in sorted(rows.items()))
    return content.getvalue().encode("utf-8")


def csv_rows(body, mapping=None):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            raw = body.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("CSV 编码应为 UTF-8 或 GB18030。")
    return csv.DictReader(StringIO(raw), dialect=csv.Sniffer().sniff(raw[:8192], delimiters=",;\t"))


def parse_csv(body, mapping=None):
    reader = csv_rows(body)
    columns = mapping or {name: name for name in FIELDS}
    if any(columns.get(name) not in (reader.fieldnames or ()) for name in FIELDS[:-1]):
        raise ValueError("请映射日期、开、高、低、收五列。")
    return normalized({field: row.get(columns.get(field)) for field in FIELDS} for row in reader)


def tdx_decode(body):
    schema = struct.Struct("<IIIIIfII")
    rows, skipped = [], []
    for number, op, hi, lo, cl, _, vol, _ in schema.iter_unpack(body):
        day=datetime.strptime(str(number),"%Y%m%d").date()
        if day.weekday()>4 or not lo<=min(op,cl)<=max(op,cl)<=hi:
            skipped.append(day.isoformat())
            continue
        rows.append(dict(zip(FIELDS,(day,op/100,hi/100,lo/100,cl/100,vol),strict=True)))
    return normalized(rows),skipped


def tdx_file(body):
    return tdx_decode(body)[0]


def last_trading_bound(item, now=None):
    zone = ZoneInfo(item.zone)
    stamp = now.astimezone(zone) if now else datetime.now(zone)
    return stamp.date() - timedelta(days=stamp.time() < time.fromisoformat(item.close))


class TdxArchive(RawIOBase):
    """Random-access view of the vendor ZIP. Only the selected index is downloaded."""

    url="https://data.tdx.com.cn/vipdoc/hsjday.zip"

    def __init__(self, client):
        self.client=client
        self.position=0
        self.name=self.url
        self.etag=None
        self.modified=None
        body,head=self.range("bytes=-65536")
        self.total=int(head["Content-Range"].rsplit("/",1)[1])
        self.tail=(self.total-len(body),body)
        self.block=self.tail
        self.etag=head.get("ETag")
        self.modified=head.get("Last-Modified")

    def range(self, spec):
        headers={"Range":spec,"Accept-Encoding":"identity"}
        if marker:=self.etag or self.modified:
            headers["If-Range"]=marker
        with self.client.get(self.url,headers=headers,stream=True,timeout=15) as response:
            if response.status_code != 206 or "Content-Range" not in response.headers:
                raise OSError("通达信归档没有返回可验证的字节区间。")
            if self.etag and response.headers.get("ETag") not in (self.etag,None):
                raise OSError("通达信归档正在更新，请稍后重试。")
            return response.content,response.headers

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        position=(0,self.position,self.total)[whence]+offset
        if position<0:
            raise OSError("Invalid ZIP offset")
        self.position=position
        return position

    def read(self, size=-1):
        start=self.position
        end=self.total if size<0 else min(self.total,start+size)
        if start>=end:
            return b""
        first,body=self.tail if start>=self.tail[0] else self.block
        if start<first or end>first+len(body):
            body,headers=self.range(f"bytes={start}-{min(self.total,end+65536)-1}")
            if not headers["Content-Range"].startswith(f"bytes {start}-") or len(body)<end-start:
                raise OSError("通达信归档返回了错误的文件区间。")
            first=start
            self.block=(first,body)
        self.position=end
        return body[start-first:end-first]


def tdx_official(code, start, end):
    import requests

    with requests.Session() as client, TdxArchive(client) as source, ZipFile(source) as archive:
        member=next((entry for entry in archive.infolist() if entry.filename.lower().endswith(f"/{code}.day")),None)
        if member is None:
            raise ValueError(f"通达信正式归档不含 {code}.day")
        rows,skipped=tdx_decode(archive.read(member))
        provenance="通达信官网日线归档"
        if skipped:
            provenance+=f" · 跳过 {len(skipped)} 个非标准日线日期："+"、".join(skipped)
        for day,values in rows.items():
            if start<=day<=end:
                yield {**dict(zip(FIELDS,(day,*values),strict=True)),"_provenance":provenance}


def tdx_online(code, start, end):
    try:
        rows=list(tdx_official(code,start,end))
    except (OSError, BadZipFile, ValueError):
        rows=[]
    if rows:
        yield from rows
        return
    yield from tdx_hq(code,start,end)


def tdx_hq(code, start, end):
    from pytdx.config.hosts import hq_hosts
    from pytdx.hq import TdxHq_API

    last_error = None
    servers = [("广东", "119.147.212.81", 7709), ("上海", "47.116.10.29", 7709),
               ("北京", "39.98.234.173", 7709), ("东莞", "113.105.142.162", 7721)]
    for _, host, port in [*servers, *hq_hosts[:4]]:
        api = TdxHq_API(raise_exception=True)
        try:
            if not api.connect(host, port, time_out=4):
                continue
            for offset in range(0, 12000, 800):
                page = api.get_index_bars(9, int(code.startswith("sh")), code[2:], offset, 800) or []
                for row in page:
                    day = date(row["year"], row["month"], row["day"])
                    if start <= day <= end:
                        yield {**row, "date": day, "volume": row["vol"]}
                if len(page) < 800 or date(page[0]["year"], page[0]["month"], page[0]["day"]) <= start:
                    return
            return
        except Exception as error:
            last_error = error
        finally:
            api.disconnect()
    raise OSError(f"连接通达信行情服务器失败 · {last_error or '超时'}")


def ak_online(code, start, end):
    import akshare as ak

    if code=="XAU":
        rows=ak.futures_foreign_hist_sina(symbol=code)
        columns=CN_KEYS
    elif code.endswith("0") and not code.startswith(("sh", "sz")):
        rows = ak.futures_main_sina(symbol=code, start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
        columns={key:label+"价" if key in FIELDS[1:5] else label for key,label in CN_KEYS.items()}
    else:
        fetch = getattr(ak, "index_zh_daily_sina", None) or ak.stock_zh_index_daily
        rows = fetch(symbol=code)
        columns=CN_KEYS
    for row in rows.to_dict("records"):
        yield {key: row.get(key, row.get(columns[key])) for key in FIELDS}


def bao_online(code, start, end):
    import baostock as bs

    with BAO_LOCK:
        status = bs.login()
        if status.error_code != "0":
            raise OSError(status.error_msg)
        try:
            cursor = bs.query_history_k_data_plus(code, ",".join(FIELDS), start_date=str(start), end_date=str(end),
                                                  frequency="d", adjustflag="3")
            while cursor.error_code == "0" and cursor.next():
                yield dict(zip(cursor.fields, cursor.get_row_data(), strict=True))
            if cursor.error_code != "0":
                raise OSError(cursor.error_msg)
        finally:
            bs.logout()


def yahoo_online(code, start, end):
    import yfinance as yf

    history = yf.Ticker(code).history(start=str(start), end=str(end+timedelta(days=1)), interval="1d",
                                      auto_adjust=False, actions=False, timeout=15, raise_errors=True)
    for stamp, row in history.iterrows():
        yield {"date": stamp.date(), **{key: row[key.title()] for key in FIELDS[1:]}}


def stooq_online(code, start, end):
    import os
    import requests

    params={"s":code,"i":"d","d1":start.strftime("%Y%m%d"),"d2":end.strftime("%Y%m%d")}
    if key:=os.environ.get("STOOQ_API_KEY", "").strip():
        params["apikey"]=key
    for domain in ("stooq.com","stooq.pl"):
        try:
            response=requests.get(f"https://{domain}/q/d/l/",params=params,timeout=8)
            if response.ok:
                reader=csv.DictReader(StringIO(response.text))
                if reader.fieldnames and {"Date","Open","High","Low","Close"}<=set(reader.fieldnames):
                    first=next(reader,None)
                    if first is None:
                        continue
                    yield from ({k.lower():v for k,v in row.items() if k} for row in chain((first,),reader))
                    return
        except requests.RequestException:
            continue
    raise OSError("Stooq 未提供可读取的日线 CSV。可用 Yahoo，或在 Stooq 中导入其日线文件。")


ONLINE = {"tdx": tdx_online, "ak": ak_online, "bao": bao_online, "yahoo": yahoo_online, "stooq": stooq_online}


@dataclass(frozen=True)
class Series:
    instrument: Instrument
    source: str
    rows: dict
    fingerprint: str
    origin: str
    basis: str = "index_raw"
    notes: str = ""
    ledger: tuple = ()

    def sessions(self, days):
        return tuple(Session(datetime.combine(day, time(9, 30), MARKET_TZ), *self.rows[day],
                             source=self.source) for day in days)


class MarketStore:
    def __init__(self, assets: Path, directory: Path):
        self.assets = assets
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.database = directory / "history.sqlite3"
        self.archives = json.loads((assets/"archive.json").read_bytes())
        self.sync_lock = threading.Lock()
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS history (
                source TEXT, symbol TEXT, csv BLOB, sha TEXT, origin TEXT, label TEXT, basis TEXT,
                PRIMARY KEY(source,symbol))""")
            db.execute("CREATE TABLE IF NOT EXISTS equity_cache (symbol TEXT PRIMARY KEY, csv BLOB, events TEXT, sha TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS actions (symbol TEXT PRIMARY KEY, ledger TEXT NOT NULL)")

    def _connect(self):
        return sqlite3.connect(self.database, timeout=10)

    def instruments(self):
        with closing(self._connect()) as db:
            custom = db.execute("SELECT symbol,label FROM history WHERE source='csv'").fetchall()
        table = dict(SYMBOLS)
        for symbol, name in custom:
            prior = table.get(symbol)
            table[symbol] = (Instrument(prior.symbol, prior.label, prior.market, prior.zone, prior.close,
                                        {**prior.codes, "csv": symbol}) if prior else
                             Instrument(symbol, name, "导入", "Asia/Shanghai", "15:00", {"csv": symbol}))
        return table

    def catalog(self):
        return {"sources": SOURCES, "instruments": describe(self.instruments().values()),
                "cases": [{k: v for k, v in case.items() if k not in ("market", "truth")}
                          for case in self.archives["cases"].values()]}

    def _archive(self, meta):
        path = self.assets/meta["file"]
        body = checked(path, meta["sha256"])
        return parse_csv(body), meta["sha256"]

    def load(self, source, symbol, case_id=None):
        instrument = self.instruments()[symbol]
        if source=="equity":
            with closing(self._connect()) as db:
                saved=db.execute("SELECT csv,events,sha FROM equity_cache WHERE symbol=?",(symbol,)).fetchone()
            if not saved:
                raise ValueError("请先同步个股日线及复权因子。")
            data,events,fingerprint=saved
            if digest(data+events.encode())!=fingerprint:
                raise ValueError("个股行情或因子校验失败")
            return Series(instrument,source,parse_csv(data),fingerprint,"新浪日线与后复权因子","equity_raw",
                          ledger=equity.decode(json.loads(events)))
        if source == "archive":
            if case_id:
                case = self.archives["cases"][case_id]
                if case["symbol"] != symbol:
                    raise ValueError("归档锚点和标的不同。")
                rows, fingerprint = self._archive(case["market"])
                return Series(instrument, source, rows, fingerprint, case_id)
            rows, fingerprint = self._archive(self.archives["long"][symbol])
            return Series(instrument, source, rows, fingerprint, "全段归档")
        with closing(self._connect()) as db:
            result = db.execute("SELECT csv,sha,origin,basis FROM history WHERE source=? AND symbol=?",
                                (source, symbol)).fetchone()
        if not result:
            raise ValueError(f"{instrument.label} 尚无 {SOURCES[source]['label']} 本地缓存。")
        data, fingerprint, origin, basis = result
        if digest(data) != fingerprint:
            raise ValueError("本地行情缓存指纹校验失败，请重新导入或同步。")
        return Series(instrument, source, parse_csv(data), fingerprint, origin, basis)

    def truth(self, case_id):
        case = self.archives["cases"].get(case_id)
        if not case or not case.get("truth"):
            return {}
        entry = case["truth"]
        return json.loads(checked(self.assets/entry["file"], entry["sha256"]))

    def save(self, source, symbol, rows, origin, label, basis="index_raw"):
        body = csv_bytes(rows)
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO history VALUES (?,?,?,?,?,?,?)",
                       (source, symbol, body, digest(body), origin, label, basis))
        return self.load(source, symbol)

    def import_csv(self, path, symbol, label, mapping, basis="index_raw"):
        if not symbol or len(symbol)>40 or basis not in ("index_raw", "equity_raw"):
            raise ValueError("请输入有效的统一编号和未复权口径。")
        rows = parse_csv(path.read_bytes(), mapping)
        return self.save("csv", symbol, rows, path.name, label.strip() or symbol, basis)

    def import_tdx(self, path, symbol):
        instrument = self.instruments()[symbol]
        if not path.stem.lower().endswith(instrument.codes["tdx"]):
            raise ValueError(f"日线文件名需与 {instrument.codes['tdx']} 对应。")
        rows,skipped=tdx_decode(path.read_bytes())
        label=f"{path.name} · 跳过 {len(skipped)} 个非标准日线日期："+"、".join(skipped) if skipped else path.name
        return self.save("tdx", symbol, rows, label, instrument.label)

    def import_stooq(self,path,symbol,columns):
        instrument=self.instruments()[symbol]
        if "stooq" not in instrument.codes:
            raise ValueError("请选择 Stooq 支持的标的。")
        return self.save("stooq",symbol,parse_csv(path.read_bytes(),columns),path.name,instrument.label)

    def import_adjustments(self,path,symbol):
        ledger=load_adjustments(path)
        payload=[(str(row.effective),row.available_at.isoformat(),row.historical_multiplier) for row in ledger]
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO actions VALUES (?,?)",(symbol,json.dumps(payload)))
        return len(payload)

    def adjustments(self,symbol):
        with closing(self._connect()) as db:
            entry=db.execute("SELECT ledger FROM actions WHERE symbol=?",(symbol,)).fetchone()
        return tuple(Adjustment(date.fromisoformat(day),datetime.fromisoformat(stamp),multiplier)
                     for day,stamp,multiplier in (json.loads(entry[0]) if entry else ()))

    def sync(self, source, symbol, *, full=False):
        instrument = self.instruments()[symbol]
        code = instrument.codes.get(source)
        if code and source=="equity":
            with self.sync_lock:
                end=last_trading_bound(instrument)
                prices,factors=equity.download(code,end)
                rows={d:v for d,v in normalized(prices).items() if d<=end}
                data=csv_bytes(rows)
                events=json.dumps(equity.ledger(factors,rows))
                with closing(self._connect()) as db,db:
                    db.execute("INSERT OR REPLACE INTO equity_cache VALUES (?,?,?,?)",
                               (symbol,data,events,digest(data+events.encode())))
                return self.load(source,symbol)
        if not code or source not in ONLINE:
            raise ValueError("该标的没有此在线适配器。")
        with self.sync_lock:
            try:
                prior = self.load(source, symbol)
            except ValueError:
                prior = None
            end = last_trading_bound(instrument)
            start = date(1970,1,1) if full or not prior else max(prior.rows)-timedelta(days=10)
            if source == "bao":
                start = max(start,date(1990,12,19))
            feed=iter(ONLINE[source](code,start,end))
            first=next(feed,None)
            if first is None:
                raise ValueError("数据源没有返回可用的日线。")
            from itertools import chain
            new,omitted=normalized_provider(chain((first,),feed))
            new = {day: row for day, row in new.items() if start <= day <= end}
            if not new:
                raise ValueError("服务未返回截至最后已收盘时点的日线。")
            rows = {**(prior.rows if prior else {}), **new}
            provenance=first.get("_provenance",code)
            if omitted:
                provenance+=f" · 略过 {len(omitted)} 个格式异常交易日："+"、".join(omitted)
            return self.save(source, symbol, rows, provenance, instrument.label)
