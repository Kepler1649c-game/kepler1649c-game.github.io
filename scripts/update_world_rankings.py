"""Documented Tamamo GET APIs. Key stays in TAMAMO_API_KEY, IDs in RAM only.
getRanking decks are AUTO-BATTLE. getPlayerComps/getBL supplies BLDefense.
No paid reload endpoint. One defense request at a time, 10.1s after response.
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
            delay = max(0, self.next_defense - time.monotonic()) if defense else 0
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
                if defense:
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

def defense_party(payload, world):
    if not isinstance(payload, dict) or payload.get('WorldID') != 1000 + world:
        raise APIError('Unexpected defense world')
    comps = payload.get('Comps')
    if not isinstance(comps, dict) or comps.get('BLDefense') is None:
        raise DefenseUnavailable('BLDefense unavailable; not counted as a confirmed empty defense')
    return characters(comps['BLDefense'])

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
    return data

def refresh_summary(snapshot):
    slots = snapshot['slots']
    times = [r['retrievedAt'] for r in slots.values()]
    snapshot.update(checkedRanks=len(slots), entries=sum(bool(r['characters']) for r in slots.values()),
        parties=aggregate([r['characters'] for r in slots.values()]), oldestAt=min(times),
        retrievedAt=max(times), deckType='battle-defense')

def save(data):
    encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    temporary = DESTINATION.with_suffix('.tmp')
    temporary.write_text(encoded+'\n', encoding='utf-8')
    os.replace(temporary, DESTINATION)
    target = ROOT / 'memento-mori-home.html'
    if target.exists():
        source = target.read_text(encoding='utf-8')
        pattern = r'(<script type="application/json" id="world-party-ranking-snapshot">).*?(</script>)'
        if re.search(pattern, source, re.S):
            source = re.sub(pattern, lambda m: m[1]+encoded.replace('<', '\\u003c')+m[2], source, count=1, flags=re.S)
            temporary = target.with_suffix('.tmp')
            temporary.write_text(source, encoding='utf-8')
            os.replace(temporary, target)

def report(data, lookups, error=None, retry_scheduled=False):
    checked = sum(s['checkedRanks'] for s in data['defenseWorlds'].values())
    full = sum(s['checkedRanks'] == 100 for s in data['defenseWorlds'].values())
    print(f'Defense lookups: {lookups}; saved rank slots: {checked}; 100/100 checked: {full}/{len(data["availableWorlds"])} worlds.', flush=True)
    if error:
        print(('::warning::' if retry_scheduled else '::error::')+error, flush=True)
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as stream:
            stream.write('## ワールド別バトリ防衛編成\n\n')
            stream.write(f'今回の照会: {lookups}件。確認済み順位枠: {checked}件。100枠確認済み: {full}/{len(data["availableWorlds"])}ワールド。\n\n')
            stream.write('各照会時点でAPIがバトリ1〜100位として返す別プレイヤーを最大100件、順次確認します。同順位は別プレイヤーなら残し、同じプレイヤーの重複行は除きます。確認枠は取得順の枠で、実際の順位は各データのbattleRankに保存します。空の防衛編成は確認済みと記録し、架空の編成で埋めません。順位変動があるため同時点の100人分ではありません。プレイヤー名・IDは保存しません。\n\n')
            auto = data.get('automation', {})
            deferred = sum(len(rows) for rows in data.get('deferredDefense', {}).values())
            if deferred:
                stream.write(f'防衛データの欠落・形式不一致などで未確認のまま保留: {deferred}枠。空編成・取得成功としては数えていません。ほかの取得を続けます。\n\n')
            if auto:
                reasons = {'collecting': '稼働中。未取得枠を毎時の実行で続きから収集します。',
                           'paused': '手動停止中。autoで再開できます。',
                           'complete': '対象ワールドの100枠をすべて確認したため、自動継続を終了しました。',
                           'api-error': 'APIエラーで自動継続を停止しました。原因を確認後、autoで再開してください。',
                           'no-progress': '未取得枠が残っていますが取得可能な新規データがなく、自動継続を停止しました。'}
                stream.write('自動継続: ' + reasons.get(auto.get('reason'), '未設定') + '\n\n')
                if 'remainingSlots' in auto:
                    stream.write(f'未確認枠: {auto["remainingSlots"]}件。空の防衛編成も確認済み枠に含まれます。\n\n')
            if retry_scheduled:
                stream.write('一時的な通信障害のため今回の処理を終了しました。自動継続は有効のままです。次の毎時実行で未確認の枠から再試行します。追加の手動実行は不要です。\n\n')
            if error:
                stream.write(f'取得停止: {error}\n\n保存済みデータは保持しています。\n')

def deferred_recent(data, world, slot):
    row = data.get('deferredDefense', {}).get(str(world), {}).get(str(slot))
    if not row:
        return False
    try:
        at = datetime.fromisoformat(row['observedAt'])
        return (datetime.now(timezone.utc) - at).total_seconds() < 24 * 3600
    except (KeyError, ValueError, TypeError):
        return False


def missing_slots(data, targets):
    return sum(str(slot) not in data['defenseWorlds'].get(str(world), {}).get('slots', {})
               for world in targets for slot in range(1, 101))


def parse_targets(data, requested):
    try:
        targets = sorted(set(map(int, requested.split(',')))) if requested.strip() else list(data['availableWorlds'])
    except ValueError:
        raise APIError('World numbers must be comma-separated integers') from None
    if not targets or any(w not in data['availableWorlds'] for w in targets):
        raise APIError('Requested world not in saved world list')
    return targets


def prepare():
    """Configure/resume automatic collection without calling the external API."""
    data = migrate(json.loads(DESTINATION.read_text(encoding='utf-8')))
    before = json.dumps(data, sort_keys=True)
    operation = os.environ.get('OPERATION', 'test')
    auto = data.get('automation', {'enabled': False})
    run, publish, only_missing, targets, budget = False, False, False, [], 1
    if operation == 'pause':
        data['automation'] = {**auto, 'enabled': False, 'reason': 'paused', 'changedAt': timestamp()}
        publish = True
    elif operation in ('auto', 'scheduled'):
        if operation == 'auto':
            targets = parse_targets(data, os.environ.get('WORLD_NUMBERS', ''))
            try:
                budget = int(os.environ.get('MAX_DEFENSE_LOOKUPS', '240'))
            except ValueError:
                raise APIError('Lookup budget must be an integer') from None
            if not 1 <= budget <= 240:
                raise APIError('Automatic lookup budget must be 1..240')
            auto = {'enabled': True, 'worlds': targets, 'lookups': budget,
                    'reason': 'collecting', 'changedAt': timestamp()}
            data['automation'] = auto
            publish = True
        elif auto.get('enabled'):
            targets = auto.get('worlds', [])
            budget = auto.get('lookups', 240)
            if not targets or any(w not in data['availableWorlds'] for w in targets) or type(budget) is not int or not 1 <= budget <= 240:
                raise APIError('Invalid saved automatic collection settings')
        if auto.get('enabled'):
            only_missing = True
            if missing_slots(data, targets) == 0:
                auto.update(enabled=False, reason='complete', changedAt=timestamp())
                publish = True
            else:
                run = publish = True
    elif operation in ('test', 'collect'):
        requested = os.environ.get('WORLD_NUMBERS', '').strip()
        targets = parse_targets(data, requested or ('154' if operation == 'test' else ''))
        try:
            budget = 1 if operation == 'test' else int(os.environ.get('MAX_DEFENSE_LOOKUPS', '240'))
        except ValueError:
            raise APIError('Lookup budget must be an integer') from None
        if not 1 <= budget <= 240:
            raise APIError('Lookup budget must be 1..240')
        run = publish = True
    else:
        raise APIError('Unknown operation')
    if before != json.dumps(data, sort_keys=True):
        save(data)
    output = os.environ.get('GITHUB_OUTPUT')
    if output:
        with open(output, 'a', encoding='utf-8') as stream:
            for key, value in {'run_collection': str(run).lower(), 'publish': str(publish).lower(),
                               'only_missing': str(only_missing).lower(), 'lookups': str(budget),
                               'worlds': ','.join(map(str, targets))}.items():
                stream.write(f'{key}={value}\n')
    print(f'Automatic collection: {data.get("automation", {}).get("reason", "not-enabled")}; run batch: {run}', flush=True)
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary and not run:
        with open(summary, 'a', encoding='utf-8') as stream:
            reason = data.get('automation', {}).get('reason', 'not-enabled')
            stream.write(f'自動収集: {reason}。今回はAPI照会を行いません。\n')
    return True


def finish_automatic_batch(data, targets, lookups, failed=False, retryable=False):
    if os.environ.get('ONLY_MISSING', '').lower() != 'true':
        return
    auto = data.get('automation')
    if not auto or not auto.get('enabled'):
        return
    remaining = missing_slots(data, targets)
    auto['remainingSlots'] = remaining
    if failed and retryable:
        auto.update(reason='collecting', lastTemporaryErrorAt=timestamp())
        print(f'Temporary API failure; automatic collection remains enabled for the next hourly run; remaining slots: {remaining}', flush=True)
        return
    if failed or remaining == 0 or lookups == 0:
        auto.update(enabled=False, reason='api-error' if failed else 'complete' if remaining == 0 else 'no-progress',
                    changedAt=timestamp())
        print(f'Automatic collection stopped: {auto["reason"]}; remaining slots: {remaining}', flush=True)
    else:
        auto['reason'] = 'collecting'
        print(f'Next hourly batch will resume automatically; remaining slots: {remaining}', flush=True)


def collect(client=None, budget=None, selected=None):
    data = migrate(json.loads(DESTINATION.read_text(encoding='utf-8')))
    budget = int(os.environ.get('MAX_DEFENSE_LOOKUPS', '240')) if budget is None else budget
    if not 0 <= budget <= 240:
        raise APIError('MAX_DEFENSE_LOOKUPS must be 0..240')
    requested = os.environ.get('WORLD_NUMBERS', '').strip() if selected is None else selected
    targets = parse_targets(data, requested)
    only_missing = os.environ.get('ONLY_MISSING', '').lower() == 'true'
    lookups = 0
    deadline = time.monotonic() + 45 * 60
    try:
        client = client or Client(os.environ.get('TAMAMO_API_KEY', ''))
        indexes = {}
        def get_index(world):
            if world not in indexes:
                # The first 100 returned profiles need not contain 100 eligible
                # battle ranks. Expand the documented count parameter, bounded
                # by the public UI's 3000-profile limit. Never change rank criteria.
                indexes[world] = {}
                returned = requested_count = 0
                for requested_count in (100, 500, 1500, 3000):
                    result = client.get(f'/getRanking/{1000+world}', {
                        'ranking': 1, 'display': 7, 'count': requested_count,
                        'start': 0, 'isdeckminify': 'false'})
                    current = ranking_players(result, allow_empty=True)
                    # Preserve previously seen distinct IDs only in memory.
                    merged = {r['pid']: r for r in indexes[world].values()}
                    merged.update({r['pid']: r for r in current.values()})
                    selected_rows = sorted(merged.values(), key=lambda r:r['battleRank'])[:100]
                    indexes[world] = dict(enumerate(selected_rows, 1))
                    returned = len(result['PlayerData'])
                    if len(indexes[world]) >= 100 or returned < requested_count:
                        break
                data.setdefault('rankingCoverage', {})[str(world)] = {
                    'observedAt': timestamp(), 'eligibleCandidates': len(indexes[world]),
                    'requestedProfiles': requested_count, 'returnedProfiles': returned}
                print(f'W{world}: {len(indexes[world])}/100 eligible candidates; '
                      f'profile count requested: {requested_count}; returned: {returned}', flush=True)
                rows = [p['auto'] for p in indexes[world].values()]
                if len(rows) == 100 and all(rows) and all(str(cid) in data['characters'] for r in rows for cid in r):
                    data['worlds'][str(world)] = {'retrievedAt': timestamp(), 'deckType': 'auto-battle',
                        'selection': 'battle-ranks-1-100', 'sourceKind': 'tamamo-api', 'entries': 100,
                        'parties': aggregate(rows)}
            return indexes[world]
        if budget == 0:
            for world in targets:
                get_index(world)
        else:
            tasks = []
            for world in targets:
                slots = data['defenseWorlds'].get(str(world), {}).get('slots', {})
                for rank in range(1, 101):
                    if only_missing and (str(rank) in slots or deferred_recent(data, world, rank)):
                        continue
                    tasks.append((slots.get(str(rank), {}).get('retrievedAt', ''), rank, world))
            tasks.sort()  # Missing acquisition slots first, round robin across all worlds.
            for _, rank, world in tasks:
                if lookups >= budget:
                    break
                if time.monotonic() >= deadline:
                    print('Batch time budget reached; checkpoints will be saved for the next run.', flush=True)
                    break
                index = get_index(world)
                if rank not in index:
                    continue
                payload = client.get('/getPlayerComps', {'PlayerID': index[rank]['pid'], 'getMode': 0, 'getBL': 1}, defense=True)
                lookups += 1  # Every successful API response consumes the budget.
                try:
                    ids = defense_party(payload, world)
                    if any(str(cid) not in data['characters'] for cid in ids):
                        raise PartyDataError('unknown-character-dictionary-entry')
                except (DefenseUnavailable, PartyDataError) as exc:
                    reason = 'BLDefense-missing' if isinstance(exc, DefenseUnavailable) else str(exc)
                    data.setdefault('deferredDefense', {}).setdefault(str(world), {})[str(rank)] = {
                        'observedAt': timestamp(), 'battleRank': index[rank]['battleRank'],
                        'reason': reason}
                    data['lastRun'] = {'at': timestamp(), 'status': 'collecting'}
                    save(data)
                    print(f'W{world} acquisition slot {rank}: {reason}; '
                          'left unconfirmed and deferred for 24 hours. Continuing.', flush=True)
                    continue
                snapshot = data['defenseWorlds'].setdefault(str(world), {'slots': {}})
                snapshot['slots'][str(rank)] = {'characters': ids, 'battleRank': index[rank]['battleRank'], 'retrievedAt': timestamp()}
                refresh_summary(snapshot)
                data.get('deferredDefense', {}).get(str(world), {}).pop(str(rank), None)
                data['lastRun'] = {'at': timestamp(), 'status': 'collecting'}
                save(data)
        finish_automatic_batch(data, targets, lookups)
        data['lastRun'] = {'at': timestamp(), 'status': 'ok'}
        save(data)
        report(data, lookups)
        return True
    except Exception as exc:
        safe_error = str(exc) if isinstance(exc, APIError) else f'Internal {type(exc).__name__}; saved data retained'
        temporary = isinstance(exc, TransientAPIError)
        finish_automatic_batch(data, targets, lookups, failed=True, retryable=temporary)
        retry_scheduled = bool(temporary and only_missing and data.get('automation', {}).get('enabled'))
        data['lastRun'] = {'at': timestamp(), 'status': 'error', 'temporary': temporary}
        save(data)
        report(data, lookups, safe_error, retry_scheduled=retry_scheduled)
        return retry_scheduled

if __name__ == '__main__':
    try:
        sys.exit(0 if (prepare() if sys.argv[1:] == ['--prepare'] else collect()) else 1)
    except (APIError, ValueError, OSError):
        print('::error::Invalid configuration or saved snapshot. Nothing was replaced.', flush=True)
        sys.exit(1)
