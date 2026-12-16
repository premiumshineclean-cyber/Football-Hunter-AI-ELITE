"""R0.8: the app's backtest gets bettable pre-closing prices (and Pinnacle closing prices for CLV) from
the football-data.co.uk season files, read through the shared cache."""
import httpx

from football_hunter.analytics.history_prices import price_indexes
from football_hunter.data import football_data_uk as FD
from football_hunter.data.teams import canonical_key

CSV = ("Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,AvgH,AvgD,AvgA,B365H,B365D,B365A,PSCH,PSCD,PSCA,"
       "Avg>2.5,Avg<2.5,PC>2.5,PC<2.5\n"
       "E0,16/08/2024,20:00,Man United,Fulham,1,0,1.60,4.20,5.50,1.62,4.0,5.25,1.55,4.40,6.10,1.8,2.0,1.85,2.05\n"
       "E0,17/08/2024,15:00,Ipswich,Liverpool,0,2,,,,6.0,4.5,1.5,6.5,4.6,1.52,,,,\n")


def provider(status=200):
    def handler(request):
        if "/2425/E0.csv" in request.url.path and status == 200:
            return httpx.Response(200, text=CSV)
        return httpx.Response(404)
    return FD.FootballDataUK("E0", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retries=1)


async def test_bet_prices_are_pre_closing_and_closing_prices_are_pinnacle():
    bet, close, errors = await price_indexes(provider(), ["2425"])
    k1 = (canonical_key("Man United"), canonical_key("Fulham"), FD.parse_kickoff("16/08/2024", "20:00").date())
    assert bet[k1][("1X2", "draw")] == 4.20                  # market average, not a closing price
    assert bet[k1][("OU2.5", "under")] == 2.0
    assert close[k1][("1X2", "draw")] == 4.40 and close[k1][("OU2.5", "over")] == 1.85
    k2 = (canonical_key("Ipswich"), canonical_key("Liverpool"), FD.parse_kickoff("17/08/2024", "15:00").date())
    assert bet[k2][("1X2", "away")] == 1.5                   # no average: Bet365 fallback
    assert errors == []


async def test_missing_files_are_reported_not_fatal():
    bet, close, errors = await price_indexes(provider(status=404), ["2425"])
    assert bet == {} and close == {} and len(errors) == 1 and "E0 2425" in errors[0]
