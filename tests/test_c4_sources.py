"""The sources #29 held back (CBA, P. LEAGUE+, National League / SIHF, Liiga, DEL, ICEHL, EIHL, Metal Ligaen).
JSON payloads are trimmed from the 2026-12-15 live runs, and fixtures/cba_teamList.json is a whole live CBA body; the
HTML snippets copy the live markup of the rows the sources read."""

import base64
import json
from pathlib import Path

import pytest
import requests

from sdv_assets import sources

S3 = sources.ESPORTS_S3
LIIGA_CDN = (
    "https://cdn.builder.io/api/v1/image/assets%2Ff11503eeae084753968caac3899a5d78%2F"
)
PRECISER = "https://photonew.preciser.io/plg/teams"


def _response(status, body=None, text=None):
    r = requests.models.Response()
    r.status_code = status
    r._content = (text if text is not None else json.dumps(body)).encode()
    r.encoding = "utf-8"
    return r


class Session:
    """Answers each exact URL from a table of url -> (status, json body) or (status, html text); records the asks."""

    def __init__(self, table):
        self.table, self.asked = table, []

    def get(self, url, headers=None, **_):
        self.asked.append((url, headers))
        if url not in self.table:
            raise AssertionError(f"unexpected URL {url}")
        status, body = self.table[url]
        return (
            _response(status, text=body)
            if isinstance(body, str)
            else _response(status, body)
        )


@pytest.fixture(autouse=True)
def _season(monkeypatch):
    monkeypatch.setattr(sources.time, "sleep", lambda _s: None)
    monkeypatch.setattr(sources, "_end_year_now", lambda: 2027)  # 2026-27


def _cba_encrypt(obj):
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    pad = padding.PKCS7(128).padder()
    plain = pad.update(json.dumps(obj, ensure_ascii=False).encode()) + pad.finalize()
    enc = Cipher(algorithms.AES(sources.CBA_KEY), modes.ECB()).encryptor()
    return base64.b64encode(enc.update(plain) + enc.finalize()).decode()


def test_cba_decrypts_the_team_list_sends_the_referer_and_keys_by_team_id(monkeypatch):
    monkeypatch.delenv("SDV_ASSETS_API_PROXY", raising=False)
    teams = [
        {
            "teamLogo": "//image.cbaleague.com/cbaleague/teamlogo/300x300/29136_300.png",
            "teamId": 29136,
            "club": "",
            "teamCnAlias": "北京控股",
        },
        {
            "teamLogo": "//image.cbaleague.com/cbaleague/teamlogo/300x300/100074683_300.png",
            "teamId": 100074683,
            "club": "",
            "teamCnAlias": "宁波町渥",
        },
        {
            "teamLogo": "",
            "teamId": 29115,
            "club": "",
            "teamCnAlias": "北京首钢",
        },  # no logo: no row
    ]
    s = Session(
        {sources.CBA_API: (200, json.dumps(_cba_encrypt(teams)))}
    )  # the body is a JSON string literal
    rows = sources.cba(s)
    assert [
        (r["entity_id"], r["entity_name"], r["url"], r["source"]) for r in rows
    ] == [
        (
            "29136",
            "北京控股",
            "https://image.cbaleague.com/cbaleague/teamlogo/300x300/29136_300.png",
            "cbaleague",
        ),
        (
            "100074683",
            "宁波町渥",
            "https://image.cbaleague.com/cbaleague/teamlogo/300x300/100074683_300.png",
            "cbaleague",
        ),
    ]
    assert s.asked[0][1]["Referer"] == "https://www.cbaleague.com/data/"
    assert s.asked[0][1]["User-Agent"] == sources.UA["User-Agent"]


def test_cba_refuses_a_body_that_does_not_decrypt():
    s = Session(
        {
            sources.CBA_API: (
                200,
                json.dumps(base64.b64encode(b"not sixteen-byte aligned").decode()),
            )
        }
    )
    with pytest.raises(ValueError):
        sources.cba(s)


def _plg_page(slug, *rows):
    return f"<html><head><title>\n  {slug} 戰績 | P. LEAGUE+</title></head><body><table><tbody>{''.join(rows)}</tbody></table>"


def _plg_row(tid, uuid, name):
    return (
        f'<tr class="text-center"><th class="is-rk">1</th><th class="team"><a href="/team/{tid}">'
        f'<img src="{PRECISER}/{uuid}.png" alt="">{name}</a></th><td>40</td></tr>'
    )


def test_plg_keys_each_club_file_once_and_skips_a_redirected_or_missing_page():
    pilots, braves = (
        "e865bb20-3d88-11ed-a956-7f44ba46b0b1",
        "e86394aa-3d88-11ed-8ba8-7f44ba46b0b1",
    )
    ark = "bf957f5a-9389-11f0-812c-a38482ec4d30"
    site = f"{sources.PLG_SITE}/standings"
    s = Session(
        {
            f"{site}/2020-21": (
                200,
                _plg_page(
                    "2020-21",
                    _plg_row(1, braves, "勇士"),
                    _plg_row(2, pilots, "領航猿"),
                ),
            ),
            f"{site}/2021-22": (404, "<html>not found</html>"),
            f"{site}/2022-23": (
                200,
                _plg_page("2025-26", _plg_row(2, "elsewhere", "x")),
            ),  # a redirect: another season
            f"{site}/2023-24": (
                200,
                _plg_page(
                    "2023-24",
                    _plg_row(2, pilots, "領航猿"),
                    _plg_row(4, "e869743f-3d88-11ed-925e-7f44ba46b0b1", "夢想家"),
                ),
            ),
            f"{site}/2024-25": (404, "<html>not found</html>"),
            f"{site}/2025-26": (
                200,
                _plg_page(
                    "2025-26",
                    _plg_row(2, pilots, "領航猿"),
                    _plg_row(1, braves, "勇士"),
                ),
            ),
            f"{site}/2026-27": (
                200,
                _plg_page(
                    "2026-27",
                    _plg_row(1, braves, "勇士 &amp; Co"),
                    _plg_row(8, ark, "方舟"),
                ),
            ),
        }
    )
    rows = sources.plg(s)
    assert [
        (
            r["entity_id"],
            r["entity_name"],
            r["url"].rsplit("/", 1)[1],
            r["valid_from"],
            r["valid_to"],
        )
        for r in rows
    ] == [  # every past page draws the club's current file, so no season range
        (
            "1",
            "勇士 & Co",
            f"{braves}.png",
            None,
            None,
        ),  # the latest page's name, unescaped
        ("2", "領航猿", f"{pilots}.png", None, None),
        ("4", "夢想家", "e869743f-3d88-11ed-925e-7f44ba46b0b1.png", None, None),
        ("8", "方舟", f"{ark}.png", None, None),
    ]
    assert {r["league"] for r in rows} == {"plg"} and {r["source"] for r in rows} == {
        "pleague"
    }


def test_nl_unions_two_seasons_and_keys_nl_and_sihf_rows_by_the_sihf_team_id():
    s = Session(
        {
            f"{sources.NL_API}?season=2026": (
                200,
                [
                    {
                        "rank": 1,
                        "teamId": "101151",
                        "name": "HC Davos",
                        "shortName": "HCD",
                    },
                    {
                        "rank": 2,
                        "teamId": "103138",
                        "name": "Fribourg-Gottéron",
                        "shortName": "FRI",
                    },
                ],
            ),
            f"{sources.NL_API}?season=2027": (
                200,
                [
                    {
                        "rank": 1,
                        "teamId": "101139",
                        "name": "ZSC Lions",
                        "shortName": "ZSC",
                    },
                    {
                        "rank": 3,
                        "teamId": "101151",
                        "name": "HC Davos",
                        "shortName": "HCD",
                    },
                ],
            ),
        }
    )
    rows = sources.nl(s)
    assert [
        (r["league"], r["entity_id"], r["entity_name"], r["url"]) for r in rows
    ] == [
        (lg, tid, name, f"https://www.nationalleague.ch/api/teams/{tid}/logo")
        for tid, name in [
            ("101139", "ZSC Lions"),
            ("101151", "HC Davos"),
            ("103138", "Fribourg-Gottéron"),
        ]
        for lg in ("nl", "sihf")
    ]


def _liiga_side(tid, name, light, dark):
    return {
        "teamId": tid,
        "teamName": name,
        "logos": {
            "darkBg": LIIGA_CDN + dark,
            "lightBg": LIIGA_CDN + light,
            "darkBgOriginal": None,
            "lightBgOriginal": None,
        },
    }


def test_liiga_keys_by_the_number_in_the_team_id_and_adds_a_distinct_dark_logo():
    jukurit, hpk = (
        "5fa94d44327f46b7b4e30ae58a3be7ca",
        "6020edd6d9bc45b68a50bd191b826deb",
    )
    lukko_light, lukko_dark = (
        "ec75b8794b254061bc4b72cf22c489f4",
        "c7acfb63cfe7436b9778f1e684cd0c57",
    )
    games = [
        {
            "id": 2701274,
            "season": 2027,
            "homeTeam": _liiga_side("292293444:jukurit", "Jukurit", jukurit, jukurit),
            "awayTeam": _liiga_side("55786244:hpk", "HPK", hpk, hpk),
        },
        {
            "id": 2701277,
            "season": 2027,
            "homeTeam": _liiga_side(
                "624554857:lukko", "Lukko", lukko_light, lukko_dark
            ),
            "awayTeam": {
                "teamId": None,
                "teamPlaceholder": "TBD",
                "teamName": None,
                "logos": None,
            },
        },
    ]
    s = Session(
        {f"{sources.LIIGA_GAMES}?season=2027&tournament=runkosarja": (200, games)}
    )
    rows = sources.liiga(s)
    assert [
        (r["entity_id"], r["entity_name"], r["variant"], r["url"][len(LIIGA_CDN) :])
        for r in rows
    ] == [
        ("292293444", "Jukurit", "default", jukurit),
        ("55786244", "HPK", "default", hpk),
        ("624554857", "Lukko", "default", lukko_light),
        ("624554857", "Lukko", "dark", lukko_dark),
    ]


def test_liiga_falls_back_to_last_season_before_this_ones_games_exist():
    hpk = "6020edd6d9bc45b68a50bd191b826deb"
    s = Session(
        {
            f"{sources.LIIGA_GAMES}?season=2027&tournament=runkosarja": (200, []),
            f"{sources.LIIGA_GAMES}?season=2026&tournament=runkosarja": (
                200,
                [
                    {
                        "id": 1,
                        "season": 2026,
                        "homeTeam": _liiga_side("55786244:hpk", "HPK", hpk, hpk),
                        "awayTeam": {},
                    }
                ],
            ),
        }
    )
    assert [r["entity_id"] for r in sources.liiga(s)] == ["55786244"]


DEL_2026 = [
    {
        "leaguePartId": 44,
        "leaguePartName": "DEL 2026/27",
        "tableData": {
            "table": [
                {
                    "id": 12,
                    "partTeamId": 498,
                    "name": "EHC Red Bull München",
                    "shortcut": "RBM",
                    "position": 1,
                },
                {
                    "id": 3,
                    "partTeamId": 495,
                    "name": "Eisbären Berlin",
                    "shortcut": "EBB",
                    "position": 2,
                },
                {
                    "id": 1,
                    "partTeamId": 494,
                    "name": "ERC Ingolstadt",
                    "shortcut": "ING",
                    "position": 9,
                },
            ]
        },
    }
]
DEL_2025 = [
    {
        "leaguePartId": 37,
        "leaguePartName": "DEL 2025/26",
        "tableData": {
            "table": [
                {
                    "id": 3,
                    "partTeamId": 436,
                    "name": "Eisbären Berlin (2025)",
                    "shortcut": "EBB",
                    "position": 1,
                },
                {
                    "id": 62,
                    "partTeamId": 451,
                    "name": "Dresdner Eislöwen",
                    "shortcut": "DRE",
                    "position": 14,
                },
            ]
        },
    }
]
DEL_HOME = """
<img alt="EHC Red Bull München" class="img-fluid" src="/fileadmin/images/teams/2023/team_12.svg" width="200" />
<img alt="ERC Ingolstadt" class="img-fluid" src="/fileadmin/_processed_/5/c/csm_team_1_7a9cf9eecf.png" width="181" />
<img alt="Eisbären Berlin" src="/fileadmin/_processed_/1/2/csm_team_3_0123abcd.png" width="50" />
<img alt="Eisbären Berlin" class="img-fluid" src="/fileadmin/images/teams/2023/team_3.svg" width="160" />
<img alt="Adler Mannheim" class="img-fluid" src="/fileadmin/images/teams/2023/team_2.svg" width="200" />
"""


def test_del_keys_the_home_page_files_by_esports_id_preferring_the_svg():
    s = Session(
        {
            f"{S3}/de.hokejovyzapis.cz/tables/2025/1.json": (200, DEL_2025),
            f"{S3}/de.hokejovyzapis.cz/tables/2026/1.json": (200, DEL_2026),
            f"{sources.DEL_SITE}/": (200, DEL_HOME),
        }
    )
    rows = sources.del_(s)
    site = sources.DEL_SITE
    # 2 (Mannheim) is on the page but not in either table; 62 (Dresden) is in a table but the page draws no file
    assert [(r["entity_id"], r["entity_name"], r["url"]) for r in rows] == [
        (
            "1",
            "ERC Ingolstadt",
            f"{site}/fileadmin/_processed_/5/c/csm_team_1_7a9cf9eecf.png",
        ),
        ("3", "Eisbären Berlin", f"{site}/fileadmin/images/teams/2023/team_3.svg"),
        (
            "12",
            "EHC Red Bull München",
            f"{site}/fileadmin/images/teams/2023/team_12.svg",
        ),
    ]
    assert {r["league"] for r in rows} == {"del"} and {r["source"] for r in rows} == {
        "penny-del"
    }


def test_esports_teams_skips_a_season_without_a_table_and_fails_when_none_has_one():
    s = Session(
        {
            f"{S3}/den.hokejovyzapis.cz/table/2025/1.json": (
                404,
                "<Error><Code>NoSuchKey</Code></Error>",
            ),
            f"{S3}/den.hokejovyzapis.cz/table/2026/1.json": (
                200,
                [
                    {
                        "groupId": None,
                        "groupName": "",
                        "complete": True,
                        "clubs": [
                            {
                                "id": 6,
                                "partTeamId": 42,
                                "name": "Herning Blue Fox",
                                "shortcut": "HER",
                                "position": 1,
                            }
                        ],
                    }
                ],
            ),
        }
    )
    rows = sources.metal(s)
    assert [(r["entity_id"], r["url"], r["source"]) for r in rows] == [
        ("6", "https://den.hokejovyzapis.cz/img/logos/her.png", "hokejovyzapis")
    ]
    empty = Session(
        {f"{S3}/den.hokejovyzapis.cz/table/{y}/1.json": (404, "") for y in (2025, 2026)}
    )
    with pytest.raises(RuntimeError, match="no standings table"):
        sources.metal(empty)


def test_icehl_names_the_vendor_file_by_the_lower_case_shortcut():
    table = [
        {
            "leaguePartId": 56,
            "leaguePartName": "ICE 2026/27",
            "tableData": {
                "table": [
                    {
                        "id": 10,
                        "partTeamId": 568,
                        "name": "Olimpija Ljubljana",
                        "shortcut": "OLL",
                        "position": 1,
                    },
                    {
                        "id": 7,
                        "partTeamId": 566,
                        "name": "HCB Südtirol Alperia",
                        "shortcut": "HCB",
                        "position": 2,
                    },
                ]
            },
        }
    ]
    s = Session(
        {
            f"{S3}/icehl.hokejovyzapis.cz/tables/2025/1.json": (200, []),
            f"{S3}/icehl.hokejovyzapis.cz/tables/2026/1.json": (200, table),
        }
    )
    assert [(r["league"], r["entity_id"], r["url"]) for r in sources.icehl(s)] == [
        ("icehl", "7", "https://icehl.hokejovyzapis.cz/img/logos/hcb.png"),
        ("icehl", "10", "https://icehl.hokejovyzapis.cz/img/logos/oll.png"),
    ]


EIHL_GAME = (
    '<a href="/game/7209-gla-car" class="scoreboard-item border-top"> <div class="mr-3"> <img alt="" width="24" '
    'height="24" class="d-block mb-1" src="/photo/team/team_9.png"> <img alt="" width="24" height="24" '
    'class="d-block" src="/photo/team/team_5.png"> </div> <div class="text-upper-case font-size-small mr-3"> '
    '<div class="mb-1">GLA</div> <div class="">CAR</div> </div> <span>final</span> </a>'
)


def test_eihl_joins_the_scoreboards_site_ids_to_the_esports_shortcut():
    table = [
        {
            "groupId": None,
            "groupName": "",
            "complete": True,
            "clubs": [
                {
                    "id": 92,
                    "partTeamId": 545,
                    "name": "Cardiff Devils",
                    "shortcut": "CAR",
                    "position": 1,
                },
                {
                    "id": 96,
                    "partTeamId": 553,
                    "name": "Glasgow Clan",
                    "shortcut": "GLA",
                    "position": 7,
                },
                {
                    "id": 91,
                    "partTeamId": 543,
                    "name": "Belfast Giants",
                    "shortcut": "BEL",
                    "position": 3,
                },
            ],
        }
    ]
    # a game link with no team files must not borrow the next game's
    home = (
        '<a href="/game/7300-bel-she" class="scoreboard-item"><div>BEL</div></a>'
        + EIHL_GAME
    )
    s = Session(
        {
            f"{S3}/eihl.hokejovyzapis.cz/table/2025/3.json": (404, ""),
            f"{S3}/eihl.hokejovyzapis.cz/table/2026/3.json": (200, table),
            f"{sources.EIHL_SITE}/": (200, home),
        }
    )
    assert [(r["entity_id"], r["entity_name"], r["url"]) for r in sources.eihl(s)] == [
        ("92", "Cardiff Devils", "https://www.eliteleague.co.uk/photo/team/team_5.png"),
        ("96", "Glasgow Clan", "https://www.eliteleague.co.uk/photo/team/team_9.png"),
    ]


def test_the_new_sources_are_registered():
    names = {f.__name__ for f in sources.SOURCES}
    assert {"cba", "plg", "nl", "liiga", "del_", "icehl", "eihl", "metal"} <= names


def test_eihl_fails_when_the_scoreboard_pairs_a_code_with_two_files():
    table = [
        {
            "groupId": None,
            "groupName": "",
            "complete": True,
            "clubs": [
                {
                    "id": 92,
                    "partTeamId": 545,
                    "name": "Cardiff Devils",
                    "shortcut": "CAR",
                    "position": 1,
                }
            ],
        }
    ]
    swapped = EIHL_GAME.replace(
        "/game/7209-gla-car", "/game/7210-car-gla"
    )  # same files, codes the other way round
    s = Session(
        {
            f"{S3}/eihl.hokejovyzapis.cz/table/2025/3.json": (404, ""),
            f"{S3}/eihl.hokejovyzapis.cz/table/2026/3.json": (200, table),
            f"{sources.EIHL_SITE}/": (200, EIHL_GAME + swapped),
        }
    )
    with pytest.raises(RuntimeError, match="two team files"):
        sources.eihl(s)


def test_cba_decrypts_a_live_body_with_the_bundle_key(monkeypatch):
    monkeypatch.delenv("SDV_ASSETS_API_PROXY", raising=False)
    live = (Path(__file__).parent / "fixtures" / "cba_teamList.json").read_text(encoding="utf-8")
    rows = sources.cba(Session({sources.CBA_API: (200, live)}))
    assert len(rows) == 20
    assert (rows[0]["entity_id"], rows[0]["entity_name"]) == ("29136", "北京控股")


def test_del_prefers_the_svg_whichever_comes_first_and_newer_names_win():
    home = (
        '<img alt="Eisbären Berlin" src="/fileadmin/images/teams/2023/team_3.svg" />'
        '<img alt="Eisbären Berlin" src="/fileadmin/_processed_/1/2/csm_team_3_0123abcd.png" />'
    )
    s = Session({
        f"{S3}/de.hokejovyzapis.cz/tables/2025/1.json": (200, DEL_2025),
        f"{S3}/de.hokejovyzapis.cz/tables/2026/1.json": (200, DEL_2026),
        f"{sources.DEL_SITE}/": (200, home),
    })
    assert [(r["entity_id"], r["entity_name"], r["url"]) for r in sources.del_(s)] == [
        ("3", "Eisbären Berlin", f"{sources.DEL_SITE}/fileadmin/images/teams/2023/team_3.svg")]
