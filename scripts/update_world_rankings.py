"""Collect public, rendered Japan Battle League parties without player identities.

Uses the same World / Battle League view as a visitor to tamamo.dev.
Requires: pip install playwright; python -m playwright install --with-deps chromium
Optional WORLD_NUMBERS=154,155 limits a manual diagnostic run.
"""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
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


async def collect():
    now = datetime.now(timezone.utc)
    data = json.loads(DESTINATION.read_text()) if DESTINATION.exists() else {
        "schema": 1, "mode": "battle", "availableWorlds": [], "characters": {}, "worlds": {}}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context(locale="ja-JP")
        # Images are unnecessary: IDs live in the rendered img attributes.
        await context.route("**/*", lambda route: route.abort() if route.request.resource_type in
                            {"image", "font", "media"} else route.continue_())
        index = await context.new_page()
        await index.goto(BASE+"/CharacterList", wait_until="domcontentloaded", timeout=60000)
        await index.wait_for_selector('a[href*="CharacterDetail/"]', timeout=60000)
        characters = await index.evaluate(READ_CHARACTERS)
        if len(characters) < 50:
            raise ValueError("Character index unavailable")
        data["characters"].update(characters)
        await index.goto(BASE+"/Rankings?world=1154&ranking=1&display=7", wait_until="domcontentloaded", timeout=60000)
        await index.wait_for_function("""() => document.querySelector('#world-selector')?.options.length>2
          && !document.querySelector('#search-exec')?.disabled""", timeout=90000)
        worlds = sorted(set(await index.evaluate(READ_WORLDS)))
        if not worlds:
            raise ValueError("World list unavailable")
        data["availableWorlds"] = worlds
        requested = os.environ.get("WORLD_NUMBERS")
        targets = [int(v) for v in requested.split(",")] if requested else worlds
        if any(w not in worlds for w in targets):
            raise ValueError("Requested world not listed")
        await index.close()
        semaphore = asyncio.Semaphore(2)
        failures = []
        successes = []
        stopped = False

        async def one(world):
            nonlocal stopped
            old = data["worlds"].get(str(world))
            if old and not requested:
                age = now - datetime.fromisoformat(old["retrievedAt"])
                if age.total_seconds() < 20*3600:
                    return
            async with semaphore:
                if stopped:
                    failures.append(world)
                    return
                page = await context.new_page()
                try:
                    await page.goto(f"{BASE}/Rankings?world={1000+world}&ranking=1&display=7",
                                    wait_until="domcontentloaded", timeout=60000)
                    await page.wait_for_function("""wid => document.querySelector('#world-selector')?.value===String(wid)
                     && !document.querySelector('#search-exec')?.disabled
                     && document.querySelectorAll('a[href*="PlayerInfo?"]').length>0""",
                                                 arg=1000+world, timeout=90000)
                    rows = await page.evaluate(READ_PARTIES)
                    parties = aggregate(rows)
                    missing = {str(cid) for row in rows for cid in row} - data["characters"].keys()
                    if missing:
                        raise ValueError("Character index does not cover ranking")
                    data["worlds"][str(world)] = {"retrievedAt": datetime.now(timezone.utc).isoformat(),
                        "entries": len(rows), "parties": parties}
                    successes.append(world)
                    print(f"W{world}: {len(rows)} entries, {len(parties)} anonymous parties", flush=True)
                except Exception as exc:
                    # Never print browser response bodies, which can contain player names.
                    failures.append(world)
                    if len(failures) >= 3 and not successes:
                        stopped = True
                    print(f"W{world}: {type(exc).__name__}; previous snapshot retained", flush=True)
                finally:
                    await page.close()
                    await asyncio.sleep(1)

        await asyncio.gather(*(one(world) for world in targets))
        await browser.close()
    if failures and not successes:
        raise ValueError("World ranking refresh failed; previous files preserved")
    if not data["worlds"]:
        raise ValueError("No ranking data collected")
    data["checkedAt"] = now.isoformat()
    data["failedWorlds"] = sorted(failures)
    save(data)
    print(f"Saved {len(data['worlds'])} worlds; {len(failures)} unavailable", flush=True)


if __name__ == "__main__":
    asyncio.run(collect())
