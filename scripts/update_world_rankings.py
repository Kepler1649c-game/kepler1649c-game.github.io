"""Collect public, rendered Japan Battle League parties without player identities.

Uses the same World / Battle League view as a visitor to tamamo.dev.
If that public view cannot be loaded, uses Maintenance Mori's documented
arena API instead (currently 20 entries, not 100). Cached character names
are sufficient when the character-list page is unavailable.
Requires: pip install playwright; python -m playwright install --with-deps chromium
Optional WORLD_NUMBERS=154,155 limits a manual diagnostic run.
"""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import re

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / "world-party-rankings.json"
BASE = "https://tamamo.dev"

# Deliberately return only character IDs. Never serialize player links/text/IDs.
READ_PARTIES = r"""() => Array.from(document.querySelectorAll('a[href*="PlayerInfo?"]'))
 .slice(0,100).map(a => Array.from(a.querySelectorAll('img[src*="CharacterIcon/"]'))
 .map(i => Number((i.getAttribute('src').match(/CHR_(\d+)/)||[])[1])))"""
READ_CHARACTERS = r"""() => Object.fromEntries(Array.from(
 document.querySelectorAll('a[href*="CharacterDetail/"]')).map(a => [
 a.getAttribute('href').match(/CharacterDetail\/(\d+)/)[1], a.textContent.trim()]))"""
READ_WORLDS = """() => Array.from(document.querySelector('#world-selector').options)
 .map(o => Number(o.value)).filter(v => v>1000 && v<2000).map(v => v-1000)"""


def aggregate(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError("No public ranking entries")
    if any(not isinstance(row, list) or not 1 <= len(row) <= 5
           or any(type(cid) is not int or not 1 <= cid <= 9999 for cid in row)
           or len(set(row)) != len(row) for row in rows):
        raise ValueError("Unexpected character slots; previous snapshot preserved")
    counts = Counter(tuple(sorted(row)) for row in rows)
    return [{"rank": i+1, "characters": list(ids), "count": count}
            for i, (ids, count) in enumerate(sorted(counts.items(), key=lambda x: (-x[1], x[0])))]


def save(data):
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    temp = DESTINATION.with_suffix(".tmp")
    temp.write_text(encoded + "\n", encoding="utf-8")
    os.replace(temp, DESTINATION)
    target = ROOT / "memento-mori-home.html"
    if target.exists():
        source = target.read_text(encoding="utf-8")
        pattern = r'(<script type="application/json" id="world-party-ranking-snapshot">).*?(</script>)'
        if re.search(pattern, source, re.S):
            source = re.sub(pattern, lambda m: m[1]+encoded.replace("<", "\\u003c")+m[2], source, count=1, flags=re.S)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(source, encoding="utf-8")
            os.replace(tmp, target)


API = "https://api.mentemori.icu"


def request_json(path):
    request = Request(API+path, headers={"Accept": "application/json",
        "User-Agent": "MementoMori-anonymous-party-ranking/1.1"})
    with urlopen(request, timeout=25) as response:
        payload = response.read(8_000_001)
    if len(payload) > 8_000_000:
        raise ValueError("API response too large")
    result = json.loads(payload)
    if result.get("status") != 200:
        raise ValueError("API status is not 200")
    return result


def api_rows(payload):
    """Public arena API currently provides 20 entries, not the site's 100."""
    players = payload.get("data")
    if not isinstance(players, list) or not 1 <= len(players) <= 100:
        raise ValueError("API returned no ranking entries")
    rows = [[character.get("CharacterId") for character in player.get("UserCharacterInfoList", [])]
            for player in players]
    aggregate(rows)  # validate before accepting the response
    stamp = payload.get("timestamp")
    if not isinstance(stamp, (int, float)) or stamp <= 0:
        raise ValueError("API data timestamp missing")
    return rows, datetime.fromtimestamp(stamp, timezone.utc).isoformat()


class PublicPageError(Exception):
    def __init__(self, status):
        self.http_status = status
        super().__init__("Public page unavailable")


def error_kind(exc):
    if isinstance(exc, PublicPageError):
        return f"HTTP {exc.http_status}"
    return f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__


async def navigate(page, url):
    response = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
    if response is None or not response.ok:
        raise PublicPageError(response.status if response else "unknown")
    return response


async def collect():
    now = datetime.now(timezone.utc)
    data = json.loads(DESTINATION.read_text()) if DESTINATION.exists() else {
        "schema": 1, "mode": "battle", "availableWorlds": [], "characters": {}, "worlds": {}}
    failures, successes = [], []
    requested = os.environ.get("WORLD_NUMBERS")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context(locale="ja-JP")
        # Keep normal loading: image-dependent scripts may control list rendering.
        index = await context.new_page()
        try:
            print("Refreshing character names (optional; cached names remain usable)", flush=True)
            await navigate(index, BASE+"/CharacterList")
            await index.wait_for_selector('a[href*="CharacterDetail/"]', state="attached", timeout=15000)
            characters = await index.evaluate(READ_CHARACTERS)
            if len(characters) >= 50:
                data["characters"].update(characters)
            else:
                print("Character list incomplete; using cached character names", flush=True)
        except Exception as exc:
            print(f"Character list: {error_kind(exc)}; using cached character names", flush=True)
        if not data["characters"]:
            raise ValueError("No cached character names; upload world-party-rankings.json first")

        # Probe once. A page denial is not retried through fingerprints or proxies.
        rendered_available = False
        try:
            await navigate(index, BASE+"/Rankings?world=1154&ranking=1&display=7")
            await index.wait_for_function("""() => document.querySelector('#world-selector')?.options.length>2
              && document.querySelector('#search-exec') && !document.querySelector('#search-exec').disabled
              && document.querySelectorAll('a[href*=\"PlayerInfo?\"]').length>0""", timeout=20000)
            worlds = sorted(set(await index.evaluate(READ_WORLDS)))
            if worlds:
                data["availableWorlds"] = sorted(set(worlds) | {int(w) for w in data["worlds"]})
                rendered_available = True
            print("Public ranking page ready (up to 100 entries per world)", flush=True)
        except Exception as exc:
            print(f"Public ranking page: {error_kind(exc)}; checking documented public API", flush=True)
            try:
                payload = await asyncio.to_thread(request_json, "/worlds")
                worlds = sorted({int(row["world_id"])-1000 for row in payload["data"]
                    if 1000 < int(row["world_id"]) < 2000 and row.get("ranking")})
                if worlds:
                    data["availableWorlds"] = sorted(set(worlds) | {int(w) for w in data["worlds"]})
            except Exception as api_exc:
                print(f"API world index: {error_kind(api_exc)}; using saved world list", flush=True)
        await index.close()
        targets = [int(v) for v in requested.split(",")] if requested else data["availableWorlds"]
        if not targets or any(w not in data["availableWorlds"] for w in targets):
            raise ValueError("Requested world not listed")
        semaphore = asyncio.Semaphore(2)
        stopped = False

        async def one(world):
            nonlocal stopped, rendered_available
            old = data["worlds"].get(str(world))
            if old and not requested:
                age = now-datetime.fromisoformat(old["retrievedAt"])
                if age.total_seconds() < 20*3600:
                    return
            async with semaphore:
                if stopped:
                    failures.append(world)
                    return
                rows, source, data_at = None, None, None
                if rendered_available:
                    page = await context.new_page()
                    try:
                        await navigate(page, f"{BASE}/Rankings?world={1000+world}&ranking=1&display=7")
                        await page.wait_for_function("""wid => document.querySelector('#world-selector')?.value===String(wid)
                          && document.querySelector('#search-exec') && !document.querySelector('#search-exec').disabled
                          && document.querySelectorAll('a[href*=\"PlayerInfo?\"]').length>0""",
                          arg=1000+world, timeout=20000)
                        rows = await page.evaluate(READ_PARTIES)
                        aggregate(rows)
                        source = "rendered-ranking"
                    except Exception as exc:
                        rendered_available = False
                        print(f"W{world} public page: {error_kind(exc)}; switching to public API", flush=True)
                        rows = None
                    finally:
                        await page.close()
                try:
                    if rows is None:
                        payload = await asyncio.to_thread(request_json, f"/{1000+world}/arena/latest")
                        rows, data_at = api_rows(payload)
                        source = "arena-api"
                    parties = aggregate(rows)
                    missing = {str(cid) for row in rows for cid in row} - data["characters"].keys()
                    if missing:
                        raise ValueError("Character names not available for new IDs")
                    data["worlds"][str(world)] = {"retrievedAt": datetime.now(timezone.utc).isoformat(),
                        "dataAt": data_at, "entries": len(rows), "parties": parties, "sourceKind": source}
                    successes.append(world)
                    print(f"W{world}: {len(rows)} entries, {len(parties)} anonymous parties ({source})", flush=True)
                except Exception as exc:
                    failures.append(world)
                    if len(failures) >= 4 and not successes:
                        stopped = True
                    print(f"W{world}: {error_kind(exc)}; previous snapshot retained", flush=True)
                finally:
                    await asyncio.sleep(0.5)
        await asyncio.gather(*(one(world) for world in targets))
        await browser.close()
    if failures and not successes:
        raise ValueError("Both public page and public API unavailable; previous files preserved. See preceding HTTP/timeout messages.")
    if not data["worlds"]:
        raise ValueError("No ranking data collected")
    data["checkedAt"] = now.isoformat()
    data["failedWorlds"] = sorted(failures)
    save(data)
    print(f"Saved {len(data['worlds'])} worlds; {len(failures)} unavailable", flush=True)


if __name__ == "__main__":
    asyncio.run(collect())
