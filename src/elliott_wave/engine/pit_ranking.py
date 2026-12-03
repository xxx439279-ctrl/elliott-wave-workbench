"""Scale-neutral scores and identifiable structure families for PIT forecasts."""
from collections import Counter
from math import log
from statistics import mean, median


def macro_family(family):
    if family in ("impulse", "leading_diagonal", "ending_diagonal"):
        return "motive"
    if family in ("contracting_triangle", "expanding_triangle"):
        return "triangle"
    if family == "flat":
        return "flat"
    if family == "zigzag":
        return "zigzag"
    return "combination"


def score_terms(bars, points, fit, provisional, components, direction):
    """Use dimensionless adjacent leg ratios and finite local recency."""
    lengths = [abs(b.price-a.price) for a,b in zip(points, points[1:])]
    normalized_swings = [abs(log(b.price/a.price)) for a,b in zip(points,points[1:])]
    if provisional and provisional["price"] != points[-1].price:
        lengths.append(abs(provisional["price"]-points[-1].price))
    ratios = [min(first, second)/max(first, second)
              for first,second in zip(lengths,lengths[1:]) if first and second]
    balance = mean(min(1.0, ratio/.382) for ratio in ratios) if ratios else 0.5
    same_role = 0.0
    if components:
        parts = [points[i:i+4] for i in range(0,len(points)-2,3)]
        comparable_widths = [segment[-1].index-segment[0].index for segment in parts]
        relative_ranges = [max(p.price for p in segment)/min(p.price for p in segment)-1 for segment in parts]
        same_role = 10.0 * (min(comparable_widths)/max(comparable_widths) + min(relative_ranges)/max(relative_ranges))
    lag = len(bars)-1-points[-1].index
    follow_through = 0.0
    if provisional:
        last_activity = next((i for i in range(len(bars)-1,points[-1].index,-1)
                              if provisional["date"] in (
                                  bars[i].high_session.isoformat(),bars[i].low_session.isoformat())),None)
        if last_activity is not None:
            lag = len(bars)-1-last_activity
        step = abs(provisional["price"]-points[-1].price)
        if step:
            follow_through = max(0.0,min(1.0,(bars[-1].close-points[-1].price)*
                                        (1 if direction=="up" else -1)/step))
    return {"price_time_fit": float(fit or 0)*.39, "same_degree_balance": 10.0*balance,
            "same_role_component_balance":same_role,
            "bounded_leg_prominence":12.0*min(1.0,median(normalized_swings)/.30),
            "local_recency": 6.0/(1.0+lag/3.0)+6.0*follow_through}


def path_key(row):
    points = tuple((p["date"],p["kind"],p["price"]) for p in row["confirmed_points"])
    return points, macro_family(row["family"])


def protected_order(rows, top_k):
    variants = {}
    primary = set()
    for row in rows:
        key = path_key(row)
        if not row.get("recovery_route"):
            primary.add(key)
        orders = (-row["score"],row["family"],row["wave"],row["direction"],row["detector"])
        if key not in variants or orders < variants[key][0]:
            variants[key] = (orders,row)
    raw_order = sorted(variants.values(),key=lambda pair: (pair[0],path_key(pair[1])))
    repeated = Counter()
    display = []
    for raw_rank,(_,row) in enumerate(raw_order,1):
        group = macro_family(row["family"]),row["wave"],row["direction"]
        penalty = 8.0*repeated[group]
        repeated[group] += 1
        display.append({**row,"deduplicated_score_rank":raw_rank,
                        "display_score":round(row["score"]-penalty,7),"scenario_repeat_penalty":penalty})
    display.sort(key=lambda row:(-row["display_score"],row["deduplicated_score_rank"]))
    # Keep the three headline slots for the ordinary pool when possible.
    # Non-contiguous recovery branches have broader search freedom and
    # unknown internal subdivisions. They stay eligible immediately below.
    core = [row for row in display if path_key(row) in primary][:3]
    keys = {path_key(row) for row in core}
    display = core + [row for row in display if path_key(row) not in keys]
    return [{**row,"rank":i} for i,row in enumerate(display[:top_k],1)]
