"""WhoScored match ids from WhoScored's own calendar, linked to the FotMob calendar — instead of page exports or of
loading match pages one by one.

A competition's calendar takes 3 kinds of request (curl_cffi, Chrome fingerprint), each cached on disk:
  1. a season page  /regions/<r>/tournaments/<t>/seasons/<s>  -> the menus `seasons` (every season id) and `stages`
     (regular season, play-offs, relegation group...; their links are HTML-escaped: &#47; for /);
  2. the calendar of a stage for a month  /tournaments/<stage>/data/?d=<yyyymm>&isAggregate=false  (JSON, the AJAX call
     of the Fixtures tab; needs Referer + X-Requested-With) -> every match of that month: id, kick-off, teams, score.
The matches are then linked to the FotMob calendar (pmd.fixtures): same two teams (pmd.whoscored_fixtures._team_sim,
>= 1.6) within 2 days, each FotMob match once.

Two modes:
  --missing (default) only the months where FotMob has played matches without a WhoScored id in
                      data/fixtures/whoscored_fixtures.csv (a handful of requests per season);
  --all               every month of the season (the whole schedule, as a page export would give).
One request every --wait seconds (default 30); a refused answer (status, anti-bot page) stops the run, and a rerun
reads what is already in the cache (data/fixtures/whoscored_cache/).

Command line (the URL of the competition on WhoScored: any of its pages):
    python -m pmd.whoscored_calendar https://www.whoscored.com/regions/225/tournaments/17/seasons/8313/turkey-super-lig \\
        --league super-lig --seasons 2020/2021 2021/2022
Output: data/fixtures/whoscored_links_calendar_<league>.csv (columns of whoscored_fixtures.csv + stage), read by
tools/run_missing.py like the other whoscored_links_*.csv files.
"""
import argparse
import html
import json
import os
import re
import sys
import time

import pandas as pd

from .fixtures import LEAGUES, league_fixtures
from .whoscored_fixtures import _team_sim

SITE = 'https://www.whoscored.com'
COMPETITION_URL = re.compile(r'/regions/(\d+)/tournaments/(\d+)', re.I)


class Client:
    """GET with a fixed pace and a disk cache; stops on a refused answer."""

    def __init__(self, cache_dir, wait=30.0):
        from curl_cffi import requests as cr
        self.cr, self.cache, self.wait, self.last = cr, cache_dir, wait, 0.0
        os.makedirs(cache_dir, exist_ok=True)

    def get(self, url, name, referer=None):
        path = os.path.join(self.cache, name)
        if os.path.exists(path):
            return open(path, encoding='utf-8').read()
        pause = self.wait - (time.monotonic() - self.last)
        if pause > 0:
            time.sleep(pause)
        headers = {'Referer': referer, 'X-Requested-With': 'XMLHttpRequest',
                   'Accept': 'application/json, text/javascript, */*; q=0.01'} if referer else {}
        resp = self.cr.get(url, impersonate='chrome', timeout=40, headers=headers)
        self.last = time.monotonic()
        text = resp.text
        if resp.status_code != 200 or len(text) < 500 or 'incapsula' in text[:5000].lower():
            sys.exit(f'[calendar] refused ({resp.status_code}, {len(text)} chars): {url} — stopped; rerun later (cache kept)')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        print(f'[calendar] {url}', flush=True)
        return text


def seasons(client, region, tournament, season_id=None):
    """{'2020/2021': season id} from the `seasons` menu of a season page (any season of the competition)."""
    url = f'{SITE}/regions/{region}/tournaments/{tournament}' + (f'/seasons/{season_id}' if season_id else '')
    page = html.unescape(client.get(url, f'competition_{region}_{tournament}.html'))
    menu = re.search(r'id="seasons".*?</select>', page, re.S)
    found = re.findall(r'Seasons/(\d+)[^"]*"[^>]*>\s*(\d{4}/\d{4})\s*<', menu.group(0) if menu else '', re.I)
    if not found:   # a tournament page may show no menu: then the season page it links to has it
        s = re.search(r'/seasons/(\d+)', page, re.I)
        if s and not season_id:
            return seasons(client, region, tournament, s.group(1))
    return {name: sid for sid, name in found}


def stages(client, region, tournament, season_id):
    """[(stage id, stage name)] of a season: regular season, play-offs, etc. (one stage when the menu is absent)."""
    page = html.unescape(client.get(f'{SITE}/regions/{region}/tournaments/{tournament}/seasons/{season_id}',
                                    f'season_{season_id}.html'))
    menu = re.search(r'id="stages".*?</select>', page, re.S)
    if menu:
        return re.findall(r'Stages/(\d+)[^"]*"[^>]*>\s*([^<]+?)\s*<', menu.group(0), re.I)
    return [(s, '') for s in dict.fromkeys(re.findall(rf'/seasons/{season_id}/stages/(\d+)', page, re.I))]


def calendar(client, region, tournament, season_id, months):
    """Every WhoScored match of the season's stages in `months` (yyyymm): one row per match."""
    rows = []
    for stage, stage_name in stages(client, region, tournament, season_id):
        referer = f'{SITE}/regions/{region}/tournaments/{tournament}/seasons/{season_id}/stages/{stage}/fixtures'
        for month in months:
            data = json.loads(client.get(f'{SITE}/tournaments/{stage}/data/?d={month}&isAggregate=false',
                                         f'data_{stage}_{month}.json', referer))
            for t in data.get('tournaments', []):
                for m in t.get('matches', []):
                    rows.append({'whoscored_match_id': int(m['id']), 'stage': t.get('stageName') or stage_name,
                                 'kickoff': m['startTime'], 'home': m['homeTeamName'], 'away': m['awayTeamName'],
                                 'home_team_id': m.get('homeTeamId'), 'away_team_id': m.get('awayTeamId'),
                                 'home_score': m.get('homeScore'), 'away_score': m.get('awayScore'),
                                 'status': m.get('status')})
    cols = ['whoscored_match_id', 'stage', 'kickoff', 'home', 'away', 'home_team_id', 'away_team_id', 'home_score',
            'away_score', 'status']
    return pd.DataFrame(rows, columns=cols).drop_duplicates('whoscored_match_id')


def link(ws, fm, taken=()):
    """WhoScored calendar rows -> FotMob match ids: same two teams (>= 1.6), kick-off within 2 days, each once."""
    fm = fm.copy()
    fm['day'] = pd.to_datetime(fm['date_utc'], utc=True, format='ISO8601').dt.tz_localize(None).dt.normalize()
    used, out = set(map(int, taken)), []
    for _, w in ws.iterrows():
        day = pd.Timestamp(w['kickoff'][:10])
        c = fm[~fm['match_id'].astype(int).isin(used) & ((fm['day'] - day).abs() <= pd.Timedelta(days=2))]
        best = max(((_team_sim(w['home'], f['home']) + _team_sim(w['away'], f['away']), f) for _, f in c.iterrows()),
                   key=lambda x: x[0], default=(0, None))
        if best[0] >= 1.6:
            used.add(int(best[1]['match_id']))
            out.append((int(best[1]['match_id']), best[1]['match_url'], round(best[0], 2)))
        else:
            out.append((None, None, None))
    ws = ws.copy()
    ws['fotmob_match_id'] = pd.array([o[0] for o in out], dtype='Int64')
    ws['fotmob_match_url'] = [o[1] for o in out]
    ws['similarity'] = [o[2] for o in out]
    return ws


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('url', help='any WhoScored page of the competition (/regions/<r>/tournaments/<t>...)')
    ap.add_argument('--league', required=True, choices=list(LEAGUES), help='pmd.fixtures slug (FotMob calendar)')
    ap.add_argument('--seasons', nargs='+', required=True, help='like 2020/2021')
    ap.add_argument('--all', action='store_true', help='every month of the season, not only the months with missing matches')
    ap.add_argument('--wait', type=float, default=30.0, help='seconds between two requests (default 30)')
    ap.add_argument('--fixtures', default=os.path.join('data', 'fixtures'))
    a = ap.parse_args(argv)

    m = COMPETITION_URL.search(a.url)
    if not m:
        ap.error('the URL must contain /regions/<id>/tournaments/<id>')
    region, tournament = m.groups()
    client = Client(os.path.join(a.fixtures, 'whoscored_cache'), a.wait)
    name = LEAGUES[a.league][1]
    known_path = os.path.join(a.fixtures, 'whoscored_fixtures.csv')
    known = pd.read_csv(known_path) if os.path.exists(known_path) else pd.DataFrame(columns=['whoscored_match_id', 'fotmob_match_id', 'competition', 'season'])
    ids = seasons(client, region, tournament)
    frames = []
    for season in a.seasons:
        if season not in ids:
            print(f'[calendar] {season}: not in the seasons menu ({", ".join(ids)})'); continue
        fm = league_fixtures(a.league, season, 0, 1000)
        played = fm[fm['finished'] == True]   # noqa: E712
        mine = known[(known['competition'] == name) & (known['season'].astype(str) == season)]
        target = played if a.all else played[~played['match_id'].astype(int).isin(set(mine['fotmob_match_id'].dropna().astype(int)))]
        if not len(target):
            print(f'[calendar] {name} {season}: nothing missing'); continue
        months = sorted(set(pd.to_datetime(target['date_utc'], utc=True, format='ISO8601').dt.strftime('%Y%m')))
        ws = calendar(client, region, tournament, ids[season], months)
        ws = ws[~ws['whoscored_match_id'].isin(set(known['whoscored_match_id'].astype(int)))]   # already listed
        ws = link(ws, target, taken=mine['fotmob_match_id'].dropna())
        print(f'[calendar] {name} {season}: {len(target)} FotMob matches to find, {ws["fotmob_match_id"].notna().sum()} found '
              f'({len(months)} months, stages: {", ".join(sorted(set(ws["stage"])) or ["-"])})')
        ws = ws[ws['fotmob_match_id'].notna()]
        ws['date'] = ws['kickoff'].str[:10]
        ws['competition'], ws['competition_slug'], ws['season'] = name, a.league, season
        ws['played'] = ws['home_score'].notna() & ws['away_score'].notna()
        ws['match_url'] = SITE + '/matches/' + ws['whoscored_match_id'].astype(str) + '/live'
        frames.append(ws)
    if not frames:
        return 0
    out = pd.concat(frames, ignore_index=True)
    path = os.path.join(a.fixtures, f'whoscored_links_calendar_{a.league}.csv')
    if os.path.exists(path):   # earlier runs: keep their rows, the new ones win
        old = pd.read_csv(path)
        out = pd.concat([old[~old['whoscored_match_id'].isin(out['whoscored_match_id'])], out], ignore_index=True)
    cols = ['whoscored_match_id', 'date', 'competition', 'competition_slug', 'season', 'stage', 'home', 'away',
            'home_team_id', 'away_team_id', 'home_score', 'away_score', 'played', 'match_url', 'fotmob_match_id',
            'fotmob_match_url', 'similarity']
    out[cols].to_csv(path, index=False)
    print(f'[calendar] {len(out)} matches -> {path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
