"""Google の検索に記事が登録 (インデックス) されているかの確認 (週1回、--weekly-review の中で実行)。

検索表示がほとんど無い時に、原因が「そもそも Google に登録されていない」のか
「登録はされているが順位が低い」のかで、打つ手が違う。Search Console の
URL 検査 API で記事ごとの登録状況を調べ、週報に件数だけ書く。
あわせて、はてなが作るサイトマップを Search Console に送っておく (送り直しても害はない)。

URL 検査 API の上限は1日2,000件なので、MAX_URLS 件までにしている。
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from urllib.parse import urlparse

log = logging.getLogger(__name__)
MAX_URLS = 200

# Search Console の coverageState を短い日本語に
_STATE_JA = {
    'Crawled - currently not indexed': 'クロール済み・未登録',
    'Discovered - currently not indexed': '発見済み・未クロール',
    'URL is unknown to Google': 'Googleが未発見',
    'Duplicate without user-selected canonical': '重複扱い',
    'Duplicate, Google chose different canonical than user': '重複扱い',
}


def summarize(results: list[tuple[str, str, str]]) -> str:
    """results: (記事ID, verdict, coverageState) → 週報の1文。"""
    if not results:
        return ''
    ok = [r for r in results if r[1] == 'PASS']
    focus = [r for r in results if '-f:' in r[0]]
    focus_ok = [r for r in focus if r[1] == 'PASS']
    reasons = Counter(_STATE_JA.get(r[2], r[2] or '不明') for r in results if r[1] != 'PASS')
    text = f'Google登録: {len(results)}記事中{len(ok)}記事が登録済み'
    if focus:
        text += f' (製品解説 {len(focus_ok)}/{len(focus)})'
    if reasons:
        text += '。未登録: ' + '、'.join(f'{k}{v}' for k, v in reasons.most_common(3))
    return text


def run(posted: list[dict], dry_run: bool = False) -> list[str]:
    site = os.environ.get('GSC_SITE_URL', '').strip()
    if not site or not posted:
        return []
    from googleapiclient.discovery import build
    from .gauth import credentials
    svc = build('searchconsole', 'v1', credentials=credentials(['https://www.googleapis.com/auth/webmasters']),
                cache_discovery=False)
    actions = []
    host = urlparse(posted[0]['url']).netloc
    if host and not dry_run:
        try:
            svc.sitemaps().submit(siteUrl=site, feedpath=f'https://{host}/sitemap_index.xml').execute()
        except Exception as e:
            log.info('sitemap submit failed: %s', str(e)[:200])
    # 新しい記事から調べる (上限に当たった時に、いま書いている記事の状況が分かるように)
    arts = sorted(posted, key=lambda a: a.get('posted_at', ''), reverse=True)[:MAX_URLS]
    results = []
    for a in arts:
        try:
            r = svc.urlInspection().index().inspect(body={'inspectionUrl': a['url'], 'siteUrl': site}).execute()
        except Exception as e:
            log.info('url inspection failed for %s: %s', a['url'], str(e)[:200])
            if not results:
                return ['Google登録の確認: URL検査APIが使えず休み']
            break
        st = (r.get('inspectionResult') or {}).get('indexStatusResult') or {}
        results.append((a.get('id', ''), st.get('verdict', ''), st.get('coverageState', '')))
    text = summarize(results)
    return actions + ([text] if text else [])
