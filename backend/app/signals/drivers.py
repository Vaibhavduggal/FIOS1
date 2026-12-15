"""
Driver map: the hand-curated causal knowledge of FIOS.

A *driver* is a real-world factor that moves Indian stocks (crude oil, the rupee,
an India–Pakistan escalation, a heatwave, an RBI rate decision...).

For each driver we define:
  - patterns  : regexes that detect it in news text; some carry an *implied
                direction* (e.g. "OPEC+ output cut" implies crude UP).
  - direction : for drivers without implied direction, nearby up/down words
                ("surge", "plunge") decide whether the driver moved up or down.
  - impacts   : who is affected and how, relative to the driver going UP.
                sign +1 = benefits when driver goes up, -1 = hurt.
                weight  = how sensitive (0..1).
  - chains    : second-order links to other drivers (Red Sea attack -> crude up).
  - proxy     : a market series measuring the driver (Brent for crude) used to
                compute each stock's empirical sensitivity (beta).

The engine never lets an LLM invent causal links: links come only from here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Impact:
    target: str  # "tag:omc" | "stock:BPCL" | "index:NIFTY50"
    sign: int  # +1 benefits when driver goes UP, -1 hurt
    weight: float  # 0..1 sensitivity
    why: str


@dataclass
class Driver:
    id: str
    name: str
    category: str
    patterns: list[tuple[str, int]]  # (regex, implied direction: +1 / -1 / 0)
    impacts: list[Impact]
    up_label: str = "up"
    down_label: str = "down"
    chains: list[tuple[str, int, float]] = field(default_factory=list)  # (driver_id, sign, weight)
    proxy: str | None = None  # MACRO id
    proxy_sign: int = 1  # driver UP == proxy UP (+1) or proxy DOWN (-1)
    india_context: bool = False  # require Indian context in the text
    gdelt_themes: tuple[str, ...] = ()
    event_like: bool = False  # occurrence = UP unless an implied -1 pattern matches
    _compiled: list[tuple[re.Pattern, int]] = field(default_factory=list, repr=False)

    def compiled(self) -> list[tuple[re.Pattern, int]]:
        if not self._compiled:
            self._compiled = [(re.compile(p, re.I), d) for p, d in self.patterns]
        return self._compiled


def I(target: str, sign: int, weight: float, why: str) -> Impact:  # noqa: E743
    return Impact(target, sign, weight, why)


UP_WORDS = re.compile(
    r"\b(surg\w*|soar\w*|jump\w*|spik\w*|rise[sn]?|rising|rall(?:y|ies|ied)|climb\w*|hike[sd]?|hiking|higher|"
    r"record high|gain\w*|increas\w*|escalat\w*|boost\w*|skyrocket\w*|strengthen\w*|tighten\w*|widen\w*|"
    r"above[- ]normal|excess|surplus|heavy)\b",
    re.I,
)
DOWN_WORDS = re.compile(
    r"\b(fall\w*|fell|slump\w*|plung\w*|drop\w*|declin\w*|slid\w*|slide|tumbl\w*|lower\w*|eas(?:e|es|ed|ing)|"
    r"cool\w*|crash\w*|slip\w*|retreat\w*|de-?escalat\w*|weaken\w*|below[- ]normal|deficient|deficit|"
    r"sink\w*|sank|dip\w*|record low|loosen\w*|narrow\w*)\b",
    re.I,
)


# A US-India trade deal that is DONE. The two sides must be named together ("India-US", "US and India", "US ...
# with India"); talk, hope and negation words veto it ("likely", "not finalised yet", "put on hold", "must not
# sign"), so deals between India and the UK/EU that merely mention Trump's tariffs do not count.
_US = r"(?:us|u\.s\.?|united states|america|washington|trump)"
_IN = r"(?:india|indian|new delhi|modi)"
_DONE = r"(?:signs?|signed|seals?|sealed|inks?|inked|clinch(?:es|ed)?|conclu(?:des?|ded|sion)|finali[sz]ed|struck)"
_DEAL = r"(?:interim |bilateral |free |historic |landmark |mini |first[- ]tranche (?:of )?)?(?:trade )?(?:deals?|agreements?|pacts?)"
_DONE_DEAL = (
    r"^(?!.*\b(?:not|no|yet|hold|halt\w*|before|close|closer|likely|could|may|might|would|will|should|must|set to|"
    r"to (?:sign|seal|ink|conclude|finali[sz]e)|aims?|hopes?|eyes?|eyeing|push\w*|near\w*|ahead|talks?|negotiat\w*|"
    r"expected|expects?|plans?|seeks?|wants?|urges?|soon|if|after|refus\w*|stop\w*|threat\w*|collaps\w*|fail\w*|"
    r"stall\w*|derail\w*|scrapp\w*|britain|uk|u\.k\.|eu|european|canada|vietnam|japan|china)\b)"
    rf".*?(?:\b{_US}\b[\s,&-]+(?:and\s+)?\b{_IN}\b|\b{_IN}\b[\s,&-]+(?:and\s+)?\b{_US}\b)"
    rf".{{0,40}}?(?:\b{_DONE}\b.{{0,30}}?\b{_DEAL}\b|\b(?:trade )?{_DEAL}\b.{{0,30}}?\b{_DONE}\b)"
    rf"|^(?!.*\b(?:not|no|yet|hold|before|likely|could|may|would|will|talks?|if|after)\b).*?\b{_US}\b\s+{_DONE}\b.{{0,40}}?\btrade\s+{_DEAL}\b\s+with\s+{_IN}\b"
)


DRIVERS: list[Driver] = [
    # ═══════════════════════ COMMODITIES ═══════════════════════
    Driver(
        "crude_oil", "Crude oil price", "commodity",
        patterns=[
            (r"\b(crude oil|crude prices?|crude futures|brent crude|brent futures|brent price|wti|oil prices?|oil futures|oil market)\b", 0),
            (r"\bopec\+?\b.{0,40}\b(cut|curb|reduc)\w*", +1),
            (r"\bopec\+?\b.{0,40}\b(rais|increas|boost|hike)\w* (output|production|supply)", -1),
            (r"\b(oil|crude) (supply|output) (disrupt|shock|halt)\w*", +1),
            (r"\boil glut\b", -1),
        ],
        impacts=[
            I("tag:omc", -1, 0.9, "OMC marketing margins shrink when crude rises faster than retail fuel prices"),
            I("tag:upstream_oil", +1, 0.8, "Upstream producers realise higher prices per barrel"),
            I("tag:paints", -1, 0.7, "Crude derivatives are ~50% of paint raw material cost"),
            I("tag:tyre", -1, 0.6, "Synthetic rubber and carbon black track crude"),
            I("tag:airline", -1, 0.8, "Aviation turbine fuel is ~40% of airline operating cost"),
            I("tag:lubricant", -1, 0.4, "Base-oil costs rise"),
            I("tag:cgd", -1, 0.2, "Linked fuel costs"),
            I("stock:RELIANCE", +1, 0.2, "Refining/GRM benefit partly offsets"),
            I("index:NIFTY50", -1, 0.3, "India imports ~85% of its oil: wider deficit, inflation, weaker rupee"),
        ],
        up_label="crude up", down_label="crude down",
        chains=[("rupee_weak", +1, 0.4)],
        proxy="BRENT", proxy_sign=+1,
        gdelt_themes=("ECON_OILPRICE", "ENV_OIL"),
    ),
    Driver(
        "natural_gas", "Natural gas / LNG price", "commodity",
        patterns=[(r"\b(natural gas|lng|henry hub|ttf gas|gas futures)\b", 0)],
        impacts=[
            I("tag:cgd", -1, 0.7, "City-gas distributors' input cost rises"),
            I("tag:fertilizer", -1, 0.5, "Gas is the main feedstock for urea"),
            I("tag:lng_import", -1, 0.3, "Higher LNG prices dent import volumes"),
            I("tag:gas_transmission", +1, 0.3, "Gas marketing spreads widen"),
            I("tag:upstream_oil", +1, 0.3, "Higher realisation on domestic gas"),
        ],
        up_label="gas up", down_label="gas down",
        proxy="NATGAS", proxy_sign=+1,
        gdelt_themes=("ENV_NATURALGAS",),
    ),
    Driver(
        "gold", "Gold price", "commodity",
        patterns=[(r"\b(gold price|gold prices|gold futures|bullion|price of gold|gold rate|gold hits|gold rallies|gold slips)\b", 0)],
        impacts=[
            I("tag:gold_finance", +1, 0.6, "Higher collateral value expands gold-loan books"),
            I("tag:jeweller", -1, 0.3, "High prices dampen jewellery volumes"),
            I("stock:HINDZINC", +1, 0.2, "Precious-metal by-product credits"),
        ],
        up_label="gold up", down_label="gold down",
        proxy="GOLD", proxy_sign=+1,
    ),
    Driver(
        "base_metals", "Base metal prices (steel, aluminium, copper, zinc)", "commodity",
        patterns=[
            (r"\b(steel|aluminium|aluminum|copper|zinc|iron ore|metal) (price|prices)\b", 0),
            (r"\blme\b", 0),
            (r"\b(safeguard|anti-?dumping) duty\b.{0,40}\bsteel\b", +1),
            (r"\bsteel\b.{0,40}\b(safeguard|anti-?dumping) duty\b", +1),
        ],
        impacts=[
            I("tag:metal_producer", +1, 0.8, "Producers' realisations rise"),
            I("tag:auto", -1, 0.2, "Input cost for vehicles"),
            I("tag:copper_input", -1, 0.4, "Copper is the key input for cables"),
            I("tag:cooling", -1, 0.2, "Copper/aluminium input cost"),
        ],
        up_label="metals up", down_label="metals down",
        proxy="COPPER", proxy_sign=+1,
    ),
    Driver(
        "china_stimulus", "China demand / stimulus", "macro",
        patterns=[
            (r"\bchina\b.{0,50}\b(stimulus|rate cut|easing|infrastructure push|property support)\b", +1),
            (r"\bchina\b.{0,50}\b(slowdown|deflation|property crisis|weak demand|contraction)\b", -1),
        ],
        impacts=[I("tag:china_sensitive", +1, 0.7, "China drives global metals demand")],
        chains=[("base_metals", +1, 0.6)],
        up_label="China demand up", down_label="China demand down",
        proxy="CHINA", proxy_sign=+1, event_like=True,
    ),
    # ═══════════════════════ MACRO / RATES / FX ═══════════════════════
    Driver(
        "rupee_weak", "Rupee weakness", "fx",
        patterns=[
            (r"\b(rupee|inr)\b.{0,40}\b(record low|all-time low|weaken\w*|depreciat\w*|fall\w*|slump\w*|slid\w*|tumbl\w*|hits? \d+)", +1),
            (r"\b(rupee|inr)\b.{0,40}\b(strengthen\w*|appreciat\w*|gain\w*|rall\w*|recover\w*)", -1),
            (r"\busd ?/?inr\b", 0),
        ],
        impacts=[
            I("tag:it", +1, 0.6, "IT services earn in dollars"),
            I("tag:pharma_us", +1, 0.4, "US generics revenue in dollars"),
            I("tag:textile_export", +1, 0.3, "Export competitiveness"),
            I("tag:omc", -1, 0.4, "Crude imports cost more in rupees"),
            I("tag:china_input", -1, 0.3, "Imported components cost more"),
            I("index:NIFTY50", -1, 0.2, "Foreign investors' dollar returns fall"),
        ],
        up_label="rupee weaker", down_label="rupee stronger",
        proxy="USDINR", proxy_sign=+1,
    ),
    Driver(
        "rbi_rates", "RBI policy rate", "rates",
        patterns=[
            (r"\b(rbi|reserve bank|monetary policy committee|mpc)\b.{0,60}\b(cut\w*|lower\w*|reduc\w*|eas\w*)\b.{0,20}\b(repo|rate|rates|crr)\b", -1),
            (r"\b(rbi|reserve bank|mpc)\b.{0,60}\b(hike\w*|rais\w*|increas\w*)\b.{0,20}\b(repo|rate|rates|crr)\b", +1),
            (r"\b(repo rate|policy rate)\b.{0,40}\b(cut|lowered|reduced)\b", -1),
            (r"\b(repo rate|policy rate)\b.{0,40}\b(hike|hiked|raised)\b", +1),
            (r"\brate cut\b.{0,40}\b(rbi|reserve bank|india)\b", -1),
            (r"\b(rbi|reserve bank)\b.{0,40}\b(hawkish)\b", +1),
            (r"\b(rbi|reserve bank)\b.{0,40}\b(dovish)\b", -1),
        ],
        impacts=[
            I("tag:rate_sensitive", -1, 0.8, "Borrowing costs drive demand for loans, homes and cars"),
            I("tag:realty", -1, 0.7, "Home-loan EMIs rise with rates"),
            I("tag:nbfc", -1, 0.6, "NBFC funding costs rise"),
            I("tag:bank", -1, 0.3, "Loan growth slows; treasury losses"),
            I("tag:auto", -1, 0.4, "Vehicle financing costlier"),
            I("index:NIFTY50", -1, 0.4, "Higher discount rate for equities"),
        ],
        up_label="RBI hike/hawkish", down_label="RBI cut/dovish",
        india_context=False, event_like=True,
    ),
    Driver(
        "us_rates", "US Fed / US yields", "rates",
        patterns=[
            (r"\b(fed|federal reserve|fomc|powell)\b.{0,60}\b(cut\w*|lower\w*|dovish|eas\w*)\b", -1),
            (r"\b(fed|federal reserve|fomc|powell)\b.{0,60}\b(hike\w*|rais\w*|hawkish|tighten\w*)\b", +1),
            (r"\b(treasury yields?|10-year yield|bond yields?)\b", 0),
        ],
        impacts=[
            I("index:NIFTY50", -1, 0.5, "Higher US yields pull foreign money out of India"),
            I("tag:bank", -1, 0.3, "FPI selling concentrates in financials"),
            I("tag:it", +1, 0.1, "Stronger dollar helps exporters slightly"),
        ],
        chains=[("rupee_weak", +1, 0.4)],
        up_label="US rates up", down_label="US rates down",
        proxy="US10Y", proxy_sign=+1,
    ),
    Driver(
        "global_risk", "Global market risk-off", "macro",
        patterns=[
            (r"\b(wall street|dow jones|s&p 500|nasdaq|global markets?|asian markets?)\b.{0,50}\b(crash\w*|plung\w*|tumbl\w*|sell-?off|rout|slump\w*|sink\w*)\b", +1),
            (r"\b(wall street|dow jones|s&p 500|nasdaq|global markets?|asian markets?)\b.{0,50}\b(rall\w*|record high|surg\w*|soar\w*)\b", -1),
            (r"\b(recession fears?|market rout|risk-off|vix spikes?)\b", +1),
            (r"\b(fii|fpi|foreign investors?)\b.{0,40}\b(sell\w*|outflow\w*|pull\w* out|dump\w*)\b", +1),
            (r"\b(fii|fpi|foreign investors?)\b.{0,40}\b(buy\w*|inflow\w*|pour\w* in)\b", -1),
        ],
        impacts=[
            I("index:NIFTY50", -1, 0.7, "Global risk-off and FPI selling hit Indian equities"),
            I("index:INDIAVIX", +1, 0.8, "Volatility rises"),
            I("tag:bank", -1, 0.3, "FPI-heavy sector"),
            I("tag:it", -1, 0.3, "Tracks US tech sentiment"),
        ],
        up_label="risk-off", down_label="risk-on",
        proxy="SPX", proxy_sign=-1, event_like=True,
    ),
    Driver(
        "us_tech_demand", "US tech spending / IT demand", "macro",
        patterns=[
            (r"\b(h-?1b|h1b)\b.{0,60}\b(fee|curb|restrict\w*|ban|crackdown|tighten\w*|cap)\b", -1),
            (r"\b(outsourcing)\b.{0,40}\b(tax|ban|curb|restrict\w*)\b", -1),
            (r"\b(tech|it) (spending|budgets?)\b.{0,40}\b(cut\w*|slash\w*|weak\w*)\b", -1),
            (r"\b(tech|it) (spending|budgets?)\b.{0,40}\b(rise|rises|boost\w*|strong)\b", +1),
            (r"\b(big tech|hyperscalers?)\b.{0,40}\b(capex|spending)\b", 0),
        ],
        impacts=[I("tag:it", +1, 0.8, "US clients are ~60% of Indian IT revenue")],
        up_label="IT demand up", down_label="IT demand down / visa curbs",
        proxy="NASDAQ", proxy_sign=+1,
    ),
    # ═══════════════════════ GEOPOLITICS ═══════════════════════
    Driver(
        "india_pakistan", "India–Pakistan tensions", "geopolitics",
        patterns=[
            (r"\b(india|indian)\b.{0,80}\bpakistan\w*\b.{0,80}\b(strike\w*|attack\w*|shell\w*|firing|clash\w*|war|tension\w*|escalat\w*|retaliat\w*|terror\w*|drone\w*|missile\w*)", +1),
            (r"\bpakistan\w*\b.{0,80}\b(india|indian)\b.{0,80}\b(strike\w*|attack\w*|shell\w*|firing|clash\w*|war|tension\w*|escalat\w*|retaliat\w*|drone\w*|missile\w*)", +1),
            (r"\b(loc|line of control|kashmir)\b.{0,60}\b(ceasefire violation|firing|infiltrat\w*|attack\w*|encounter|terror\w*)", +1),
            (r"\b(india|pakistan)\b.{0,60}\b(ceasefire agreed|ceasefire holds|de-?escalat\w*|peace talks)\b", -1),
        ],
        impacts=[
            I("tag:defence", +1, 0.9, "Defence order expectations rise during conflict"),
            I("index:NIFTY50", -1, 0.4, "War risk premium"),
            I("tag:airline", -1, 0.4, "Airspace closures and rerouting"),
            I("tag:hotel", -1, 0.3, "Tourism drops"),
            I("index:INDIAVIX", +1, 0.6, "Volatility rises"),
        ],
        up_label="escalation", down_label="de-escalation",
        event_like=True,
        gdelt_themes=("ARMEDCONFLICT", "MILITARY", "TERROR"),
    ),
    Driver(
        "india_china", "India–China tensions", "geopolitics",
        patterns=[
            (r"\b(india|indian)\b.{0,60}\bchin\w+\b.{0,60}\b(border|lac|clash\w*|standoff|tension\w*|incursion)", +1),
            (r"\b(lac|galwan|arunachal|ladakh)\b.{0,60}\b(clash\w*|standoff|incursion|pla)\b", +1),
            (r"\bchina\b.{0,60}\b(export curbs?|export ban|restrict\w*)\b.{0,40}\b(rare earth\w*|magnets?|fertili[sz]er\w*|api|apis|chips?)\b", +1),
            (r"\b(india|indian)\b.{0,60}\bchin\w+\b.{0,60}\b(disengag\w*|thaw|talks progress|resume flights|ties improve)", -1),
        ],
        impacts=[
            I("tag:defence", +1, 0.6, "Border tension supports defence spending"),
            I("tag:china_input", -1, 0.6, "Electronics manufacturers rely on Chinese components"),
            I("tag:ev", -1, 0.4, "Rare-earth magnet dependence"),
            I("tag:pharma", -1, 0.2, "API import dependence"),
            I("index:NIFTY50", -1, 0.2, "Risk premium"),
        ],
        up_label="tension up", down_label="tension easing",
        event_like=True,
    ),
    Driver(
        "middle_east", "Middle East conflict / shipping lanes", "geopolitics",
        patterns=[
            (r"\b(strait of hormuz|hormuz)\b", +1),
            (r"\b(red sea|bab el-?mandeb|suez)\b.{0,60}\b(attack\w*|houthi\w*|disrupt\w*|divert\w*|block\w*|closure)", +1),
            (r"\bhouthi\w*\b", +1),
            (r"\b(iran|israel|saudi|gulf)\b.{0,60}\b(strike\w*|attack\w*|missile\w*|war|retaliat\w*|escalat\w*)", +1),
            (r"\b(iran|israel|gaza|hezbollah)\b.{0,60}\b(ceasefire|truce|peace deal|de-?escalat\w*)", -1),
        ],
        impacts=[
            I("tag:shipping", +1, 0.6, "Freight rates spike on rerouting"),
            I("tag:airline", -1, 0.3, "Airspace closures, fuel"),
            I("tag:textile_export", -1, 0.3, "Longer, costlier shipping to Europe/US"),
            I("index:NIFTY50", -1, 0.3, "Risk-off; India's Gulf trade and remittances exposed"),
            I("index:INDIAVIX", +1, 0.4, "Volatility rises"),
        ],
        chains=[("crude_oil", +1, 0.8)],
        up_label="escalation", down_label="de-escalation",
        event_like=True,
        gdelt_themes=("ARMEDCONFLICT", "MARITIME_INCIDENT"),
    ),
    Driver(
        "russia_ukraine", "Russia–Ukraine war / Russia sanctions", "geopolitics",
        patterns=[
            (r"\b(russia\w*|ukrain\w*|kremlin|putin|zelensky)\b.{0,60}\b(attack\w*|offensive|strikes?|escalat\w*|missiles?|drone (strike|attack)\w*)\b", +1),
            (r"\bsanction\w*\b.{0,60}\b(russia\w*|rosneft|lukoil)\b", +1),
            (r"\b(russia\w*|rosneft|lukoil)\b.{0,60}\bsanction\w*", +1),
            (r"\b(russia|ukraine)\b.{0,60}\b(ceasefire|peace deal|peace talks|truce)\b", -1),
        ],
        impacts=[
            I("tag:refiner", -1, 0.3, "Indian refiners lose discounted Russian crude"),
            I("tag:omc", -1, 0.3, "Loss of crude discounts"),
            I("tag:fertilizer", -1, 0.3, "Fertiliser supply from Russia/Belarus"),
            I("tag:defence", +1, 0.2, "Global rearmament theme"),
        ],
        chains=[("crude_oil", +1, 0.5)],
        up_label="escalation/sanctions", down_label="peace progress",
        event_like=True,
    ),
    Driver(
        "us_trade_india", "US tariffs / trade measures on India", "trade",
        patterns=[
            (r"\b(tariff\w*|dut(?:y|ies)|levy|trade (?:war|curbs?|action))\b.{0,80}\b(india|indian)\b", +1),
            (r"\b(india|indian)\b.{0,80}\b(tariff\w*|reciprocal tariff\w*|trade war)\b", +1),
            (r"\btrump\b.{0,80}\b(india|indian|modi)\b.{0,60}\b(tariff\w*|penalt\w*|trade)\b", +1),
            (r"\b(india|indian)\b.{0,40}\b(us|u\.s\.|american)\b.{0,40}\btrade (deal|agreement|pact)\b", -1),
            (r"\btrade (deal|agreement|pact)\b.{0,60}\b(india|indian)\b.{0,40}\b(us|u\.s\.|washington)\b", -1),
            (r"\btariff\w*\b.{0,40}\b(cut|lowered|reduced|rolled back|exempt\w*|paused)\b.{0,40}\bindia\b", -1),
            # A US-India deal that is DONE (signed, sealed, concluded) is relief and outweighs everything else in
            # the headline. Deal TALKS keep the tariff reading: in 2025, while tariffs were rising, shorting the
            # exporters on talk headlines paid (+0.26% a trade, 427 trades); reading all deal headlines as relief
            # cut the backtest from Rs 26,848 to Rs 18,023. This narrow rule changes one past day (3 Feb 2026, "US,
            # India ink trade agreement") and lifts it to Rs 27,192 (scripts/bt_trade_reading.py).
            (_DONE_DEAL, -5),
        ],
        impacts=[
            I("tag:textile_export", -1, 0.8, "US is the largest market for Indian textiles"),
            I("tag:shrimp_export", -1, 0.8, "US takes ~40% of Indian shrimp exports"),
            I("tag:auto_parts_export", -1, 0.5, "Auto-component exports to US"),
            I("tag:jeweller", -1, 0.2, "Gems & jewellery exports"),
            I("tag:pharma_us", -1, 0.3, "Risk of pharma tariffs"),
            I("tag:electronics_mfg", -1, 0.4, "Smartphone export hub status at risk"),
            I("tag:it", -1, 0.2, "Sentiment, services-trade spillover"),
            I("index:NIFTY50", -1, 0.4, "GDP and FPI sentiment hit"),
        ],
        up_label="tariffs up", down_label="trade deal / relief",
        event_like=True,
    ),
    # ═══════════════════════ WEATHER / DISASTER ═══════════════════════
    Driver(
        "monsoon", "Monsoon / rainfall", "weather",
        patterns=[
            (r"\bmonsoon\b.{0,60}\b(above[- ]normal|surplus|excess|good|normal|strong|early onset|advance\w*)", +1),
            (r"\bmonsoon\b.{0,60}\b(below[- ]normal|deficient|deficit|weak|delay\w*|failure|erratic|break)", -1),
            (r"\b(above[- ]normal|surplus|excess|good|normal|bountiful) (monsoon|rainfall|rains)\b", +1),
            (r"\b(below[- ]normal|deficient|deficit|weak|delayed|poor|erratic) (monsoon|rainfall|rains)\b", -1),
            (r"\bel ni[nñ]o\b", -1),
            (r"\bla ni[nñ]a\b", +1),
            (r"\b(drought)\b.{0,40}\b(india|maharashtra|karnataka|punjab|states?)\b", -1),
        ],
        impacts=[
            I("tag:rural", +1, 0.6, "Rural incomes drive mass-consumption demand"),
            I("tag:tractor", +1, 0.8, "Tractor demand tracks sowing"),
            I("tag:fertilizer", +1, 0.5, "Fertiliser off-take"),
            I("tag:agrochem", +1, 0.5, "Crop-protection demand"),
            I("tag:fmcg", +1, 0.3, "Rural FMCG volumes"),
            I("tag:two_wheeler", +1, 0.4, "Rural two-wheeler demand"),
            I("tag:sugar", +1, 0.3, "Cane output"),
        ],
        up_label="good monsoon", down_label="weak monsoon",
        india_context=True, event_like=True,
    ),
    Driver(
        "heatwave", "Heatwave / power demand", "weather",
        patterns=[
            (r"\b(heatwave|heat wave|heat-wave|scorching heat|record temperatures?)\b.{0,80}\b(india|delhi|mumbai|rajasthan|uttar pradesh|imd|north india|states?)\b", +1),
            (r"\b(india|delhi|imd)\b.{0,80}\b(heatwave|heat wave)\b", +1),
            (r"\b(peak power demand|power demand)\b.{0,40}\b(record|surg\w*|high)\b", +1),
        ],
        impacts=[
            I("tag:cooling", +1, 0.7, "AC and cooler sales jump"),
            I("tag:power", +1, 0.5, "Higher plant load factors"),
            I("tag:power_exchange", +1, 0.6, "Spot power volumes and prices rise"),
            I("tag:coal", +1, 0.3, "Coal off-take"),
        ],
        up_label="heatwave", down_label="cooler",
        india_context=True, event_like=True,
    ),
    Driver(
        "india_disaster", "Natural disaster in India", "disaster",
        patterns=[
            (r"\b(cyclone|earthquake|floods?|flooding|landslides?|cloudburst|tsunami)\b.{0,80}\b(india|gujarat|odisha|kerala|tamil nadu|andhra|west bengal|maharashtra|mumbai|chennai|assam|uttarakhand|himachal|bihar|karnataka|delhi)\b", +1),
            (r"\b(india|gujarat|odisha|kerala|tamil nadu|andhra|west bengal|maharashtra|mumbai|chennai|assam|uttarakhand|himachal)\b.{0,60}\b(cyclone|earthquake|floods?|landslides?|cloudburst)\b", +1),
        ],
        impacts=[
            I("tag:insurer_gi", -1, 0.6, "General insurers face claims"),
            I("tag:cement", +1, 0.2, "Reconstruction demand (medium term)"),
            I("tag:rural", -1, 0.2, "Crop and income losses"),
        ],
        up_label="disaster", down_label="",
        event_like=True,
        gdelt_themes=("NATURAL_DISASTER", "NATURAL_DISASTER_FLOODS", "NATURAL_DISASTER_EARTHQUAKE", "NATURAL_DISASTER_CYCLONE"),
    ),
    Driver(
        "pandemic", "Disease outbreak", "disaster",
        patterns=[
            (r"\b(virus|covid|flu|influenza|cholera|ebola|mpox|nipah|dengue|measles|disease|h5n1)\b.{0,40}\b(outbreak|pandemic|epidemic|spread\w*|cases (surge|spike|jump))", +1),
            (r"\b(pandemic|epidemic|new covid variant|health emergency)\b", +1),
        ],
        impacts=[
            I("tag:pharma", +1, 0.4, "Drug and diagnostics demand"),
            I("tag:hospital", +1, 0.3, "Hospital occupancy"),
            I("tag:airline", -1, 0.6, "Travel restrictions"),
            I("tag:hotel", -1, 0.6, "Travel restrictions"),
            I("index:NIFTY50", -1, 0.3, "Growth fears"),
        ],
        up_label="outbreak", down_label="",
        event_like=True,
        gdelt_themes=("TAX_DISEASE", "WB_1406_DISEASES"),
    ),
    # ═══════════════════════ DOMESTIC POLICY / REGULATION ═══════════════════════
    Driver(
        "sebi_fo", "SEBI derivatives / market regulation", "regulation",
        patterns=[
            (r"\bsebi\b.{0,80}\b(f&o|futures and options|derivatives?|weekly expir\w*|options trading)\b.{0,60}\b(curb\w*|tighten\w*|restrict\w*|cap\w*|hike\w*|ban\w*|limit\w*|stricter)", -1),
            (r"\bsebi\b.{0,80}\b(f&o|derivatives?)\b.{0,60}\b(relax\w*|eas\w*|allow\w*)", +1),
            (r"\b(securities transaction tax|stt)\b.{0,40}\b(hike\w*|rais\w*|increas\w*)", -1),
        ],
        impacts=[I("tag:fo_sensitive", +1, 0.9, "Exchange and broker revenues depend on F&O volumes")],
        up_label="F&O-friendly", down_label="F&O curbs",
        india_context=False, event_like=True,
    ),
    Driver(
        "defence_policy", "Defence orders / spending", "policy",
        patterns=[
            (r"\b(defence|defense) (ministry|budget|procurement|acquisition council|exports?)\b", +1),
            (r"\b(dac|defence acquisition council)\b.{0,60}\b(approv\w*|clear\w*)", +1),
            (r"\b(order|contract)\b.{0,40}\b(fighter jets?|missiles?|warships?|submarines?|radars?|tejas|brahmos|akash)\b", +1),
        ],
        impacts=[I("tag:defence", +1, 0.8, "Order inflows drive defence stocks")],
        up_label="more defence spend", down_label="",
        india_context=True, event_like=True,
    ),
    Driver(
        "infra_capex", "Government infrastructure / capex push", "policy",
        patterns=[
            (r"\b(capex|capital expenditure|infrastructure (spending|push|projects?)|railway (budget|projects?)|highway projects?)\b.{0,60}\b(boost\w*|rais\w*|increas\w*|approv\w*|record|lakh crore)", +1),
            (r"\b(cabinet|government)\b.{0,40}\bapprov\w*\b.{0,60}\b(railway|highway|metro|port|airport|infrastructure)\b", +1),
        ],
        impacts=[
            I("tag:infra", +1, 0.7, "Order pipeline for contractors"),
            I("tag:capex", +1, 0.5, "Capital-goods demand"),
            I("tag:cement", +1, 0.4, "Construction demand"),
            I("tag:steel", +1, 0.3, "Steel demand"),
            I("tag:railways", +1, 0.5, "Railway orders"),
        ],
        up_label="capex push", down_label="capex cut",
        india_context=True, event_like=True,
    ),
    Driver(
        "fuel_policy", "Fuel price / windfall tax policy", "policy",
        patterns=[
            (r"\bwindfall tax\b.{0,40}\b(scrap\w*|cut\w*|remov\w*|withdraw\w*)", -1),
            (r"\bwindfall tax\b", +1),
            (r"\bexcise duty\b.{0,40}\b(petrol|diesel)\b.{0,40}\b(hike\w*|rais\w*)", +1),
            (r"\b(petrol|diesel)\b.{0,40}\bprice\w* (cut|reduced|slashed)\b", +1),
        ],
        impacts=[
            I("tag:upstream_oil", -1, 0.6, "Windfall tax caps upstream realisations"),
            I("tag:omc", -1, 0.5, "Government burden-sharing on OMCs"),
        ],
        up_label="fuel-tax burden up", down_label="relief",
        india_context=True, event_like=True,
    ),
    Driver(
        "sugar_ethanol", "Sugar / ethanol policy", "policy",
        patterns=[
            (r"\b(sugar)\b.{0,40}\bexport\w*\b.{0,30}\b(allow\w*|permit\w*|quota)", +1),
            (r"\b(sugar)\b.{0,40}\bexport\w*\b.{0,30}\b(ban\w*|curb\w*|restrict\w*)", -1),
            (r"\bethanol\b.{0,40}\b(price hike|blending|procurement price|e20|e27)\b", +1),
        ],
        impacts=[I("tag:sugar", +1, 0.8, "Sugar mills' realisations")],
        up_label="supportive", down_label="restrictive",
        india_context=True, event_like=True,
    ),
    Driver(
        "telecom_tariff", "Telecom tariffs / AGR", "policy",
        patterns=[
            (r"\b(telecom|mobile|jio|airtel|vodafone idea)\b.{0,40}\btariff\w*\b.{0,30}\b(hike\w*|rais\w*|increas\w*)", +1),
            (r"\bagr\b.{0,40}\b(relief|waiver)\b", +1),
        ],
        impacts=[I("tag:telecom", +1, 0.8, "ARPU and margins")],
        up_label="tariff hike / relief", down_label="",
        india_context=True, event_like=True,
    ),
    Driver(
        "renewable_policy", "Renewable energy policy", "policy",
        patterns=[
            (r"\b(solar|wind|renewable|green hydrogen)\b.{0,60}\b(pli|subsidy|tender|scheme|target|auction|incentive|almm|safeguard duty)\b", +1),
        ],
        impacts=[I("tag:renewable", +1, 0.7, "Order and capacity pipeline")],
        up_label="supportive", down_label="",
        india_context=True, event_like=True,
    ),
    Driver(
        "ev_policy", "EV policy", "policy",
        patterns=[
            (r"\b(ev|electric vehicle\w*)\b.{0,60}\b(subsidy|fame|pm e-drive|pli|incentive|policy)\b", +1),
        ],
        impacts=[I("tag:ev", +1, 0.6, "EV demand and margins"), I("tag:battery", +1, 0.4, "Battery demand")],
        up_label="supportive", down_label="",
        india_context=True, event_like=True,
    ),
    Driver(
        "pharma_usfda", "USFDA actions on Indian pharma", "regulation",
        patterns=[
            (r"\b(usfda|us fda|fda)\b.{0,60}\b(warning letter|import alert|form 483|observations|oai)\b", -1),
            (r"\b(usfda|us fda|fda)\b.{0,60}\b(approv\w*|clean report|eir|vai)\b", +1),
        ],
        impacts=[I("tag:pharma_us", +1, 0.3, "Read-across for US-focused generics")],
        up_label="approvals", down_label="regulatory action",
        india_context=True, event_like=True,
    ),
    Driver(
        "india_politics", "Indian political / election risk", "politics",
        patterns=[
            (r"\b(lok sabha|assembly) (election|poll)\w*\b.{0,60}\b(result\w*|exit poll\w*|win\w*|lose\w*|hung)\b", 0),
            (r"\b(coalition crisis|government collapse|no-confidence motion)\b", +1),
        ],
        impacts=[
            I("tag:psu", -1, 0.4, "PSU stocks trade on reform/policy continuity"),
            I("index:NIFTY50", -1, 0.3, "Policy-continuity risk"),
            I("index:INDIAVIX", +1, 0.5, "Volatility"),
        ],
        up_label="political risk up", down_label="stability",
        india_context=True, event_like=True,
    ),
    Driver(
        "terror_india", "Terror / security incident in India", "security",
        patterns=[
            (r"\b(terror attack|blast|bomb\w*|explosion|militant attack)\b.{0,60}\b(india|delhi|mumbai|kashmir|jammu|pahalgam|bengaluru|hyderabad)\b", +1),
            (r"\b(india|delhi|mumbai|kashmir)\b.{0,40}\b(terror attack|blast|militant attack)\b", +1),
        ],
        impacts=[
            I("index:NIFTY50", -1, 0.3, "Risk premium"),
            I("tag:hotel", -1, 0.4, "Tourism"),
            I("tag:airline", -1, 0.2, "Travel demand"),
            I("tag:defence", +1, 0.4, "Retaliation / security spending expectations"),
        ],
        chains=[("india_pakistan", +1, 0.3)],
        up_label="incident", down_label="",
        event_like=True,
    ),
]

DRIVER_BY_ID: dict[str, Driver] = {d.id: d for d in DRIVERS}


# ── Company-specific news (applied to any company detected in the text) ──
COMPANY_POSITIVE = re.compile(
    r"\b(bags?|wins?|won|secures?|bagged|clinch\w*) .{0,30}\b(order|contract|deal)\b|"
    r"\b(profit|net income|revenue|earnings|ebitda)\b.{0,30}\b(jump\w*|surg\w*|soar\w*|rise[sn]?|beat\w*|up \d+|grows?|doubl\w*)|"
    r"\b(beats? (estimates|expectations))\b|\b(upgrade[sd]?|buy rating|outperform)\b|\b(buyback|bonus issue|special dividend)\b|"
    r"\b(approv\w*|clearance)\b.{0,20}\b(usfda|fda|cdsco)\b|\b(usfda|fda)\b.{0,20}\bapprov\w*|"
    r"\b(record (sales|production|deliveries))\b|\b(sales|volumes?|deliveries|orders?|bookings)\b.{0,20}\b(jump\w*|surg\w*|soar\w*|grow\w*|rise[sn]?|up \d+)|"
    r"\b(shares?|stock)\b.{0,20}\b(jump\w*|surg\w*|soar\w*|rall\w*|zoom\w*|hits? 52-week high)|\b(stake (buy|hike)|acquires?|acquisition of)\b|\b(order inflow|order book)\b.{0,20}\b(rise|record|strong)",
    re.I,
)
COMPANY_NEGATIVE = re.compile(
    r"\b(profit|net income|revenue|earnings|ebitda)\b.{0,30}\b(fall\w*|fell|drop\w*|declin\w*|slump\w*|plung\w*|miss\w*|down \d+|halv\w*)|"
    r"\b(miss(es)? (estimates|expectations))\b|\b(shares?|stock)\b.{0,20}\b(tank\w*|plung\w*|crash\w*|slump\w*|tumbl\w*|hits? 52-week low)|"
    r"\b(sales|volumes?|deliveries)\b.{0,20}\b(fall\w*|fell|drop\w*|declin\w*|slump\w*)|\b(downgrade[sd]?|sell rating|underperform)\b|"
    r"\b(raid\w*|probe|investigation|fraud|scam|penalt\w*|fine[sd]?|show-?cause|ban(ned)?|indict\w*|bribery|default\w*)\b|"
    r"\b(warning letter|import alert|form 483)\b|\b(fire|explosion|blast|strike|lockout|shutdown|recall\w*)\b.{0,20}\b(plant|factory|unit|refinery)\b|"
    r"\b(ceo|cfo|md|chairman)\b.{0,20}\b(resign\w*|quits?|steps down|exit)\b|\b(stake sale|block deal|promoter (sells?|pledge))\b|"
    r"\b(loses?|lost) .{0,20}\b(contract|order|licen[cs]e)\b|\b(short seller|hindenburg)\b",
    re.I,
)
