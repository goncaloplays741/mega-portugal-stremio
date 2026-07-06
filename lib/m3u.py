import base64
import json
import os
import re
import sqlite3
import time

from .common import make_session, log, DEFAULT_TIMEOUT, PROFILE_DIR, ensure_dir
from urllib.parse import urlparse, urlunparse

MASTER_URL = base64.b64decode('aHR0cHM6Ly9vbmVwbGF5aGQuY29tL2xpc3Rhc19vbmVwbGF5L21hc3Rlci50eHQ=').decode('utf-8')
SESSION = make_session()
M3U_META_CACHE = {}
LISTS_CACHE = {'items': [], 'fetched_at': 0}
LISTS_CACHE_SECONDS = 120

NAV_CACHE_DIR = ensure_dir(os.path.join(PROFILE_DIR, 'navigation_cache'))
NAV_DB_FILE = os.path.join(NAV_CACHE_DIR, 'm3u_navigation.sqlite')
NAV_VALIDATION_SECONDS = 120
NAV_DB_TIMEOUT_SECONDS = 1.0
NAV_DB_BUSY_TIMEOUT_MS = 1000
NAV_SCHEMA_READY = False

EPG_CACHE_DIR = ensure_dir(os.path.join(PROFILE_DIR, 'epg_cache'))


def _to_text(value):
    if value is None:
        return ''
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return str(value)


def _nav_connect():
    global NAV_SCHEMA_READY
    ensure_dir(NAV_CACHE_DIR)
    conn = sqlite3.connect(NAV_DB_FILE, timeout=NAV_DB_TIMEOUT_SECONDS)
    conn.execute('PRAGMA busy_timeout={}'.format(int(NAV_DB_BUSY_TIMEOUT_MS)))
    if not NAV_SCHEMA_READY:
        conn.execute(
            'CREATE TABLE IF NOT EXISTS nav_sources ('
            'm3u_url TEXT PRIMARY KEY, etag TEXT, last_modified TEXT, '
            'cached_at INTEGER NOT NULL, hash TEXT NOT NULL)'
        )
        conn.execute(
            'CREATE TABLE IF NOT EXISTS nav_groups ('
            'm3u_url TEXT NOT NULL, group_name TEXT NOT NULL, '
            'channel_count INTEGER NOT NULL DEFAULT 0, '
            'PRIMARY KEY(m3u_url, group_name))'
        )
        conn.execute(
            'CREATE TABLE IF NOT EXISTS nav_channels ('
            'm3u_url TEXT NOT NULL, channel_id TEXT NOT NULL, '
            'name TEXT NOT NULL, url TEXT NOT NULL, '
            'logo TEXT DEFAULT "", group_name TEXT DEFAULT "", '
            'tvg_id TEXT DEFAULT "", tvg_name TEXT DEFAULT "", '
            'PRIMARY KEY(m3u_url, channel_id))'
        )
        conn.execute('CREATE INDEX IF NOT EXISTS idx_nav_channels_group ON nav_channels(m3u_url, group_name)')
        conn.commit()
        NAV_SCHEMA_READY = True
    return conn


def _nav_close(conn):
    try:
        if conn is not None:
            conn.close()
    except:
        pass


def _hash_text(text):
    import hashlib
    return hashlib.sha256(_to_text(text).encode('utf-8')).hexdigest()


def _parse_m3u(content):
    channels = []
    lines = content.split('\n')
    current_extinf = None
    for line in lines:
        line = line.strip()
        if line.startswith('#EXTINF:'):
            current_extinf = line
        elif line and not line.startswith('#'):
            url = line
            name = 'Canal'
            logo = ''
            tvg_id = ''
            tvg_name = ''
            group = ''
            if current_extinf:
                match = re.search(r'tvg-id="([^"]*)"', current_extinf)
                if match:
                    tvg_id = match.group(1)
                match = re.search(r'tvg-name="([^"]*)"', current_extinf)
                if match:
                    tvg_name = match.group(1)
                match = re.search(r'tvg-logo="([^"]*)"', current_extinf)
                if match:
                    logo = match.group(1)
                match = re.search(r'group-title="([^"]*)"', current_extinf)
                if match:
                    group = match.group(1)
                parts = current_extinf.rsplit(',', 1)
                if len(parts) > 1:
                    name = parts[-1].strip()
            channels.append({
                'name': name,
                'url': url,
                'logo': logo,
                'group': group,
                'tvg_id': tvg_id,
                'tvg_name': tvg_name or name,
                'id': _hash_text(url),
            })
            current_extinf = None
    return channels


def _fetch_m3u(url):
    try:
        resp = SESSION.get(url, timeout=DEFAULT_TIMEOUT)
        if resp.status_code == 200:
            return resp.text
    except Exception as exc:
        log('M3U fetch failed for {}: {}'.format(url, exc))
    return None


def _nav_refresh_m3u(m3u_url):
    conn = None
    try:
        conn = _nav_connect()
        row = conn.execute(
            'SELECT etag, last_modified, cached_at, hash FROM nav_sources WHERE m3u_url=?',
            (m3u_url,)
        ).fetchone()
        now_ts = int(time.time())
        if row:
            cached_at = int(row[2] or 0)
            if (now_ts - cached_at) <= NAV_VALIDATION_SECONDS:
                return {'etag': row[0], 'last_modified': row[1], 'cached_at': cached_at, 'hash': row[3]}

        headers = {}
        if row:
            if row[0]:
                headers['If-None-Match'] = row[0]
            if row[1]:
                headers['If-Modified-Since'] = row[1]

        resp = SESSION.get(m3u_url, timeout=DEFAULT_TIMEOUT, headers=headers or None)
        status = resp.status_code if hasattr(resp, 'status_code') else 0

        if status == 304 and row:
            conn.execute(
                'UPDATE nav_sources SET cached_at=? WHERE m3u_url=?',
                (now_ts, m3u_url)
            )
            conn.commit()
            return {'etag': row[0], 'last_modified': row[1], 'cached_at': now_ts, 'hash': row[3]}

        if status != 200:
            if row:
                return {'etag': row[0], 'last_modified': row[1], 'cached_at': cached_at, 'hash': row[3]}
            return None

        content = resp.text
        content_hash = _hash_text(content)
        new_etag = resp.headers.get('ETag', '') or ''
        new_lm = resp.headers.get('Last-Modified', '') or ''

        channels = _parse_m3u(content)

        conn.execute(
            'INSERT OR REPLACE INTO nav_sources(m3u_url, etag, last_modified, cached_at, hash) VALUES (?,?,?,?,?)',
            (m3u_url, new_etag, new_lm, now_ts, content_hash)
        )

        conn.execute('DELETE FROM nav_groups WHERE m3u_url=?', (m3u_url,))
        conn.execute('DELETE FROM nav_channels WHERE m3u_url=?', (m3u_url,))

        groups_seen = {}
        for ch in channels:
            ch_id = _hash_text(ch['url'])
            conn.execute(
                'INSERT OR REPLACE INTO nav_channels(m3u_url, channel_id, name, url, logo, group_name, tvg_id, tvg_name) '
                'VALUES (?,?,?,?,?,?,?,?)',
                (m3u_url, ch_id, ch['name'], ch['url'], ch['logo'],
                 ch['group'], ch['tvg_id'], ch['tvg_name'])
            )
            group_name = ch['group'] or 'Sem Grupo'
            groups_seen[group_name] = groups_seen.get(group_name, 0) + 1

        for group_name, count in groups_seen.items():
            conn.execute(
                'INSERT OR REPLACE INTO nav_groups(m3u_url, group_name, channel_count) VALUES (?,?,?)',
                (m3u_url, group_name, count)
            )

        conn.commit()
        return {'etag': new_etag, 'last_modified': new_lm, 'cached_at': now_ts, 'hash': content_hash}
    except Exception as exc:
        log('M3U refresh failed for {}: {}'.format(m3u_url, exc))
        return None
    finally:
        _nav_close(conn)


def get_lists(force=False):
    now_ts = int(time.time())
    cached_items = LISTS_CACHE.get('items') or []
    fetched_at = int(LISTS_CACHE.get('fetched_at') or 0)
    if (not force) and cached_items and (now_ts - fetched_at) <= LISTS_CACHE_SECONDS:
        return list(cached_items)

    items = [
        'https://oneplayhd.com/listas_oneplay/lista02.txt',
        'https://oneplayhd.com/listas_oneplay/lista05.txt',
    ]
    LISTS_CACHE['items'] = list(items)
    LISTS_CACHE['fetched_at'] = now_ts
    return items


def get_group_index(m3u_url):
    _nav_refresh_m3u(m3u_url)
    conn = None
    try:
        conn = _nav_connect()
        rows = conn.execute(
            'SELECT group_name, channel_count FROM nav_groups WHERE m3u_url=? ORDER BY group_name',
            (m3u_url,)
        ).fetchall()
        ordered = []
        counts = {}
        for row in rows:
            name = _to_text(row[0])
            count = int(row[1] or 0)
            ordered.append(name)
            counts[name] = count
        return ordered, counts
    except:
        return [], {}
    finally:
        _nav_close(conn)


def get_group_channels(m3u_url, group_name):
    _nav_refresh_m3u(m3u_url)
    conn = None
    try:
        conn = _nav_connect()
        rows = conn.execute(
            'SELECT channel_id, name, url, logo, group_name, tvg_id, tvg_name '
            'FROM nav_channels WHERE m3u_url=? AND group_name=? ORDER BY name',
            (m3u_url, group_name)
        ).fetchall()
        channels = []
        for row in rows:
            channels.append({
                'id': _to_text(row[0]),
                'name': _to_text(row[1]),
                'url': _to_text(row[2]),
                'logo': _to_text(row[3]),
                'group': _to_text(row[4]),
                'tvg_id': _to_text(row[5]),
                'tvg_name': _to_text(row[6]),
            })
        return channels
    except:
        return []
    finally:
        _nav_close(conn)


def get_all_channels(m3u_url):
    _nav_refresh_m3u(m3u_url)
    conn = None
    try:
        conn = _nav_connect()
        rows = conn.execute(
            'SELECT channel_id, name, url, logo, group_name, tvg_id, tvg_name '
            'FROM nav_channels WHERE m3u_url=? ORDER BY name',
            (m3u_url,)
        ).fetchall()
        channels = []
        for row in rows:
            channels.append({
                'id': _to_text(row[0]),
                'name': _to_text(row[1]),
                'url': _to_text(row[2]),
                'logo': _to_text(row[3]),
                'group': _to_text(row[4]),
                'tvg_id': _to_text(row[5]),
                'tvg_name': _to_text(row[6]),
            })
        return channels
    except:
        return []
    finally:
        _nav_close(conn)


def convert_to_m3u8(url):
    if not url:
        return url
    if '|' in url:
        url = url.split('|', 1)[0]
    if '%7C' in url:
        url = url.split('%7C', 1)[0]
    lowered = url.lower()
    if ('.m3u8' not in lowered and '/hl' not in lowered and url.count('/') > 4 and
            '.mp4' not in lowered and '.avi' not in lowered):
        parsed = urlparse(url)
        host_part = '{}://{}'.format(parsed.scheme, parsed.netloc)
        remainder = url.split(host_part, 1)[1]
        url = host_part + '/live' + remainder
        if remainder.lower().endswith('.ts'):
            url = url[:-3] + '.m3u8'
        else:
            url = url + '.m3u8'
    return url


def convert_to_ts(url):
    if not url:
        return url
    if '|' in url:
        url = url.split('|', 1)[0]
    if '%7C' in url:
        url = url.split('%7C', 1)[0]
    from urllib.parse import urlsplit, urlunsplit
    parts = urlsplit(url)
    path = parts.path or ''
    if '/live/' in path:
        path = path.replace('/live/', '/', 1)
    path = re.sub(r'\.m3u8$', '', path, flags=re.IGNORECASE)
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))
