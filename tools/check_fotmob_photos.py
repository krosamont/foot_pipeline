"""Does FotMob have a photo of each player? -> z_raw.fotmob_player_photo (one row per FotMob id, the latest check).

FotMob's photo URL is built from the player's id (images.fotmob.com/image_resources/playerimages/<id>.png), whether or
not FotMob has a photo: without one it answers 403 (a 263-byte XML error, e.g. Mamadou Koné, Lorient, 2026-27). foot_db's
int_player used that URL for every player with a FotMob id, so such players had no photo at all. With this table it
takes FotMob's photo only when has_photo, else Transfermarkt's.

    python tools/check_fotmob_photos.py              (ids never checked first, then the checks due; at most --limit)
    python tools/check_fotmob_photos.py --limit 50   (test)

Which ids: every fm_player_id of foot_db's b_intermediate.int_player_id. A check is due again after 7 days for a player
without photo (FotMob adds them), after 90 days for one with a photo. One HEAD request per id, PAUSE seconds apart; the
database is opened only to read the ids and to write each block of rows (never during the requests). Each block is one
transaction: delete the rows of its ids, insert the new ones.
Exit code 0 = rows written (dbt build worth running), 3 = nothing to check.
"""
import argparse
import os
import sys
import time
from datetime import datetime

import duckdb
import requests

DATABASE = os.environ.get('FOOT_DB', os.path.expanduser('~/data/foot.duckdb'))
TABLE = 'z_raw.fotmob_player_photo'
URL = 'https://images.fotmob.com/image_resources/playerimages/{}.png'
HEADERS = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36'}
AGAIN_WITHOUT, AGAIN_WITH = 7, 90   # days before a check is due again
PAUSE = 0.2
BLOCK = 500
COLUMNS = ('fm_player_id BIGINT, photo_url VARCHAR, http_status INTEGER, content_type VARCHAR, has_photo BOOLEAN, '
           'checked_at TIMESTAMP, _loaded_at TIMESTAMP')


def ids_to_check(con, limit):
    """The FotMob ids never checked, then the due checks (oldest first)."""
    con.execute(f'create table if not exists {TABLE} ({COLUMNS})')
    if not con.execute("select count(*) from information_schema.tables where table_schema = 'b_intermediate' "
                       "and table_name = 'int_player_id'").fetchone()[0]:
        return []   # foot_db not built yet
    return [r[0] for r in con.execute(f"""
        select ids.fm_player_id
        from (select distinct fm_player_id from b_intermediate.int_player_id where fm_player_id is not null) as ids
        left join {TABLE} as p on ids.fm_player_id = p.fm_player_id
        where p.fm_player_id is null
           or p.checked_at < now() - to_days(case when p.has_photo then {AGAIN_WITH} else {AGAIN_WITHOUT} end)
        order by p.checked_at nulls first, ids.fm_player_id
        limit {int(limit)}""").fetchall()]


def check(session, fm_id):
    """One HEAD request: the row of the table (a network error -> status null, has_photo null: checked again next time)."""
    url = URL.format(fm_id)
    try:
        r = session.head(url, timeout=15, allow_redirects=True)
        status, ctype = r.status_code, r.headers.get('content-type')
        has = status == 200 and (ctype or '').startswith('image/')
    except requests.RequestException:
        status, ctype, has = None, None, None
    return (fm_id, url, status, ctype, has, datetime.now())


def write(con, rows):
    now = datetime.now()
    con.execute('begin')
    con.execute(f'delete from {TABLE} where fm_player_id in (select unnest(?))', [[r[0] for r in rows]])
    con.executemany(f'insert into {TABLE} values (?, ?, ?, ?, ?, ?, ?)', [(*r, now) for r in rows])
    con.execute('commit')


def main(argv=None, session=None, pause=PAUSE):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--limit', type=int, default=3000, help='at most this many ids per run (default 3000, ~10 min)')
    ap.add_argument('--database', default=DATABASE, help='DuckDB file (default: $FOOT_DB or ~/data/foot.duckdb)')
    a = ap.parse_args(argv)
    con = duckdb.connect(a.database)
    todo = ids_to_check(con, a.limit)
    con.close()
    print(f'[photos] {len(todo)} FotMob ids to check', flush=True)
    if not todo:
        return 3
    session = session or requests.Session()
    session.headers.update(HEADERS)
    t0, found, failed = time.time(), 0, 0
    for k in range(0, len(todo), BLOCK):
        rows = []
        for fm_id in todo[k:k + BLOCK]:
            rows.append(check(session, fm_id))
            time.sleep(pause)
        con = duckdb.connect(a.database)
        write(con, rows)
        con.close()
        found += sum(1 for r in rows if r[4])
        failed += sum(1 for r in rows if r[4] is None)
        print(f'[photos] {min(k + BLOCK, len(todo))}/{len(todo)} checked ({time.time() - t0:.0f} s)', flush=True)
    print(f'[photos] {found} with a photo, {len(todo) - found - failed} without, {failed} network errors', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
