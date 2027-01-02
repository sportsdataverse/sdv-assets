"""Fetch every candidate mark, keep the real ones, store them by sha256 and update the manifest.

    uv run python -m sdv_assets.capture            # all sources
    uv run python -m sdv_assets.capture nhl_catalog mlbstatic

Images go to $SDV_ASSETS_STORE (default /mnt/sdv_repos/sdv-assets-store), outside git; scripts/publish.sh
uploads them to DigitalOcean Spaces. The manifest (manifest/marks.csv) keeps one row per mark and image:
a URL whose bytes change gets a new row, and the old row keeps its last_seen date, so history accumulates.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import os
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import requests
from PIL import Image

from sdv_assets import sources

STORE = Path(os.environ.get("SDV_ASSETS_STORE", "/mnt/sdv_repos/sdv-assets-store"))
MANIFEST = Path(__file__).resolve().parent.parent / "manifest"
PUBLIC_BASE = "https://sdv.nyc3.cdn.digitaloceanspaces.com/assets/public/sha256"
WORKERS = int(os.environ.get("SDV_ASSETS_WORKERS", "4"))
# sha256 -> (ext, width, height) for images an earlier run already validated
VALIDATED: dict[str, tuple] = {}

MARK_FIELDS = [
    "level",
    "league",
    "entity_id",
    "entity_name",
    "program",
    "mark_type",
    "variant",
    "valid_from",
    "valid_to",
    "source",
    "url",
]
IMAGE_FIELDS = [
    "sha256",
    "ext",
    "bytes",
    "width",
    "height",
    "archive_url",
    "first_seen",
    "last_seen",
]


def sniff(body: bytes) -> tuple[str | None, int | None, int | None]:
    """Image type and size from the bytes themselves; None when it isn't a usable image.
    Status codes lie: ESPN answers a missing logo with a 1-byte body."""
    if len(body) < 64:
        return None, None, None
    head = body[:512].lstrip()
    if head.startswith(b"<?xml") or head.startswith(b"<svg") or b"<svg" in body[:2048]:
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            return None, None, None
        return ("svg", None, None) if root.tag.endswith("svg") else (None, None, None)
    try:
        img = Image.open(io.BytesIO(body))
        img.verify()
        img = Image.open(io.BytesIO(body))
    except Exception:
        return None, None, None
    w, h = img.size
    if w < 8 or h < 8:
        return None, None, None
    # a fully transparent or single-colour image is a placeholder, not a mark, at any size. Decoding a
    # 4096 px brand-set PNG costs seconds, so fetch() only calls sniff() for images it hasn't validated before.
    extrema = (img if img.mode == "RGBA" else img.convert("RGBA")).getextrema()
    if extrema[3][1] == 0 or (all(lo == hi for lo, hi in extrema[:3]) and extrema[3][0] == extrema[3][1]):
        return None, None, None
    return (
        {"PNG": "png", "JPEG": "jpg", "GIF": "gif", "WEBP": "webp"}.get(
            img.format, img.format.lower()
        ),
        w,
        h,
    )


def fetch(session: requests.Session, url: str) -> dict:
    extra = sources.IMAGE_HOSTS.get(urlsplit(url).hostname)
    unreachable = False
    for attempt in range(4):
        try:
            # an IMAGE_HOSTS host's headers go to that host only: no redirect may carry them elsewhere
            r = session.get(url, headers={**sources.UA, **(extra or {})}, timeout=60, allow_redirects=extra is None)
        except requests.RequestException as e:
            err, unreachable = str(e), isinstance(e, requests.ConnectionError)
        else:
            unreachable = False
            if r.status_code in (429, 500, 502, 503, 504):
                err = f"HTTP {r.status_code}"
            else:
                sha = hashlib.sha256(r.content).hexdigest()
                if r.status_code != 200:
                    ext, w, h = None, None, None
                elif sha in VALIDATED:
                    ext, w, h = VALIDATED[sha]
                else:
                    ext, w, h = sniff(r.content)
                if not ext:
                    return {
                        "url": url,
                        "ok": False,
                        "error": f"HTTP {r.status_code}, not an image ({len(r.content)} B)",
                    }
                path = STORE / "sha256" / sha[:2] / f"{sha}.{ext}"
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(r.content)
                return {
                    "url": url,
                    "ok": True,
                    "sha256": sha,
                    "ext": ext,
                    "bytes": len(r.content),
                    "width": w,
                    "height": h,
                    "archive_url": f"{PUBLIC_BASE}/{sha[:2]}/{sha}.{ext}",
                }
        time.sleep(2**attempt if extra is None else max(2**attempt, sources.IMAGE_DELAY))  # a polite host: never closer
    return {"url": url, "ok": False, "error": err, "unreachable": unreachable}


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda r: tuple(str(r.get(k) or "") for k in fields))
    # Write beside the file, then rename over it, so a killed or failed capture leaves the old manifest whole for the
    # later stages. The dot name keeps a leftover out of the manifest/*.csv glob, git (.gitignore) and stage 20's upload.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")  # per process: two captures never share one
    try:
        with tmp.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def merge_soccer_competitions(path: Path, rows: list[dict]) -> None:
    """Add this run's club-competition memberships to the file. Earlier seasons stay, so it builds a history the way
    marks.csv does; a row seen again replaces the old one (ESPN may rename a competition)."""
    merged = {
        (r["competition"], r["season"], r["team_id"]): r for r in read_csv(path) + rows
    }
    write_csv(path, list(merged.values()), sources.SOCCER_COMPETITION_FIELDS)


def main(names: list[str]) -> None:
    today = dt.date.today().isoformat()
    session = requests.Session()
    for r in read_csv(MANIFEST / "marks.csv"):
        VALIDATED[r["sha256"]] = (r["ext"], int(r["width"]) if r["width"] else None, int(r["height"]) if r["height"] else None)
    chosen = [s for s in sources.SOURCES if not names or s.__name__ in names]

    candidates = []
    broken = []
    for src in chosen:
        # one source's host going down (or a league in its off-season) must not cost every other source's capture:
        # its manifest rows stay as they are, and the run still exits non-zero
        try:
            rows = src(session)
        except sources.PartlyFailed as e:
            print(f"{src.__name__}: PARTLY FAILED ({e})", flush=True)
            rows = e.rows
            broken.append(src.__name__)
        except Exception as e:
            print(f"{src.__name__}: FAILED ({type(e).__name__}: {e})", flush=True)
            traceback.print_exc()
            broken.append(src.__name__)
            continue
        print(f"{src.__name__}: {len(rows)} candidate marks", flush=True)
        candidates += rows
    if sources.soccer_competitions:  # only when espn_soccer ran; a run over other sources leaves the file alone
        merge_soccer_competitions(MANIFEST / "soccer_competitions.csv", sources.soccer_competitions)
    urls = sorted({r["url"] for r in candidates})
    print(f"fetching {len(urls)} unique URLs with {WORKERS} workers", flush=True)

    results = {}
    # hosts that asked for a gentler rate get one request at a time, IMAGE_DELAY apart, and each URL once
    polite = [u for u in urls if urlsplit(u).hostname in sources.IMAGE_HOSTS]
    if polite:
        print(f"fetching {len(polite)} URLs one at a time from {sorted(sources.IMAGE_HOSTS)}", flush=True)
    dead = set()  # hosts that could not be reached this run: don't spend four timeouts on each of their files
    for i, u in enumerate(polite):
        host = urlsplit(u).hostname
        if host in dead:
            results[u] = {"url": u, "ok": False, "error": f"not fetched: {host} was unreachable earlier this run"}
            continue
        if i:
            time.sleep(sources.IMAGE_DELAY)
        results[u] = fetch(session, u)
        if results[u].get("unreachable"):
            dead.add(host)
    rest = [u for u in urls if u not in results]
    with ThreadPoolExecutor(WORKERS) as pool:
        for i, res in enumerate(pool.map(lambda u: fetch(session, u), rest), 1):
            results[res["url"]] = res
            if i % 500 == 0:
                print(f"  {i}/{len(rest)}", flush=True)

    # carry first_seen forward for images already in the manifest; keep rows this run didn't see
    old = read_csv(MANIFEST / "marks.csv")
    first_seen = {(r["url"], r["sha256"]): r["first_seen"] for r in old}
    kept = {
        (
            r["url"],
            r["sha256"],
            r["level"],
            r["league"],
            r["entity_id"],
            r["variant"],
        ): r
        for r in old
    }
    failures = []
    for c in candidates:
        res = results[c["url"]]
        if not res["ok"]:
            failures.append({**c, "error": res["error"], "checked": today})
            continue
        key = (
            c["url"],
            res["sha256"],
            c["level"],
            c["league"],
            c["entity_id"],
            c["variant"],
        )
        kept[key] = {
            **c,
            **res,
            "first_seen": first_seen.get((c["url"], res["sha256"]), today),
            "last_seen": today,
        }

    write_csv(MANIFEST / "marks.csv", list(kept.values()), MARK_FIELDS + IMAGE_FIELDS)
    # a run over some sources keeps the other sources' failures
    failures += [r for r in read_csv(MANIFEST / "failures.csv") if r["url"] not in results]
    write_csv(MANIFEST / "failures.csv", failures, MARK_FIELDS + ["error", "checked"])
    ok = sum(1 for r in results.values() if r["ok"])
    images = len({r["sha256"] for r in results.values() if r["ok"]})
    print(
        f"done: {ok}/{len(urls)} URLs are images ({images} distinct), {len(kept)} manifest rows, "
        f"{len(failures)} candidate rows failed",
        flush=True,
    )
    if broken:
        sys.exit(f"sources that failed: {', '.join(broken)}")


if __name__ == "__main__":
    main(sys.argv[1:])
