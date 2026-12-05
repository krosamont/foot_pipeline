"""Downloading the raw match data.

- FotMob matchDetails JSON (xG, xGOT, colours, line-ups, momentum, stadium...)
- WhoScored matchCentreData (play-by-play events), with an anti-bot cascade:
  curl_cffi (real Chrome TLS) -> Playwright (challenge-aware) when curl_cffi got no real page.
"""
import asyncio
import json
import os
import re

import requests

from .config import FOTMOB_MATCH_PAGE, FOTMOB_URL, HEADERS, WHOSCORED_URL


# keys of the matchDetails API answer; the match web page holds the same ones (plus page-only keys, dropped)
FOTMOB_MATCH_KEYS = ('general', 'header', 'nav', 'ongoing', 'hasPendingVAR', 'content', 'seo')


def fotmob_page_props(url, params=None, timeout=30):
    """The data a FotMob web page is built from (its __NEXT_DATA__ script: props.pageProps).

    Since December 2026 FotMob's API answers 401 (`x-mas-rejected: missing`) without the signed `x-mas` header its
    site computes in the browser; the web pages still embed the same JSON."""
    r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        raise ValueError(f"no __NEXT_DATA__ in {r.url}")
    return json.loads(m.group(1))["props"]["pageProps"]


def fetch_fotmob(match_id):
    """FotMob matchDetails JSON for `match_id`: the API, else (401) the match web page (raises on HTTP errors)."""
    response = requests.get(FOTMOB_URL.format(match_id), headers=HEADERS, timeout=30)
    if response.status_code == 401:
        props = fotmob_page_props(FOTMOB_MATCH_PAGE.format(match_id))
        if str((props.get('general') or {}).get('matchId')) != str(match_id):
            raise ValueError(f"FotMob page of match {match_id} holds match {(props.get('general') or {}).get('matchId')}")
        print("Success! Data retrieved (web page).")
        return {k: props[k] for k in FOTMOB_MATCH_KEYS if k in props}
    response.raise_for_status()
    print("Success! Data retrieved.")
    return response.json()


# ------------------------------------------------------------------------------
# WhoScored
# ------------------------------------------------------------------------------
# Markers telling the REAL page apart from an Incapsula challenge
REAL_PAGE_MARKERS = ("require.config.params", "matchCentreData")
CHALLENGE_MARKERS = ("incapsula", "_incapsula", "request unsuccessful", "unusual traffic")


def looks_like_real_page(html: str) -> bool:
    return bool(html) and any(m in html for m in REAL_PAGE_MARKERS)


def looks_like_challenge(html: str) -> bool:
    low = (html or "").lower()
    return any(m in low for m in CHALLENGE_MARKERS)


# ------------------------------------------------------------------------------
# FALLBACK 1 — curl_cffi: a real Chrome TLS signature (+ optional proxy)
# ------------------------------------------------------------------------------
def fetch_with_curl_cffi(url, proxy=None):
    from curl_cffi import requests as cffi

    proxies = {"http": proxy, "https": proxy} if proxy else None
    session = cffi.Session(impersonate="chrome", headers=HEADERS)
    resp = session.get(url, timeout=25, proxies=proxies)
    resp.raise_for_status()

    if not looks_like_real_page(resp.text):
        raise RuntimeError(
            f"200 response but suspicious content ({len(resp.text)} chars) — probably an Incapsula challenge."
        )
    print(f"[curl_cffi] Success! {len(resp.text)} characters.")
    return resp.text


# ------------------------------------------------------------------------------
# FALLBACK 2 — Playwright async, conscient du challenge Incapsula (+ proxy optionnel)
# ------------------------------------------------------------------------------
async def _fetch_with_playwright_async(url, proxy=None, max_retries=4):
    from playwright.async_api import async_playwright
    try:
        from playwright_stealth import Stealth
        stealth = Stealth()
    except Exception:
        stealth = None

    launch_args = ["--no-sandbox", "--disable-setuid-sandbox", "--disable-blink-features=AutomationControlled"]
    launch_kwargs = {"headless": True, "args": launch_args}
    if proxy:
        launch_kwargs["proxy"] = {"server": proxy}

    async with async_playwright() as p:
        browser = await p.chromium.launch(**launch_kwargs)
        context = await browser.new_context(
            user_agent=HEADERS["User-Agent"],
            viewport={"width": 1366, "height": 768},
            locale="fr-FR",
        )
        page = await context.new_page()
        if stealth is not None:
            try:
                await stealth.apply_stealth_async(page)
            except Exception:
                pass

        html = ""
        for attempt in range(1, max_retries + 1):
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(6000)  # let the challenge JS set its cookies
            html = await page.content()

            if looks_like_real_page(html):
                print(f"[playwright] Real page on attempt {attempt} ({len(html)} chars)")
                break

            print(f"[playwright] Essai {attempt}: challenge probable ({len(html)} car.), reload…")
            await page.wait_for_timeout(4000)
            await page.reload(wait_until="domcontentloaded")
            await page.wait_for_timeout(3000)
            html = await page.content()
            if looks_like_real_page(html):
                print(f"[playwright] Real page after reload, attempt {attempt} ({len(html)} chars)")
                break

        await browser.close()

    if not looks_like_real_page(html):
        raise RuntimeError(
            f"Challenge not solved after {max_retries} attempts ({len(html)} chars) — "
            "datacenter IP block very likely."
        )
    return html


def fetch_with_playwright(url, proxy=None):
    return asyncio.get_event_loop().run_until_complete(
        _fetch_with_playwright_async(url, proxy=proxy)
    )


# ------------------------------------------------------------------------------
# Extraction du blob JS WhoScored (`matchCentreData`)
# ------------------------------------------------------------------------------
def parse_match_centre_data(html):
    if not html:
        return None
    m = re.search(r"require\.config\.params\['args'\]\s*=\s*(\{.*?\});", html, re.DOTALL)
    if not m:
        m = re.search(r"matchCentreData\s*:\s*(\{.*?\}),\s*matchCentreEventTypeJson", html, re.DOTALL)
    if not m:
        print("[parse] Bloc matchCentreData introuvable.")
        return None
    raw = m.group(1)
    raw = re.sub(r"matchId:.*?,", "", raw)  # possible non-JSON keys
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        print("[parse] JSON non parsable directement — nettoyage manuel du blob requis.")
        return raw


# ==============================================================================
# MAIN — Playwright only when curl_cffi got no real page
# ==============================================================================
def fetch_whoscored(match_id, proxy=None):
    """WhoScored matchCentreData for `match_id`: curl_cffi, then Playwright only when curl_cffi got no real page.
    A real page without matchCentreData (match not played, or not covered by WhoScored) is an error at once: another
    way of loading the same page would not find more."""
    url = WHOSCORED_URL.format(match_id)
    try:
        html = fetch_with_curl_cffi(url, proxy)
    except Exception as e:
        print(f"[curl_cffi] Failed: {e}")
        html = None
    if html is None:
        import nest_asyncio
        nest_asyncio.apply()  # asyncio inside an already-running loop (Colab / Jupyter)
        try:
            html = fetch_with_playwright(url, proxy)
        except Exception as e:
            raise RuntimeError(f"WhoScored page not loaded (curl_cffi, then Playwright: {e})") from e
    data = parse_match_centre_data(html)
    if not data:
        raise RuntimeError("WhoScored page without matchCentreData (match not played, or no events on WhoScored)")
    return data


