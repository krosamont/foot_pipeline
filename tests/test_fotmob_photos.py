"""tools/check_fotmob_photos.py on a local DuckDB file, with a fake HTTP session (no network).

Usage: python tests/test_fotmob_photos.py   (or pytest)
"""
import os
import sys
import tempfile

import duckdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import check_fotmob_photos as cp  # noqa: E402


class Response:
    def __init__(self, status, ctype):
        self.status_code, self.headers = status, {'content-type': ctype}


class Session:
    """FotMob as seen on 2026-12-01: 200 image/png with a photo, 403 application/xml without."""
    def __init__(self, with_photo):
        self.with_photo, self.headers, self.asked = with_photo, {}, []

    def head(self, url, **kw):
        fm_id = int(url.rsplit('/', 1)[1].split('.')[0])
        self.asked.append(fm_id)
        return Response(200, 'image/png') if fm_id in self.with_photo else Response(403, 'application/xml')


def base(path):
    con = duckdb.connect(path)
    con.execute('create schema b_intermediate')
    con.execute('create schema z_raw')
    con.execute('create table b_intermediate.int_player_id as select * from (values (1, 1717493), (2, 1888816), (3, null)) '
                't(ws_player_id, fm_player_id)')
    con.close()


def test_photos():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, 'foot.duckdb')
        base(db)
        s = Session({1717493})
        assert cp.main(['--database', db], session=s, pause=0) == 0
        assert sorted(s.asked) == [1717493, 1888816]                     # the null id is not asked
        con = duckdb.connect(db)
        got = dict(con.execute(f'select fm_player_id, has_photo from {cp.TABLE}').fetchall())
        assert got == {1717493: True, 1888816: False}
        # nothing due the next day: exit code 3, no request
        s2 = Session(set())
        con.close()
        assert cp.main(['--database', db], session=s2, pause=0) == 3 and s2.asked == []
        # 8 days later the player without photo is due again (7 days), not the one with a photo (90 days)
        con = duckdb.connect(db)
        con.execute(f"update {cp.TABLE} set checked_at = checked_at - interval 8 day")
        con.close()
        s3 = Session({1888816})                                          # FotMob has added his photo
        assert cp.main(['--database', db], session=s3, pause=0) == 0 and s3.asked == [1888816]
        con = duckdb.connect(db)
        assert con.execute(f'select count(*), bool_and(has_photo) from {cp.TABLE}').fetchone() == (2, True)
        con.close()


def test_no_foot_db_yet():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, 'foot.duckdb')
        duckdb.connect(db).execute('create schema z_raw').close()
        assert cp.main(['--database', db], session=Session(set()), pause=0) == 3


if __name__ == '__main__':
    test_photos()
    test_no_foot_db_yet()
    print('ok')
