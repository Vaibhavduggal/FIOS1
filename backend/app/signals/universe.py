"""
Instrument universe for the signal engine: Indian stocks, NSE indices and global
macro proxies.

Each stock carries:
  - tags:    exposure tags the driver map targets (e.g. "omc", "defence", "it")
  - aliases: names used to spot the company in news text
  - ambiguous aliases (common words like "Titan", "SAIL") are matched
    case-sensitively and only when the text has Indian-market context.

Yahoo symbols: NSE stocks are "<TICKER>.NS".
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Stock:
    ticker: str
    name: str
    sector: str
    tags: tuple[str, ...]
    aliases: tuple[str, ...] = ()
    ambiguous: tuple[str, ...] = ()  # case-sensitive, need India context

    @property
    def yahoo(self) -> str:
        return YAHOO_OVERRIDE.get(self.ticker, f"{self.ticker}.NS")


# Stocks a retail account cannot trade intraday or short. BSE-only listings in the Z / trade-to-trade
# group settle by compulsory delivery: no intraday square-off and no short selling. (SpiceJet, Dec 2026:
# BSE group Z, 100% deliverable, 5% price band.) Backtests leave them out of tradable rules and the
# playbook never offers them as trades - in the replayed year FIOS called SELL on SpiceJet on 232 of
# 250 days and most of the paper profit came from it, profit nobody could have taken.
NOT_INTRADAY = {
    "SPICEJET": "BSE Z group, trade-to-trade (compulsory delivery): can't be traded intraday or shorted",
}
MIN_PRICE = 20.0  # below this one tick is >0.05% and circuits are tight: no intraday trades


def intraday_block(ticker: str, price: float | None = None) -> str | None:
    """Why a stock can't be an intraday trade for a retail account, or None if it can."""
    if ticker in NOT_INTRADAY:
        return NOT_INTRADAY[ticker]
    if price is not None and 0 < price < MIN_PRICE:
        return f"price below ₹{MIN_PRICE:.0f} (tick size and circuit limits make intraday fills unreliable)"
    return None


# Tickers whose Yahoo symbol differs from <TICKER>.NS (renames, demergers, BSE-only listings)
YAHOO_OVERRIDE = {
    "SPICEJET": "SPICEJET.BO",  # BSE-only
    "TATAMOTORS": "TMPV.NS",  # Tata Motors demerged (Oct 2025): passenger vehicles + JLR
    "LTIM": "LTM.NS",  # LTIMindtree renamed LTM Ltd
}


@dataclass(frozen=True)
class Index:
    symbol: str  # our id
    name: str
    yahoo: str
    tags: tuple[str, ...] = field(default_factory=tuple)  # tags that roll up into this index


def _s(ticker, name, sector, tags, aliases=(), ambiguous=()):
    return Stock(ticker, name, sector, tuple(tags.split()), tuple(aliases), tuple(ambiguous))


STOCKS: list[Stock] = [
    # ── Oil & gas ──────────────────────────────────────────────
    _s("RELIANCE", "Reliance Industries", "Energy", "refiner oil_large conglomerate nifty50", ["Reliance Industries", "RIL", "Mukesh Ambani", "Jio"]),
    _s("ONGC", "Oil and Natural Gas Corp", "Energy", "upstream_oil psu nifty50", ["ONGC", "Oil and Natural Gas"]),
    _s("OIL", "Oil India", "Energy", "upstream_oil psu", ["Oil India"]),
    _s("BPCL", "Bharat Petroleum", "Energy", "omc psu nifty50", ["BPCL", "Bharat Petroleum"]),
    _s("HINDPETRO", "Hindustan Petroleum", "Energy", "omc psu", ["HPCL", "Hindustan Petroleum"]),
    _s("IOC", "Indian Oil Corp", "Energy", "omc psu", ["Indian Oil", "IndianOil"]),
    _s("GAIL", "GAIL (India)", "Energy", "gas_transmission psu", ["GAIL"]),
    _s("PETRONET", "Petronet LNG", "Energy", "lng_import", ["Petronet"]),
    _s("IGL", "Indraprastha Gas", "Energy", "cgd", ["Indraprastha Gas", "IGL"]),
    _s("MGL", "Mahanagar Gas", "Energy", "cgd", ["Mahanagar Gas"]),
    _s("CASTROLIND", "Castrol India", "Energy", "lubricant crude_input", ["Castrol India"]),
    # ── Paints / chemicals / tyres (crude-derivative inputs) ───
    _s("ASIANPAINT", "Asian Paints", "Materials", "paints crude_input nifty50", ["Asian Paints"]),
    _s("BERGEPAINT", "Berger Paints", "Materials", "paints crude_input", ["Berger Paints"]),
    _s("PIDILITIND", "Pidilite Industries", "Materials", "chemicals crude_input", ["Pidilite", "Fevicol"]),
    _s("MRF", "MRF", "Consumer Discretionary", "tyre crude_input", ["MRF"]),
    _s("APOLLOTYRE", "Apollo Tyres", "Consumer Discretionary", "tyre crude_input", ["Apollo Tyres"]),
    _s("CEATLTD", "CEAT", "Consumer Discretionary", "tyre crude_input", ["CEAT"]),
    _s("SRF", "SRF", "Materials", "chemicals", ["SRF Ltd"]),
    _s("UPL", "UPL", "Materials", "agrochem", ["UPL"]),
    _s("PIIND", "PI Industries", "Materials", "agrochem", ["PI Industries"]),
    _s("CHAMBLFERT", "Chambal Fertilisers", "Materials", "fertilizer", ["Chambal Fertilisers"]),
    _s("COROMANDEL", "Coromandel International", "Materials", "fertilizer", ["Coromandel International"]),
    _s("RCF", "Rashtriya Chemicals & Fertilizers", "Materials", "fertilizer psu", ["Rashtriya Chemicals"]),
    # ── Aviation / travel / hospitality ────────────────────────
    _s("INDIGO", "InterGlobe Aviation (IndiGo)", "Industrials", "airline nifty50", ["IndiGo", "InterGlobe Aviation"]),
    _s("SPICEJET", "SpiceJet", "Industrials", "airline", ["SpiceJet"]),
    _s("INDHOTEL", "Indian Hotels (Taj)", "Consumer Discretionary", "hotel", ["Indian Hotels", "Taj Hotels"]),
    _s("IRCTC", "IRCTC", "Industrials", "travel psu", ["IRCTC"]),
    # ── Defence / shipbuilding ─────────────────────────────────
    _s("HAL", "Hindustan Aeronautics", "Industrials", "defence psu", ["Hindustan Aeronautics", "HAL"]),
    _s("BEL", "Bharat Electronics", "Industrials", "defence psu nifty50", ["Bharat Electronics"]),
    _s("BDL", "Bharat Dynamics", "Industrials", "defence psu", ["Bharat Dynamics"]),
    _s("MAZDOCK", "Mazagon Dock Shipbuilders", "Industrials", "defence shipbuilder psu", ["Mazagon Dock"]),
    _s("COCHINSHIP", "Cochin Shipyard", "Industrials", "defence shipbuilder psu", ["Cochin Shipyard"]),
    _s("GRSE", "Garden Reach Shipbuilders", "Industrials", "defence shipbuilder psu", ["Garden Reach"]),
    _s("DATAPATTNS", "Data Patterns", "Industrials", "defence", ["Data Patterns"]),
    _s("SOLARINDS", "Solar Industries", "Industrials", "defence", ["Solar Industries"]),
    _s("BHARATFORG", "Bharat Forge", "Industrials", "defence auto_parts_export", ["Bharat Forge"]),
    # ── IT services ────────────────────────────────────────────
    _s("TCS", "Tata Consultancy Services", "IT", "it it_large nifty50", ["Tata Consultancy", "TCS"]),
    _s("INFY", "Infosys", "IT", "it it_large nifty50", ["Infosys"]),
    _s("WIPRO", "Wipro", "IT", "it it_large nifty50", ["Wipro"]),
    _s("HCLTECH", "HCLTech", "IT", "it it_large nifty50", ["HCLTech", "HCL Technologies"]),
    _s("TECHM", "Tech Mahindra", "IT", "it nifty50", ["Tech Mahindra"]),
    _s("LTIM", "LTM (LTIMindtree)", "IT", "it", ["LTIMindtree"]),
    _s("PERSISTENT", "Persistent Systems", "IT", "it", ["Persistent Systems"]),
    _s("COFORGE", "Coforge", "IT", "it", ["Coforge"]),
    _s("MPHASIS", "Mphasis", "IT", "it", ["Mphasis"]),
    # ── Pharma / healthcare ────────────────────────────────────
    _s("SUNPHARMA", "Sun Pharmaceutical", "Healthcare", "pharma pharma_us nifty50", ["Sun Pharma", "Sun Pharmaceutical"]),
    _s("DRREDDY", "Dr. Reddy's Laboratories", "Healthcare", "pharma pharma_us nifty50", ["Dr Reddy", "Dr. Reddy"]),
    _s("CIPLA", "Cipla", "Healthcare", "pharma pharma_us nifty50", ["Cipla"]),
    _s("LUPIN", "Lupin", "Healthcare", "pharma pharma_us", ["Lupin"]),
    _s("AUROPHARMA", "Aurobindo Pharma", "Healthcare", "pharma pharma_us", ["Aurobindo"]),
    _s("ZYDUSLIFE", "Zydus Lifesciences", "Healthcare", "pharma pharma_us", ["Zydus"]),
    _s("BIOCON", "Biocon", "Healthcare", "pharma", ["Biocon"]),
    _s("DIVISLAB", "Divi's Laboratories", "Healthcare", "pharma", ["Divi's", "Divis Lab"]),
    _s("GLENMARK", "Glenmark Pharma", "Healthcare", "pharma pharma_us", ["Glenmark"]),
    _s("APOLLOHOSP", "Apollo Hospitals", "Healthcare", "hospital nifty50", ["Apollo Hospitals"]),
    _s("MAXHEALTH", "Max Healthcare", "Healthcare", "hospital", ["Max Healthcare"]),
    # ── Banks / financials ─────────────────────────────────────
    _s("HDFCBANK", "HDFC Bank", "Financials", "bank pvt_bank nifty50", ["HDFC Bank"]),
    _s("ICICIBANK", "ICICI Bank", "Financials", "bank pvt_bank nifty50", ["ICICI Bank"]),
    _s("SBIN", "State Bank of India", "Financials", "bank psu_bank psu nifty50", ["State Bank of India", "SBI"]),
    _s("KOTAKBANK", "Kotak Mahindra Bank", "Financials", "bank pvt_bank nifty50", ["Kotak Mahindra Bank", "Kotak Bank"]),
    _s("AXISBANK", "Axis Bank", "Financials", "bank pvt_bank nifty50", ["Axis Bank"]),
    _s("INDUSINDBK", "IndusInd Bank", "Financials", "bank pvt_bank nifty50", ["IndusInd"]),
    _s("BANKBARODA", "Bank of Baroda", "Financials", "bank psu_bank psu", ["Bank of Baroda"]),
    _s("PNB", "Punjab National Bank", "Financials", "bank psu_bank psu", ["Punjab National Bank", "PNB"]),
    _s("CANBK", "Canara Bank", "Financials", "bank psu_bank psu", ["Canara Bank"]),
    _s("BAJFINANCE", "Bajaj Finance", "Financials", "nbfc rate_sensitive nifty50", ["Bajaj Finance"]),
    _s("BAJAJFINSV", "Bajaj Finserv", "Financials", "nbfc nifty50", ["Bajaj Finserv"]),
    _s("SHRIRAMFIN", "Shriram Finance", "Financials", "nbfc nifty50", ["Shriram Finance"]),
    _s("CHOLAFIN", "Cholamandalam Finance", "Financials", "nbfc", ["Cholamandalam"]),
    _s("MUTHOOTFIN", "Muthoot Finance", "Financials", "gold_finance", ["Muthoot"]),
    _s("MANAPPURAM", "Manappuram Finance", "Financials", "gold_finance", ["Manappuram"]),
    _s("LICHSGFIN", "LIC Housing Finance", "Financials", "housing_finance rate_sensitive", ["LIC Housing"]),
    _s("ICICIGI", "ICICI Lombard", "Financials", "insurer_gi", ["ICICI Lombard"]),
    _s("GICRE", "General Insurance Corp", "Financials", "insurer_gi psu", ["General Insurance Corporation", "GIC Re"]),
    _s("NIACL", "New India Assurance", "Financials", "insurer_gi psu", ["New India Assurance"]),
    _s("SBILIFE", "SBI Life", "Financials", "insurer_life nifty50", ["SBI Life"]),
    _s("HDFCLIFE", "HDFC Life", "Financials", "insurer_life nifty50", ["HDFC Life"]),
    _s("LICI", "Life Insurance Corp", "Financials", "insurer_life psu", ["Life Insurance Corporation", "LIC"]),
    _s("BSE", "BSE Ltd", "Financials", "capital_markets fo_sensitive", ["BSE Ltd"]),
    _s("CDSL", "CDSL", "Financials", "capital_markets fo_sensitive", ["CDSL", "Central Depository"]),
    _s("ANGELONE", "Angel One", "Financials", "capital_markets fo_sensitive", ["Angel One"]),
    _s("MCX", "Multi Commodity Exchange", "Financials", "capital_markets", ["Multi Commodity Exchange"]),
    _s("IEX", "Indian Energy Exchange", "Financials", "power_exchange", ["Indian Energy Exchange", "IEX"]),
    _s("JIOFIN", "Jio Financial Services", "Financials", "nbfc nifty50", ["Jio Financial"]),
    # ── Autos & ancillaries ────────────────────────────────────
    _s("MARUTI", "Maruti Suzuki", "Autos", "auto pv rate_sensitive nifty50", ["Maruti Suzuki", "Maruti"]),
    _s("TATAMOTORS", "Tata Motors PV (TMPV)", "Autos", "auto pv ev jlr nifty50", ["Tata Motors", "Jaguar Land Rover", "JLR"]),
    _s("TMCV", "Tata Motors CV", "Autos", "auto cv", ["Tata Motors commercial vehicle", "Tata trucks"]),
    _s("M&M", "Mahindra & Mahindra", "Autos", "auto pv tractor ev nifty50", ["Mahindra & Mahindra", "Mahindra and Mahindra"]),
    _s("BAJAJ-AUTO", "Bajaj Auto", "Autos", "auto two_wheeler nifty50", ["Bajaj Auto"]),
    _s("HEROMOTOCO", "Hero MotoCorp", "Autos", "auto two_wheeler rural nifty50", ["Hero MotoCorp"]),
    _s("EICHERMOT", "Eicher Motors (Royal Enfield)", "Autos", "auto two_wheeler nifty50", ["Eicher Motors", "Royal Enfield"]),
    _s("TVSMOTOR", "TVS Motor", "Autos", "auto two_wheeler ev", ["TVS Motor"]),
    _s("ASHOKLEY", "Ashok Leyland", "Autos", "auto cv", ["Ashok Leyland"]),
    _s("ESCORTS", "Escorts Kubota", "Autos", "tractor rural", ["Escorts Kubota"]),
    _s("MOTHERSON", "Samvardhana Motherson", "Autos", "auto_parts_export", ["Motherson"]),
    _s("SONACOMS", "Sona BLW Precision", "Autos", "auto_parts_export ev", ["Sona BLW", "Sona Comstar"]),
    _s("EXIDEIND", "Exide Industries", "Autos", "battery ev", ["Exide"]),
    _s("OLAELEC", "Ola Electric", "Autos", "ev two_wheeler", ["Ola Electric"]),
    # ── Metals & mining ────────────────────────────────────────
    _s("TATASTEEL", "Tata Steel", "Metals", "steel metal_producer china_sensitive nifty50", ["Tata Steel"]),
    _s("JSWSTEEL", "JSW Steel", "Metals", "steel metal_producer china_sensitive nifty50", ["JSW Steel"]),
    _s("SAIL", "Steel Authority of India", "Metals", "steel metal_producer psu", ["Steel Authority of India"], ["SAIL"]),
    _s("JINDALSTEL", "Jindal Steel & Power", "Metals", "steel metal_producer", ["Jindal Steel"]),
    _s("HINDALCO", "Hindalco (Novelis)", "Metals", "aluminium metal_producer china_sensitive nifty50", ["Hindalco", "Novelis"]),
    _s("NATIONALUM", "National Aluminium", "Metals", "aluminium metal_producer psu", ["NALCO", "National Aluminium"]),
    _s("VEDL", "Vedanta", "Metals", "metal_producer zinc aluminium china_sensitive", ["Vedanta"]),
    _s("HINDZINC", "Hindustan Zinc", "Metals", "zinc silver metal_producer", ["Hindustan Zinc"]),
    _s("NMDC", "NMDC", "Metals", "iron_ore psu china_sensitive", ["NMDC"]),
    _s("COALINDIA", "Coal India", "Energy", "coal psu nifty50", ["Coal India"]),
    # ── FMCG / consumer ────────────────────────────────────────
    _s("HINDUNILVR", "Hindustan Unilever", "FMCG", "fmcg rural crude_input nifty50", ["Hindustan Unilever", "HUL"]),
    _s("ITC", "ITC", "FMCG", "fmcg tobacco nifty50", [], ["ITC"]),
    _s("NESTLEIND", "Nestle India", "FMCG", "fmcg nifty50", ["Nestle India"]),
    _s("BRITANNIA", "Britannia", "FMCG", "fmcg nifty50", ["Britannia"]),
    _s("DABUR", "Dabur", "FMCG", "fmcg rural", ["Dabur"]),
    _s("MARICO", "Marico", "FMCG", "fmcg rural", ["Marico"]),
    _s("TATACONSUM", "Tata Consumer", "FMCG", "fmcg tea nifty50", ["Tata Consumer"]),
    _s("TITAN", "Titan Company", "Consumer Discretionary", "jeweller nifty50", ["Titan Company", "Tanishq"], ["Titan"]),
    _s("KALYANKJIL", "Kalyan Jewellers", "Consumer Discretionary", "jeweller", ["Kalyan Jewellers"]),
    _s("TRENT", "Trent (Zudio)", "Consumer Discretionary", "retail nifty50", ["Zudio", "Westside"], ["Trent"]),
    _s("DMART", "Avenue Supermarts (DMart)", "Consumer Discretionary", "retail", ["DMart", "Avenue Supermarts"]),
    _s("ETERNAL", "Eternal (Zomato)", "Consumer Discretionary", "internet nifty50", ["Zomato", "Eternal Ltd", "Blinkit"]),
    _s("BALRAMCHIN", "Balrampur Chini", "FMCG", "sugar ethanol", ["Balrampur Chini"]),
    _s("RENUKA", "Shree Renuka Sugars", "FMCG", "sugar ethanol", ["Renuka Sugars"]),
    _s("UBL", "United Breweries", "FMCG", "alcohol", ["United Breweries"]),
    _s("AVANTIFEED", "Avanti Feeds", "FMCG", "shrimp_export", ["Avanti Feeds"]),
    _s("WELSPUNLIV", "Welspun Living", "Consumer Discretionary", "textile_export", ["Welspun"]),
    _s("TRIDENT", "Trident", "Consumer Discretionary", "textile_export", ["Trident Ltd"]),
    _s("KPRMILL", "KPR Mill", "Consumer Discretionary", "textile_export", ["KPR Mill"]),
    _s("GOKEX", "Gokaldas Exports", "Consumer Discretionary", "textile_export", ["Gokaldas"]),
    # ── Power / utilities / renewables ─────────────────────────
    _s("NTPC", "NTPC", "Utilities", "power psu nifty50", ["NTPC"]),
    _s("POWERGRID", "Power Grid Corp", "Utilities", "power_grid psu nifty50", ["Power Grid"]),
    _s("TATAPOWER", "Tata Power", "Utilities", "power renewable", ["Tata Power"]),
    _s("ADANIPOWER", "Adani Power", "Utilities", "power adani", ["Adani Power"]),
    _s("ADANIGREEN", "Adani Green Energy", "Utilities", "renewable adani", ["Adani Green"]),
    _s("JSWENERGY", "JSW Energy", "Utilities", "power renewable", ["JSW Energy"]),
    _s("NHPC", "NHPC", "Utilities", "power hydro psu", ["NHPC"]),
    _s("SUZLON", "Suzlon Energy", "Utilities", "renewable wind", ["Suzlon"]),
    _s("INOXWIND", "Inox Wind", "Utilities", "renewable wind", ["Inox Wind"]),
    _s("WAAREEENER", "Waaree Energies", "Utilities", "renewable solar", ["Waaree"]),
    _s("PREMIERENE", "Premier Energies", "Utilities", "renewable solar", ["Premier Energies"]),
    _s("VOLTAS", "Voltas", "Consumer Discretionary", "cooling", ["Voltas"]),
    _s("BLUESTARCO", "Blue Star", "Consumer Discretionary", "cooling", ["Blue Star"]),
    _s("HAVELLS", "Havells", "Consumer Discretionary", "cooling electricals", ["Havells"]),
    _s("POLYCAB", "Polycab", "Industrials", "electricals copper_input", ["Polycab"]),
    _s("DIXON", "Dixon Technologies", "Industrials", "electronics_mfg china_input", ["Dixon Technologies"]),
    _s("KAYNES", "Kaynes Technology", "Industrials", "electronics_mfg semiconductor", ["Kaynes"]),
    # ── Infra / capital goods / cement / realty ────────────────
    _s("LT", "Larsen & Toubro", "Industrials", "infra capex defence nifty50", ["Larsen & Toubro", "L&T"]),
    _s("ADANIENT", "Adani Enterprises", "Industrials", "adani conglomerate nifty50", ["Adani Enterprises", "Adani Group", "Gautam Adani"]),
    _s("ADANIPORTS", "Adani Ports", "Industrials", "ports logistics adani nifty50", ["Adani Ports"]),
    _s("RVNL", "Rail Vikas Nigam", "Industrials", "infra railways psu", ["Rail Vikas Nigam", "RVNL"]),
    _s("IRFC", "Indian Railway Finance Corp", "Financials", "railways psu", ["IRFC"]),
    _s("CONCOR", "Container Corp", "Industrials", "logistics railways psu", ["Container Corporation", "CONCOR"]),
    _s("SCI", "Shipping Corp of India", "Industrials", "shipping psu", ["Shipping Corporation of India"]),
    _s("GESHIP", "Great Eastern Shipping", "Industrials", "shipping", ["Great Eastern Shipping"]),
    _s("SIEMENS", "Siemens", "Industrials", "capex", ["Siemens Ltd"]),
    _s("ABB", "ABB India", "Industrials", "capex", ["ABB India"]),
    _s("BHEL", "BHEL", "Industrials", "capex psu", ["BHEL", "Bharat Heavy Electricals"]),
    _s("ULTRACEMCO", "UltraTech Cement", "Materials", "cement nifty50", ["UltraTech"]),
    _s("AMBUJACEM", "Ambuja Cements", "Materials", "cement adani", ["Ambuja Cement"]),
    _s("SHREECEM", "Shree Cement", "Materials", "cement", ["Shree Cement"]),
    _s("GRASIM", "Grasim", "Materials", "cement nifty50", ["Grasim"]),
    _s("DLF", "DLF", "Real Estate", "realty rate_sensitive", ["DLF"]),
    _s("GODREJPROP", "Godrej Properties", "Real Estate", "realty rate_sensitive", ["Godrej Properties"]),
    _s("LODHA", "Lodha (Macrotech)", "Real Estate", "realty rate_sensitive", ["Macrotech", "Lodha"]),
    # ── Telecom / media ────────────────────────────────────────
    _s("BHARTIARTL", "Bharti Airtel", "Telecom", "telecom nifty50", ["Bharti Airtel", "Airtel"]),
    _s("IDEA", "Vodafone Idea", "Telecom", "telecom", ["Vodafone Idea", "Vi "]),
    _s("INDUSTOWER", "Indus Towers", "Telecom", "telecom", ["Indus Towers"]),
]

STOCK_BY_TICKER: dict[str, Stock] = {s.ticker: s for s in STOCKS}


INDICES: list[Index] = [
    Index("NIFTY50", "Nifty 50", "^NSEI", ("market",)),
    Index("SENSEX", "Sensex", "^BSESN", ("market",)),
    Index("BANKNIFTY", "Nifty Bank", "^NSEBANK", ("bank", "pvt_bank", "psu_bank")),
    Index("NIFTYIT", "Nifty IT", "^CNXIT", ("it",)),
    Index("NIFTYAUTO", "Nifty Auto", "^CNXAUTO", ("auto", "two_wheeler", "pv", "cv", "tractor")),
    Index("NIFTYPHARMA", "Nifty Pharma", "^CNXPHARMA", ("pharma",)),
    Index("NIFTYFMCG", "Nifty FMCG", "^CNXFMCG", ("fmcg",)),
    Index("NIFTYMETAL", "Nifty Metal", "^CNXMETAL", ("metal_producer", "steel", "aluminium")),
    Index("NIFTYENERGY", "Nifty Energy", "^CNXENERGY", ("omc", "upstream_oil", "refiner", "power")),
    Index("NIFTYREALTY", "Nifty Realty", "^CNXREALTY", ("realty",)),
    Index("NIFTYPSUBANK", "Nifty PSU Bank", "^CNXPSUBANK", ("psu_bank",)),
    Index("INDIAVIX", "India VIX", "^INDIAVIX", ()),
]

INDEX_BY_SYMBOL: dict[str, Index] = {i.symbol: i for i in INDICES}


# Global macro proxies — used for live context and empirical sensitivity (beta).
MACRO: dict[str, tuple[str, str]] = {
    # id: (yahoo symbol, label)
    "BRENT": ("BZ=F", "Brent crude"),
    "WTI": ("CL=F", "WTI crude"),
    "NATGAS": ("NG=F", "Natural gas"),
    "USDINR": ("INR=X", "USD/INR"),
    "GOLD": ("GC=F", "Gold"),
    "SILVER": ("SI=F", "Silver"),
    "COPPER": ("HG=F", "Copper"),
    "ALUMINIUM": ("ALI=F", "Aluminium"),
    "WHEAT": ("ZW=F", "Wheat"),
    "SUGAR": ("SB=F", "Sugar"),
    "COTTON": ("CT=F", "Cotton"),
    "US10Y": ("^TNX", "US 10Y yield"),
    "DXY": ("DX-Y.NYB", "Dollar index"),
    "SPX": ("^GSPC", "S&P 500"),
    "NASDAQ": ("^IXIC", "Nasdaq"),
    "CHINA": ("000001.SS", "Shanghai Composite"),
}


def stocks_with_tag(tag: str) -> list[Stock]:
    return [s for s in STOCKS if tag in s.tags]


def all_tags() -> set[str]:
    out: set[str] = set()
    for s in STOCKS:
        out.update(s.tags)
    return out
