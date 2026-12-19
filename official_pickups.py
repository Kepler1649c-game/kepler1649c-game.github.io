"""Read confirmed Japanese pickup dates from the publisher's public press releases."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
import json
import re
import unicodedata

from lxml import html

ROOT = Path(__file__).resolve().parent
JST = timezone(timedelta(hours=9))
ARCHIVE = "https://boi.jp/news/"
PERIOD = re.compile(
    r"【開催期間】\s*(\d{4}/\d{1,2}/\d{1,2})(?:\([^)]*\))?\s*(\d{1,2}:\d{2})?"
    r"\s*[～〜~]\s*(\d{4}/\d{1,2}/\d{1,2})(?:\([^)]*\))?\s*(\d{1,2}:\d{2})"
)
PICKUP = re.compile(r"「([^」]+)」(?:が出現するピックアップガチャ|が、?期間中ピックアップガチャに登場|がピックアップされ(?:ます|るガチャ)|のピックアップガチャ)")


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def get_page(url):
    request = Request(url, headers={"User-Agent": "Kepler1649c guide data refresh/1.0"})
    with urlopen(request, timeout=8) as response:
        return html.fromstring(response.read(4_000_000))


def read_catalog():
    page = html.fromstring((ROOT / "memento-mori-home.html").read_bytes())
    return {
        normalize(f"[{title}]{name}" if title else name): attribute
        for attribute, name, title, *_ in json.loads(page.xpath('string(//*[@id="league-character-data"])'))
    }


def article_urls(page, archive):
    rows = {}
    for link in page.xpath('//a[contains(@class,"p-news__link")]'):
        title = link.text_content()
        url = urljoin(archive, link.get("href", ""))
        parsed = urlparse(url)
        if (parsed.scheme == "https" and parsed.netloc == "boi.jp"
                and re.fullmatch(r"/news/[0-9]{6}[a-z]?\.html", parsed.path)
                and "メメントモリ" in title
                and any(word in title for word in ("登場", "ガチャ", "復刻", "キャンペーン"))):
            rows[url] = title
    return rows


def date_value(value, clock):
    raw = datetime.strptime(value, "%Y/%m/%d")
    if not clock:
        return raw.date().isoformat()
    hours, minutes = map(int, clock.split(":"))
    return raw.replace(hour=hours, minute=minutes, tzinfo=JST).isoformat(timespec="minutes")


def parse_article(page, url, catalog):
    output = []
    for paragraph in page.xpath('//*[contains(@class,"p-newsDetail__content")]//p'):
        text = unicodedata.normalize("NFKC", paragraph.text_content()).strip()
        period = PERIOD.search(text)
        if not period:
            continue
        start, start_time, end, end_time = period.groups()
        start, end = date_value(start, start_time), date_value(end, end_time)
        if start[:10] > end[:10] or (len(start) > 10 and start > end):
            continue
        headings = paragraph.xpath('preceding-sibling::*[self::h2 or self::h3][1]')
        heading = normalize(headings[0].text_content()) if headings else ""
        if "灯影ガチャ" in heading and "上記期間中は" in text:
            kind = "灯影"
        elif "ピックアップガチャ" in text or "がピックアップされるガチャ" in text:
            kind = "PU・運命"
        elif "星の導きガチャ" in heading:
            kind = "星の導き"
        else:
            continue
        # Match an explicitly named featured character, not a campaign participant.
        for label in set(map(normalize, PICKUP.findall(text[period.end():]))):
            name = label if label in catalog else re.sub(r"^【[^】]+】", "", label)
            if name in catalog:
                output.append({"name": name, "element": catalog[name],
                               "event": [start, end, kind, url]})
    return output


def merge_pickups(snapshot, new_rows):
    units = {unit["name"]: unit for unit in snapshot.get("units", [])}
    for row in new_rows:
        unit = units.setdefault(row["name"], {"name": row["name"], "element": row["element"], "events": []})
        event = row["event"]
        # One published slot per character, start date and banner type.
        unit["events"] = [old for old in unit["events"] if (old[0][:10], old[2]) != (event[0][:10], event[2])]
        unit["events"].append(event)
        unit["events"].sort()
    return {"origin": "official", "units": sorted(units.values(), key=lambda unit: unit["name"])}


def refresh_pickups(snapshot):
    catalog = read_catalog()
    if snapshot.get("origin") != "official":
        snapshot = {}
    known = {event[3] for unit in snapshot.get("units", []) for event in unit["events"]}
    urls = article_urls(get_page(ARCHIVE), ARCHIVE)
    if not urls:
        raise ValueError("No game press releases found on publisher archive")
    rows = []
    for url in list(urls)[:12]:
        if url not in known:
            rows.extend(parse_article(get_page(url), url, catalog))
    checked = merge_pickups(snapshot, rows)
    if not checked["units"]:
        raise ValueError("No confirmed pickups")
    return checked
