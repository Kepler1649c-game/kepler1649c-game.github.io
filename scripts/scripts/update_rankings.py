"""Fetch published party usage data and atomically replace the local snapshot."""
from pathlib import Path
from urllib.request import Request, urlopen
from datetime import datetime, timezone
from lxml import html
import json
import os
import re

SOURCE = "https://ichigogames.net/mementomori/party_ranking/"
ROOT = Path(__file__).resolve().parents[1]

def parse(raw):
    page = html.fromstring(raw)
    dates = page.xpath('//select[@id="latest_date"]/option[@selected]/@value')
    if len(dates) != 1 or not re.fullmatch(r"\d{8}", dates[0]):
        raise ValueError("Ranking date missing")
    parties = []
    for row in page.xpath('//tr[td[@data-column="party"]]'):
        names = row.xpath('td[@data-column="party"]//img/@alt')
        numbers = row.xpath('td[@data-column="used-number"]/text()')
        ranks = row.xpath('td[@data-column="ranking"][1]/text()')
        if len(names) != 5 or not numbers or not ranks:
            raise ValueError("Unexpected party row")
        parties.append({
            "rank": int(ranks[0].strip()),
            "characters": names,
            "count": int(re.sub(r"[^0-9]", "", numbers[0])),
        })
    if not parties or len({p["rank"] for p in parties}) != len(parties):
        raise ValueError("Empty or duplicated ranking")
    return {"date": dates[0], "parties": parties}

def save(snapshot):
    destination = ROOT / "party-rankings.json"
    if destination.exists():
        old = json.loads(destination.read_text())
        if old.get("date", "") > snapshot["date"]:
            raise ValueError("Refusing older data")
        if old.get("date") == snapshot["date"] and old.get("parties") == snapshot["parties"]:
            return
    snapshot["checkedAt"] = datetime.now(timezone.utc).isoformat()
    temp = destination.with_suffix(".tmp")
    temp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    os.replace(temp, destination)

if __name__ == "__main__":
    with urlopen(Request(SOURCE, headers={"User-Agent": "MementoMori-party-ranking-reader/1.0"}), timeout=40) as response:
        raw = response.read(4_000_000)
    save(parse(raw))
