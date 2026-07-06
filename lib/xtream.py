import json, time, hashlib
from .common import log, make_session

SERVER = 'http://inax.top:8080'
USERNAME = 'megarestream'
PASSWORD = 'Hehe321@restreamer'

SESSION = make_session()
_CACHE = {'channels': [], 'fetched_at': 0}
_CACHE_TTL = 300

def _hash_id(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]

def _build_url(path):
    from urllib.parse import quote
    return '{}/{}'.format(SERVER, path)

def fetch_pt_channels(force=False):
    now = int(time.time())
    if not force and _CACHE['channels'] and (now - _CACHE['fetched_at']) < _CACHE_TTL:
        return _CACHE['channels']

    try:
        api_url = '{}/player_api.php?username={}&password={}&action=get_live_streams'.format(
            SERVER, USERNAME, PASSWORD)
        resp = SESSION.get(api_url, timeout=20)
        if resp.status_code != 200:
            log('Xtream API error: {}'.format(resp.status_code))
            return _CACHE['channels']

        all_streams = resp.json()
        pt = []
        for s in all_streams:
            name = s.get('name', '')
            if not name.startswith('PT:'):
                continue
            stream_id = s.get('stream_id')
            name_clean = name.replace('PT: ', '').replace('PT:', '').strip()
            ch = {
                'id': _hash_id(str(stream_id)),
                'stream_id': stream_id,
                'name': name_clean,
                'tv': 'PT: ' + name_clean,
                'logo': s.get('stream_icon', ''),
                'category_id': s.get('category_id', ''),
                'group': 'Portugal',
            }
            pt.append(ch)

        _CACHE['channels'] = pt
        _CACHE['fetched_at'] = now
        log('Xtream: {} PT channels loaded'.format(len(pt)))
        return pt
    except Exception as e:
        log('Xtream fetch failed: {}'.format(e))
        return _CACHE['channels']

def get_stream_url(stream_id):
    from urllib.parse import quote
    pw_enc = quote(PASSWORD, safe='')
    return '{}/live/{}/{}/{}.m3u8'.format(SERVER, USERNAME, pw_enc, stream_id)
