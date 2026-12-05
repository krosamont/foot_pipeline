"""Matches not played on the pitch, and the raw cache (pmd.run), without network.

Usage: python tests/test_not_played.py   (or pytest)
"""
import os
import sys
import tempfile

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from pmd import fetch  # noqa: E402
from pmd.run import _cached, not_played  # noqa: E402

AWARDED = {'header': {'status': {'finished': True, 'awarded': True, 'cancelled': False,
                                 'reason': {'short': 'AW', 'long': 'Awarded win'}}}}   # Gaziantep - Galatasaray, 05/03/2023


def test_not_played():
    assert not_played(AWARDED) == 'Awarded win'
    assert not_played({'header': {'status': {'cancelled': True}}}) == 'cancelled'
    assert not_played({'header': {'status': {'finished': True, 'awarded': False}}}) is None
    assert not_played({'header': None}) is None


def test_cache_keeps_no_empty_file():
    with tempfile.TemporaryDirectory() as d:
        try:
            _cached(d, 'whoscored.json', lambda: pd.DataFrame({'a': [1]}))
        except TypeError:
            pass
        assert not os.path.exists(os.path.join(d, 'whoscored.json'))
        open(os.path.join(d, 'old.json'), 'w').close()   # an empty file left by an older version: fetched again
        assert _cached(d, 'old.json', lambda: {'events': []}) == {'events': []}
        assert _cached(d, 'old.json', lambda: None) == {'events': []}


def test_page_without_match_centre_data():
    fetch.fetch_with_curl_cffi, real = (lambda url, proxy=None: '<html>' + 'x' * 2000 + '</html>'), fetch.fetch_with_curl_cffi
    try:
        fetch.fetch_whoscored('1678288')
        raise AssertionError('no error')
    except RuntimeError as e:
        assert 'without matchCentreData' in str(e)
    finally:
        fetch.fetch_with_curl_cffi = real


if __name__ == '__main__':
    test_not_played()
    test_cache_keeps_no_empty_file()
    test_page_without_match_centre_data()
    print('ok')
