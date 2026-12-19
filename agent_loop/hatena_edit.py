"""公開済み記事のタイトル・本文を AtomPub で書き換える。公開日時は変えない。"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET

import requests
from requests.auth import HTTPBasicAuth

from .hatena_cleanup import NS, _entries

HATENABLOG_NS = 'http://www.hatena.ne.jp/info/xmlns#hatenablog'
for _p, _u in [('', NS['a']), ('app', NS['app']), ('hatena', 'http://www.hatena.ne.jp/info/xmlns#'),
               ('hatenablog', HATENABLOG_NS)]:
    ET.register_namespace(_p, _u)


def _auth():
    user = os.environ['HATENA_USER_ID']
    return user, os.environ['HATENA_BLOG_ID'], HTTPBasicAuth(user, os.environ['HATENA_API_KEY'])


def find_edit_urls(public_urls: set[str]) -> dict[str, str]:
    """公開URL → AtomPub の編集URL。"""
    user, blog, auth = _auth()
    return {e['alternate']: e['edit'] for e in _entries(user, blog, auth)
            if e['alternate'] in public_urls and e['edit']}


def _get(edit_url: str):
    _, _, auth = _auth()
    r = requests.get(edit_url, auth=auth, timeout=60)
    r.raise_for_status()
    return ET.fromstring(r.content)


def _put(edit_url: str, root) -> None:
    _, _, auth = _auth()
    # <updated> は元の値のまま送るので、公開日時は変わらない
    body = ET.tostring(root, encoding='utf-8', xml_declaration=True)
    r = requests.put(edit_url, data=body, auth=auth, timeout=60,
                     headers={'Content-Type': 'application/atom+xml; charset=utf-8'})
    r.raise_for_status()


def set_title(edit_url: str, new_title: str) -> str:
    """タイトルだけ変えて保存し、変更前のタイトルを返す。"""
    root = _get(edit_url)
    title_el = root.find('a:title', NS)
    old = title_el.text or ''
    title_el.text = new_title
    _put(edit_url, root)
    return old


def entries_without_category(public_urls: set[str]) -> dict[str, str]:
    """カテゴリーが1つも付いていない記事: 公開URL → 編集URL。"""
    user, blog, auth = _auth()
    return {e['alternate']: e['edit'] for e in _entries(user, blog, auth)
            if e['alternate'] in public_urls and e['edit'] and not e.get('categories')}


def add_categories(edit_url: str, categories: list[str]) -> None:
    """カテゴリーを付けて保存する (本文・公開日時はそのまま)。"""
    root = _get(edit_url)
    for c in categories:
        ET.SubElement(root, f'{{{NS["a"]}}}category', term=c)
    _put(edit_url, root)


def get_content(edit_url: str) -> str:
    """記事本文 (はてなに送った Markdown/HTML そのもの)。"""
    return _get(edit_url).findtext('a:content', default='', namespaces=NS)


def set_content(edit_url: str, new_content: str) -> None:
    """本文だけ差し替えて保存する。"""
    root = _get(edit_url)
    root.find('a:content', NS).text = new_content
    _put(edit_url, root)


def is_draft(edit_url: str) -> bool:
    root = _get(edit_url)
    return (root.findtext('app:control/app:draft', default='no', namespaces=NS) or '').strip() == 'yes'


def set_draft(edit_url: str) -> bool:
    """公開中の記事を下書きに戻す。本文・タイトル・日時はそのまま。
    はてなの仕様書に「公開→下書き」の記載がないため、保存後に読み直して下書きになったかを返す。"""
    root = _get(edit_url)
    control = root.find('app:control', NS)
    if control is None:
        control = ET.SubElement(root, f'{{{NS["app"]}}}control')
    draft = control.find('app:draft', NS)
    if draft is None:
        draft = ET.SubElement(control, f'{{{NS["app"]}}}draft')
    draft.text = 'yes'
    _put(edit_url, root)
    return is_draft(edit_url)


def set_published(edit_url: str) -> tuple[bool, str]:
    """下書きを公開に戻す (日時はそのまま)。(公開できたか, 公開後のURL) を返す。"""
    root = _get(edit_url)
    control = root.find('app:control', NS)
    if control is None:
        control = ET.SubElement(root, f'{{{NS["app"]}}}control')
    draft = control.find('app:draft', NS)
    if draft is None:
        draft = ET.SubElement(control, f'{{{NS["app"]}}}draft')
    draft.text = 'no'
    _put(edit_url, root)
    after = _get(edit_url)
    ok = (after.findtext('app:control/app:draft', default='no', namespaces=NS) or 'no').strip() != 'yes'
    url = next((l.get('href') for l in after.findall('a:link', NS) if l.get('rel') == 'alternate'), '')
    return ok, url or ''


def _alternate(root) -> str:
    return next((l.get('href') for l in root.findall('a:link', NS) if l.get('rel') == 'alternate'), '') or ''


def set_custom_url(edit_url: str, path: str) -> str:
    """記事のURL (/entry/ の後ろ) を path に変える。保存後に読み直した公開URLを返す。
    はてなの「カスタムURL」(AtomPub の hatenablog:custom-url)。本文・日時は変えない。"""
    root = _get(edit_url)
    el = root.find(f'{{{HATENABLOG_NS}}}custom-url')
    if el is None:
        el = ET.SubElement(root, f'{{{HATENABLOG_NS}}}custom-url')
    el.text = path
    _put(edit_url, root)
    return _alternate(_get(edit_url))
