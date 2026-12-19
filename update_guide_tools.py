"""Refresh the pickup dates and the 48th-place Grand Battle power snapshot."""
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json
import os
import re
import time

from lxml import html

BASE = "https://ichigogames.net/mementomori/"
ROOT = Path(__file__).resolve().parent
DATE_PATTERN = r"(?:[0-9]{4}/)?[0-9]{2}/[0-9]{2}"


def fetch(path, **params):
    url = BASE + path + (("?" + urlencode(params)) if params else "")
    request = Request(url, headers={"User-Agent": "Kepler1649c guide data refresh/1.0"})
    with urlopen(request, timeout=7) as response:
        return html.fromstring(response.read(7_000_000))


def class_selector(name):
    return 'contains(concat(" ", normalize-space(@class), " "), " ' + name + ' ")'


def page_date(page):
    return date.fromisoformat(page.xpath('//time[@datetime]/@datetime')[0]).isoformat()


def pickups(page, reference):
    found = {}
    for unit in reference.xpath('//*[@data-seasonal and @data-pickup-count]'):
        path = unit.xpath('.//a[@data-skill-url]/@href')[0]
        label = unit.xpath('.//span[' + class_selector("pickup-character-label") + ']/@title')[0]
        date_label = unit.xpath('.//span[' + class_selector("pickup-date-range") + ']/@aria-label')[0]
        start, end = (date.fromisoformat(x.replace("/", "-")).isoformat()
                      for x in re.findall(r"[0-9]{4}/[0-9]{2}/[0-9]{2}", date_label))
        found[path] = {
            "name": label,
            "element": unit.get("data-character-attribute"),
            "seasonal": unit.get("data-seasonal") == "true",
            "appearances": int(unit.get("data-pickup-count")),
            "countThrough": start,
            "events": [[start, end, ""]],
        }
    for row in page.xpath('//tr[@data-start-date and @data-history-type]'):
        start = date.fromisoformat(row.get("data-start-date")[:10])
        date_cell = row.xpath('td[@data-column="date"]')[0]
        dates = re.findall(DATE_PATTERN, date_cell.text_content())
        end = None
        if len(dates) == 2:
            parts = [int(value) for value in dates[-1].split("/")]
            if len(parts) == 2:
                month, day = parts
                parts = [start.year + (month < start.month), month, day]
            end = date(*parts)
            if end < start:
                raise ValueError(f"Invalid pickup range {start}–{end}")
        for unit in row.xpath('.//*[@data-character-attribute]'):
            path = unit.xpath('.//a[@data-skill-url]/@href')[0]
            label = unit.xpath('.//span[' + class_selector("history-character-label") + ']/@title')[0]
            record = found.setdefault(path, {
                "name": label,
                "element": unit.get("data-character-attribute"),
                "seasonal": False,
                "events": [],
            })
            events = record["events"]
            if events[0][2] == "" and events[0][0] == start.isoformat():
                events.pop(0)
            events.append([start.isoformat(), end.isoformat() if end else None, row.get("data-history-type")])
    if len(found) < 90:
        raise ValueError("Pickup history is incomplete")
    return {"date": page_date(page), "units": list(found.values())}


def group_rows(page):
    return {
        node.get("value"): [int(world) for world in re.findall(r"W([0-9]+)", node.text_content())]
        for node in page.xpath('//select[@id="group_id"]/option[@value]')
    }


def line(page, group, worlds, updated):
    if page_date(page) != updated or page.xpath('//select[@id="group_id"]/option[@selected]/@value') != [group]:
        raise ValueError(f"Unexpected ranking snapshot for group {group}")
    rows = page.xpath('//tr[td[@data-column="rank"]]')
    cutoff = None
    if len(rows) >= 48:
        row = page.xpath('//tr[td[@data-column="rank" and normalize-space()="48"]]')[0]
        power = "".join(row.xpath('td[@data-column="bp"]/text()'))
        cutoff = int(re.sub(r"[^0-9]", "", power))
    elif not rows:
        raise ValueError(f"Ranking rows missing for group {group}")
    return {"id": group, "worlds": worlds, "power": cutoff, "ranked": len(rows)}


def grand_battle(page):
    updated = page_date(page)
    groups = group_rows(page)
    if len(groups) < 20 or any(not worlds for worlds in groups.values()):
        raise ValueError("Grand Battle group list is incomplete")
    default = page.xpath('//select[@id="group_id"]/option[@selected]/@value')[0]
    entries = []
    missing = []
    rate_limited = False
    for group, worlds in groups.items():
        if rate_limited:
            entries.append({"id": group, "worlds": worlds})
            missing.append(group)
            continue
        try:
            if group == default:
                source = page
            else:
                time.sleep(1)
                source = fetch("grand_battle_line/", group_id=group)
            entries.append(line(source, group, worlds, updated))
        except (OSError, ValueError, IndexError) as error:
            rate_limited = isinstance(error, HTTPError) and error.code == 429
            entries.append({"id": group, "worlds": worlds})
            missing.append(group)
    if missing:
        print("::warning::Missing Grand Battle groups: " + ", ".join(missing))
    schedule = page.xpath('//main/p[contains(., "開催期間")]')
    return {
        "date": updated,
        "schedule": " ".join(schedule[0].text_content().split()).split("】")[-1].strip() if schedule else "",
        "groups": entries,
    }


def main():
    path = ROOT / "guide-tools-data.json"
    current = json.loads(path.read_text()) if path.exists() else {}
    errors = []
    try:
        pickup = pickups(fetch("history/"), fetch("pickup_que/"))
        if pickup["date"] >= current.get("pickup", {}).get("date", ""):
            current["pickup"] = pickup
    except (OSError, IndexError, ValueError) as error:
        errors.append(f"Pickup refresh failed: {error}")
    try:
        page = fetch("grand_battle_line/")
        previous = current.get("grand", {})
        if page_date(page) > previous.get("date", "") or (
            page_date(page) == previous.get("date", "")
            and any("power" not in row for row in previous.get("groups", ()))
        ):
            refreshed = grand_battle(page)
            if refreshed["date"] == previous.get("date"):
                old = {entry["id"]: entry for entry in previous["groups"]}
                for entry in refreshed["groups"]:
                    prior = old.get(entry["id"], {})
                    if "power" not in entry and prior.get("worlds") == entry["worlds"] and "power" in prior:
                        entry.update(power=prior["power"], ranked=prior["ranked"])
            current["grand"] = refreshed
    except (OSError, IndexError, ValueError) as error:
        errors.append(f"Grand Battle refresh failed: {error}")
    if current:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(current, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(temporary, path)
    for error in errors:
        print(f"::warning::{error}")
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
