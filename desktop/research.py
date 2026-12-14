"""Desktop orchestration of the frozen engine and independent chart diagnostics."""

from bisect import bisect_right
from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256
from itertools import combinations
from math import isfinite
from pathlib import Path
from importlib import import_module
from tempfile import NamedTemporaryFile
import json
import os
import sys
from zipfile import ZipFile, ZIP_DEFLATED

from catalog import SOURCES
from market import checked, csv_bytes, last_trading_bound
from elliott_wave.engine import pit_forecast
from elliott_wave.engine.features import leg_amplitude
from elliott_wave.engine.geometry import _project_price
from elliott_wave.engine.pit_boundaries import watch_price
from elliott_wave.engine.pit_forecast import describe_point, observe_revised
from elliott_wave.engine.pit_market import aggregate, cutoff_time, freeze_sessions, input_digest, period_number
from elliott_wave.engine.pit_policy import AuthorVeto, retracement_level
from ranking import ranked, unified_pool
from subdivision import recursive_pool
from selection import choose
from forest import attach, forests, rescore
from scenarios import VERSION, advance, ballot, evaluate
from equity import aligned
from elliott_wave.engine.pit_upgrade import read_policy


PERIODS = {"week":"周线", "month":"月线", "quarter":"季线"}
FAMILIES = {"impulse":"推动浪", "flat":"平台", "zigzag":"锯齿", "wxy":"联合 W–X–Y", "wxyxz":"联合 W–X–Y–X–Z",
            "contracting_triangle":"收敛三角形", "expanding_triangle":"扩散三角形", "leading_diagonal":"引导斜纹",
            "ending_diagonal":"终结斜纹"}
TERMS = {"third_c":"第 3 浪与 C 浪辨别","cross_frame":"跨周期结构","nested_support":"跨级路径印证","duration_conflict":"子浪时间失衡",
         "peer_timing":"同级时间失衡","extra_links":"额外连接浪","price_time_fit":"价时比例拟合", "same_degree_balance":"同级比例均衡", "same_role_component_balance":"组合的同级平衡",
         "bounded_leg_prominence":"幅度饱和", "local_recency":"近端活跃度", "right_edge_buffer":"右侧确认缓冲",
         "soft_ceiling":"收盘确认罚分", "risk_decay":"连续预警扣分", "origin_extreme":"起点极值覆盖",
         "preceding_swing":"前序反向摆动", "first_leg_strength":"首段强度", "shape_support":"形态支持", "child_structure":"子浪完整性",
         "segment_excursion":"段内越界", "flat_band":"平台比例扣分", "missed_role_extrema":"遗漏极值扣分"}
AUDIT_LABELS={"risk":{"CLEAR":"正常","PREWARNING":"预警","CONFIRMED":"收盘触发"},
              "route":{"ordinary":"常规枚举","tilted_triangle":"倾斜三角形补充枚举",
                       "noncontiguous_terminal_abc":"非邻接 ABC 补充枚举"}}


def verified_policy(assets):
    freeze_path = assets / "freeze.json"
    freeze = json.loads(checked(freeze_path,"678d6be90f62b394cf299ff12a94df66a0f0c1b15d0982d471b1e766faa5b1db"))
    engine = Path(pit_forecast.__file__).parent
    if getattr(sys,"frozen",False):
        engine = assets/"verified-engine"
    for module, expected in freeze["engine_modules"].items():
        source=checked(engine/module, expected)
        if getattr(sys,"frozen",False):
            name=f"elliott_wave.engine.{Path(module).stem}"
            installed=import_module(name)
            loaded=installed.__loader__.get_code(name)
            if loaded != compile(source, loaded.co_filename, "exec", dont_inherit=True, optimize=0):
                raise ValueError(f"可执行文件的实际引擎代码不匹配 · {module}")
    path = assets / "policy.json"
    checked(path,freeze["policy_json_sha256"])
    policy = read_policy(path)
    if policy.fingerprint != freeze["policy_sha256"]:
        raise ValueError("已安装数浪参数与 0.9.8 冻结清单不一致。")
    return policy


def candidate_id(row):
    return "/".join((row["family"],row["wave"],row["direction"],*(p["date"] for p in row["confirmed_points"])))


def trace_engine(bars, observed, actions, top, policy, symbol, as_of, vetoes):
    recorded = {}
    code = observe_revised.__code__
    previous = sys.getprofile()

    def collect(frame, event, arg):
        if event == "return" and frame.f_code is code and arg is not None:
            for name in ("layers", "candidates"):
                recorded[name] = frame.f_locals[name]

    sys.setprofile(collect)
    try:
        result = observe_revised(bars, observed, actions, top, policy, symbol, as_of, vetoes)
    finally:
        sys.setprofile(previous)
    return result, recorded["layers"], recorded["candidates"]


def score_rank_map(candidates):
    counterfactual = [{**row,"score":round(row["score"]-row["score_terms"].get("risk_decay",0),7)} for row in candidates]
    without = ranked(counterfactual)
    return {candidate_id(row):row["rank"] for row in without}


def chart_bar(bar, *, ghost=False):
    return {"time":bar.first_session.isoformat(), "through":bar.last_session.isoformat(), "open":bar.open,
            "high":bar.high, "low":bar.low, "close":bar.close, "ghost":ghost, "closed":bar.closed}


def projection(row, observed, bars, scale, interval):
    points = row["confirmed_points"]
    last, previous = points[-1], points[-2]
    reference = (points[-3],previous) if row["wave"].endswith("C") and len(points)>=3 else (previous,last)
    if row["wave"] == "3" and len(points)>=3:
        reference = points[0],points[1]
    width = leg_amplitude(reference[0]["price"],reference[1]["price"],scale)
    sign = 1 if row["direction"] == "up" else -1
    ratios = (.618,1.0,1.618)
    if row["wave"] in ("2","4","B") or row["wave"].endswith("-B"):
        ratios = (.382,.618,.786)
    close=bars[-1].close
    start=date.fromisoformat(last["date"])
    duration=max(1,period_number(start,interval)-period_number(date.fromisoformat(previous["date"]),interval))
    elapsed=max(0,period_number(observed[-1].day,interval)-period_number(start,interval))
    targets = []
    for label, ratio in zip(("保守","主目标","扩展"),ratios,strict=True):
        movement = sign*ratio*width
        price = _project_price(last["price"],movement,scale)
        if price is None or price<=0:
            targets.append({"label":label,"ratio":ratio,"state":"超出正价格定义域"})
            continue
        delta = (price/close-1)*100
        spread = abs(price-last["price"])*.04
        formula = f"{last['price']:.4g} + ({sign:+}) × {width:.4g} × {ratio:g}"
        if scale == "log":
            formula = f"{last['price']:.4g} × exp(({sign:+}) × {width:.4g} × {ratio:g})"
        targets.append({"label":label,"ratio":ratio,"price":price,"low":max(price-spread,price*.01),"high":price+spread,
                        "distance_pct":delta,"passed":delta*sign<=0,"formula":formula,"formula_basis":[p["label"] for p in reference],
                        "time_window":[max(1,round(duration*.618)-elapsed),max(1,round(duration*1.618)-elapsed)]})
    hard = row.get("hard_invalidation",[])
    soft = [b for b in row.get("soft_invalidation",[]) if b.get("active")]
    main = targets[1].get("price")
    risk = []
    for boundary in (*hard,*soft):
        value=watch_price(boundary,observed[-1])
        distance=abs(value-close)
        risk.append({**boundary,"as_of_price":value,"distance_pct":(value/close-1)*100,
                     "reward_to_risk":abs(main-close)/distance if main is not None and (main-close)*sign>0 and distance else None})
    confirm=row.get("guideline_boundary")
    if not confirm and row.get("forming_point"):
        confirm={"price":row["forming_point"]["price"],"operator":">" if sign>0 else "<",
                 "scope":"forming_extreme_confirmation"}
    return {"stage":f"{row['wave']} · {'上行' if sign > 0 else '下行'}", "targets":targets,"boundaries":risk,
            "confirm":confirm,"origin":last, "arithmetic_or_log":scale}


def relabel(row, bars, risk_ranks, observed, period, scale):
    start_dates=[bar.first_session.isoformat() for bar in bars]
    points=[]
    for point in row["confirmed_points"]:
        index=max(0,bisect_right(start_dates,point["date"])-1)
        previous=points[-1] if points else None
        points.append({**point,"index":index, "candles":index-previous["index"] if previous else None,
                       "swing":point["price"]-previous["price"] if previous else None})
    key=candidate_id(row)
    no_band=risk_ranks.get(key)
    pairwise={**row["score_terms"]}
    route=row.get("recovery_route") or "ordinary"
    return {**row, "key":key,"confirmed_points":points,
            "without_band_rank":no_band,"band_rank_delta":row["rank"]-no_band if no_band else None,
            "route":route,"family_label":FAMILIES.get(row["family"],row["family"]),"pairwise_terms":pairwise,
            "risk_deduction":-sum(row["score_terms"].get(key,0) for key in ("risk_decay","soft_ceiling")),
            "projection":projection(row,observed,bars,scale,period)}


def continue_scenario(packet,previous):
    # Carry state only over an adjacent session on the identical tape and policy.
    if not previous:
        return
    keys=("source","symbol","period","scale","trial","adjust","conditions")
    if (previous["file_sha256"]!=packet["file_sha256"] or
            any(previous["request"].get(k)!=packet["request"].get(k) for k in keys)):
        return
    prev=previous["scenario"]
    tape=packet["election"]
    if tape["day"]==prev["day"] and previous["election"]==tape:
        packet["scenario"]=prev
        return
    if tape["day"] not in packet["days"]:
        return
    i=packet["days"].index(tape["day"])
    if i>0 and packet["days"][i-1]==prev["day"]:
        packet["scenario"]=advance(prev,tape)


class Research:
    def __init__(self, store):
        self.store = store
        self.policy = verified_policy(store.assets)

    def analyze(self, request):
        store=self.store
        source,symbol,period=(request[key] for key in ("source","symbol","period"))
        if period not in PERIODS:
            raise ValueError("请选择周、月或季度。")
        case_id=request.get("case_id") or None
        case=store.archives["cases"].get(case_id) if case_id else None
        date_choice=request.get("date")
        exact_case=bool(case and case["symbol"]==symbol and (not date_choice or date_choice==case["published"][:10]))
        series=store.load(source,symbol,case_id if exact_case and source=="archive" else None)
        last_available=min(max(series.rows),last_trading_bound(series.instrument))
        date_choice=date_choice or (case["published"][:10] if exact_case else last_available.isoformat())
        known=cutoff_time(date_choice+"T15:00:00+08:00")
        if exact_case:
            known=cutoff_time(case["published"])
        days=[day for day in sorted(series.rows) if day<=last_available and day<=known.date()]
        if not days:
            raise ValueError("截断日前没有已收盘行情。")
        nonpositive=[day for day in days if series.rows[day][2]<=0]
        bump=int(request.get("trial",{}).get("start_skip") or 0)
        if bump<0:
            raise ValueError("起点偏移须是非负交易日数。")
        left=bisect_right(days,nonpositive[-1]) if nonpositive else 0
        daily=series.sessions(days[left+bump:])
        ledger=series.ledger or (store.adjustments(symbol) if request.get("adjust") else ())
        observed,actions=freeze_sessions(daily,known,series.basis,ledger)
        bars=aggregate(observed,period,known,actions)
        if len(bars)<8:
            raise ValueError("该截断日期至少需要八根已观察的大周期 K 线。")
        scale=request.get("scale","arithmetic")
        trial=request.get("trial",{})
        policy=replace(self.policy,price_scale=scale,
                       flat=replace(self.policy.flat,floor=float(trial.get("flat_floor",self.policy.flat.floor))),
                       turn_omission_weight=float(trial.get("enumeration_weight",self.policy.turn_omission_weight)))
        saturation=float(trial.get("amplitude_knee",.30))
        if not isfinite(saturation) or not .02<=saturation<=2:
            raise ValueError("幅度饱和拐点应在 0.02 到 2 之间。")
        vetoes=tuple(AuthorVeto.from_dict(condition) for condition in request.get("conditions",[]))
        top=int(request.get("top",15))
        if not 1<=top<=25:
            raise ValueError("候选数量须为 1–25。")
        result,layers,pool=trace_engine(bars,observed,actions,top,policy,symbol,known,vetoes)
        adjusted = aligned(observed,actions)
        local = choose(recursive_pool(unified_pool(bars, pool, saturation, scale), adjusted, scale), adjusted)
        levels,summary = forests(adjusted,known)
        preliminary = rescore(attach(local,levels,period),enabled=())
        scored = evaluate(preliminary,adjusted,levels,period)
        result["frames"] = summary
        active = [row for row in scored if row["status"] == "ACTIVE"]
        ordered = ranked(active)
        result["election"] = ballot(ordered,adjusted)
        result["scenario"] = advance(None,result["election"])
        no_band = score_rank_map(active)
        result["ranking_version"] = VERSION
        result["engine"] = [relabel(row, bars, no_band, observed, period, scale) for row in ordered[:top]]
        diagnostics = ranked(row for row in scored if row["status"] == "SOFT_INVALIDATED")
        for row in diagnostics:
            row["diagnostic_order"] = row.pop("rank")
        result["soft_invalidation_events"] = diagnostics[:8]
        tracking = None
        if track_key := request.get("track_key"):
            track = next((row for row in ordered if candidate_id(row) == track_key), None)
            if track:
                tracking = {"rank": track["rank"], "score": track["score"], "without": no_band.get(track_key)}
        mark={}
        for name,pivots,_ in layers:
            for point in pivots:
                info=describe_point(bars,point,point.kind)
                key=(info["date"],info["kind"],info["price"])
                mark.setdefault(key,{**info,"detectors":[]})["detectors"].append(name)
        result["pivot_pool"]=sorted(mark.values(),key=lambda p:(p["date"],p["kind"],p["price"]))
        label=store.truth(case_id) if case and case["symbol"]==symbol and known>=cutoff_time(case["published"]) else {}
        reference=[{**p,"provisional":tentative} for key,tentative in (("anchors",False),("tentative_anchors",True))
                   for p in label.get(key,[]) if p["date"]<=observed[-1].day.isoformat()]
        ghost=[]
        timeline_series=store.load("archive",symbol) if source=="archive" and case_id else series
        timeline_limit=min(max(timeline_series.rows),last_trading_bound(series.instrument))
        if request.get("ghost"):
            future=timeline_series.sessions([day for day in sorted(timeline_series.rows) if known.date()<day<=timeline_limit])
            if future:
                ghost=[chart_bar(bar,ghost=True) for bar in aggregate(future,period,future[-1].end_time)]
        return {**result,"request":request,"symbol":symbol,"title":series.instrument.label,"source":SOURCES[source]["label"],
                "file_sha256":series.fingerprint,"source_origin":series.origin,"pit_sha256":input_digest(observed,actions),"engine_policy":policy.to_dict(),
                "engine_policy_sha256":policy.fingerprint,"as_of":known.isoformat(),"basis":series.basis,"scale":scale,
                "applied_adjustments":[{"effective":str(a.effective),"available_at":a.available_at.isoformat(),
                                        "historical_multiplier":a.historical_multiplier} for a in actions],
                "raw_range":[str(min(series.rows)),str(last_available)],"data_first":str(observed[0].day),
                "days":[str(day) for day in sorted(timeline_series.rows) if day<=timeline_limit],"daily_n":len(observed),"last_bar":bars[-1].summary(),
                "as_of_market_zone":series.instrument.zone,"ghost":ghost,"bars":[chart_bar(bar) for bar in bars],"reference":reference,
                "reference_sources":label.get("sources",[]),"terms":TERMS,"audit_labels":AUDIT_LABELS,"conditions":request.get("conditions",[]),"tracking":tracking,
                "notice":f"引擎从 {observed[0].day} 起计算 · 更早日线含非正价" if nonpositive else ""}, observed


    def compare(self, request, sources):
        if len(set(sources))<2:
            raise ValueError("请选择至少两个有本地缓存的数据源。")
        case=self.store.archives["cases"].get(request.get("case_id"))
        if not request.get("date") and case and case["symbol"]==request["symbol"]:
            request={**request,"date":case["published"][:10]}
        elif not request.get("date"):
            last_days=[]
            for source in dict.fromkeys(sources):
                source_data=self.store.load(source,request["symbol"])
                last_days.append(min(max(source_data.rows),last_trading_bound(source_data.instrument)))
            request={**request,"date":str(min(last_days))}
        items=[]
        for source in dict.fromkeys(sources):
            payload,prefix=self.analyze({**request,"source":source,"top":25,"ghost":False})
            items.append((source,payload,{row.day:row for row in prefix}))
        output=[]
        for (one,lhs,a),(two,rhs,b) in combinations(items,2):
            common=sorted(a.keys()&b.keys())
            ties=lambda n:[(row["family"],row["wave"],row["direction"]) for row in n["engine"][:3]]
            bounds=set()
            if common:
                values={side:[(day,getattr(a[day],side),getattr(b[day],side)) for day in common
                              if getattr(a[day],side)!=getattr(b[day],side)] for side in ("high","low")}
                levels=set()
                for data in (lhs,rhs):
                    for row in data["engine"]:
                        for bound in row["projection"]["boundaries"]:
                            if bound.get("scope")=="b_retracement" and "band_start" in bound:
                                since=date.fromisoformat(row["confirmed_points"][-1]["date"])
                                levels.add(("预警价",bound["price"],bound["operator"],since))
                                levels.add(("缓冲带起点",bound["band_start"],bound["operator"],since))
                        if row["family"]=="flat" and len(row["confirmed_points"])>=2:
                            p,q=row["confirmed_points"][:2]
                            threshold=retracement_level(p["price"],q["price"],data["engine_policy"]["flat"]["floor"],data["scale"])
                            levels.add(("平台回撤底线",threshold,">=" if p["price"]>q["price"] else "<=",date.fromisoformat(q["date"])))
                for kind,threshold,operator,since in levels:
                    side="high" if operator.startswith(">") else "low"
                    test={">":float.__gt__,">=":float.__ge__,"<":float.__lt__,"<=":float.__le__}[operator]
                    bounds.update((kind,threshold,str(day)) for day,left,right in values[side]
                                  if day>since and test(left,threshold)!=test(right,threshold))
            deviations={}
            for key in ("high","low"):
                if common:
                    day=max(common,key=lambda day:abs(getattr(a[day],key)-getattr(b[day],key)))
                    deviations[key]={"day":str(day),"difference":getattr(a[day],key)-getattr(b[day],key),
                                     "values":[getattr(a[day],key),getattr(b[day],key)]}
            overlap=(common[0],common[-1]) if common else None
            missing=[len([d for d in side if d not in other and overlap and overlap[0]<=d<=overlap[1]]) for side,other in ((b,a),(a,b))]
            def targets(packet):
                return packet["engine"][0]["projection"]["targets"] if packet["engine"] else []
            output.append({"sources":[lhs["source"],rhs["source"]],"as_of":lhs["as_of"],"starts":[str(min(a)),str(min(b))],"overlap":len(common),
                           "missing":missing,"deviations":deviations,"same_top3":ties(lhs)==ties(rhs),"top3":[ties(lhs),ties(rhs)],
                           "targets":[targets(lhs),targets(rhs)],"alerts":[{"kind":kind,"price":price,"day":day}
                                                                         for kind,price,day in sorted(bounds,key=lambda row:(row[2],row[0],row[1]))]})
        return output


def seal(path, payload, observed):
    fitted={**payload,"ghost":[],"days":[str(row.day) for row in observed]}
    files={"行情截断.csv":csv_bytes({row.day:(row.open,row.high,row.low,row.close,row.volume) for row in observed}),
           "拟合结果.json":json.dumps(fitted,ensure_ascii=False,indent=2,allow_nan=False).encode("utf-8")}
    sums="".join(f"{sha256(body).hexdigest()}  {name}\n" for name,body in files.items())
    with NamedTemporaryFile(dir=path.parent,prefix=".pit-",suffix=".zip",delete=False) as handle:
        temporary=Path(handle.name)
    try:
        with ZipFile(temporary,"w",ZIP_DEFLATED) as archive:
            for name,body in files.items():
                archive.writestr(name,body)
            archive.writestr("SHA256SUMS.txt",sums.encode("utf-8"))
        os.replace(temporary,path)
    finally:
        temporary.unlink(missing_ok=True)
