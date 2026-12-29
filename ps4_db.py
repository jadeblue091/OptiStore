"""Local PS4 catalog DB (SQLite), seeded from SuperPSX + archive.org data.

Purpose: when the SuperPSX scraper is built, it can ask this DB whether a
page / link / title is already known and skip re-scraping it.

Seed sources (repo root):
  export_with_covers.json  - SuperPSX PS4 records (game pages + release links)
  games.json               - archive.org "PS4 FPKG Collection" .pkg entries

Usage:
  python3 ps4_db.py seed                      # rebuild ps4.db from scratch
  python3 ps4_db.py stats
  python3 ps4_db.py check-page <url>          # exit 0 = seen, 1 = new
  python3 ps4_db.py check-link <url>          # exit 0 = seen, 1 = new
  python3 ps4_db.py check-title "<title>"     # exit 0 = seen, 1 = new

Scraper integration (importable):
  from ps4_db import connect, page_seen, link_seen, game_seen_by_title
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "ps4.db"
SUPERP_SX_JSON = ROOT / "export_with_covers.json"
GAMES_JSON = ROOT / "games.json"

SCHEMA = """
CREATE TABLE games (
    id INTEGER PRIMARY KEY,
    norm_title TEXT NOT NULL,
    title TEXT NOT NULL,
    title_id TEXT DEFAULT '',
    poster_url TEXT DEFAULT '',
    source TEXT NOT NULL,
    source_page_url TEXT DEFAULT '',
    first_seen_at TEXT DEFAULT '',
    last_seen_at TEXT DEFAULT '',
    raw_json TEXT DEFAULT ''
);
CREATE INDEX idx_games_norm_title ON games(norm_title);
CREATE INDEX idx_games_source_page ON games(source_page_url);

CREATE TABLE pages (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    kind TEXT DEFAULT '',
    game_id INTEGER REFERENCES games(id),
    source TEXT NOT NULL,
    checked_at TEXT DEFAULT '',
    status TEXT DEFAULT 'seen'
);

CREATE TABLE release_links (
    id INTEGER PRIMARY KEY,
    game_id INTEGER REFERENCES games(id),
    url TEXT NOT NULL,
    host TEXT DEFAULT '',
    region TEXT DEFAULT '',
    kind TEXT DEFAULT '',
    firmware TEXT DEFAULT '',
    version TEXT DEFAULT '',
    title_id TEXT DEFAULT '',
    label TEXT DEFAULT '',
    source_url TEXT DEFAULT '',
    source_section TEXT DEFAULT '',
    evidence TEXT DEFAULT '',
    source TEXT NOT NULL,
    first_seen_at TEXT DEFAULT '',
    last_seen_at TEXT DEFAULT '',
    raw_json TEXT DEFAULT ''
);
CREATE INDEX idx_release_links_url ON release_links(url);
CREATE INDEX idx_release_links_game ON release_links(game_id);

CREATE TABLE archive_entries (
    id INTEGER PRIMARY KEY,
    game_id INTEGER REFERENCES games(id),
    url TEXT NOT NULL UNIQUE,
    archive_item TEXT DEFAULT '',
    filename TEXT DEFAULT '',
    version TEXT DEFAULT '',
    size_bytes INTEGER,
    min_fw TEXT DEFAULT '',
    region_tag TEXT DEFAULT '',
    first_seen_at TEXT DEFAULT '',
    raw_json TEXT DEFAULT ''
);
"""


def norm_title(title: str) -> str:
    s = re.sub(r"\[[^\]]*\]", " ", title or "")
    s = re.sub(r"\bPS4\b", " ", s, flags=re.I)
    s = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return re.sub(r"\s+", " ", s)


def clean_title(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]", " ", title or "")).strip()


def host_of(url: str) -> str:
    try:
        return urlparse(url).netloc
    except Exception:
        return ""


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def page_seen(conn: sqlite3.Connection, url: str) -> bool:
    return conn.execute("SELECT 1 FROM pages WHERE url=?", (url,)).fetchone() is not None


def link_seen(conn: sqlite3.Connection, url: str) -> bool:
    return conn.execute("SELECT 1 FROM release_links WHERE url=?", (url,)).fetchone() is not None


def game_seen_by_title(conn: sqlite3.Connection, title: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM games WHERE norm_title=?", (norm_title(title),)
    ).fetchone() is not None


def seed(db_path: Path = DB_PATH) -> dict:
    export = json.loads(SUPERP_SX_JSON.read_text(encoding="utf-8"))
    records = export.get("records") or []
    seed_ts = export.get("updated_at") or ""
    games_data = json.loads(GAMES_JSON.read_text(encoding="utf-8")).get("DATA") or {}

    if db_path.exists():
        db_path.unlink()
    conn = connect(db_path)
    conn.executescript(SCHEMA)
    cur = conn.cursor()

    game_by_norm: dict[str, int] = {}
    n_pages = n_links = 0

    for rec in records:
        links = rec.get("release_links") or []
        tids = [l.get("title_id") for l in links if l.get("title_id")]
        title_id = max(set(tids), key=tids.count) if tids else ""
        checked = rec.get("checked_at") or seed_ts
        cur.execute(
            "INSERT INTO games (norm_title,title,title_id,poster_url,source,source_page_url,first_seen_at,last_seen_at,raw_json)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (norm_title(rec.get("name", "")), rec.get("name", ""), title_id,
             rec.get("cover_image", ""), "SuperPSX", rec.get("page_url", ""),
             checked, checked, json.dumps(rec, ensure_ascii=False)),
        )
        gid = cur.lastrowid
        game_by_norm.setdefault(norm_title(rec.get("name", "")), gid)

        page_urls = [(rec.get("page_url", ""), "game_page")]
        page_urls += [(u, "download_page") for u in (rec.get("download_pages") or [])]
        for url, kind in page_urls:
            if url:
                cur.execute(
                    "INSERT OR IGNORE INTO pages (url,kind,game_id,source,checked_at) VALUES (?,?,?,?,?)",
                    (url, kind, gid, "SuperPSX", checked),
                )
                n_pages += cur.rowcount

        for l in links:
            cur.execute(
                "INSERT INTO release_links (game_id,url,host,region,kind,firmware,version,title_id,label,source_url,source_section,evidence,source,first_seen_at,last_seen_at,raw_json)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (gid, l.get("url", ""), host_of(l.get("url", "")), l.get("region", ""),
                 l.get("kind", ""), l.get("firmware", ""), l.get("version", ""),
                 l.get("title_id", ""), l.get("source_label", ""), l.get("source_url", ""),
                 l.get("source_section", ""), l.get("evidence", ""), "SuperPSX",
                 checked, checked, json.dumps(l, ensure_ascii=False)),
            )
            n_links += 1

    merged = created = 0
    for url, v in games_data.items():
        parts = urlparse(url).path.split("/")
        item = parts[2] if len(parts) > 2 else ""
        fname = unquote(parts[-1]) if parts else ""
        m = re.search(r"\[(US|EU|JP)\]", v.get("name", ""))
        region_tag = m.group(1) if m else v.get("region", "")
        gid = game_by_norm.get(norm_title(v.get("name", "")))
        if gid is None:
            cur.execute(
                "INSERT INTO games (norm_title,title,title_id,poster_url,source,source_page_url,first_seen_at,last_seen_at,raw_json)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (norm_title(v.get("name", "")), clean_title(v.get("name", "")), "",
                 v.get("cover_url", ""), "archive.org", f"https://archive.org/details/{item}",
                 seed_ts, seed_ts, json.dumps(v, ensure_ascii=False)),
            )
            gid = cur.lastrowid
            game_by_norm[norm_title(v.get("name", ""))] = gid
            created += 1
        else:
            merged += 1
        cur.execute(
            "INSERT OR IGNORE INTO archive_entries (game_id,url,archive_item,filename,version,size_bytes,min_fw,region_tag,first_seen_at,raw_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (gid, url, item, fname, v.get("version", ""), v.get("size"),
             v.get("min_fw", ""), region_tag, seed_ts, json.dumps(v, ensure_ascii=False)),
        )
        cur.execute(
            "INSERT INTO release_links (game_id,url,host,region,kind,version,label,source,first_seen_at,last_seen_at,raw_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (gid, url, host_of(url), region_tag, "base", v.get("version", ""),
             "archive.org - " + fname, "archive.org", seed_ts, seed_ts,
             json.dumps({"url": url, **v}, ensure_ascii=False)),
        )
        n_links += 1

    conn.commit()
    stats = dict(conn.execute(
        "SELECT (SELECT COUNT(*) FROM games) games,"
        " (SELECT COUNT(*) FROM pages) pages,"
        " (SELECT COUNT(*) FROM release_links) release_links,"
        " (SELECT COUNT(*) FROM archive_entries) archive_entries"
    ).fetchone())
    stats.update({"superpsx_records": len(records), "archive_merged": merged,
                  "archive_new_games": created, "seeded_links": n_links})
    conn.close()
    return stats


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "seed":
        print(json.dumps(seed(), indent=1))
        return 0
    if cmd == "stats":
        conn = connect()
        for t in ("games", "pages", "release_links", "archive_entries"):
            print(t, conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
        print("by source:")
        for r in conn.execute("SELECT source, COUNT(*) FROM games GROUP BY source"):
            print(" ", r[0], r[1])
        conn.close()
        return 0
    if cmd in ("check-page", "check-link", "check-title") and len(argv) >= 3:
        conn = connect()
        fn = {"check-page": page_seen, "check-link": link_seen,
              "check-title": game_seen_by_title}[cmd]
        seen = fn(conn, argv[2])
        conn.close()
        print("seen" if seen else "new")
        return 0 if seen else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))