"""このシステムが下書き保存したまま放置された記事を Hatena から削除する。

削除してよいのは次の両方を満たす記事だけ:
  - Hatena 上で下書き (app:draft = yes)
  - URL が ③投稿待ち記事で status=posted として記録されている
    (= このシステムが送ったもの。あなたが手で書いた下書きは対象外)

使い方: python -m agent_loop.main --cleanup-drafts            # 対象を表示するだけ
        HATENA_CLEANUP_CONFIRM=1 python -m agent_loop.main --cleanup-drafts  # 実際に削除
"""

from __future__ import annotations

import logging
import os
import xml.etree.ElementTree as ET

import requests
from requests.auth import HTTPBasicAuth

from . import sheets

log = logging.getLogger(__name__)
NS = {'a': 'http://www.w3.org/2005/Atom', 'app': 'http://www.w3.org/2007/app'}


def _entries(user: str, blog: str, auth) -> list[dict]:
    url = f'https://blog.hatena.ne.jp/{user}/{blog}/atom/entry'
    out = []
    for _ in range(200):  # 安全のためページ数に上限
        r = requests.get(url, auth=auth, timeout=60)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for e in root.findall('a:entry', NS):
            draft = (e.findtext('app:control/app:draft', default='no', namespaces=NS) or 'no').strip()
            links = {l.get('rel'): l.get('href') for l in e.findall('a:link', NS)}
            out.append({
                'title': e.findtext('a:title', default='', namespaces=NS),
                'published': e.findtext('a:published', default='', namespaces=NS),
                'draft': draft == 'yes',
                'edit': links.get('edit'),
                'alternate': links.get('alternate'),
                'categories': [c.get('term') for c in e.findall('a:category', NS)],
            })
        nxt = next((l.get('href') for l in root.findall('a:link', NS) if l.get('rel') == 'next'), None)
        if not nxt:
            break
        url = nxt
    return out


def run(confirm: bool) -> tuple[int, int]:
    user = os.environ['HATENA_USER_ID']
    blog = os.environ['HATENA_BLOG_ID']
    auth = HTTPBasicAuth(user, os.environ['HATENA_API_KEY'])
    ours = sheets.list_agent_posted_urls()
    entries = _entries(user, blog, auth)
    targets = [e for e in entries if e['draft'] and e['edit'] and e['alternate'] in ours]
    print(f'[cleanup] 全記事 {len(entries)} / 下書き {sum(e["draft"] for e in entries)} / '
          f'削除対象 {len(targets)}（このシステムが送った下書きのみ）')
    for e in targets:
        print(f'  - {e["title"]}')
    if not confirm:
        print('[cleanup] 確認モードのため削除していません (HATENA_CLEANUP_CONFIRM=1 で削除)')
        return len(targets), 0
    deleted = 0
    for e in targets:
        r = requests.delete(e['edit'], auth=auth, timeout=60)
        if r.status_code in (200, 204):
            deleted += 1
        else:
            log.warning('delete failed %s: %s', e['title'], r.status_code)
    print(f'[cleanup] {deleted}/{len(targets)} 件を削除しました')
    return len(targets), deleted
