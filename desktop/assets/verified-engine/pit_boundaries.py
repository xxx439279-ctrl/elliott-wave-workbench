"""Apply scoped, as-of price events to publication replay candidates."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import date, datetime
from functools import lru_cache

from elliott_wave.engine.pit_forecast import breach
from elliott_wave.engine.pit_policy import retracement_level


PREWARNING_FRACTION = .95


def candidate_ceilings(row, policy):
    points = row["confirmed_points"]
    if row["family"] in ("zigzag", "flat") and row["wave"] == "B" and len(points) == 2:
        first, a = [p["price"] for p in points]
        sign = ">" if row["direction"] == "up" else "<"
        return [{"price": retracement_level(first, a, ratio, scale), "basis": "close",
                 "operator": sign, "scope": "b_retracement", "ratio": ratio, "price_scale": scale,
                 **({"band_start": retracement_level(first,a,ratio*PREWARNING_FRACTION,scale)}
                    if policy.version=="0.9.8" and ratio==policy.ceiling_ratios[0] else {}),
                 "required_closes": confirms, "active": scale == policy.price_scale}
                for scale in ("arithmetic", "log")
                for ratio, confirms in zip(policy.ceiling_ratios, (2, 1), strict=True)]
    # For a triangle thrust, watch an adverse close through the line joining
    # the last two extrema on the side that should withstand the thrust.
    if row["wave"] == "post-E" and len(points) >= 5:
        adverse = "low" if row["direction"] == "up" else "high"
        anchors = [p for p in points if p["kind"] == adverse][-2:]
        if len(anchors) == 2:
            return [{"operator": "<" if adverse == "low" else ">", "basis": "close",
                     "scope": "triangle_adverse_channel", "line": anchors, "required_closes": 2, "active": True}]
    return []


def watch_price(boundary, session):
    if "price" in boundary:
        return boundary["price"]
    first, second = boundary["line"]
    start, end = [date.fromisoformat(p["date"]) for p in (first, second)]
    weight = (session.day-start).days/(end-start).days
    return first["price"] + weight*(second["price"]-first["price"])


class BoundaryMonitor:
    def __init__(self, sessions, policy, symbol, as_of, vetoes=(), actions=()):
        self.sessions = sessions
        self.dates = [row.day for row in sessions]
        self.policy = policy
        self.symbol = symbol
        self.as_of = as_of
        self.vetoes = tuple(veto for veto in vetoes if veto.symbol == symbol and veto.known_at <= as_of)
        self.actions = actions
        self.hard_events = []
        self.fixed_event = lru_cache(maxsize=512)(self.fixed_event)
        self.band_event = lru_cache(maxsize=256)(self.band_event)

    def _observations(self, start, **kwargs):
        index = bisect_right(self.dates, start)
        if "known_at" in kwargs:
            known_at = datetime.fromisoformat(kwargs["known_at"])
            index = max(index, bisect_left(self.dates, known_at.date()))
            return (r for r in self.sessions[index:] if r.end_time >= known_at)
        return iter(self.sessions[index:])

    def fixed_event(self, start, price, operator, basis, known_at=None):
        options = {"known_at": known_at} if known_at else {}
        boundary = {"price": price, "operator": operator, "basis": basis}
        if self.actions or known_at:
            # Structural levels use the local adjusted units. A published
            # author level originally uses that date's unadjusted units.
            observations = self._observations(start, **options)
            published = datetime.fromisoformat(known_at) if known_at else None
            for session in observations:
                scale = 1.0
                if published and basis == "extreme" and session.timestamp < published < session.end_time:
                    continue
                for action in self.actions:
                    if published is None and session.day < action.effective:
                        scale *= action.historical_multiplier
                    elif (published and published.date() < action.effective <= session.day
                          and action.available_at <= session.end_time):
                        scale /= action.historical_multiplier
                if breach(session, {**boundary, "price": price/scale}):
                    return session
            return None
        return next((session for session in self._observations(start) if breach(session, boundary)), None)

    def soft_event(self, start, boundary):
        streak = 0
        for session in self._observations(start):
            price = watch_price(boundary, session)
            if self.actions:
                for action in self.actions:
                    if session.day < action.effective:
                        price /= action.historical_multiplier
            streak = streak+1 if breach(session, {**boundary, "price": price}) else 0
            if streak >= boundary["required_closes"]:
                return {"date": session.day.isoformat(), "available_at": session.end_time.isoformat(),
                        "close": session.close, "threshold": price}
        return None

    def band_event(self,start,warning,threshold,op):
        sign = 1 if op.startswith(">") else -1
        width = abs(threshold-warning)
        progress,entered,wick = 0.0,None,None
        for session in self._observations(start):
            scale = 1.0
            for action in self.actions:
                if session.day < action.effective:
                    scale *= action.historical_multiplier
            close = session.close*scale
            extreme = (session.high if sign > 0 else session.low)*scale
            # Wick evidence contributes immediately, with lower confidence
            # than a daily close. A breach alone cannot exclude a candidate.
            cl_dist = min(1.0,max(0.0,sign*(close-warning)/width))
            wick_dist = min(1.0,max(0.0,sign*(extreme-warning)/width))
            progress = max(progress, .75*cl_dist+.25*wick_dist)
            if progress and entered is None:
                entered = session.day.isoformat()
            if sign*(extreme-threshold)>0 and wick is None:
                wick = session.day.isoformat()
        return {"progress":progress,"first_band_day":entered,"first_intraday_breach_day":wick}

    def apply(self, row, bars):
        row = dict(row)
        points = row["confirmed_points"]
        start = date.fromisoformat(points[-1]["date"])
        hard = [row["invalidation"]] if row["invalidation"] else []
        hard.extend(rule.boundary() for rule in self.vetoes if rule.applies(row, self.symbol, self.as_of))
        for boundary in hard:
            hit = self.fixed_event(start, boundary["price"], boundary["operator"],
                                   boundary.get("basis", "extreme"), boundary.get("known_at"))
            if hit:
                info = {"family": row["family"], "wave": row["wave"], "origin": points[0]["date"],
                        "status": "HARD_INVALIDATED", "boundary": boundary,
                        "event_day": hit.day.isoformat(), "available_at": hit.end_time.isoformat()}
                if info not in self.hard_events:
                    self.hard_events.append(info)
                return None
        row["hard_invalidation"] = hard
        row["soft_invalidation"] = [{**bound, "event": self.soft_event(start, bound)}
                                    for bound in candidate_ceilings(row, self.policy)]
        if self.policy.version=="0.9.8":
            for bound in row["soft_invalidation"]:
                if "band_start" in bound:
                    bound["prewarning"] = self.band_event(start,bound["band_start"],bound["price"],bound["operator"])
        active_events = [bound for bound in row["soft_invalidation"] if bound["active"] and bound["event"]]
        soft = bool(active_events)
        terms = dict(row.get("score_terms", {}))
        cutoff_day = self.sessions[-1].day
        last_confirmation = datetime.fromisoformat(points[-1]["confirmation_at"]).date()
        own_bucket = not bars[-1].closed and start >= bars[-1].first_session
        right = bisect_right(self.dates, cutoff_day) - bisect_left(self.dates, last_confirmation)
        shortfall = max(0, self.policy.edge_confirmation_sessions-right) if own_bucket else 0
        terms["right_edge_buffer"] = -self.policy.edge_penalty * shortfall/self.policy.edge_confirmation_sessions
        upper_rung = any(bound.get("ratio") == self.policy.ceiling_ratios[-1] for bound in active_events)
        terms["soft_ceiling"] = -self.policy.ceiling_penalty * (1.5 if upper_rung else 1.0) if soft else 0.0
        if self.policy.version=="0.9.8":
            pressure = max((b["prewarning"]["progress"] for b in row["soft_invalidation"]
                            if b["active"] and "prewarning" in b),default=0.0)
            terms["risk_decay"] = -.5*self.policy.ceiling_penalty*pressure if not soft else 0.0
            row["risk_state"] = "CONFIRMED" if soft else "PREWARNING" if pressure else "CLEAR"
        row["score_before_monitor"] = row["score"]
        row["score"] = round(row["score"]+terms["right_edge_buffer"]+terms["soft_ceiling"]+terms.get("risk_decay",0.0), 7)
        row["score_terms"] = terms
        row["status"] = "SOFT_INVALIDATED" if soft else "ACTIVE"
        row["right_edge"] = {"in_unclosed_period": own_bucket, "right_sessions": right,
                             "required": self.policy.edge_confirmation_sessions, "shortfall": shortfall}
        return row


def rank_with_ceiling(rows, top_k, ranker):
    # Feedback to the caller is explicit even with fewer than three live
    # alternatives. A flagged candidate may never be rendered as a top-three.
    live = ranker((row for row in rows if row["status"] == "ACTIVE"), top_k)
    soft = ranker((row for row in rows if row["status"] == "SOFT_INVALIDATED"), top_k)
    first_soft = max(4, len(live)+1)
    return live + [{**row, "rank": rank}
                   for rank,row in enumerate(soft, first_soft) if rank <= top_k]
