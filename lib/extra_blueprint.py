# -*- coding: utf-8 -*-
import json
from flask import Blueprint, jsonify, request, Response

from . import xtream

extra = Blueprint('extra', __name__, url_prefix='/extra')

ADDON_ID = 'community.megaportugalextra'
ADDON_NAME = 'Mega Portugal (Extra)'
ADDON_VERSION = '1.0.0'


@extra.route('/manifest.json')
def manifest():
    data = {
        'id': ADDON_ID,
        'version': ADDON_VERSION,
        'name': ADDON_NAME,
        'description': 'Canais PT via Xtream: Sport TV, Cartoon Network, Nickelodeon, SIC, TVI, RTP e muito mais.',
        'logo': 'https://i.imgur.com/1Q9ZqYL.png',
        'resources': [
            {'name': 'catalog', 'types': ['tv']},
            {'name': 'meta', 'types': ['tv']},
            {'name': 'stream', 'types': ['tv']},
        ],
        'types': ['tv'],
        'idPrefixes': ['xtream:'],
        'catalogs': [
            {'type': 'tv', 'id': 'tv_live', 'name': 'TV PT (Extra)'},
        ],
    }
    if request.args.get('json'):
        return Response(json.dumps(data, ensure_ascii=False, indent=2), mimetype='application/json')
    return jsonify(data)


@extra.route('/catalog/tv/tv_live.json')
def catalog_tv():
    channels = xtream.fetch_pt_channels()
    metas = []
    for ch in channels:
        metas.append({
            'id': ch['id'],
            'type': 'tv',
            'name': ch['name'],
            'poster': ch.get('logo') or 'https://i.imgur.com/1Q9ZqYL.png',
            'background': ch.get('logo') or 'https://i.imgur.com/1Q9ZqYL.png',
            'logo': ch.get('logo'),
            'description': 'Canal {} da Mega Portugal (Extra)'.format(ch['name']),
        })
    return jsonify({'metas': metas})


@extra.route('/meta/tv/<item_id>.json')
def meta_tv(item_id):
    channels = xtream.fetch_pt_channels()
    ch = next((c for c in channels if c['id'] == item_id[:16]), None)
    if not ch:
        return jsonify({'meta': {}})
    return jsonify({
        'meta': {
            'id': ch['id'],
            'type': 'tv',
            'name': ch['name'],
            'poster': ch.get('logo') or 'https://i.imgur.com/1Q9ZqYL.png',
            'background': ch.get('logo') or 'https://i.imgur.com/1Q9ZqYL.png',
            'logo': ch.get('logo'),
            'description': 'Canal {} da Mega Portugal (Extra)'.format(ch['name']),
        }
    })


@extra.route('/stream/tv/<item_id>.json')
def stream_tv(item_id):
    channels = xtream.fetch_pt_channels()
    ch = next((c for c in channels if c['id'] == item_id[:16]), None)
    if not ch:
        return jsonify({'streams': []})
    url = xtream.get_stream_url(ch['stream_id'])
    return jsonify({
        'streams': [{
            'name': ADDON_NAME,
            'description': ch['name'],
            'url': url,
        }]
    })


@extra.route('/health')
def health():
    return jsonify({'status': 'ok', 'addon': ADDON_ID, 'version': ADDON_VERSION})
