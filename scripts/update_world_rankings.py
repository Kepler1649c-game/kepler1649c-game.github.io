"""Fetch one 500-profile ranking per world; never query individual compositions.
Public output contains anonymous aggregates only. Existing defense archives are retained.
"""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / 'world-party-rankings.json'
API = 'https://api.tamamo.dev'
DELAY = 10.1
# Tamamo's public WorldInfo catalog, checked 2026-12-17.
# Japan keeps the existing local numbers in saved data. Other regions use API IDs.
OVERSEAS_WORLD_ENDS = {2000: 20, 3000: 24, 4000: 22, 5000: 12, 6000: 31}
OVERSEAS_WORLDS = tuple(
    base + number
    for base, last in OVERSEAS_WORLD_ENDS.items()
    for number in range(1, last + 1)
)


def api_world_id(world):
    return 1000 + world if world < 1000 else world


def world_label(world):
    region = {2: 'KR', 3: 'AS', 4: 'NA', 5: 'EU', 6: 'GL'}.get(world // 1000)
    return f'{region} W{world % 1000}' if region else f'W{world}'

class APIError(Exception):
    """Safe message, never containing requests, response bodies, keys or IDs."""

class TransientAPIError(APIError):
    """A temporary transport/server failure; never an auth or schema failure."""

class PartyDataError(APIError):
    """Unusable per-party data, never treated as an empty confirmed party."""

class DefenseUnavailable(APIError):
    """A player's response lacks defense data; not an empty confirmed defense."""

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise APIError('API redirect refused; authentication not forwarded')

class Client:
    def __init__(self, key):
        self.key = key.strip()
        if not self.key:
            raise APIError('TAMAMO_API_KEY is missing. Set the repository Actions secret.')
        self.opener = build_opener(NoRedirect())
        self.next_defense = time.monotonic() + DELAY

    def get(self, path, query=None, defense=False):
        request = Request(API + path + ('?' + urlencode(query) if query else ''), headers={
            'Authorization': 'ApiKey ' + self.key, 'Accept': 'application/json',
            'User-Agent': 'MementoMori-party-guide/3.1'})
        attempts = 3
        for attempt in range(attempts):
            delay = max(0, self.next_defense - time.monotonic())
            if attempt:
                delay = max(delay, 20 * attempt)
                print(f'Temporary API communication failure; retry {attempt+1}/{attempts} after {delay:.1f}s.', flush=True)
            if delay:
                time.sleep(delay)
            try:
                with self.opener.open(request, timeout=30) as response:
                    raw = response.read(12_000_001)
                if len(raw) > 12_000_000:
                    raise APIError('API response exceeds size limit')
                payload = json.loads(raw)
                if not isinstance(payload, dict) or payload.get('status') != 200:
                    raise APIError('API did not return status 200; saved data retained')
                return payload.get('data')
            except HTTPError as exc:
                if exc.code not in (408, 500, 502, 503, 504):
                    raise APIError(f'API HTTP {exc.code}; stopped without retrying or changing routes') from None
                safe_failure = f'API HTTP {exc.code}'
            except (URLError, TimeoutError, ConnectionError) as exc:
                safe_failure = f'API {type(exc).__name__}'
            except json.JSONDecodeError:
                raise APIError('API JSONDecodeError; saved data retained') from None
            finally:
                self.next_defense = time.monotonic() + DELAY
        raise TransientAPIError(f'{safe_failure} after {attempts} attempts; saved data retained') from None

def timestamp():
    return datetime.now(timezone.utc).isoformat()

def characters(rows):
    if not isinstance(rows, list):
        raise PartyDataError('party-not-list')
    if not 0 <= len(rows) <= 5:
        raise PartyDataError('party-size-out-of-range')
    ids = [r.get('CharacterId') if isinstance(r, dict) else None for r in rows]
    if any(type(cid) is not int or not 1 <= cid <= 9999 for cid in ids) or len(set(ids)) != len(ids):
        raise PartyDataError('invalid-character-slots')
    return ids

def ranking_players(payload, allow_empty=False):
    if not isinstance(payload, dict) or not isinstance(payload.get('PlayerData'), list):
        raise APIError('Unexpected ranking response')
    candidates = []
    unusable_auto = 0
    for row in payload['PlayerData']:
        if not isinstance(row, dict):
            raise APIError('Unexpected ranking row')
        rank, pid = row.get('BattleLeagueRanking'), row.get('PlayerId')
        if type(rank) is not int or not 1 <= rank <= 100:
            continue
        if not ((type(pid) is int and pid > 0) or
                (isinstance(pid, str) and re.fullmatch(r'[1-9][0-9]{0,23}', pid))):
            raise APIError('Missing player identifier')
        try:
            auto = characters(row.get('DeckCharacterInfoList'))
        except PartyDataError:
            # Optional reference auto deck must never block defense collection.
            auto = None
            unusable_auto += 1
        candidates.append({'pid': str(pid), 'battleRank': rank, 'auto': auto})
    # A ranking label is not a unique player identifier. Keep distinct players
    # with the same reported rank; remove repeated player IDs in RAM only.
    # Slot numbers are acquisition positions, not fabricated battle ranks.
    candidates.sort(key=lambda item: item['battleRank'])
    selected, identities, repeated_ids = [], set(), 0
    for item in candidates:
        if item['pid'] in identities:
            repeated_ids += 1
            continue
        identities.add(item['pid'])
        selected.append(item)
    selected = selected[:100]
    if not selected and not allow_empty:
        raise APIError('No Battle League ranks 1..100 in API response')
    repeated_ranks = len(selected) - len({item['battleRank'] for item in selected})
    print(f'Ranking validation: {len(selected)} distinct players in reported ranks 1..100; '
          f'{repeated_ids} repeated player rows removed; {repeated_ranks} repeated rank labels retained; '
          f'{unusable_auto} optional auto decks unavailable.', flush=True)
    return {slot: item for slot, item in enumerate(selected, 1)}

def aggregate(rows):
    counts = Counter(tuple(sorted(ids)) for ids in rows if ids)
    return [{'rank': i+1, 'characters': list(ids), 'count': n}
            for i, (ids, n) in enumerate(sorted(counts.items(), key=lambda item: (-item[1], item[0])))]

def migrate(data):
    if data.get('schema') == 1:
        for snapshot in data.get('worlds', {}).values():
            snapshot['deckType'] = 'auto-battle'
            snapshot['selection'] = data.get('sampling', 'legacy-published-order')
        data.update(schema=2, sampling='ranked-auto-decks', defenseWorlds={})
        data.pop('failedWorlds', None)
    if data.get('schema') != 2 or data.get('mode') != 'battle':
        raise APIError('Unsupported saved data')
    if not data.get('characters') or not isinstance(data.get('availableWorlds'), list):
        raise APIError('Upload supplied world-party-rankings.json first')
    data.setdefault('defenseWorlds', {})
    previous_worlds = set(data['availableWorlds'])
    all_worlds = sorted(previous_worlds.union(OVERSEAS_WORLDS))
    automation = data.get('automation', {})
    targets = automation.get('worlds')
    if isinstance(targets, list) and set(targets) == previous_worlds:
        automation['worlds'] = all_worlds
    data['availableWorlds'] = all_worlds
    return data

def save(data):
    encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    temporary = DESTINATION.with_suffix('.tmp')
    temporary.write_text(encoded+'\n', encoding='utf-8')
    os.replace(temporary, DESTINATION)

def parse_targets(data, requested):
    if requested.strip().lower() == 'overseas':
        return list(OVERSEAS_WORLDS)
    try:
        targets = sorted(set(map(int, requested.split(',')))) if requested.strip() else list(data['availableWorlds'])
    except ValueError:
        raise APIError('World numbers must be comma-separated integers') from None
    if not targets or any(w not in data['availableWorlds'] for w in targets):
        raise APIError('Requested world not in saved world list')
    return targets


def prepare():
    data = migrate(json.loads(DESTINATION.read_text(encoding='utf-8')))
    operation = os.environ.get('OPERATION', 'test')
    auto = data.get('automation', {'enabled': False})
    targets, run = [], False
    if operation == 'pause':
        auto = {**auto, 'enabled': False, 'reason': 'paused', 'changedAt': timestamp()}
    elif operation == 'auto':
        targets = parse_targets(data, os.environ.get('WORLD_NUMBERS', ''))
        auto = {'enabled': True, 'worlds': targets, 'reason': 'collecting',
                'source': 'ranking-500', 'changedAt': timestamp()}
        run = True
    elif operation == 'scheduled':
        if auto.get('enabled'):
            targets = parse_targets(data, ','.join(map(str, auto.get('worlds', data['availableWorlds']))))
            auto.update(source='ranking-500', reason='collecting')
            run = True
    elif operation in ('test', 'collect'):
        targets = parse_targets(data, os.environ.get('WORLD_NUMBERS', '').strip() or ('154' if operation == 'test' else ''))
        if operation == 'test':
            targets = targets[:1]
        run = True
    else:
        raise APIError('Unknown operation')
    data['automation'] = auto
    save(data)
    output = os.environ.get('GITHUB_OUTPUT')
    if output:
        with open(output, 'a', encoding='utf-8') as stream:
            for key, value in {'run_collection': str(run).lower(), 'publish': 'true',
                               'worlds': ','.join(map(str, targets))}.items():
                stream.write(f'{key}={value}\n')
    print(f'Ranking-500 collection enabled: {run}; target worlds: {len(targets)}', flush=True)
    return True


def report(data, lookups, error=None):
    snapshots = data.get('rankingWorlds', {})
    entries = sum(s['entries'] for s in snapshots.values())
    message = f'ランキング照会: {lookups}回。保存済み: {len(snapshots)}ワールド、{entries}編成。個別の防衛照会: 0回。\n'
    print(message, flush=True)
    for region, code in enumerate(('日本', '韓国', 'アジア', '北米', 'ヨーロッパ', 'グローバル'), 1):
        scope = [w for w in data['availableWorlds'] if api_world_id(w) // 1000 == region]
        covered = [snapshots[str(w)] for w in scope if str(w) in snapshots]
        message += f'\n- {code}: {len(covered)}/{len(scope)}ワールド、{sum(s["entries"] for s in covered)}編成'
    if error:
        print('::error::'+error, flush=True)
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as stream:
            stream.write('## ワールド別ランキング掲載編成\n\n'+message+'\n\n')
            stream.write('各ワールドのランキングをcount=500で1回取得。返却されたBL順位1〜100位の候補から、有効な5人編成を集計します。100人に満たない場合も追加照会しません。未登録キャラを含む編成は除外件数に記録して取得を続けます。オートバトル由来の最終保存編成で、現在のBL防衛とは異なる場合があります。プレイヤー名・IDは保存しません。既存の防衛データは別枠で保持します。\n\n')
            if error:
                stream.write('取得停止: '+error+'。取得済みデータは保持しています。\n')


def collect(client=None, budget=None, selected=None):
    # budget is accepted for older invocations but no longer controls player calls.
    data = migrate(json.loads(DESTINATION.read_text(encoding='utf-8')))
    targets = parse_targets(data, os.environ.get('WORLD_NUMBERS', '') if selected is None else selected)
    snapshots = data.setdefault('rankingWorlds', {})
    # Oldest worlds first so a timeout does not starve later worlds next hour.
    targets.sort(key=lambda w: (snapshots.get(str(w), {}).get('retrievedAt', ''), w))
    lookups = 0
    deadline = time.monotonic() + 45 * 60
    try:
        client = client or Client(os.environ.get('TAMAMO_API_KEY', ''))
        for world in targets:
            if time.monotonic() >= deadline:
                break
            result = client.get(f'/getRanking/{api_world_id(world)}', {
                'ranking': 1, 'display': 7, 'count': 500,
                'start': 0, 'isdeckminify': 'false'})
            lookups += 1
            index = ranking_players(result, allow_empty=True)
            full_rows = [p['auto'] for p in index.values() if p['auto'] is not None and len(p['auto']) == 5]
            rows = [row for row in full_rows if all(str(cid) in data['characters'] for cid in row)]
            unknown_count = len(full_rows) - len(rows)
            if unknown_count:
                print(f'{world_label(world)}: {unknown_count} parties omitted because character names are not registered; continuing.', flush=True)
            at = timestamp()
            snapshots[str(world)] = {'retrievedAt': at, 'deckType': 'auto-battle',
                'sourceKind': 'tamamo-api', 'selection': 'battle-ranks-1-100-from-500',
                'entries': len(rows), 'eligibleCandidates': len(index),
                'excludedCandidates': len(index)-len(rows), 'unknownCharacterCandidates': unknown_count,
                'requestedProfiles': 500, 'returnedProfiles': len(result['PlayerData']),
                'parties': aggregate(rows)}
            data['collectionSource'] = 'ranking-500'
            data['lastRun'] = {'at': at, 'status': 'collecting', 'source': 'ranking-500'}
            save(data)
            print(f'{world_label(world)}: {len(rows)} full parties from {len(index)} eligible players; one ranking request.', flush=True)
        data['lastRun'] = {'at': timestamp(), 'status': 'ok', 'source': 'ranking-500', 'worldsUpdated': lookups}
        save(data)
        report(data, lookups)
        return True
    except Exception as exc:
        error = str(exc) if isinstance(exc, APIError) else f'Internal {type(exc).__name__}; saved data retained'
        temporary = isinstance(exc, TransientAPIError)
        if not temporary and data.get('automation', {}).get('enabled'):
            data['automation'].update(enabled=False, reason='api-error', changedAt=timestamp())
        data['lastRun'] = {'at': timestamp(), 'status': 'error', 'temporary': temporary, 'source': 'ranking-500'}
        save(data)
        report(data, lookups, error)
        return temporary and bool(data.get('automation', {}).get('enabled'))


if __name__ == '__main__':
    try:
        sys.exit(0 if (prepare() if sys.argv[1:] == ['--prepare'] else collect()) else 1)
    except (APIError, ValueError, OSError):
        print('::error::Invalid configuration or saved snapshot. Nothing was replaced.', flush=True)
        sys.exit(1)
