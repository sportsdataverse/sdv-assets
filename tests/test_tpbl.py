"""TPBL: the source, and the capture path that fetches its logos with the site's Referer, one at a time.
JSON and HTML are trimmed from the 2026-12-15 live run; fixtures/tpbl_aquas.webp is a live capture (see
fixtures/README.md)."""

import hashlib
import json
import threading
from pathlib import Path

import requests

from sdv_assets import capture, sources

AQUAS = "https://assets.tpbl.basketball/frontend/_nuxt/aquas.CB-Rq9NB.webp"
FIXTURE = Path(__file__).parent / "fixtures" / "tpbl_aquas.webp"
REFERER = "https://tpbl.basketball/"


def _response(status, content):
    r = requests.models.Response()
    r.status_code = status
    r._content = content if isinstance(content, bytes) else content.encode()
    r.encoding = "utf-8"
    return r


def _side(tid, gohoops, name, slug):
    return {
        "id": tid,
        "gohoops_id": gohoops,
        "name": name,
        "is_league": False,
        "meta": {
            "logo": f"https://assets.tpbl.basketball/logos/{slug}.webp",
            "alt_name": slug,
        },
    }


SEASONS = [
    {"id": 3, "gohoops_id": 275, "name": "2026-2027 賽季", "status": "IN_PROGRESS"},  # listed first on purpose
    {"id": 1, "gohoops_id": 101, "name": "2024-2025 賽季", "status": "COMPLETED"},
]
GAMES = {
    1: [
        {
            "id": 6,
            "home_team": _side(4, 942, "新竹御嵿攻城獅", "lioneers"),
            "away_team": _side(8, 946, "臺北台新戰神", "mars"),
        }
    ],
    3: [
        {
            "id": 27535,
            "home_team": _side(6, 944, "新北中信特攻", "dea"),
            "away_team": _side(2, 940, "高雄全家海神", "aquas"),
        },
        {
            "id": 27536,
            "home_team": _side(8, 946, "臺北戰神 (2026)", "mars"),
            "away_team": {
                "id": 1,
                "name": "TPBL",
                "is_league": True,
                "meta": {"alt_name": "tpbl"},
            },
        },
    ],
}
HOME = """
<link nonce="x" rel="prefetch" as="image" type="image/webp" href="https://assets.tpbl.basketball/frontend/_nuxt/bg-aquas.aPAyVuiP.webp">
<link nonce="x" rel="prefetch" as="image" type="image/webp" href="https://assets.tpbl.basketball/frontend/_nuxt/aquas.CB-Rq9NB.webp">
<link nonce="x" rel="prefetch" as="image" type="image/png" href="https://assets.tpbl.basketball/frontend/_nuxt/empty-dreamers.CSDPUMPs.png">
<link nonce="x" rel="prefetch" as="image" type="image/webp" href="https://assets.tpbl.basketball/frontend/_nuxt/mars.BbDWfkG6.webp">
<link nonce="x" rel="prefetch" as="image" type="image/webp" href="https://assets.tpbl.basketball/frontend/_nuxt/tpbl.3KwqZg_H.webp">
"""


def test_tpbl_keys_the_builds_logo_by_tpbl_team_id(monkeypatch):
    monkeypatch.setattr(sources.time, "sleep", lambda _s: None)
    table = {
        f"{sources.TPBL_API}/seasons": json.dumps(SEASONS),
        f"{sources.TPBL_SITE}/": HOME,
    }
    table.update(
        {
            f"{sources.TPBL_API}/seasons/{k}/games": json.dumps(v)
            for k, v in GAMES.items()
        }
    )

    class Session:
        def get(self, url, headers=None, **_):
            assert "Referer" not in (headers or {}), (
                "the Referer goes only on TPBL image fetches"
            )
            return _response(200, table[url])

    rows = sources.tpbl(Session())
    # 4 (lioneers) and 6 (dea) have no file in this build; the league's own side is not a team
    assert [
        (r["entity_id"], r["entity_name"], r["url"], r["source"], r["league"])
        for r in rows
    ] == [
        ("2", "高雄全家海神", AQUAS, "tpbl", "tpbl"),
        (
            "8",
            "臺北戰神 (2026)",
            "https://assets.tpbl.basketball/frontend/_nuxt/mars.BbDWfkG6.webp",
            "tpbl",
            "tpbl",
        ),
    ]


class RefererGate:
    """Serves the live TPBL capture only to a request carrying tpbl.basketball's Referer (403 otherwise)."""

    def __init__(self):
        self.asked = []

    def get(self, url, headers=None, **_):
        self.asked.append((url, dict(headers or {})))
        if (headers or {}).get("Referer") != REFERER:
            return _response(
                403, b'<?xml version="1.0"?><Error><Code>AccessDenied</Code></Error>'
            )
        return _response(200, FIXTURE.read_bytes())


def test_capture_fetches_a_tpbl_logo_with_the_referer_into_the_store(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(capture, "STORE", tmp_path)
    res = capture.fetch(RefererGate(), AQUAS)
    sha = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert res["ok"], res
    assert (res["sha256"], res["ext"], res["width"], res["height"]) == (
        sha,
        "webp",
        500,
        500,
    )
    assert (
        tmp_path / "sha256" / sha[:2] / f"{sha}.webp"
    ).read_bytes() == FIXTURE.read_bytes()
    assert (
        res["archive_url"] == f"{capture.PUBLIC_BASE}/{sha[:2]}/{sha}.webp"
    )  # served from our CDN, not theirs


def test_no_other_host_gets_the_referer(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "STORE", tmp_path)
    gate = RefererGate()
    assert not capture.fetch(
        gate, "https://image.cbaleague.com/cbaleague/teamlogo/300x300/29136_300.png"
    )["ok"]
    assert "Referer" not in gate.asked[0][1]


def test_capture_fetches_tpbl_images_once_each_one_at_a_time(tmp_path, monkeypatch):
    urls = [AQUAS, "https://assets.tpbl.basketball/frontend/_nuxt/mars.BbDWfkG6.webp"]

    def src(_session):
        return [
            sources.row("team", "tpbl", i, "x", u, "tpbl")
            for i, u in enumerate(urls + urls)
        ] + [sources.row("team", "x", 9, "X", "https://img.example/9.png", "x")]

    fetched, sleeps = [], []
    monkeypatch.setattr(capture, "MANIFEST", tmp_path)
    monkeypatch.setattr(sources, "SOURCES", [src])
    monkeypatch.setattr(capture.time, "sleep", sleeps.append)
    monkeypatch.setattr(
        capture,
        "fetch",
        lambda _s, url: (
            fetched.append((url, threading.current_thread()))
            or {"url": url, "ok": False, "error": "HTTP 404, not an image (9 B)"}
        ),
    )
    capture.main([])
    tpbl = [(u, t) for u, t in fetched if "tpbl" in u]
    assert sorted(u for u, _t in tpbl) == sorted(
        urls
    )  # each once, though two rows name each
    assert {t for _u, t in tpbl} == {threading.main_thread()}  # not in the worker pool
    assert sleeps == [sources.IMAGE_DELAY]  # spaced
    assert [u for u, _t in fetched if "tpbl" not in u] == ["https://img.example/9.png"]


def test_the_tpbl_source_is_registered():
    assert sources.tpbl in sources.SOURCES
    assert sources.IMAGE_HOSTS == {"assets.tpbl.basketball": {"Referer": REFERER}}


def test_the_fixture_matches_its_provenance_note():
    # tests/fixtures/README.md: captured 2026-12-15T22:43Z from this URL with the Referer
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == (
        "38b951b3605cd012c00251a3432db0cc133229789e0205a253b470ce131683c9"
    )


def test_a_dead_tpbl_host_costs_one_url_not_every_one(tmp_path, monkeypatch):
    urls = [AQUAS, "https://assets.tpbl.basketball/frontend/_nuxt/mars.BbDWfkG6.webp"]
    monkeypatch.setattr(capture, "MANIFEST", tmp_path)
    monkeypatch.setattr(sources, "SOURCES", [lambda _s: [sources.row("team", "tpbl", i, "x", u, "tpbl")
                                                        for i, u in enumerate(urls)]])
    monkeypatch.setattr(capture.time, "sleep", lambda _s: None)
    asked = []

    class Down:
        def get(self, url, **_):
            asked.append(url)
            raise requests.ConnectionError("connect timeout")

    monkeypatch.setattr(capture.requests, "Session", Down)
    capture.main([])
    assert asked == [AQUAS] * 4  # fetch's four attempts at the first file, none at the second
    errors = {r["url"]: r["error"] for r in capture.read_csv(tmp_path / "failures.csv")}
    assert errors == {AQUAS: "connect timeout",
                      urls[1]: "not fetched: assets.tpbl.basketball was unreachable earlier this run"}


def test_a_file_that_fails_with_a_status_does_not_skip_the_hosts_other_files(tmp_path, monkeypatch):
    urls = [AQUAS, "https://assets.tpbl.basketball/frontend/_nuxt/mars.BbDWfkG6.webp"]
    monkeypatch.setattr(capture, "MANIFEST", tmp_path)
    monkeypatch.setattr(sources, "SOURCES", [lambda _s: [sources.row("team", "tpbl", i, "x", u, "tpbl")
                                                        for i, u in enumerate(urls)]])
    monkeypatch.setattr(capture.time, "sleep", lambda _s: None)
    monkeypatch.setattr(capture.requests, "Session", RefererGate)
    gate_asked = []
    monkeypatch.setattr(RefererGate, "get", lambda self, url, headers=None, **_: gate_asked.append(url) or
                        _response(404, b"gone"))
    capture.main([])
    assert gate_asked == urls


def test_a_slug_that_moved_to_a_new_team_id_keeps_only_the_newest(monkeypatch):
    monkeypatch.setattr(sources.time, "sleep", lambda _s: None)
    games = {1: [{"id": 1, "home_team": _side(5, 943, "桃園雲豹 (old)", "aquas"), "away_team": _side(8, 946, "戰神", "mars")}],
             3: [{"id": 2, "home_team": _side(2, 940, "高雄全家海神", "aquas"), "away_team": _side(8, 946, "戰神", "mars")}]}
    table = {f"{sources.TPBL_API}/seasons": json.dumps(SEASONS), f"{sources.TPBL_SITE}/": HOME}
    table.update({f"{sources.TPBL_API}/seasons/{k}/games": json.dumps(v) for k, v in games.items()})

    class Session:
        def get(self, url, **_):
            return _response(200, table[url])

    assert [r["entity_id"] for r in sources.tpbl(Session())] == ["2", "8"]


def test_a_retry_to_a_polite_host_keeps_the_spacing(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "STORE", tmp_path)
    sleeps = []
    monkeypatch.setattr(capture.time, "sleep", sleeps.append)
    answers = [_response(503, b"busy"), _response(200, FIXTURE.read_bytes())]

    class Busy:
        def get(self, url, **_):
            return answers.pop(0)

    assert capture.fetch(Busy(), AQUAS)["ok"]
    assert sleeps == [sources.IMAGE_DELAY]  # not the 1 s the first backoff step would give
