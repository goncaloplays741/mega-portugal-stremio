# -*- coding: utf-8 -*-
"""Mega Portugal - Stremio Addon

Servidor HTTP que implementa o protocolo Stremio para:
  - Catálogo TMDB (filmes e séries)
  - TV ao vivo portuguesa (M3U)
  - Meta-dados TMDB
  - Streams de TV ao vivo
"""

import os
import sys
import json
import time
import re
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from flask import Flask, jsonify, request, Response, redirect
except ImportError:
    print('ERRO: flask nao instalado. Corre: pip install flask requests')
    sys.exit(1)

from lib import tmdb, m3u
from lib.common import log, DEFAULT_USER_AGENT, make_session
from lib.extra_blueprint import extra as extra_blueprint

app = Flask(__name__)

@app.after_request
def add_cors(response):
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Headers'] = '*'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    return response

@app.before_request
def handle_options():
    if request.method == 'OPTIONS':
        resp = Response()
        resp.headers['Access-Control-Allow-Origin'] = '*'
        resp.headers['Access-Control-Allow-Headers'] = '*'
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.status_code = 200
        return resp

ADDON_ID = 'community.megaportugal'
ADDON_NAME = 'Mega Portugal'
ADDON_VERSION = '1.0.0'

_LIVE_TV_CACHE = {'groups': [], 'fetched_at': 0}
_LIVE_TV_CACHE_TTL = 120


def _slugify(text):
    text = re.sub(r'[^a-zA-Z0-9]+', '-', text).strip('-').lower()
    return text or 'canal'


def _get_tv_channels():
    now_ts = int(time.time())
    if _LIVE_TV_CACHE['groups'] and (now_ts - _LIVE_TV_CACHE['fetched_at']) < _LIVE_TV_CACHE_TTL:
        return _LIVE_TV_CACHE['groups']

    try:
        lists = m3u.get_lists()
    except Exception as exc:
        log('Erro a obter listas M3U: {}'.format(exc))
        return _LIVE_TV_CACHE.get('groups', [])

    all_groups = []
    seen_ids = set()

    for m3u_url in lists:
        try:
            ordered_groups, group_counts = m3u.get_group_index(m3u_url)
            if 'lista02' in m3u_url:
                allowed = {'Portugal Sportv', 'Portugal Abertos', 'Portugal Esportes',
                           'Portugal Notícias', 'Portugal Reality', 'Portugal Variedades'}
            elif 'lista05' in m3u_url:
                allowed = {'Canais | Portugal (PT)'}
            else:
                allowed = set(ordered_groups)

            for group in ordered_groups:
                if group not in allowed:
                    continue
                channels = m3u.get_group_channels(m3u_url, group)
                for ch in channels:
                    ch_id = ch.get('id', '')
                    if ch_id in seen_ids:
                        continue
                    seen_ids.add(ch_id)
                    stream_url_m3u8 = m3u.convert_to_m3u8(ch['url'])
                    all_groups.append({
                        'id': ch_id,
                        'name': ch['name'],
                        'url': ch['url'],
                        'url_m3u8': stream_url_m3u8,
                        'logo': ch.get('logo', ''),
                        'group': group,
                        'tvg_id': ch.get('tvg_id', ''),
                        'tvg_name': ch.get('tvg_name', ch['name']),
                    })
        except Exception as exc:
            log('Erro a processar lista {}: {}'.format(m3u_url, exc))

    _LIVE_TV_CACHE['groups'] = all_groups
    _LIVE_TV_CACHE['fetched_at'] = now_ts
    return all_groups


# ─── Manifest ────────────────────────────────────────────────────────────────

@app.route('/manifest.json')
def manifest():
    manifest_data = {
        'id': ADDON_ID,
        'version': ADDON_VERSION,
        'name': ADDON_NAME,
        'description': 'TV ao vivo portuguesa com Sport TV, RTP, SIC, TVI e catalogo TMDB.',
        'logo': 'https://i.imgur.com/1Q9ZqYL.png',
        'resources': [
            {'name': 'catalog', 'types': ['movie', 'series', 'tv']},
            {'name': 'meta', 'types': ['movie', 'series', 'tv']},
            {'name': 'stream', 'types': ['movie', 'series', 'tv']},
        ],
        'types': ['movie', 'series', 'tv'],
        'idPrefixes': ['tmdb:', 'tt'],
        'catalogs': [
            {
                'type': 'movie',
                'id': 'movie_trending',
                'name': 'Filmes em Alta',
            },
            {
                'type': 'movie',
                'id': 'movie_top',
                'name': 'Filmes Top Avaliados',
            },
            {
                'type': 'movie',
                'id': 'movie_now_playing',
                'name': 'Filmes nos Cinemas',
            },
            {
                'type': 'series',
                'id': 'series_trending',
                'name': 'Series em Alta',
            },
            {
                'type': 'series',
                'id': 'series_top',
                'name': 'Series Top Avaliadas',
            },
            {
                'type': 'series',
                'id': 'series_on_the_air',
                'name': 'Series no Ar',
            },
            {
                'type': 'tv',
                'id': 'tv_live',
                'name': 'TV ao Vivo',
            },
        ],
    }
    if request.args.get('json'):
        return Response(json.dumps(manifest_data, ensure_ascii=False, indent=2),
                        mimetype='application/json')
    return jsonify(manifest_data)


# ─── Catalog ─────────────────────────────────────────────────────────────────

@app.route('/catalog/<type_>/<catalog_id>.json')
def catalog(type_, catalog_id):
    extra = {}
    if request.args:
        extra = dict(request.args)

    if type_ == 'tv' and catalog_id == 'tv_live':
        return _catalog_tv(extra)

    skip_val = int(extra.get('skip', 0))
    page = (skip_val // 20) + 1 if skip_val else 1

    type_map = {
        'movie_trending': ('movie', 'trending'),
        'movie_top': ('movie', 'top'),
        'movie_now_playing': ('movie', 'now_playing'),
        'movie_upcoming': ('movie', 'upcoming'),
        'series_trending': ('series', 'trending'),
        'series_top': ('series', 'top'),
        'series_on_the_air': ('series', 'on_the_air'),
        'series_recent_premieres': ('series', 'recent_premieres'),
    }

    if catalog_id not in type_map:
        return jsonify({'metas': []})

    media_type, category = type_map[catalog_id]
    try:
        items = tmdb.get_items(media_type, category, page=page)
    except Exception as exc:
        log('Erro TMDB catalog {}: {}'.format(catalog_id, exc))
        items = []

    metas = []
    for item in items:
        meta = {
            'id': 'tmdb:{}:{}'.format(item['type'], item['id'].split(':')[-1]),
            'type': item['type'],
            'name': item['name'],
            'poster': item.get('poster'),
            'background': item.get('background'),
            'description': item.get('description'),
            'year': item.get('year'),
        }
        metas.append(meta)

    return jsonify({'metas': metas})


def _catalog_tv(extra):
    try:
        channels = _get_tv_channels()
    except Exception as exc:
        log('Erro TV catalog: {}'.format(exc))
        channels = []

    metas = []
    for ch in channels:
        ch_id = ch['id'][:16]
        meta = {
            'id': ch_id,
            'type': 'tv',
            'name': ch['name'],
            'poster': ch.get('logo') or 'https://i.imgur.com/1Q9ZqYL.png',
            'background': ch.get('logo') or 'https://i.imgur.com/1Q9ZqYL.png',
            'logo': ch.get('logo'),
            'description': 'Canal {} do grupo {}'.format(ch['name'], ch.get('group', '')),
        }
        metas.append(meta)

    return jsonify({'metas': metas})


# ─── Meta ────────────────────────────────────────────────────────────────────

@app.route('/meta/tv/<item_id>.json')
def meta_tv(item_id):
    return _meta_tv(item_id)

@app.route('/meta/<type_>/<item_id>.json')
def meta(type_, item_id):
    if type_ == 'tv':
        return _meta_tv(item_id)

    if item_id.startswith('tmdb:'):
        parts = item_id.split(':')
        if len(parts) >= 3:
            media_type = parts[1]
            tmdb_id = parts[2]
        else:
            return jsonify({'meta': {}})
    else:
        tmdb_id = item_id
        media_type = type_

    try:
        data = tmdb.get_meta(media_type, tmdb_id)
    except Exception as exc:
        log('Erro TMDB meta: {}'.format(exc))
        data = {}

    if not data.get('name'):
        return jsonify({'meta': {}})

    meta_data = {
        'id': 'tmdb:{}:{}'.format(media_type, tmdb_id),
        'type': media_type,
        'name': data.get('name'),
        'poster': data.get('poster'),
        'background': data.get('background'),
        'description': data.get('description'),
        'year': int(data['year']) if data.get('year') else None,
    }

    if media_type == 'series':
        try:
            seasons = tmdb.get_seasons(media_type, tmdb_id)
            meta_data['videos'] = []
            for season in seasons:
                try:
                    episodes = tmdb.get_episodes(media_type, tmdb_id, season['season_number'])
                except:
                    episodes = []
                for ep in episodes:
                    meta_data['videos'].append({
                        'id': '{}:{}:{}'.format(tmdb_id, season['season_number'], ep['episode_number']),
                        'title': ep['name'],
                        'season': season['season_number'],
                        'episode': ep['episode_number'],
                        'released': str(ep.get('year', '')),
                        'thumbnail': ep.get('poster'),
                    })
        except Exception as exc:
            log('Erro a obter episodios: {}'.format(exc))

    return jsonify({'meta': meta_data})


def _meta_tv(item_id):
    channels = _get_tv_channels()
    tv_id = item_id[:16]

    ch = None
    for c in channels:
        if c['id'].startswith(tv_id):
            ch = c
            break

    if not ch:
        return jsonify({'meta': {}})

    meta_data = {
        'id': ch['id'][:16],
        'type': 'tv',
        'name': ch['name'],
        'poster': ch.get('logo') or 'https://i.imgur.com/1Q9ZqYL.png',
        'background': ch.get('logo') or 'https://i.imgur.com/1Q9ZqYL.png',
        'logo': ch.get('logo'),
        'description': 'Canal {} do grupo {}'.format(ch['name'], ch.get('group', '')),
    }
    return jsonify({'meta': meta_data})


# ─── Stream ──────────────────────────────────────────────────────────────────

@app.route('/stream/tv/<item_id>.json')
def stream_tv(item_id):
    return _stream_tv(item_id)

@app.route('/stream/<type_>/<item_id>.json')
def stream(type_, item_id):
    if type_ == 'tv':
        return _stream_tv(item_id)

    if item_id.startswith('tmdb:'):
        parts = item_id.split(':')
        if len(parts) >= 3:
            media_type = parts[1]
            tmdb_id = parts[2]
        else:
            return jsonify({'streams': []})
    else:
        tmdb_id = item_id
        media_type = type_

    streams = _search_streams(media_type, tmdb_id)
    return jsonify({'streams': streams})


@app.route('/stream/<type_>/<item_id>/<season>/<episode>.json')
def stream_episode(type_, item_id, season, episode):
    if item_id.startswith('tmdb:'):
        parts = item_id.split(':')
        if len(parts) >= 3:
            tmdb_id = parts[2]
        else:
            return jsonify({'streams': []})
    else:
        tmdb_id = item_id

    streams = _search_streams('series', tmdb_id, season=season, episode=episode)
    return jsonify({'streams': streams})


def _search_streams(media_type, tmdb_id, season=None, episode=None):
    """Procura streams no catalogo TMDB.

    Nota: O Mega Portugal Kodi nao tem fontes de VOD embutidas.
    Esta funcao e um placeholder - precisas de integrar um servico
    como Torrentio, Debrid ou similar para streams reais.
    """
    try:
        imdb_id = tmdb.get_imdb_id(tmdb_id, media_type)
    except:
        imdb_id = ''

    streams = []

    if imdb_id:
        streams.append({
            'name': 'Mega Portugal (TMDB)',
            'description': 'Usa Torrentio, Orion ou outro addon com IMDB ID: {}'.format(imdb_id),
            'infoHash': None,
            'url': None,
            'behaviorHints': {
                'notWebReady': True,
            }
        })

    if not streams:
        streams.append({
            'name': 'Sem Stream',
            'description': 'Nao ha fontes de video incorporadas. Instala Torrentio para filmes/series.',
            'infoHash': None,
            'url': None,
        })

    return streams


def _stream_tv(item_id):
    channels = _get_tv_channels()
    tv_id = item_id[:16]

    ch = None
    for c in channels:
        if c['id'].startswith(tv_id):
            ch = c
            break

    if not ch:
        return jsonify({'streams': []})

    streams = []
    seen_urls = set()

    raw_url = ch['url']
    m3u8_url = ch.get('url_m3u8') or raw_url
    ts_url = m3u.convert_to_ts(raw_url)

    from urllib.parse import quote as q_enc
    proxy_base = request.host_url.rstrip('/') + '/proxy/?url='

    urls_config = [
        ('Mega Portugal', m3u8_url, False),
        ('Mega Portugal (Proxy)', m3u8_url, True),
        ('Mega Portugal TS', ts_url, False),
        ('Mega Portugal TS (Proxy)', ts_url, True),
    ]

    for name, url, use_proxy in urls_config:
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        final_url = proxy_base + q_enc(url, safe='') if use_proxy else url
        streams.append({
            'name': name,
            'description': ch['name'],
            'url': final_url,
            'behaviorHints': {
                'notWebReady': use_proxy,
                'bingeGroup': 'tv_live_{}'.format(_slugify(ch['group'])),
            },
        })

    if not streams:
        streams.append({
            'name': 'Mega Portugal',
            'description': ch['name'],
            'url': raw_url,
        })

    return jsonify({'streams': streams})


# ─── Proxy ───────────────────────────────────────────────────────────────────

_PROXY_SESSION = make_session()
_PROXY_HEADERS = {
    'User-Agent': DEFAULT_USER_AGENT,
    'Referer': 'https://oneplayhd.com/',
    'Origin': 'https://oneplayhd.com',
}


@app.route('/proxy/')
def proxy_stream():
    url = request.args.get('url', '')
    if not url:
        return 'Missing url', 400

    try:
        resp = _PROXY_SESSION.get(url, headers=_PROXY_HEADERS, timeout=15, stream=True)
        if resp.status_code != 200:
            return 'Stream error: {}'.format(resp.status_code), resp.status_code

        content_type = resp.headers.get('Content-Type', '').lower()

        if 'm3u8' in content_type or 'application/vnd.apple.mpegurl' in content_type or url.endswith('.m3u8'):
            body = resp.text
            base_url = url.rsplit('/', 1)[0] + '/'
            import re as rx

            def rewrite_seg(m):
                seg_url = m.group(1)
                if seg_url.startswith('http'):
                    full = seg_url
                else:
                    full = (base_url + seg_url.lstrip('/'))
                return m.group(0).replace(seg_url, '/proxy/?url=' + quote(full, safe=''))

            body = rx.sub(r'(https?://[^\s#]+|(?:/(?:[^\s#/]+/)*)?[^\s#]+\.(?:ts|m3u8|aac|mp4|m4s)(?:[?#][^\s]*)?)', rewrite_seg, body)
            return Response(body, content_type='application/vnd.apple.mpegurl; charset=utf-8')

        def generate():
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    yield chunk

        return Response(generate(), content_type=content_type)
    except Exception as exc:
        log('Proxy error: {}'.format(exc))
        return 'Proxy error', 502


app.register_blueprint(extra_blueprint)


# ─── Health ──────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return redirect('/manifest.json')


@app.route('/health')
def health():
    return jsonify({'status': 'ok', 'addon': ADDON_ID, 'version': ADDON_VERSION})


# ─── Main ────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 7000))
    host = os.environ.get('HOST', '0.0.0.0')
    debug = os.environ.get('DEBUG', '').lower() == 'true'

    log('Mega Portugal Stremio Addon a iniciar em http://{}:{}'.format(host, port))
    log('Adiciona em Stremio: http://localhost:{}/manifest.json'.format(port))

    app.run(host=host, port=port, debug=debug)
