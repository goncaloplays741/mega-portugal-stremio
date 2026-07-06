import os
import time
import requests
import tempfile

text_type = str

DEFAULT_TIMEOUT = 12
DEFAULT_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36'
)

PROFILE_DIR = os.path.join(tempfile.gettempdir(), 'megaportugal_stremio')
LOG_FILE = os.path.join(PROFILE_DIR, 'megaportugal_debug.log')

_settings_cache = {}

def set_setting(key, value):
    _settings_cache[key] = value

def get_setting_text(key, default=''):
    return _settings_cache.get(key, default)

def get_setting_bool(key, default=False):
    val = _settings_cache.get(key)
    if val is None:
        return default
    return str(val).lower() == 'true'

def get_setting_enum_value(key, values, default=None):
    raw = _settings_cache.get(key, '0')
    try:
        index = int(raw)
        if 0 <= index < len(values):
            return values[index]
    except:
        pass
    return values[0] if default is None else default

def ensure_dir(path):
    if not path:
        return path
    try:
        if not os.path.exists(path):
            os.makedirs(path)
    except:
        pass
    return path

ensure_dir(PROFILE_DIR)

def safe_text(value):
    if value is None:
        return ''
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    try:
        return str(value)
    except:
        return repr(value)

def log(message, level=None):
    try:
        timestamp = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write('{} {}\n'.format(timestamp, safe_text(message)))
    except:
        pass

def log_debug(message, component=None):
    prefix = '[Mega Portugal STREMIO DEBUG]'
    if component:
        prefix = '{}[{}]'.format(prefix, component)
    log('{} {}'.format(prefix, safe_text(message)))

def make_session(user_agent=None, retries=2):
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    session = requests.Session()
    session.headers.update({'User-Agent': user_agent or DEFAULT_USER_AGENT})
    if HTTPAdapter and Retry:
        retry = Retry(
            total=retries, connect=retries, read=retries,
            backoff_factor=0.35,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=frozenset(['GET', 'HEAD'])
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=8)
        session.mount('http://', adapter)
        session.mount('https://', adapter)
    return session
