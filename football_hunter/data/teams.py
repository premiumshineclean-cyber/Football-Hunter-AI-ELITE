"""Cross-source team identity.

Every provider spells clubs differently ("Manchester United FC", "Man United",
"Manchester Utd"). Without a shared identity, odds are not matched to fixtures and a
team's history is split across several names, which silently weakens every model.

Two layers are used:

* ``canonical_key`` — deterministic identity for a single name: accent folding,
  removal of legal/generic tokens (FC, AFC, SC, ...) and a curated alias table. It
  never guesses: an unknown name keeps its own normalized key.
* ``team_similarity`` — a fuzzy score used ONLY when both teams and the kickoff time
  of a fixture are compared together (``match_pair``). A single fuzzy name is never
  enough to merge two clubs (e.g. "Manchester City" vs "Manchester United").
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

# Legal forms, sponsor-free prefixes and generic words that do not identify a club.
GENERIC_TOKENS = frozenset({
    "fc", "cf", "afc", "sc", "ac", "as", "ssc", "ss", "us", "sv", "vfl", "vfb", "tsg", "fsv",
    "bsc", "cd", "ud", "rcd", "rc", "ca", "sl", "ogc", "hsc", "kv", "bc", "cfc", "acf", "calcio",
    "club", "de", "del", "la", "le", "fk", "sk", "nk", "if", "bk", "ff", "cp",
})
# Tokens that mark a different squad of the same club; never merged with the first team.
SQUAD_MARKERS = frozenset({
    "b", "ii", "u17", "u18", "u19", "u20", "u21", "u23", "women", "w", "ladies", "reserves", "youth",
    "academy", "fem", "feminino", "femenino", "feminine", "frauen",
})

# canonical key -> known spellings from football-data.org, football-data.co.uk,
# The Odds API, ClubElo, PinnFeed and common media usage.
ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    # England
    "arsenal": ("Arsenal FC", "Arsenal"),
    "aston villa": ("Aston Villa FC", "Aston Villa", "Villa"),
    "bournemouth": ("AFC Bournemouth", "Bournemouth"),
    "brentford": ("Brentford FC",),
    "brighton": ("Brighton & Hove Albion FC", "Brighton and Hove Albion", "Brighton Hove Albion", "Brighton"),
    "burnley": ("Burnley FC",),
    "chelsea": ("Chelsea FC",),
    "crystal palace": ("Crystal Palace FC",),
    "everton": ("Everton FC",),
    "fulham": ("Fulham FC",),
    "leeds": ("Leeds United FC", "Leeds United", "Leeds Utd", "Leeds"),
    "liverpool": ("Liverpool FC",),
    "man city": ("Manchester City FC", "Manchester City", "Man City", "Man. City", "Manchester C"),
    "man united": ("Manchester United FC", "Manchester United", "Man United", "Man Utd", "Manchester Utd",
                   "Man. United", "Manchester U"),
    "newcastle": ("Newcastle United FC", "Newcastle United", "Newcastle Utd", "Newcastle"),
    "nottingham forest": ("Nottingham Forest FC", "Nottingham Forest", "Nott'm Forest", "Nottm Forest",
                          "Nottingham", "Forest"),
    "sunderland": ("Sunderland AFC", "Sunderland"),
    "tottenham": ("Tottenham Hotspur FC", "Tottenham Hotspur", "Tottenham", "Spurs"),
    "west ham": ("West Ham United FC", "West Ham United", "West Ham", "West Ham Utd"),
    "wolves": ("Wolverhampton Wanderers FC", "Wolverhampton Wanderers", "Wolverhampton", "Wolves"),
    "leicester": ("Leicester City FC", "Leicester City", "Leicester"),
    "ipswich": ("Ipswich Town FC", "Ipswich Town", "Ipswich"),
    "southampton": ("Southampton FC",),
    "sheffield united": ("Sheffield United FC", "Sheffield United", "Sheffield Utd", "Sheff Utd"),
    "sheffield wednesday": ("Sheffield Wednesday FC", "Sheffield Wednesday", "Sheffield Weds", "Sheff Wed"),
    "west brom": ("West Bromwich Albion FC", "West Bromwich Albion", "West Brom", "WBA"),
    "norwich": ("Norwich City FC", "Norwich City", "Norwich"),
    "luton": ("Luton Town FC", "Luton Town", "Luton"),
    "middlesbrough": ("Middlesbrough FC", "Middlesbrough", "Boro"),
    "coventry": ("Coventry City FC", "Coventry City", "Coventry"),
    "hull": ("Hull City AFC", "Hull City", "Hull"),
    "stoke": ("Stoke City FC", "Stoke City", "Stoke"),
    "swansea": ("Swansea City AFC", "Swansea City", "Swansea"),
    "cardiff": ("Cardiff City FC", "Cardiff City", "Cardiff"),
    "bristol city": ("Bristol City FC", "Bristol City", "Bristol C"),
    "qpr": ("Queens Park Rangers FC", "Queens Park Rangers", "QPR"),
    "preston": ("Preston North End FC", "Preston North End", "Preston"),
    "blackburn": ("Blackburn Rovers FC", "Blackburn Rovers", "Blackburn"),
    "derby": ("Derby County FC", "Derby County", "Derby"),
    "plymouth": ("Plymouth Argyle FC", "Plymouth Argyle", "Plymouth"),
    "oxford": ("Oxford United FC", "Oxford United", "Oxford", "Oxford Utd"),
    "charlton": ("Charlton Athletic FC", "Charlton Athletic", "Charlton"),
    "wrexham": ("Wrexham AFC", "Wrexham"),
    "birmingham": ("Birmingham City FC", "Birmingham City", "Birmingham"),
    "portsmouth": ("Portsmouth FC",),
    "millwall": ("Millwall FC",),
    "watford": ("Watford FC",),
    # Spain
    "real madrid": ("Real Madrid CF", "Real Madrid"),
    "barcelona": ("FC Barcelona", "Barcelona", "Barca", "Barça"),
    "atletico madrid": ("Club Atlético de Madrid", "Atletico Madrid", "Atlético Madrid", "Ath Madrid",
                        "Atl. Madrid", "Atletico", "Atlético de Madrid", "Atl Madrid"),
    "athletic bilbao": ("Athletic Club", "Athletic Bilbao", "Ath Bilbao", "Athletic", "Bilbao"),
    "real sociedad": ("Real Sociedad de Fútbol", "Real Sociedad", "Sociedad"),
    "real betis": ("Real Betis Balompié", "Real Betis", "Betis"),
    "villarreal": ("Villarreal CF", "Villarreal"),
    "sevilla": ("Sevilla FC", "Sevilla", "Seville"),
    "valencia": ("Valencia CF", "Valencia"),
    "celta vigo": ("RC Celta de Vigo", "Celta Vigo", "Celta", "Celta de Vigo"),
    "espanyol": ("RCD Espanyol de Barcelona", "Espanyol", "Espanol", "RCD Espanyol"),
    "getafe": ("Getafe CF", "Getafe"),
    "girona": ("Girona FC", "Girona"),
    "osasuna": ("CA Osasuna", "Osasuna"),
    "mallorca": ("RCD Mallorca", "Mallorca"),
    "rayo vallecano": ("Rayo Vallecano de Madrid", "Rayo Vallecano", "Vallecano", "Rayo"),
    "alaves": ("Deportivo Alavés", "Alaves", "Alavés", "Deportivo Alaves"),
    "las palmas": ("UD Las Palmas", "Las Palmas"),
    "leganes": ("CD Leganés", "Leganes", "Leganés"),
    "valladolid": ("Real Valladolid CF", "Real Valladolid", "Valladolid"),
    "elche": ("Elche CF", "Elche"),
    "levante": ("Levante UD", "Levante"),
    "real oviedo": ("Real Oviedo", "Oviedo"),
    "cadiz": ("Cádiz CF", "Cadiz", "Cádiz"),
    "granada": ("Granada CF", "Granada"),
    "almeria": ("UD Almería", "Almeria", "Almería"),
    # Germany
    "bayern munich": ("FC Bayern München", "Bayern Munich", "Bayern München", "Bayern Muenchen", "Bayern"),
    "dortmund": ("Borussia Dortmund", "Dortmund", "BVB"),
    "leverkusen": ("Bayer 04 Leverkusen", "Bayer Leverkusen", "Leverkusen"),
    "rb leipzig": ("RB Leipzig", "Leipzig", "RasenBallsport Leipzig"),
    "eintracht frankfurt": ("Eintracht Frankfurt", "Ein Frankfurt", "Frankfurt"),
    "stuttgart": ("VfB Stuttgart", "Stuttgart"),
    "freiburg": ("SC Freiburg", "Freiburg"),
    "wolfsburg": ("VfL Wolfsburg", "Wolfsburg"),
    "gladbach": ("Borussia Mönchengladbach", "Borussia Monchengladbach", "M'gladbach", "Mgladbach",
                 "Gladbach", "Monchengladbach", "Mönchengladbach"),
    "union berlin": ("1. FC Union Berlin", "Union Berlin"),
    "werder bremen": ("SV Werder Bremen", "Werder Bremen", "Werder", "Bremen"),
    "hoffenheim": ("TSG 1899 Hoffenheim", "TSG Hoffenheim", "Hoffenheim"),
    "mainz": ("1. FSV Mainz 05", "Mainz 05", "FSV Mainz", "Mainz"),
    "augsburg": ("FC Augsburg", "Augsburg"),
    "heidenheim": ("1. FC Heidenheim 1846", "Heidenheim"),
    "st pauli": ("FC St. Pauli 1910", "FC St. Pauli", "St Pauli", "St. Pauli"),
    "koln": ("1. FC Köln", "FC Koln", "Koln", "Köln", "Cologne", "FC Cologne"),
    "hamburg": ("Hamburger SV", "Hamburg", "HSV"),
    "bochum": ("VfL Bochum 1848", "Bochum"),
    "holstein kiel": ("Holstein Kiel", "Kiel"),
    "darmstadt": ("SV Darmstadt 98", "Darmstadt"),
    "hertha": ("Hertha BSC", "Hertha", "Hertha Berlin"),
    "schalke": ("FC Schalke 04", "Schalke 04", "Schalke"),
    # Italy
    "inter": ("FC Internazionale Milano", "Inter", "Inter Milan", "Internazionale", "Inter Milano"),
    "ac milan": ("AC Milan", "Milan"),
    "juventus": ("Juventus FC", "Juventus", "Juve"),
    "napoli": ("SSC Napoli", "Napoli"),
    "roma": ("AS Roma", "Roma"),
    "lazio": ("SS Lazio", "Lazio"),
    "atalanta": ("Atalanta BC", "Atalanta"),
    "fiorentina": ("ACF Fiorentina", "Fiorentina"),
    "bologna": ("Bologna FC 1909", "Bologna"),
    "torino": ("Torino FC", "Torino"),
    "udinese": ("Udinese Calcio", "Udinese"),
    "genoa": ("Genoa CFC", "Genoa"),
    "cagliari": ("Cagliari Calcio", "Cagliari"),
    "lecce": ("US Lecce", "Lecce"),
    "verona": ("Hellas Verona FC", "Hellas Verona", "Verona"),
    "parma": ("Parma Calcio 1913", "Parma"),
    "como": ("Como 1907", "Como"),
    "sassuolo": ("US Sassuolo Calcio", "Sassuolo"),
    "cremonese": ("US Cremonese", "Cremonese"),
    "pisa": ("AC Pisa 1909", "Pisa"),
    "empoli": ("Empoli FC", "Empoli"),
    "monza": ("AC Monza", "Monza"),
    "venezia": ("Venezia FC", "Venezia"),
    "sampdoria": ("UC Sampdoria", "Sampdoria"),
    # France
    "psg": ("Paris Saint-Germain FC", "Paris Saint-Germain", "Paris Saint Germain", "Paris SG", "PSG"),
    "paris fc": ("Paris FC",),
    "marseille": ("Olympique de Marseille", "Olympique Marseille", "Marseille"),
    "lyon": ("Olympique Lyonnais", "Olympique Lyon", "Lyon"),
    "monaco": ("AS Monaco FC", "AS Monaco", "Monaco"),
    "lille": ("Lille OSC", "LOSC Lille", "Lille"),
    "nice": ("OGC Nice", "Nice"),
    "lens": ("Racing Club de Lens", "RC Lens", "Lens"),
    "rennes": ("Stade Rennais FC 1901", "Stade Rennais", "Rennes"),
    "brest": ("Stade Brestois 29", "Stade Brestois", "Brest"),
    "nantes": ("FC Nantes", "Nantes"),
    "toulouse": ("Toulouse FC", "Toulouse"),
    "strasbourg": ("RC Strasbourg Alsace", "Strasbourg"),
    "auxerre": ("AJ Auxerre", "Auxerre"),
    "angers": ("Angers SCO", "Angers"),
    "le havre": ("Le Havre AC", "Le Havre", "Havre"),
    "lorient": ("FC Lorient", "Lorient"),
    "metz": ("FC Metz", "Metz"),
    "reims": ("Stade de Reims", "Reims"),
    "montpellier": ("Montpellier HSC", "Montpellier"),
    "saint etienne": ("AS Saint-Étienne", "Saint-Etienne", "Saint Etienne", "St Etienne", "St. Etienne"),
    # Netherlands
    "ajax": ("AFC Ajax", "Ajax", "Ajax Amsterdam"),
    "psv": ("PSV", "PSV Eindhoven", "Eindhoven"),
    "feyenoord": ("Feyenoord Rotterdam", "Feyenoord"),
    "az alkmaar": ("AZ", "AZ Alkmaar", "Alkmaar"),
    "twente": ("FC Twente '65", "FC Twente", "Twente"),
    "utrecht": ("FC Utrecht", "Utrecht"),
    "groningen": ("FC Groningen", "Groningen"),
    "heerenveen": ("SC Heerenveen", "Heerenveen"),
    "nec nijmegen": ("NEC", "NEC Nijmegen", "Nijmegen"),
    "sparta rotterdam": ("Sparta Rotterdam", "Sparta R'dam"),
    "go ahead eagles": ("Go Ahead Eagles", "Go Ahead"),
    "fortuna sittard": ("Fortuna Sittard", "For Sittard", "Sittard"),
    "pec zwolle": ("PEC Zwolle", "Zwolle"),
    "heracles": ("Heracles Almelo", "Heracles"),
    "nac breda": ("NAC Breda", "NAC"),
    # Portugal
    "benfica": ("Sport Lisboa e Benfica", "SL Benfica", "Benfica"),
    "porto": ("FC Porto", "Porto"),
    "sporting cp": ("Sporting Clube de Portugal", "Sporting CP", "Sporting Lisbon", "Sp Lisbon", "Sporting"),
    "braga": ("Sporting Clube de Braga", "SC Braga", "Sp Braga", "Braga"),
    "guimaraes": ("Vitória SC", "Vitoria SC", "Vitoria Guimaraes", "Guimaraes"),
    # Scotland, Belgium, Turkey and other European regulars
    "celtic": ("Celtic FC", "Celtic"),
    "rangers": ("Rangers FC", "Rangers", "Glasgow Rangers"),
    "club brugge": ("Club Brugge KV", "Club Brugge", "Brugge", "Club Bruges"),
    "anderlecht": ("RSC Anderlecht", "Anderlecht"),
    "union sg": ("Royale Union Saint-Gilloise", "Union Saint-Gilloise", "St. Gilloise", "St Gilloise", "Union SG"),
    "galatasaray": ("Galatasaray SK", "Galatasaray"),
    "fenerbahce": ("Fenerbahçe SK", "Fenerbahce", "Fenerbahçe"),
    "besiktas": ("Beşiktaş JK", "Besiktas", "Beşiktaş"),
    "salzburg": ("FC Red Bull Salzburg", "Red Bull Salzburg", "RB Salzburg", "Salzburg"),
    "red star": ("FK Crvena Zvezda", "Crvena Zvezda", "Red Star Belgrade", "Red Star"),
    "copenhagen": ("FC København", "FC Copenhagen", "Kobenhavn", "København", "Copenhagen"),
    "bodo glimt": ("FK Bodø/Glimt", "Bodø/Glimt", "Bodo/Glimt", "Bodo Glimt"),
    "olympiacos": ("Olympiacos FC", "Olympiakos", "Olympiacos Piraeus", "Olympiacos"),
    "shakhtar": ("FC Shakhtar Donetsk", "Shakhtar Donetsk", "Shakhtar"),
    "dinamo zagreb": ("GNK Dinamo Zagreb", "Dinamo Zagreb", "Dinamo Zagreb"),
    "slavia praha": ("SK Slavia Praha", "Slavia Prague", "Slavia Praha"),
    "sparta praha": ("AC Sparta Praha", "Sparta Prague", "Sparta Praha"),
    "young boys": ("BSC Young Boys", "Young Boys"),
}

_ABBREVIATIONS = {"utd": "united", "nottm": "nottingham", "mgladbach": "monchengladbach"}
# Tokens too common to identify a club on their own in fuzzy comparisons.
_WEAK_TOKENS = frozenset({
    "united", "city", "real", "athletic", "atletico", "sporting", "town", "rovers", "wanderers", "county",
    "albion", "saint", "st", "inter", "olympique", "racing", "dynamo", "dinamo", "deportivo", "borussia",
    "eintracht", "union", "stade", "royal", "royale", "young", "north", "end", "park", "rangers",
})


def _fold(text: str) -> str:
    value = unicodedata.normalize("NFKD", text).casefold()
    return "".join(ch for ch in value if not unicodedata.combining(ch))


@lru_cache(maxsize=8192)
def normalize_name(name: str) -> str:
    """Deterministic, accent-free name normalization without alias resolution."""
    if not isinstance(name, str):
        return ""
    value = _fold(name).replace("&", " and ").replace("ø", "o").replace("ß", "ss")
    value = re.sub(r"[’'`´]", "", value)
    value = re.sub(r"[^\w\s]", " ", value)
    tokens = []
    for token in value.split():
        token = _ABBREVIATIONS.get(token, token)
        if token in GENERIC_TOKENS or token.isdigit():
            continue
        tokens.append(token)
    if not tokens:
        # A name made only of generic tokens ("AC", "Club") keeps its folded text.
        return " ".join(re.sub(r"[^\w\s]", " ", _fold(name)).split())
    return " ".join(tokens)


def _build_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for canonical, variants in ALIAS_GROUPS.items():
        for variant in (canonical, *variants):
            key = normalize_name(variant)
            if key:
                aliases.setdefault(key, canonical)
    return aliases


ALIASES = _build_aliases()


@lru_cache(maxsize=8192)
def canonical_key(name: str) -> str:
    """Stable identity for a team name. Unknown names keep their normalized form."""
    normalized = normalize_name(name)
    return ALIASES.get(normalized, normalized)


def same_team(a: str, b: str) -> bool:
    key_a, key_b = canonical_key(a), canonical_key(b)
    return bool(key_a) and key_a == key_b


@lru_cache(maxsize=16384)
def team_similarity(a: str, b: str) -> float:
    """0..1 similarity. Exact canonical identity is 1.0; otherwise a conservative fuzzy score."""
    key_a, key_b = canonical_key(a), canonical_key(b)
    if not key_a or not key_b:
        return 0.0
    if key_a == key_b:
        return 1.0
    tokens_a, tokens_b = set(key_a.split()), set(key_b.split())
    if (tokens_a ^ tokens_b) & SQUAD_MARKERS:
        return 0.3
    strong_a, strong_b = tokens_a - _WEAK_TOKENS, tokens_b - _WEAK_TOKENS
    # Different distinctive words ("city" vs "united" are weak, "manchester" is shared) -> low score.
    if strong_a and strong_b and not (strong_a & strong_b):
        return 0.25 * SequenceMatcher(None, key_a, key_b).ratio()
    if tokens_a <= tokens_b or tokens_b <= tokens_a:
        smaller = tokens_a if len(tokens_a) <= len(tokens_b) else tokens_b
        if smaller - _WEAK_TOKENS and not ((tokens_a ^ tokens_b) - _WEAK_TOKENS - smaller):
            return 0.88
        if smaller - _WEAK_TOKENS:
            return 0.8
    jaccard = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
    sequence = SequenceMatcher(None, key_a, key_b).ratio()
    return round(max(jaccard, 0.85 * sequence), 4)


def pair_score(home_a: str, away_a: str, home_b: str, away_b: str) -> float:
    """Score for the same fixture across sources; both teams must look alike."""
    return min(team_similarity(home_a, home_b), team_similarity(away_a, away_b))


def _unpack(item):
    if isinstance(item, tuple):
        return item
    return item.home, item.away, item.kickoff, item


def match_all(home: str, away: str, kickoff, candidates, tolerance_hours: float = 12.0,
              threshold: float = 0.78) -> list:
    """All candidate records for the same fixture (duplicates from several sources included).

    ``candidates`` items need ``home``, ``away`` and ``kickoff`` attributes or a
    ``(home, away, kickoff, payload)`` tuple. When the best score is shared by two
    *different* team pairs the result is ambiguous and an empty list is returned rather
    than guessing.
    """
    scored = []
    for item in candidates:
        c_home, c_away, c_kickoff, payload = _unpack(item)
        if kickoff is not None and c_kickoff is not None:
            ko_a = kickoff if kickoff.tzinfo else kickoff.replace(tzinfo=c_kickoff.tzinfo)
            ko_b = c_kickoff if c_kickoff.tzinfo else c_kickoff.replace(tzinfo=ko_a.tzinfo)
            if abs((ko_a - ko_b).total_seconds()) > tolerance_hours * 3600:
                continue
        score = pair_score(home, away, c_home, c_away)
        if score >= threshold:
            scored.append((score, (canonical_key(c_home), canonical_key(c_away)), payload))
    if not scored:
        return []
    scored.sort(key=lambda row: row[0], reverse=True)
    best_score, best_pair, _ = scored[0]
    if any(pair != best_pair and score >= best_score - 0.02 for score, pair, _ in scored[1:]):
        return []
    return [payload for score, pair, payload in scored if pair == best_pair]


def match_pair(home: str, away: str, kickoff, candidates, tolerance_hours: float = 12.0,
               threshold: float = 0.78):
    """The best unambiguous candidate for (home, away, kickoff), or None."""
    found = match_all(home, away, kickoff, candidates, tolerance_hours, threshold)
    return found[0] if found else None
