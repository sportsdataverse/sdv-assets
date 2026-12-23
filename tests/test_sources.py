import collections
import csv
import json
from urllib.parse import quote

import pytest
import requests

from sdv_assets import sources


def _response(status, body=None):
    r = requests.models.Response()
    r.status_code = status
    r._content = json.dumps(body or {}).encode()
    return r


class FakeSession:
    """Answers each URL from a prefix -> (status, body) table."""

    def __init__(self, table):
        self.table = table

    def get(self, url, **_):
        for prefix, (status, body) in self.table.items():
            if url.startswith(prefix):
                return _response(status, body)
        raise AssertionError(f"unexpected URL {url}")


def _teams(*teams):
    return {"sports": [{"leagues": [{"teams": [{"team": t} for t in teams]}]}]}


def _logo(href, *rel):
    return {"href": href, "rel": ["full", *rel]}


def test_a_competition_without_a_team_list_is_skipped_but_a_block_fails_the_source():
    site = f"{sources.ESPN_SITE}/soccer"
    ok = FakeSession(
        {
            f"{site}/none/": (404, {}),
            f"{site}/eng.1/": (200, _teams({"id": 1, "logos": []})),
        }
    )
    assert sources._espn_site_teams(ok, "soccer", "none") == []
    assert len(sources._espn_site_teams(ok, "soccer", "eng.1")) == 1
    blocked = FakeSession({f"{site}/eng.1/": (403, {})})
    with pytest.raises(requests.HTTPError):
        sources._espn_site_teams(blocked, "soccer", "eng.1")


def test_espn_seasons_uses_league_files_and_gives_a_reused_file_to_its_last_team(monkeypatch):
    monkeypatch.setattr(sources, "ESPN_SEASONS", [("ufl", "football", "ufl", [2024, 2025, 2026])])
    monkeypatch.setattr(sources, "ESPN_SEASON_EXTRA", [("ufl", 2026, 9)])
    core = f"{sources.ESPN_CORE}/football/leagues/ufl/seasons"

    def team(tid, name, abbr):
        guid = f"https://a.espncdn.com/guid/{tid}/logos/default.png"
        return (200, {"id": tid, "displayName": name, "abbreviation": abbr, "logos": [{"href": guid}]})

    session = FakeSession({
        f"{core}/2024/teams?": (200, {"items": [{"$ref": "https://core/rough"}, {"$ref": "https://core/dc"}]}),
        f"{core}/2025/teams?": (200, {"items": [{"$ref": "https://core/rough"}, {"$ref": "https://core/dc"}]}),
        f"{core}/2026/teams?": (200, {"items": [{"$ref": "https://core/gamb"}]}),
        f"{core}/2026/teams/9": team(9, "D.C. Defenders", "DC"),  # left out of 2026's list; respelled, not renamed
        "https://core/rough": team(1, "Houston Roughnecks", "HOU"),
        "https://core/gamb": team(1, "Houston Gamblers", "HOU"),  # same franchise id, rebranded
        "https://core/dc": team(9, "DC Defenders", "DC"),
    })
    rows = {(r["entity_name"], r["variant"], r["url"].split("teamlogos/")[1], r["valid_from"], r["valid_to"])
            for r in sources.espn_seasons(session)}
    assert rows == {
        # hou.png passed from the Roughnecks to the Gamblers (one franchise id, renamed), so today's file is only the Gamblers'
        ("Houston Gamblers", "default", "ufl/500/hou.png", 2026, 2026),
        ("Houston Gamblers", "dark", "ufl/500-dark/hou.png", 2026, 2026),
        ("D.C. Defenders", "default", "ufl/500/dc.png", 2024, 2026),
        ("D.C. Defenders", "dark", "ufl/500-dark/dc.png", 2024, 2026),
    }  # and no guid URL: one guid serves a team's current image for every season


def test_hockey_seasons_are_keyed_by_their_ending_year():
    assert sources._hockey_season("2024-25 Regular Season") == 2025
    assert sources._hockey_season("1999-00 Regular Season") == 2000  # no century slip
    assert sources._hockey_season("2024 Regular Season") == 2024  # PWHL's inaugural, single-year season
    assert sources._hockey_season("All-Star Game") is None
    # junior leagues' spellings (CCHL, OJHL)
    assert sources._hockey_season("CCHL 2026-27") == 2027
    assert sources._hockey_season("OJHL 2019/2020") == 2020
    assert sources._hockey_season("26-27 Regular Season") == 2027
    assert sources._hockey_season("OJHL 22-23") == 2023
    assert sources._hockey_season("CCHL Preseason 2026") is None
    assert sources._hockey_season("19 Tie Break") is None  # a WHL tiebreaker, not a season


def test_fox_logos_resolve_to_the_original_file():
    base = "https://b.fssta.com/uploads/application/usfl/team-logos/"
    assert sources._fox_original(base + "Stallions.vresize.200.200.medium.1.png") == base + "Stallions.png"
    assert sources._fox_original(base + "Stallions.png") == base + "Stallions.png"


def test_mlb_stats_api_calls_skip_the_proxy(monkeypatch):
    """The Stats API answers the decodo proxy with 403, which failed the whole monthly capture."""
    monkeypatch.setenv("SDV_ASSETS_API_PROXY", "http://user:pass@proxy:7000")
    seen = []

    class Recorder:
        def get(self, url, **kw):
            seen.append(kw.get("proxies"))
            return _response(200, {"teams": []})

    sources._get_json(Recorder(), "http://statsapi.mlb.com/api/v1/teams?sportId=1", use_proxy=False)
    sources._get_json(Recorder(), "https://site.web.api.espn.com/x")
    assert seen == [None, {"http": "http://user:pass@proxy:7000", "https": "http://user:pass@proxy:7000"}]
    monkeypatch.setattr(sources, "MILB_LEVELS", {11: "aaa"})
    with pytest.raises(RuntimeError):  # an empty Stats API answer fails the source instead of publishing nothing
        sources.milb(Recorder(), first_season=sources.dt.date.today().year)
    assert seen[-1] is None


def test_milb_skips_a_level_missing_from_a_season_but_keeps_the_rest(monkeypatch):
    monkeypatch.setattr(sources, "MILB_LEVELS", {11: "aaa", 15: "short_a"})
    year = sources.dt.date.today().year
    session = FakeSession({
        "http://statsapi.mlb.com/api/v1/teams?sportId=15": (404, {}),
        "http://statsapi.mlb.com/api/v1/teams?sportId=11": (200, {"teams": [{"id": 234, "name": "Durham Bulls"}]}),
    })
    rows = sources.milb(session, first_season=year)
    assert {(r["entity_id"], r["program"]) for r in rows} == {("234", "aaa")}
    assert len(rows) == len(sources.MILB_FOLDERS)


def test_hockeytech_spans_a_file_reused_across_seasons(monkeypatch):
    monkeypatch.setattr(sources, "HOCKEYTECH", [("ohl", "ohl", "k", "https://ht/feed", "junior")])
    base = "https://ht/feed?feed=modulekit&key=k&client_code=ohl&fmt=json"
    seasons = [{"season_id": "2", "season_name": "2024-25 Regular Season", "career": "1", "playoff": "0"},
               {"season_id": "1", "season_name": "2023-24 Regular Season", "career": "1", "playoff": "0"},
               {"season_id": "9", "season_name": "2024 Playoffs", "career": "1", "playoff": "1"}]
    reused = {"id": "7", "name": "Kitchener Rangers", "team_logo_url": "https://ht/logos/7.png"}
    session = FakeSession({
        f"{base}&view=seasons": (200, {"SiteKit": {"Seasons": seasons}}),
        f"{base}&view=teamsbyseason&season_id=1": (200, {"SiteKit": {"Teamsbyseason": [
            reused, {"id": "8", "name": "London Knights", "team_logo_url": "https://ht/logos/8_1.png"}]}}),
        f"{base}&view=teamsbyseason&season_id=2": (200, {"SiteKit": {"Teamsbyseason": [
            reused, {"id": "8", "name": "London Knights", "team_logo_url": "https://ht/logos/8_2.png"}]}}),
    })
    rows = {(r["url"], r["valid_from"], r["valid_to"]) for r in sources.hockeytech(session)}
    assert rows == {("https://ht/logos/7.png", 2024, 2025),  # one file, both seasons
                    ("https://ht/logos/8_1.png", 2024, 2024), ("https://ht/logos/8_2.png", 2025, 2025)}



def test_espn_cricket_reads_every_curated_team_once():
    rows = sources.espn_cricket(None)
    ids = [r["entity_id"] for r in rows if r["variant"] == "default"]
    assert len(ids) == len(set(ids)) >= 100  # one ESPN row per Cricinfo id
    by_id = {r["entity_id"]: r for r in rows if r["variant"] == "default"}
    assert by_id["6"]["url"].endswith("/cricket/500/6.png") and by_id["6"]["program"] == "mens"  # India
    assert by_id["1381353"]["entity_name"] == "Texas Super Kings"  # Major League Cricket
    assert any(r["program"] == "womens" for r in rows)
    cricinfo = {r["entity_name"]: r["url"] for r in rows if r["variant"] == "cricinfo"}
    assert cricinfo["Texas Super Kings"].startswith(sources.CRICINFO_IMG + "/lsci/db/PICTURES/CMS/")


def test_aaf_crops_are_marked_derived_and_keyed_by_pff_franchise_id():
    rows = sources.aaf_strip(None)
    strip, crops = rows[0], rows[1:]
    assert strip["level"] == "league" and strip["url"] == sources.AAF_STRIP
    assert len(crops) == 8 and {r["source"] for r in crops} == {"aaf-strip-crop"}
    assert {r["variant"] for r in crops} == {"crop_64px"}
    assert [r["entity_id"] for r in crops] == [str(i) for i in range(719, 727)]  # PFF ids, strip order
    assert crops[6]["entity_name"] == "San Antonio Commanders"
    assert all(sources.AAF_CROPS_COMMIT in r["url"] for r in crops)


def test_phf_rows_point_at_wayback_originals_with_season_ranges():
    rows = sources.phf_wayback(None)
    assert rows and all(r["url"].startswith("https://web.archive.org/web/") and "id_/" in r["url"] for r in rows)
    pride = [r for r in rows if r["entity_name"] == "Boston Pride"]
    assert sorted((r["valid_from"], r["valid_to"], r["source"]) for r in pride) == [
        (2016, 2016, "nwhl.co"),  # the inaugural mark, from the league's own 2015-16 site
        (2017, 2023, "shiftstats"),
    ]
    assert any(r["mark_type"] == "wordmark" for r in rows)  # the Beauts script
    assert any(r["valid_from"] is None for r in rows)  # files no schedule dates (2020 Toronto Six, Whale alternate)


def test_ncaa_com_matching_is_exact_after_ap_abbreviations():
    index = {}
    for slug, name in [("fla-southern", "Fla. Southern"), ("southern-nh", "Southern N.H."), ("bethany-ks", "Bethany (KS)"),
                       ("bethany-wv", "Bethany (WV)"), ("baker", "Baker")]:
        index.setdefault(sources._school_key(name), set()).add(slug)
    assert sources._ncaa_slug("Florida Southern", index) == "fla-southern"
    assert sources._ncaa_slug("Southern New Hampshire", index) == "southern-nh"
    assert sources._ncaa_slug("Bethany (KS)", index) == "bethany-ks"
    assert sources._ncaa_slug("Bethany", index) is None  # never guesses between the two Bethanys
    assert sources._ncaa_slug("Baker University", index) == "baker"  # trailing University dropped, still unique
    assert sources._ncaa_slug("Arizona Christian", index) is None


def test_wayback_marks_point_at_archived_originals():
    rows = sources.wayback_marks(None)
    dragons = [r for r in rows if r["entity_name"] == "Seattle Dragons"]
    assert dragons and dragons[0]["url"].startswith("https://web.archive.org/web/") and "id_/" in dragons[0]["url"]
    assert (dragons[0]["valid_from"], dragons[0]["valid_to"]) == (2020, 2020)


def test_espn_teams_pools_several_espn_lists_into_one_row_per_team_id(monkeypatch):
    monkeypatch.setattr(sources, "ESPN_LEAGUES", [
        ("fiba", "basketball", "fiba", None),
        ("fiba", "basketball", "mens-olympics-basketball", "mens"),
        ("fiba", "basketball", "womens-olympics-basketball", "womens"),
        ("iihf", "hockey", "olympics-mens-ice-hockey", "national"),
        ("iihf", "hockey", "olympics-womens-ice-hockey", "national"),
        ("ncaa_whockey", "hockey", "womens-college-hockey", "womens"),
    ])
    monkeypatch.setattr(sources, "ESPN_MISSING_IDS", {"ncaa_whockey": [48]})
    site = "https://site.web.api.espn.com/apis/site/v2/sports"

    def flag(tid, name, iso):
        return {"id": tid, "displayName": name, "logos": [_logo(f"https://a.espncdn.com/i/teamlogos/countries/500/{iso}.png")]}

    aus_w, aus_m, mli = flag(17472, "Australia", "aus"), flag(104882, "Australia", "aus"), flag(83469, "Mali", "mli")
    usa = flag(79, "United States", "usa")
    session = FakeSession({
        # basketball/fiba lists every team twice, and today it is the women's World Cup (Australia's women's id)
        f"{site}/basketball/fiba/teams?": (200, _teams(aus_w, mli, aus_w, mli)),
        f"{site}/basketball/mens-olympics-basketball/teams?": (200, _teams(aus_m)),
        f"{site}/basketball/womens-olympics-basketball/teams?": (200, _teams(aus_w)),
        f"{site}/hockey/olympics-mens-ice-hockey/teams?": (200, _teams(usa)),
        f"{site}/hockey/olympics-womens-ice-hockey/teams?": (200, _teams(usa)),  # one id across genders
        f"{site}/hockey/womens-college-hockey/teams?": (200, _teams()),
        f"{site}/hockey/womens-college-hockey/teams/48": (200, {"team": {
            "id": 48, "displayName": "Delaware Blue Hens", "logos": [_logo(f"{sources.ESPN}/ncaa/500/48.png")]}}),
    })
    rows = sources.espn_teams(session)
    assert sorted((r["league"], r["entity_id"], r["program"]) for r in rows) == [
        ("fiba", "104882", "mens"),
        ("fiba", "17472", "womens"),  # listed by fiba and womens-olympics: one row, the women's program
        ("fiba", "83469", "national"),  # only in basketball/fiba, which names no program
        ("iihf", "79", "national"),
        ("ncaa_whockey", "48", "womens"),  # Delaware, left out of ESPN's list and fetched by id
    ]


def _more_session(monkeypatch, **changed):
    monkeypatch.setattr(sources, "ESPN_MORE_LEAGUES", [
        ("nrl", "rugby-league", "3", "pro"),
        ("ncaa_wvolleyball", "volleyball", "womens-college-volleyball", "womens"),
    ])
    site, core = sources.ESPN_SITE, sources.ESPN_CORE
    insecure = core.replace("https://", "http://")  # how Core v2 writes its $refs

    def team(tid, name, *logos):
        return {"id": tid, "displayName": name, "logos": list(logos)}

    def png(tid, folder="500"):
        return f"{sources.ESPN}/rugby/{folder}/{tid}.png"

    def refs(sport, league, *ids):
        return (200, {"pageCount": 1, "items": [{"$ref": f"{insecure}/{sport}/leagues/{league}/teams/{i}?lang=en"} for i in ids]})

    lions = team("1", "Lions", _logo(png(1), "default"), _logo(png(1, "500-dark"), "dark"))
    return FakeSession({
        f"{core}/rugby/leagues?": (200, {"items": [{"$ref": f"{insecure}/rugby/leagues/{i}?lang=en"} for i in (10, 20, 30)]}),
        f"{site}/rugby/10/": (200, _teams(lions)),
        f"{core}/rugby/leagues/10/teams?": refs("rugby", 10),
        f"{site}/rugby/20/": (200, _teams(lions, team("2", "Bulls", _logo(png(2), "default")))),
        f"{core}/rugby/leagues/20/teams?": refs("rugby", 20, 1, 2),
        f"{site}/rugby/30/": (404, {}),
        f"{core}/rugby/leagues/30/teams?": (400, {}),  # a competition between editions
        f"{site}/rugby-league/3/": (200, _teams(team("7", "Storm", _logo(png(7), "default")))),
        f"{core}/rugby-league/leagues/3/teams?": refs("rugby-league", 3, 7),
        f"{site}/volleyball/womens-college-volleyball/": (200, _teams()),
        f"{core}/volleyball/leagues/womens-college-volleyball/teams?": refs("volleyball", "womens-college-volleyball", 610, -2),
        f"{core}/volleyball/leagues/womens-college-volleyball/teams/610": (
            200, team("610", "Seattle University null", _logo(png(610), "default"))),
        **changed,
    })


def test_espn_more_pools_rugby_and_completes_the_site_list_from_core(monkeypatch):
    rows = sources.espn_more(_more_session(monkeypatch))
    teams = [r for r in rows if r["level"] == "team"]
    assert sorted((r["league"], r["entity_id"], r["entity_name"], r["variant"], r["program"]) for r in teams) == [
        ("ncaa_wvolleyball", "610", "Seattle University", "default", "womens"),  # only in Core; -2 is a "TBD" slot
        ("nrl", "7", "Storm", "default", "pro"),
        ("rugby", "1", "Lions", "dark", None),  # in two competitions: one row per logo
        ("rugby", "1", "Lions", "default", None),
        ("rugby", "2", "Bulls", "default", None),
    ]


def test_espn_more_fails_rather_than_publish_a_gap(monkeypatch):
    site, core = sources.ESPN_SITE, sources.ESPN_CORE
    monkeypatch.setattr(sources, "RETRY_WAIT", 0)
    for changed, error in [
        ({f"{core}/rugby-league/leagues/3/teams?": (400, {})}, RuntimeError),  # the site list alone may have gaps
        ({f"{core}/rugby-league/leagues/3/teams?": (403, {})}, requests.HTTPError),
        ({f"{core}/rugby-league/leagues/3/teams?": (200, {"pageCount": 2, "items": []})}, RuntimeError),
        ({f"{core}/rugby/leagues?": (200, {"items": []})}, RuntimeError),
        ({f"{site}/rugby/{i}/": (404, {}) for i in (10, 20)} | {f"{core}/rugby/leagues/{i}/teams?": (400, {}) for i in (10, 20)},
         RuntimeError),  # every rugby competition empty
        ({f"{core}/rugby-league/leagues/3/teams?": (200, {"items": [{"$ref": "https://example.com/teams/8"}]})}, RuntimeError),
        ({f"{core}/volleyball/leagues/womens-college-volleyball/teams/610": (200, {"id": "611"})}, RuntimeError),
    ]:
        with pytest.raises(error):
            sources.espn_more(_more_session(monkeypatch, **changed))


def test_espn_more_leaves_out_a_logo_espn_shows_on_the_wrong_team(monkeypatch):
    def rows(file):
        team = {"id": "25920", "displayName": "Perpignan", "logos": [_logo(f"{sources.ESPN}/{file}", "default")]}
        session = _more_session(monkeypatch, **{f"{sources.ESPN_SITE}/rugby/10/": (200, _teams(team))})
        return [r for r in sources.espn_more(session) if r["entity_id"] == "25920"]

    assert rows("countries/500/usa.png") == []  # the flag of the United States
    assert len(rows("rugby/teams/500/25920.png")) == 1  # its own mark, once ESPN has it


def test_espn_more_league_marks_are_marks_not_espns_generic_sport_icons(monkeypatch):
    marks = [r for r in sources.espn_more(_more_session(monkeypatch)) if r["level"] == "league"]
    assert len({(r["league"], r["entity_id"], r["variant"]) for r in marks}) == len(marks)
    assert len({r["url"] for r in marks}) == len(marks)
    for r in marks:
        assert r["url"].startswith("https://a.espncdn.com/") and "/redesign/" not in r["url"] and "combiner" not in r["url"]
    assert {("pll", "PLL"), ("golf", "pga"), ("mma", "ufc"), ("racing", "irl")} <= {(r["league"], r["entity_id"]) for r in marks}


def test_nhl_playoff_marks_are_the_conference_final_wordmarks_by_bracket_year(monkeypatch):
    png = "https://assets.nhle.com/logos/playoffs/png"

    def bracket(ecf, wcf):
        return (200, {"series": [
            {"seriesAbbrev": "R1", "seriesLogo": None},
            {"seriesAbbrev": "ECF", "seriesLogo": f"{png}/{ecf}"},
            {"seriesAbbrev": "WCF", "seriesLogo": f"{png}/{wcf}"},
            {"seriesAbbrev": "SCF", "seriesLogo": f"{png}/SCP Logo.png"},
        ]})

    old = ("ecf-20232024-wordmark-en.png", "wcf-20232024-wordmark-en.png")
    session = FakeSession({
        f"{sources.NHL_BRACKET}/2024": bracket(*old),
        f"{sources.NHL_BRACKET}/2025": bracket("ecf-wordmark-en.png", "wcf-wordmark-en.png"),
        f"{sources.NHL_BRACKET}/2026": bracket(*old),  # the 2024 files linked again
        f"{sources.NHL_BRACKET}/2027": (200, {"series": []}),  # a season whose playoffs haven't started
        f"{sources.NHL_BRACKET}/": (404, {}),
    })
    rows = sources.nhl_playoff_marks(session)
    assert {(r["level"], r["league"], r["entity_id"], r["entity_name"], r["mark_type"], r["variant"]) for r in rows} == {
        ("conference", "nhl", "EAS", "Eastern Conference", "wordmark", "conference_final"),
        ("conference", "nhl", "WES", "Western Conference", "wordmark", "conference_final"),
    }
    assert sorted((r["entity_id"], r["url"].rsplit("/", 1)[1], r["valid_from"], r["valid_to"]) for r in rows) == [
        ("EAS", "ecf-20232024-wordmark-en.png", 2024, 2026),  # one row per image: first to last season linked, spanning 2025
        ("EAS", "ecf-wordmark-en.png", 2025, 2025),
        ("WES", "wcf-20232024-wordmark-en.png", 2024, 2026),
        ("WES", "wcf-wordmark-en.png", 2025, 2025),
    ]
    with pytest.raises(RuntimeError):  # no linked mark at all fails the source instead of publishing nothing
        sources.nhl_playoff_marks(FakeSession({f"{sources.NHL_BRACKET}/": (200, {"series": []})}))


def test_hockeytech_carries_the_junior_and_minor_leagues_and_sdv_pys_echl_key():
    by_league = {league: (client, key, program) for league, client, key, _, program in sources.HOCKEYTECH}
    assert len(by_league) == len(sources.HOCKEYTECH) == 20
    assert by_league["echl"] == ("echl", "2c2b89ea7345cae8", "pro")
    assert {lg for lg, (*_, p) in by_league.items() if p == "pro"} == {"pwhl", "ahl", "echl", "sphl", "chl"}
    for league in ["bchl", "ajhl", "sjhl", "ojhl", "cchl", "gojhl", "mhl", "nojhl", "vijhl", "kijhl", "mjhl"]:
        assert by_league[league][0] == league and by_league[league][2] == "junior"


def test_ncaa_com_uses_curated_slugs_before_the_name_match():
    assert sources._ncaa_com_overrides()[("ncaa_mhockey", "132633")][0] == "maryville-mo"  # not cfb 2373 Maryville (TN)
    schools = "".join(f'<a href="/schools/school-{i}">School {i}</a>' for i in range(600))

    class Html:
        def get(self, url, **_):
            r = requests.models.Response()
            r.status_code = 200
            if url.startswith("https://www.ncaa.com/schools-index/"):
                r._content = schools.encode()
            elif "/hockey/mens-college-hockey/" in url:  # Morrisville listed with no logo; Maryville left out
                r._content = json.dumps(_teams({"id": 126813, "location": "SUNY Morrisville",
                                                "displayName": "SUNY Morrisville Mustangs", "logos": []})).encode()
            else:
                r._content = json.dumps(_teams()).encode()
            return r

    rows = sources.ncaa_com(Html())
    assert sorted((r["league"], r["entity_id"], r["entity_name"], r["url"].rsplit("/", 1)[1], r["program"]) for r in rows) == [
        ("ncaa_mhockey", "126813", "SUNY Morrisville Mustangs", "morrisville-st.svg", "mens"),
        ("ncaa_mhockey", "132633", "Maryville (Mo) Saints", "maryville-mo.svg", "mens"),
    ]


def test_cebl_sends_the_hub_key_and_drops_a_defunct_teams_borrowed_icon():
    logos = "https://storage.googleapis.com/cebl-project.appspot.com"
    teams = [
        {"id": 16, "name_en": "Vancouver Bandits", "is_active": True,
         "logo_url": f"{logos}/logos/vancouver.png", "icon_url": f"{logos}/icons/vancouver.png"},
        {"id": 54, "name_en": "Fraser Valley Bandits", "is_active": False,  # relocated; shows Vancouver's icon
         "logo_url": f"{logos}/logos/fraservalley.png", "icon_url": f"{logos}/icons/vancouver.png"},
        {"id": 53, "name_en": "Guelph Nighthawks", "is_active": False,
         "logo_url": f"{logos}/logos/guelph.png", "icon_url": f"{logos}/icons/guelph.png"},
    ]
    sent = {}

    class Session:
        def get(self, url, headers=None, **_):
            assert url == f"{sources.CEBL_API}/teams/"
            sent.update(headers)
            return _response(200, teams)

    rows = sources.cebl(Session())
    assert sent["X-Api-Key"] == sources.CEBL_KEY and sent["Origin"] == sources.CEBL_HUB
    assert sorted((r["entity_id"], r["variant"], r["url"].split("cebl-project.appspot.com/")[1]) for r in rows) == [
        ("16", "default", "logos/vancouver.png"),
        ("16", "icon", "icons/vancouver.png"),
        ("53", "default", "logos/guelph.png"),
        ("53", "icon", "icons/guelph.png"),
        ("54", "default", "logos/fraservalley.png"),
    ]
    assert {(r["league"], r["program"], r["source"]) for r in rows} == {("cebl", "pro", "cebl")}


def test_easl_rows_are_keyed_by_the_datacore_team_uuid():
    logo = "https://images.dc.connect.sportradar.com/b1e0z/ac4b69b92e994138a41e668a04993a1a?size=RAW"
    session = FakeSession({f"{sources.EASL_API}/teams": (200, [
        {"id": 1, "teamId": "0548e9a7-99e0-11f0-9c0a-a1d6bfd6d57a", "nameFullLocal": "Alvark Tokyo", "logo": logo},
        {"id": 2, "teamId": "27492b3f-5ada-11ef-86eb-61fb7e764dd2", "nameFullLocal": "Hong Kong Eastern", "logo": None},
    ])})
    assert [(r["league"], r["entity_id"], r["entity_name"], r["url"]) for r in sources.easl(session)] == [
        ("easl", "0548e9a7-99e0-11f0-9c0a-a1d6bfd6d57a", "Alvark Tokyo", logo)
    ]


def test_lba_keys_by_club_id_in_sdv_ending_years_and_ignores_another_seasons_answer(monkeypatch):
    first = sources.dt.date.today().year - 2
    monkeypatch.setattr(sources, "LBA_FIRST", first)
    monkeypatch.setattr(sources, "LBA_DELAY", 0)
    cdn = "https://lba-media.s3.eu-south-1.amazonaws.com"

    def teams(year, milano_key):
        return {"cdn_url": cdn, "teams": [
            {"id": 1700 + year, "name": f"Milano {year}", "year": year, "club_id": 28, "logo_key": milano_key},
            {"id": 1800 + year, "name": "Cantu", "year": year, "club_id": 12, "logo_key": None},
        ]}

    answers = {first: teams(first, "aaa"), first + 1: teams(first + 1, "aaa"), first + 2: teams(first + 1, "bbb")}

    class Session:
        def get(self, url, **_):
            assert url.startswith(sources.LBA_API)
            return _response(200, answers[int(url.rsplit("year=", 1)[1])])

    rows = sources.lba(Session())
    # one file reused for two seasons is one row spanning them; the last year answered for the season before is skipped
    assert [(r["league"], r["entity_id"], r["entity_name"], r["url"], r["valid_from"], r["valid_to"]) for r in rows] == [
        ("lba", "28", f"Milano {first + 1}", f"{cdn}/aaa", first + 1, first + 2)
    ]


def test_the_international_basketball_sources_are_registered():
    assert {sources.cebl, sources.easl, sources.lba} <= set(sources.SOURCES)


def test_f1_media_rows_are_keyed_by_jolpica_constructor_id_and_season():
    rows = sources.f1_media(None)
    assert {(r["level"], r["league"], r["program"], r["source"]) for r in rows} == {("team", "f1", "pro", "formula1.com")}
    assert all(r["valid_from"] == r["valid_to"] for r in rows)
    by = {(r["entity_id"], r["valid_from"], r["variant"]): r["url"] for r in rows}
    assert len(by) == len(rows)  # one row per constructor, season and variant
    svg = "https://media.formula1.com/image/upload/common/f1"
    assert by[("ferrari", 2025, "default")] == f"{svg}/2025/ferrari/2025ferrarilogo"  # no extension: the SVG original
    assert by[("ferrari", 2025, "dark")] == f"{svg}/2025/ferrari/2025ferrarilogowhite"
    assert by[("ferrari", 2025, "on_light")] == f"{svg}/2025/ferrari/2025ferrarilogoblack"
    png = "https://media.formula1.com/content/dam/fom-website/teams"
    assert by[("red_bull", 2019, "default")] == f"{png}/2019/red-bull-racing-logo.png"
    assert ("red_bull", 2019, "dark") not in by  # the pre-2024 path has one PNG per team
    assert ("ferrari", 2024, "dark") in by and ("ferrari", 2024, "on_light") not in by  # 2024 has no logoblack
    assert not [u for u in by.values() if "/2024/" in u and u.endswith("logoblack")]  # every one answers 404
    assert by[("sauber", 2024, "default")].endswith("/2024/kicksauber/2024kicksauberlogo")  # slugs follow rebrands
    assert ("sauber", 2026, "default") not in by and ("audi", 2026, "default") in by
    seasons = collections.Counter(r["valid_from"] for r in rows if r["variant"] == "default")
    assert seasons == {y: 11 if y == 2026 else 10 for y in range(2019, 2027)}  # every grid, 2019-2026


def test_f1_history_rows_cover_the_seasons_before_f1_media():
    rows = sources.f1_history(None)
    assert sources.f1_history in sources.SOURCES
    assert {(r["level"], r["league"], r["program"], r["variant"]) for r in rows} == {("team", "f1", "pro", "default")}
    assert len({r["url"] for r in rows}) == len(rows)  # capture keys a manifest row by URL: no file twice
    assert all(r["valid_from"] <= r["valid_to"] < 2019 for r in rows)  # f1_media owns 2019 on
    fom = [r for r in rows if r["source"] == "formula1.com"]
    assert all(r["valid_from"] == r["valid_to"] and "/web/" + str(r["valid_from"]) in r["url"] or r["entity_id"] == "mercedes"
               for r in fom)  # one season each, captured in it (2017 Mercedes' only capture is from 2018)
    assert all(r["url"].startswith("https://web.archive.org/web/") and "id_/https://www.formula1.com/content/" in r["url"]
               for r in fom)
    grids = collections.Counter(r["valid_from"] for r in fom)
    assert grids == {2015: 9, 2016: 11, 2017: 10, 2018: 10}  # 2015's page had no Manor
    commons = [r for r in rows if r["source"] == "wikimedia-commons"]
    assert commons and all(r["url"].startswith("https://upload.wikimedia.org/wikipedia/commons/") for r in commons)
    with open(sources.CURATED / "f1_history.csv", newline="") as f:
        lic = {t["url"]: (t["license"], t["file_page"]) for t in csv.DictReader(f) if t["source"] == "wikimedia-commons"}
    assert {v[0] for v in lic.values()} <= {"PD-textlogo", "PD-ineligible"}  # public domain only, per file
    assert all(v[1].startswith("https://commons.wikimedia.org/wiki/File:") for v in lic.values())
    by = {(r["entity_id"], r["valid_from"]): r for r in rows}
    assert (by[("bmw_sauber", 2006)]["valid_to"], by[("brawn", 2009)]["valid_to"]) == (2009, 2009)
    assert by[("manor", 2015)]["source"] == "wikimedia-commons" and by[("manor", 2016)]["source"] == "formula1.com"


def test_espn_soccer_records_each_clubs_competitions_from_the_lists_it_already_fetches(monkeypatch):
    monkeypatch.setattr(sources, "soccer_competitions", [])
    site = f"{sources.ESPN_SITE}/soccer"
    arsenal = {"id": 359, "displayName": "Arsenal", "logos": [_logo("https://a.espncdn.com/i/teamlogos/soccer/500/359.png")]}

    def league(slug, name, year, *teams):
        body = _teams(*teams)
        body["sports"][0]["leagues"][0].update(slug=slug, name=name, season={"year": year, "displayName": str(year)})
        return (200, body)

    session = FakeSession({
        f"{sources.ESPN_CORE}/soccer/leagues?": (200, {"items": [
            {"$ref": f"http://core/soccer/leagues/{s}?lang=en"} for s in ["eng.1", "uefa.champions", "none"]
        ]}),
        f"{site}/eng.1/": league("eng.1", "English Premier League", 2026, arsenal, {"id": 360, "logos": []}),
        f"{site}/uefa.champions/": league("uefa.champions", "UEFA Champions League", 2026, arsenal),
        f"{site}/none/": (404, {}),
    })
    rows = sources.espn_soccer(session)
    assert len(rows) == 2  # Arsenal's logo once per list; capture collapses the repeat
    assert {(m["competition"], m["season"], m["team_id"]) for m in sources.soccer_competitions} == {
        ("eng.1", "2026", "359"), ("eng.1", "2026", "360"), ("uefa.champions", "2026", "359"),
    }  # a club with no logo is still a member, and a competition with no team list adds nothing
    assert {m["competition_name"] for m in sources.soccer_competitions} == {"English Premier League", "UEFA Champions League"}
    sources.espn_soccer(session)  # a second run replaces the list rather than doubling it
    assert len(sources.soccer_competitions) == 3


def test_soccer_competitions_merge_keeps_earlier_seasons(tmp_path):
    from sdv_assets import capture

    path = tmp_path / "soccer_competitions.csv"
    old = {"competition": "eng.1", "competition_name": "Premier League", "season": "2025", "team_id": "359"}
    capture.merge_soccer_competitions(path, [old, {**old, "season": "2026"}])
    capture.merge_soccer_competitions(path, [{**old, "season": "2026", "competition_name": "English Premier League"}])
    assert capture.read_csv(path) == [
        old, {**old, "season": "2026", "competition_name": "English Premier League"},
    ]


@pytest.mark.parametrize("step", ["write", "replace"])
def test_a_failed_manifest_write_leaves_the_old_file_whole(tmp_path, monkeypatch, step):
    from sdv_assets import capture

    path = tmp_path / "marks.csv"
    capture.write_csv(path, [{"a": "1"}], ["a"])
    before = path.read_bytes()

    def fail_midway(self, rows):
        self.writer.writerow(["partial"])
        raise OSError("disk full")

    def fail_replace(self, target):
        raise OSError("disk full")

    if step == "write":
        monkeypatch.setattr(capture.csv.DictWriter, "writerows", fail_midway)
    else:  # the temp file is complete, the rename fails
        monkeypatch.setattr(capture.Path, "replace", fail_replace)
    with pytest.raises(OSError, match="disk full"):
        capture.write_csv(path, [{"a": "2"}], ["a"])
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]  # the temp file is gone too


def test_cfl_rows_are_the_leagues_svgs_keyed_by_espn_team_id():
    rows = sources.cfl(None)
    teams = [r for r in rows if r["level"] == "team"]
    assert {r["entity_id"] for r in teams} == {str(i) for i in range(79, 88)}  # ESPN's nine CFL ids, as sdv-py keys them
    assert all(r["url"].startswith(sources.CFL_LOGOS + "/") and r["url"].endswith(".svg") for r in rows)  # never the rasters
    assert {r["league"] for r in rows} == {"cfl"} and {r["program"] for r in teams} == {"pro"}
    by_id = {}
    for r in teams:
        by_id.setdefault(r["entity_id"], set()).add((r["variant"], r["url"].rsplit("/", 1)[1]))
    assert by_id["81"] == {("dark", "edm-dark.svg")}  # Edmonton has no primary SVG
    assert by_id["87"] == {("default", "ott-primary.svg"), ("dark", "ott-dark.svg")}
    league = {(r["entity_id"], r["variant"], r["url"].rsplit("/", 1)[1]) for r in rows if r["level"] == "league"}
    assert league == {("CFL", "default", "cfl-primary.svg"), ("CFL", "french", "lcf-primary.svg")}


def test_curated_conference_marks_are_wayback_copies_keyed_by_espn_group_id():
    rows = sources.curated_conference_marks(None)
    keys = [(r["league"], r["entity_id"]) for r in rows]
    assert len(keys) == len(set(keys)) >= 56  # one mark per conference
    ids = [i for league, i in keys if league == "cfb"]
    assert {(r["level"], r["league"], r["source"]) for r in rows} == {
        ("conference", league, "wayback") for league in ("cfb", "ncaa_mhockey", "ncaa_whockey")
    }
    assert all(r["url"].startswith("https://web.archive.org/web/") and "id_/https://" in r["url"] for r in rows)
    by_id = {r["entity_id"]: r for r in rows}
    assert by_id["129"]["url"].endswith("://northernsun.org/images/logos/site/site.png")  # NSIC, ESPN group 129
    assert by_id["187"]["variant"] == "on_dark"  # Conference Carolinas' site mark is white
    assert {"112", "113"}.isdisjoint(ids)  # ESPN's D-II / D-III independents are no conference
    # the hockey rows carry the sdv-reference-data group id, a league-prefixed slug
    hockey = [(league, i) for league, i in keys if league != "cfb"]
    assert len(hockey) == 12 and all(i.startswith(f"{league}:") for league, i in hockey)
    assert {("ncaa_whockey", "ncaa_whockey:newha"), ("ncaa_mhockey", "ncaa_mhockey:cha")} <= set(hockey)


def test_an_unreachable_proxy_falls_back_to_direct_for_the_run(monkeypatch):
    monkeypatch.setenv("SDV_ASSETS_API_PROXY", "http://user:pass@proxy.invalid:7000")
    monkeypatch.setattr(sources, "_PROXY_DOWN", [])
    calls = []

    class Session:
        def get(self, url, proxies=None, **_):
            calls.append(proxies)
            if proxies:
                raise sources.requests.exceptions.ProxyError("Unable to connect to proxy")
            return _response(200, {"ok": True})

    assert sources._get_json(Session(), "https://site.api.espn.com/a") == {"ok": True}
    assert sources._get_json(Session(), "https://site.api.espn.com/b") == {"ok": True}
    assert [bool(p) for p in calls] == [True, False, False]  # one failed proxied call, then direct


def test_a_passing_403_is_retried_and_the_last_try_goes_direct(monkeypatch):
    """2026-12-01: one 403 from ESPN's core API failed the whole espn_seasons source."""
    monkeypatch.setenv("SDV_ASSETS_API_PROXY", "http://user:pass@proxy:7000")
    monkeypatch.setattr(sources, "_PROXY_DOWN", [])
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)

    def session(statuses, calls):
        class Session:
            def get(self, url, proxies=None, **_):
                calls.append(bool(proxies))
                return _response(statuses.pop(0), {"ok": True})

        return Session()

    calls = []
    assert sources._get_json(session([403, 200], calls), "https://sports.core.api.espn.com/a") == {"ok": True}
    assert calls == [True, True]
    calls = []
    assert sources._get_json(session([403, 403, 200], calls), "https://sports.core.api.espn.com/a") == {"ok": True}
    assert calls == [True, True, False]
    calls = []
    with pytest.raises(sources.requests.HTTPError):  # a lasting refusal still fails the source
        sources._get_json(session([403, 403, 403], calls), "https://sports.core.api.espn.com/a")
    calls = []
    with pytest.raises(sources.requests.HTTPError):  # a missing page is an answer, not a blip
        sources._get_json(session([404], calls), "https://sports.core.api.espn.com/a")
    assert calls == [True]


def test_cfbplotr_wordmarks_are_pinned_legacy_rows_keyed_by_espn_id():
    rows = sources.cfbplotr_wordmarks(None)
    assert sources.cfbplotr_wordmarks in sources.SOURCES  # in the default capture, not only callable
    with open(sources.CURATED / "cfbplotr_wordmarks.csv", newline="", encoding="utf-8") as f:
        curated = list(csv.DictReader(f))
    assert len(curated) == 366 and len({t["file"] for t in curated}) == 366  # every cfbplotR file, listed once
    assert len(rows) == sum(1 for t in curated if t["entity_id"])  # the unmatched files are listed, not captured
    assert {(r["source"], r["mark_type"]) for r in rows} == {("cfbplotr-legacy", "wordmark")}
    assert all(r["url"].startswith(sources.CFBPLOTR_WORDMARKS + "/") for r in rows) and "/main/" not in sources.CFBPLOTR_WORDMARKS
    assert all(r["valid_from"] is None and r["valid_to"] is None for r in rows)
    keys = [(r["level"], r["league"], r["entity_id"], r["variant"]) for r in rows]
    assert len(keys) == len(set(keys))  # one wordmark per entity and variant
    by_key = {(r["level"], r["league"], r["entity_id"]): r for r in rows}
    assert by_key[("team", "cfb", "333")]["program"] == "football"  # Alabama, by the ESPN id of cfbplotR's logo
    assert by_key[("team", "mbb", "2250")]["program"] == "mens"  # Gonzaga, a basketball-only school
    assert by_key[("conference", "cfb", "8")]["program"] is None  # the SEC, ESPN group 8 as espn_groups keys it
    # each URL is its own CSV file name, URL-quoted (not the name column, not unquoted)
    assert [r["url"] for r in rows] == [f"{sources.CFBPLOTR_WORDMARKS}/{quote(t['file'])}" for t in curated if t["entity_id"]]
    assert "%26" in by_key[("team", "cfb", "50")]["url"]  # Florida A&M: the file name is URL-quoted
