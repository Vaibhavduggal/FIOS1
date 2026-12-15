

def _trade_reading(title):
    from datetime import datetime, timezone

    from app.signals.engine import detect_drivers
    from app.signals.sources import Item
    it = Item(source="news", title=title, url="", published=datetime.now(timezone.utc), india=True)
    return [h.direction for h in detect_drivers(it) if h.driver == "us_trade_india"]


def test_signed_us_india_deal_reads_as_relief():
    for t in ("India, US sign interim trade deal in Miami on G20 sidelines",
              "Trump signs trade deal with India, targets $500 bln trade by 2030",
              "India-US Interim Trade Deal Sealed, Joint Statement Released",
              "US, India ink trade agreement, lower tariffs to 18%: Trump"):
        assert _trade_reading(t) == [-1], t


def test_deal_talk_and_other_countries_keep_the_tariff_reading():
    # talks, hopes, negations and India's deals with others: as before (shorting exporters on these paid in 2025)
    for t in ("India likely among 'first' to sign trade deal as Trump pushes tariff realignment",
              "Donald Trump says US-India trade deal not finalised yet, hints at 20-25% tariff",
              "Signing of US trade deal put on hold until Washington decides new tariff structure: India",
              "Britain and India clinch landmark trade deal in shadow of Trump's tariffs",
              "Trump threatens fresh tariffs on India over Russian oil"):
        assert _trade_reading(t) == [1], t
