"""Canonical instruments and adapter capabilities."""

from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class Instrument:
    symbol: str
    label: str
    market: str
    zone: str
    close: str
    codes: dict[str, str]


def china(symbol, label, local, yahoo, *, archive=False):
    codes = {"tdx": local, "ak": local, "bao": local[:2]+"."+local[2:], "yahoo": yahoo}
    if archive:
        codes["archive"] = symbol
    return Instrument(symbol, label, "内地指数", "Asia/Shanghai", "15:00", codes)


def global_index(symbol, label, market, zone, close, yahoo, stooq=None):
    codes = {"yahoo": yahoo} if yahoo else {}
    if stooq:
        codes["stooq"] = stooq
    return Instrument(symbol, label, market, zone, close, codes)


ITEMS = (
    china("000001.SH", "上证指数", "sh000001", "000001.SS", archive=True),
    china("399001.SZ", "深证成指", "sz399001", "399001.SZ", archive=True),
    china("399006.SZ", "创业板指", "sz399006", "399006.SZ", archive=True),
    Instrument("603259.SH", "药明康德", "内地个股", "Asia/Shanghai", "15:00", {"equity":"sh603259"}),
    china("000300.SH", "沪深 300", "sh000300", "000300.SS"),
    china("000688.SH", "科创 50", "sh000688", "000688.SS"),
    china("000905.SH", "中证 500", "sh000905", "000905.SS", archive=True),
    china("000933.SH", "中证医药", "sh000933", "000933.SS"),
    china("000932.SH", "中证消费", "sh000932", "000932.SS"),
    global_index("HSI.HK", "恒生指数", "全球指数", "Asia/Hong_Kong", "16:10", "^HSI", "^hsi"),
    global_index("SPX.US", "标普 500", "全球指数", "America/New_York", "16:00", "^GSPC"),
    global_index("IXIC.US", "纳斯达克综合指数", "全球指数", "America/New_York", "16:00", "^IXIC", "^ndq"),
    global_index("N225.JP", "日经 225", "全球指数", "Asia/Tokyo", "15:30", "^N225", "^nkx"),
    Instrument("XAU.USD", "伦敦现货黄金", "大宗", "America/New_York", "17:00", {"stooq":"xauusd","ak":"XAU"}),
    global_index("CL.USD", "WTI 原油连续", "大宗", "America/New_York", "17:00", "CL=F", "cl.f"),
    global_index("GC.USD", "COMEX 黄金连续", "大宗", "America/New_York", "17:00", "GC=F", "gc.f"),
    Instrument("AU.CN", "沪金主连", "大宗", "Asia/Shanghai", "15:00", {"ak": "AU0"}),
    Instrument("RB.CN", "螺纹钢主连", "大宗", "Asia/Shanghai", "15:00", {"ak": "RB0"}),
)
SYMBOLS = {item.symbol: item for item in ITEMS}
SOURCES = {
    "equity": {"label":"A 股日线 · 新浪", "group":"内地", "live":True},
    "archive": {"label": "冻结归档", "group": "离线"},
    "tdx": {"label": "通达信", "group": "内地", "import": "day", "live": True},
    "ak": {"label": "AkShare", "group": "内地历史", "live": True},
    "bao": {"label": "BaoStock", "group": "内地历史", "live": True},
    "yahoo": {"label": "Yahoo Finance", "group": "全球", "live": True},
    "stooq": {"label": "Stooq", "group": "全球", "live": True},
    "csv": {"label": "自定义 CSV", "group": "离线", "import": "csv"},
}


def describe(items):
    return [asdict(item) for item in items]
