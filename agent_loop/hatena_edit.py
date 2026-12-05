"""公開済み記事のタイトルを AtomPub で書き換える (本文はそのまま)。"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET

import requests
from requests.auth import HTTPBasicAuth

from .hatena_cleanup import NS, _entries

for _p, _u in [('', NS['a']), ('app', NS['app']), ('hatena', 'http://www.hatena.ne.jp/info/xmlns#')]:
    ET.register_namespace(_p, _u)


def _auth():
    user = os.environ['HATENA_USER_ID']
    return user, os.environ['HATENA_BLOG_ID'], HTTPBasicAuth(user, os.environ['HATENA_API_KEY'])


def find_edit_urls(public_urls: set[str]) -> dict[str, str]:
    """公開URL → AtomPub の編集URL。"""
    user, blog, auth = _auth()
    return {e['alternate']: e['edit'] for e in _entries(user, blog, auth)
            if e['alternate'] in public_urls and e['edit']}


def set_title(edit_url: str, new_title: str) -> str:
    """タイトルだけ変えて保存し、変更前のタイトルを返す。"""
    _, _, auth = _auth()
    r = requests.get(edit_url, auth=auth, timeout=60)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    title_el = root.find('a:title', NS)
    old = title_el.text or ''
    title_el.text = new_title
    # <updated> は元の値のまま送るので、公開日時は変わらない
    body = ET.tostring(root, encoding='utf-8', xml_declaration=True)
    r = requests.put(edit_url, data=body, auth=auth, timeout=60,
                     headers={'Content-Type': 'application/atom+xml; charset=utf-8'})
    r.raise_for_status()
    return old
