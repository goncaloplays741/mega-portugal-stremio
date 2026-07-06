import hashlib
import json
import os
import sqlite3
import time

from .common import PROFILE_DIR, ensure_dir, log

CACHE_DIR = ensure_dir(os.path.join(PROFILE_DIR, 'navigation_cache'))
CACHE_DB_FILE = os.path.join(CACHE_DIR, 'megaportugal_cache.sqlite')
CACHE_SCHEMA_VERSION = 'megaportugal_cache_v1'
MAX_VALUE_BYTES = 8 * 1024 * 1024
CACHE_DB_TIMEOUT_SECONDS = 1.25
CACHE_DB_BUSY_TIMEOUT_MS = 1250
CACHE_SCHEMA_READY = False


def _to_text(value):
    if value is None:
        return ''
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return str(value)


def make_key(value):
    raw = _to_text(value).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _close_quietly(conn):
    try:
        if conn is not None:
            conn.close()
    except:
        pass


def _is_database_damage(exc):
    text = _to_text(exc).lower()
    markers = (
        'file is not a database', 'database disk image is malformed',
        'database corrupt', 'malformed database schema',
        'unsupported file format',
    )
    return any(marker in text for marker in markers)


def _quarantine_database(path):
    stamp = '{}.{}'.format(int(time.time()), os.getpid() if hasattr(os, 'getpid') else 0)
    moved = False
    for suffix in ('', '-wal', '-shm', '-journal'):
        source = path + suffix
        if not os.path.exists(source):
            continue
        target = '{}.corrupt.{}{}'.format(path, stamp, suffix)
        try:
            os.replace(source, target)
            moved = True
        except:
            pass
    return moved


def _table_columns(conn, table_name):
    try:
        return set(_to_text(row[1]) for row in conn.execute('PRAGMA table_info({})'.format(table_name)))
    except:
        return set()


def _schema_state(conn):
    try:
        wanted = set(('cache_entries', 'cache_meta'))
        names = set(_to_text(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('cache_entries','cache_meta')"
        ))
        if not names:
            return 'empty'
        if not wanted.issubset(names):
            return 'incomplete'
        entries = _table_columns(conn, 'cache_entries')
        meta = _table_columns(conn, 'cache_meta')
        required_entries = set(('namespace', 'cache_key', 'value_json', 'content_hash', 'updated_at', 'expires_at', 'etag', 'last_modified'))
        required_meta = set(('meta_key', 'meta_value'))
        return 'ready' if required_entries.issubset(entries) and required_meta.issubset(meta) else 'incomplete'
    except:
        return 'broken'


def _create_schema(conn):
    conn.execute(
        'CREATE TABLE IF NOT EXISTS cache_entries ('
        'namespace TEXT NOT NULL, cache_key TEXT NOT NULL, value_json TEXT NOT NULL, '
        'content_hash TEXT NOT NULL, updated_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, '
        "etag TEXT NOT NULL DEFAULT '', last_modified TEXT NOT NULL DEFAULT '', "
        'PRIMARY KEY(namespace, cache_key))'
    )
    conn.execute('CREATE INDEX IF NOT EXISTS idx_cache_entries_expiry ON cache_entries(namespace, expires_at)')
    conn.execute(
        'CREATE TABLE IF NOT EXISTS cache_meta ('
        'meta_key TEXT PRIMARY KEY, meta_value TEXT NOT NULL)'
    )
    conn.execute('INSERT OR REPLACE INTO cache_meta(meta_key, meta_value) VALUES (?, ?)', ('schema_version', CACHE_SCHEMA_VERSION))
    conn.commit()


def _connect(allow_recovery=True):
    global CACHE_SCHEMA_READY
    ensure_dir(CACHE_DIR)
    conn = None
    try:
        conn = sqlite3.connect(CACHE_DB_FILE, timeout=CACHE_DB_TIMEOUT_SECONDS)
        conn.execute('PRAGMA busy_timeout={}'.format(int(CACHE_DB_BUSY_TIMEOUT_MS)))
        state = _schema_state(conn)
        if state == 'empty':
            _create_schema(conn)
        elif state == 'incomplete':
            raise sqlite3.DatabaseError('incomplete cache schema')
        elif state == 'broken':
            raise sqlite3.DatabaseError('malformed cache schema')
        elif not CACHE_SCHEMA_READY:
            conn.execute('INSERT OR REPLACE INTO cache_meta(meta_key, meta_value) VALUES (?, ?)',
                         ('schema_version', CACHE_SCHEMA_VERSION))
            conn.commit()
        CACHE_SCHEMA_READY = True
        return conn
    except Exception as exc:
        _close_quietly(conn)
        CACHE_SCHEMA_READY = False
        if allow_recovery and _is_database_damage(exc):
            if _quarantine_database(CACHE_DB_FILE):
                return _connect(allow_recovery=False)
        raise


def get_record(namespace, cache_key):
    conn = None
    try:
        conn = _connect()
        row = conn.execute(
            'SELECT value_json, content_hash, updated_at, expires_at, etag, last_modified '
            'FROM cache_entries WHERE namespace=? AND cache_key=?',
            (_to_text(namespace), _to_text(cache_key))
        ).fetchone()
        if not row:
            return None
        value = json.loads(row[0])
        return {
            'value': value,
            'content_hash': _to_text(row[1]),
            'updated_at': int(row[2] or 0),
            'expires_at': int(row[3] or 0),
            'etag': _to_text(row[4]),
            'last_modified': _to_text(row[5]),
        }
    except:
        return None
    finally:
        _close_quietly(conn)


def is_fresh(record, now_ts=None):
    if not record:
        return False
    if now_ts is None:
        now_ts = int(time.time())
    try:
        return int(record.get('expires_at') or 0) > int(now_ts)
    except:
        return False


def set_record(namespace, cache_key, value, ttl_seconds, etag='', last_modified=''):
    conn = None
    try:
        payload = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        encoded = payload.encode('utf-8')
        if len(encoded) > MAX_VALUE_BYTES:
            return False
        now_ts = int(time.time())
        ttl = max(1, int(ttl_seconds or 1))
        content_hash = hashlib.sha256(encoded).hexdigest()
        conn = _connect()
        existing = conn.execute(
            'SELECT content_hash FROM cache_entries WHERE namespace=? AND cache_key=?',
            (_to_text(namespace), _to_text(cache_key))
        ).fetchone()
        if existing and _to_text(existing[0]) == content_hash:
            conn.execute(
                'UPDATE cache_entries SET updated_at=?, expires_at=?, etag=?, last_modified=? '
                'WHERE namespace=? AND cache_key=?',
                (now_ts, now_ts + ttl, _to_text(etag), _to_text(last_modified),
                 _to_text(namespace), _to_text(cache_key))
            )
        else:
            conn.execute(
                'INSERT OR REPLACE INTO cache_entries('
                'namespace, cache_key, value_json, content_hash, updated_at, expires_at, etag, last_modified'
                ') VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (_to_text(namespace), _to_text(cache_key), payload, content_hash,
                 now_ts, now_ts + ttl, _to_text(etag), _to_text(last_modified))
            )
        conn.commit()
        return True
    except:
        try:
            if conn is not None:
                conn.rollback()
        except:
            pass
        return False
    finally:
        _close_quietly(conn)


def clear_namespace(namespace):
    conn = None
    try:
        conn = _connect()
        cursor = conn.execute('DELETE FROM cache_entries WHERE namespace=?', (_to_text(namespace),))
        conn.commit()
        return int(cursor.rowcount or 0)
    except:
        return 0
    finally:
        _close_quietly(conn)
