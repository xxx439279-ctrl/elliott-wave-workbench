"""Versioned, observable confirmation, classification and invalidation policy."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from hashlib import sha256
from math import exp, isfinite, log
import json


@dataclass(frozen=True, slots=True)
class FlatBand:
    floor: float = .80
    no_penalty_at: float = .90
    max_penalty: float = 12.0

    def __post_init__(self):
        if not 0 < self.floor < self.no_penalty_at <= 1 or not isfinite(self.max_penalty) or self.max_penalty < 0:
            raise ValueError("The flat penalty band must have ordered positive bounds and a finite penalty.")

    def penalty(self, retracement):
        """Squared penalty on accepted candidates; zero above the reference."""
        return self.max_penalty * max(0.0, (self.no_penalty_at-retracement) /
                                      (self.no_penalty_at-self.floor))**2


@dataclass(frozen=True, slots=True)
class ForecastPolicy:
    flat: FlatBand = FlatBand()
    reversal_thresholds: tuple[float, ...] = (.075, .125, .20)
    coarse_thresholds: tuple[float, ...] = (.125, .20)
    edge_confirmation_sessions: int = 2
    edge_penalty: float = 4.0
    ceiling_penalty: float = 45.0
    ceiling_ratios: tuple[float, float] = (.786, .809)
    price_scale: str = "arithmetic"
    turn_omission_weight: float = 12.0
    version: str = "0.9.7"

    def __post_init__(self):
        if (self.price_scale not in ("arithmetic", "log")
                or any(not isfinite(x) or x < 0 for x in (self.edge_penalty, self.ceiling_penalty, self.turn_omission_weight))
                or self.edge_confirmation_sessions < 1
                or not 0 < self.ceiling_ratios[0] < self.ceiling_ratios[1] < 1
                or not self.reversal_thresholds or not self.coarse_thresholds
                or any(not 0 < th < 1 for th in (*self.reversal_thresholds, *self.coarse_thresholds))):
            raise ValueError("Invalid forecast policy.")

    def to_dict(self):
        return asdict(self)

    @property
    def fingerprint(self):
        return sha256(json.dumps(self.to_dict(), sort_keys=True).encode()).hexdigest()


POLICY = ForecastPolicy()
POLICY_098 = replace(POLICY, version="0.9.8")


def retracement_ratio(origin, a_end, b_end, scale="arithmetic"):
    if scale == "log":
        return abs(log(b_end/a_end)) / abs(log(a_end/origin))
    return abs(b_end-a_end)/abs(a_end-origin)


def retracement_level(origin, a_end, fraction, scale):
    if scale == "log":
        return exp(log(a_end) + fraction*(log(origin)-log(a_end)))
    return a_end + fraction*(origin-a_end)


@dataclass(frozen=True, slots=True)
class AuthorVeto:
    symbol: str
    family: str
    origin: date
    known_at: datetime
    price: float
    operator: str
    basis: str
    source: str
    wave: str | None = None

    def __post_init__(self):
        if (self.known_at.utcoffset() is None or not isfinite(self.price) or self.price <= 0
                or self.operator not in ("<", "<=", ">", ">=") or self.basis not in ("close", "extreme")
                or not self.symbol or not self.family or not self.source):
            raise ValueError("An author veto needs an observable clock, scoped scenario, raw price and source.")

    @classmethod
    def from_dict(cls, item):
        return cls(**{**item, "origin": date.fromisoformat(item["origin"]),
                      "known_at": datetime.fromisoformat(item["known_at"])})

    def applies(self, row, symbol, as_of):
        return (symbol == self.symbol and as_of >= self.known_at and row["family"] == self.family
                and row["confirmed_points"][0]["date"] == self.origin.isoformat()
                and (self.wave is None or row["wave"] == self.wave))

    def boundary(self):
        return {"price": self.price, "operator": self.operator, "basis": self.basis,
                "scope": "author_scenario", "known_at": self.known_at.isoformat(), "source": self.source}
