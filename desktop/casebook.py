"""Retrospective SQLite casebook. Never imported by forecasting modules."""
from bisect import bisect_left
from contextlib import closing
from datetime import date
import json
import sqlite3

from market import checked


def scope(r):
    if r.get("scope"):
        return r["scope"]
    if not r.get("main"):
        return "boundary"
    if r.get("proxy_main"):
        return "proxy"
    if r.get("direction_only"):
        return "direction"
    if not r["main"].get("context_start"):
        return "parent"
    return "tentative" if r.get("tentative_anchors") else "anchors"


def build(store):
    records = json.loads((store.assets/"decisions.json").read_bytes())
    for key,s in store.archives["cases"].items():
        if t:=s.get("truth"):
            raw = json.loads(checked(store.assets/t["file"],t["sha256"]))
            records.append(dict(raw,id=key,symbol=s["symbol"],published=s["published"],period=s["period"]))
    records.sort(key=lambda r:r["published"])
    previous = {}
    with closing(sqlite3.connect(store.directory/"decisions.sqlite3")) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS decisions (
            id TEXT PRIMARY KEY,author TEXT,symbol TEXT,published TEXT,scope TEXT,previous_id TEXT,
            observation TEXT,outcome TEXT)""")
        for r in records:
            key = r["author"],r["symbol"]
            tape = store.load("archive",r["symbol"])
            days = sorted(tape.rows)
            i = bisect_left(days,date.fromisoformat(r["published"][:10]))-1
            assert i>=0 and r["sources"]
            outcome = {}
            if i+63<len(days):
                outcome=dict(end=str(days[i+63]),change=tape.rows[days[i+63]][3]/tape.rows[days[i]][3]-1)
            if limit:=r.get("invalidation"):
                for day in days[i+1:]:
                    _,h,l,c,_=tape.rows[day]
                    op = limit["operator"]
                    value = c if limit["basis"]=="close" else h if ">" in op else l
                    v = limit["price"]
                    if {">":value>v,"<":value<v,">=":value>=v,"<=":value<=v}[op]:
                        outcome["breach"]=str(day)
                        break
            record = {k:r[k] for k in ("main","anchors","alternatives","tentative_anchors",
                      "invalidation","sources","note","anchor_note","no_alternative","no_level",
                      "third_party_alternatives","target_levels","target_ranges") if k in r}
            record.update(last=str(days[i]),through=str(days[-1]),period=r["period"],market=tape.fingerprint)
            db.execute("INSERT OR REPLACE INTO decisions VALUES(?,?,?,?,?,?,?,?)",
                       (r["id"],*key,r["published"],scope(r),previous.get(key),
                        json.dumps(record,ensure_ascii=False),json.dumps(outcome)))
            previous[key] = r["id"]
        db.row_factory=sqlite3.Row
        return [dict(dict(row),observation=json.loads(row["observation"]),outcome=json.loads(row["outcome"]))
                for row in db.execute("SELECT * FROM decisions ORDER BY published DESC")]
