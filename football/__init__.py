"""mo_football: the research toolkit next to the Football Hunter app.

Two sub-packages:
    football.sources   public data loaders (football-data.co.uk) and a shared disk cache
    football.tools     odds maths, Dixon-Coles model, value scanner, bet tracker, news monitor,
                       pre-bet checklist

Both re-use the app's single implementations in ``football_hunter.core`` (de-margining, goal model
maths, value and Kelly sizing, CLV) and ``football_hunter.data.football_data_uk`` (season code,
kick-off parser), so research numbers and app numbers can never disagree.
"""
