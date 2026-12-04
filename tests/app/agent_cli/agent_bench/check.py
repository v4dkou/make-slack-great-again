"""Scripted answer checks. A run is correct only if its final message carries the seeded answer."""
import json
import re
import unicodedata


def _plain(text):
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(c for c in text if not unicodedata.combining(c))
    return re.sub(r'\s+', ' ', text).strip().lower()


def extract(final_text):
    """The text after the last 'ANSWER:' marker, or None."""
    if not final_text:
        return None
    hits = list(re.finditer(r'ANSWER\s*:', final_text, re.I))
    if not hits:
        return None
    value = final_text[hits[-1].end():].strip()
    return value.strip('`* \n')


def _single(value, expected):
    low = _plain(value)
    if _plain(expected['answer']) not in low:
        return False, 'expected value not in the answer'
    wrong = [w for w in expected['wrong'] if _plain(w) in low]
    if wrong:
        return False, 'answer also names a wrong candidate: ' + ', '.join(wrong)
    return True, 'ok'


def _incidents(value, expected):
    start, end = value.find('['), value.rfind(']')
    if start < 0 or end < start:
        return False, 'no JSON array in the answer'
    try:
        rows = json.loads(value[start:end + 1])
    except ValueError as e:
        return False, f'answer is not valid JSON: {e}'
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return False, 'answer is not an array of objects'
    want = {i['id']: i for i in expected['incidents']}
    got = {}
    for r in rows:
        got[str(r.get('id', '')).strip().upper()] = r
    problems = []
    missing, extra = sorted(set(want) - set(got)), sorted(set(got) - set(want))
    if missing:
        problems.append('missing ' + ','.join(missing))
    if extra:
        problems.append('extra ' + ','.join(extra))
    for key, w in want.items():
        r = got.get(key)
        if r is None:
            continue
        resolver = _plain(str(r.get('resolver', '')))
        if not all(part in resolver for part in _plain(w['resolver']).split()):
            problems.append(f'{key} resolver')
        cause = _plain(str(r.get('root_cause', ''))) + ' '
        if not any(k in cause for k in w['keywords']):
            problems.append(f'{key} root cause')
    return (not problems), ('ok' if not problems else '; '.join(problems))


def check(scenario, final_text, expected):
    """(correct, extracted value, detail)."""
    value = extract(final_text)
    if value is None:
        return False, None, 'no ANSWER line in the final message'
    if scenario == 'long_steps':
        ok, detail = _incidents(value, expected[scenario])
    else:
        ok, detail = _single(value, expected[scenario])
    return ok, value[:2000], detail
