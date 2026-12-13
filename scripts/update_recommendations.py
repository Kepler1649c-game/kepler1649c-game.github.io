"""Refresh bounded, public battle/legend search snapshots. No user answers are sent."""
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from datetime import datetime, date
from zoneinfo import ZoneInfo
from calendar import monthrange
from lxml import html
import json
import re
import os
import time

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://ichigogames.net"
DEST = ROOT / "recommendation-data.json"
COLORS = ["藍", "紅", "翠", "黄", "天", "冥", "ソーサラー"]

def fetch(path):
    time.sleep(0.6)
    req = Request(BASE + path, headers={"User-Agent": "MementoMori-party-guide/2.0"})
    with urlopen(req, timeout=45) as response:
        raw = response.read(8_000_000)
    return html.fromstring(raw)

def six_months_before(day):
    index = day.year * 12 + day.month - 1 - 6
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))

def world_scope(page, today):
    # Historical snapshots prove a world existed by that date. Never infer an opening date.
    script = next((s.text for s in page.xpath('//script') if 'const targetDateMaxWorld' in (s.text or '')), '')
    match = re.search(r"JSON.parse\('([^']+)'\)", script)
    if not match:
        raise ValueError("World history unavailable; refusing unverified range")
    history = json.loads(match[1].replace('\\u0022', '"'))
    cutoff = six_months_before(today).strftime('%Y%m%d')
    dates = [d for d in history if re.fullmatch(r'\d{8}', d) and d <= cutoff]
    if not dates:
        raise ValueError("No verified mature worlds")
    checked = max(dates)
    return {"start": 1, "end": int(history[checked]), "confirmedBy": checked, "cutoff": cutoff,
            "method": "historical-snapshot", "exactOpeningDates": False}

def latest(page):
    dates = page.xpath('//select[@name="latest_date"]/option/@value')
    dates = [d for d in dates if re.fullmatch(r'\d{8}', d)]
    if not dates:
        raise ValueError("Latest date unavailable")
    return max(dates)

def rows(page):
    result = []
    for row in page.xpath('//table//tr[td[@data-column="party"]]'):
        names = row.xpath('td[@data-column="party"]//img/@alt')
        count = ''.join(row.xpath('td[@data-column="used-number"]//text()'))
        if len(names) != 5 or len(set(names)) != 5 or 'とけねこ' in names:
            continue
        if not re.search(r'\d+', count):
            raise ValueError("Invalid adoption count")
        result.append({"characters": names, "count": int(re.sub(r'\D', '', count))})
    return result

def collect(mode, page, scope):
    day = latest(page)
    prefix = '/mementomori/' + ('legend_league/' if mode == 'legend' else '')
    parties = {}
    for color in COLORS:
        query = {"latest_date": day, "party_color": color, "party_color_count": 3, "character_id_1": ""}
        if mode == 'battle':
            query.update(start_world=1, end_world=scope['end'])
        found = rows(fetch(prefix + 'party_search/?' + urlencode(query)))
        for party in found:
            key = '\x1f'.join(sorted(party['characters']))
            parties[key] = party
        print(mode, color, len(found), flush=True)
    query = {"latest_date": day}
    if mode == 'battle':
        query.update(start_world=1, end_world=scope['end'])
    # General top rankings supply mixed parties absent from the 3-character dye searches.
    general = fetch(prefix + 'party_ranking/?' + urlencode(query))
    for party in rows(general):
        parties['\x1f'.join(sorted(party['characters']))] = party
    if not parties:
        raise ValueError("No valid parties; keeping the previous snapshot")
    return {"date": day, "worldScope": scope if mode == 'battle' else None,
            "scopeNote": "mature-worlds-verified" if mode == 'battle' else "all-groups-no-world-filter",
            "coverage": "各染め検索の上位30件と全体ランキング掲載分",
            "parties": sorted(parties.values(), key=lambda p: (-p['count'], p['characters']))}

def first_turn_speed_rules(raw_rules):
    """Normalize verified first-turn effects; exclude effects that act after order selection."""
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ValueError("Speed buff data unavailable")
    result = []
    for original in raw_rules:
        rule = json.loads(json.dumps(original))
        if not all(k in rule for k in ('characterId', 'trigger', 'target', 'percent')):
            raise ValueError("Malformed speed buff rule")
        if not isinstance(rule['percent'], (int, float)) or not 0 <= rule['percent'] <= 1000:
            raise ValueError("Invalid speed buff percent")
        # Skuld's active heal buffs its targets after T1 order selection; it is not a start-of-battle self buff.
        if str(rule['characterId']) == '804':
            continue
        # Artoria's slowest-red speed buff is unlocked by exclusive weapon Lv2 (UR), not SSR.
        if str(rule['characterId']) == '178':
            rule['trigger'] = {'type': 'all', 'conditions': [
                {'type': 'exclusive_weapon_rarity', 'rarity': 'UR'}, rule['trigger']]}
        # Lucille is +5% without UR and +20% with exclusive Lv2; do not grant the upgrade to SSR.
        if (str(rule['characterId']) == '186' and rule['percent'] == 20
                and rule['trigger'].get('type') == 'always'):
            result.append({**rule, 'name': '紅の味方（基本効果）', 'percent': 5})
            result.append({**rule, 'name': '紅の味方（専用Lv2強化）', 'percent': 15,
                           'trigger': {'type': 'exclusive_weapon_rarity', 'rarity': 'UR'}})
            continue
        result.append(rule)
    return result

def main():
    battle = fetch('/mementomori/party_search/')
    legend = fetch('/mementomori/legend_league/party_search/')
    manager = fetch('/mementomori/party_manager/')
    bootstrap = json.loads(manager.xpath('//script[@id="pm-bootstrap-data"]/text()')[0])
    characters = bootstrap['characters']
    if not characters or not all(all(k in c for k in ('id', 'name', 'color', 'weapon', 'speed', 'isLimited')) for c in characters):
        raise ValueError("Character metadata unavailable")
    scope = world_scope(battle, datetime.now(ZoneInfo('Asia/Tokyo')).date())
    old = json.loads(DEST.read_text()) if DEST.exists() else {}
    modes = {}
    for mode, page in [('battle', battle), ('legend', legend)]:
        prior = old.get('modes', {}).get(mode, {})
        same_world = mode == 'legend' or prior.get('worldScope', {}).get('end') == scope['end']
        if prior.get('date') == latest(page) and same_world and prior.get('parties'):
            modes[mode] = prior
            if mode == 'battle':
                modes[mode]['worldScope'] = scope
        else:
            modes[mode] = collect(mode, page, scope)
    output = {"schema": 1, "checkedAt": datetime.now(ZoneInfo('Asia/Tokyo')).isoformat(),
              "characters": characters, "runeEffects": bootstrap['runeEffectMap'],
              "speedBuffRules": first_turn_speed_rules(bootstrap.get('speedBuffRules')),
              "speedBuffModel": "turn1-max-skill-v1", "modes": modes}
    for mode in modes:
        if old.get('modes', {}).get(mode, {}).get('date', '') > modes[mode]['date']:
            raise ValueError("Refusing older recommendation data")
    temp = DEST.with_suffix('.tmp')
    temp.write_text(json.dumps(output, ensure_ascii=False, separators=(',', ':')) + '\n')
    os.replace(temp, DEST)
    refresh_html(output)
    print('Saved', {k: len(v['parties']) for k,v in modes.items()}, flush=True)

def refresh_html(snapshot):
    destination = ROOT / 'memento-mori-home.html'
    if not destination.exists():
        return
    text = destination.read_text()
    safe_json = json.dumps(snapshot, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    pattern = r'(<script type="application/json" id="recommendation-snapshot">)[\s\S]*?(</script>)'
    if not re.search(pattern, text):
        raise ValueError('Recommendation HTML is not installed')
    text = re.sub(pattern, lambda m: m[1]+'\n'+safe_json+'\n  '+m[2], text, count=1)
    # Extend the selectable catalog when new variants arrive; keep existing portraits unchanged.
    pattern = r'(<script type="application/json" id="league-character-data">)[\s\S]*?(</script>)'
    match = re.search(pattern, text)
    if match:
        existing = json.loads(re.search(r'>([\s\S]*)</script>', match[0])[1])
        names = {('['+r[2]+']' if r[2] else '')+r[1] for r in existing}
        for c in snapshot['characters']:
            if c['name'] not in names:
                parts = re.fullmatch(r'\[([^]]+)\](.+)', c['name'])
                name, variant = (parts[2], parts[1]) if parts else (c['name'], '')
                existing.append([c['color'], name, variant, BASE+'/static/icons/'+c['iconName']])
        catalog = json.dumps(existing, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
        text = re.sub(pattern, lambda m: m[1]+'\n'+catalog+'\n  '+m[2], text, count=1)
    destination.write_text(text)

if __name__ == '__main__':
    main()
