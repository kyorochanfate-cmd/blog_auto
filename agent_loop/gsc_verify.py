"""サービスアカウントを Search Console のサイト所有者にする (一度だけ実行)。

Search Console の画面からサービスアカウントをユーザー追加すると弾かれるため、
サービスアカウント自身が Site Verification API で所有権を確認する。

手順:
  1. python -m agent_loop.main --gsc-token
     → はてなブログに貼る <meta> タグが表示される
  2. はてなブログの 設定 → 詳細設定 → 「headに要素を追加」にそのタグを貼って保存
  3. python -m agent_loop.main --gsc-verify
     → 所有権を確認し、Search Console にサイトを登録する

前提: GCP プロジェクトで siteverification.googleapis.com と
      searchconsole.googleapis.com が有効になっていること。
環境変数: GSC_SITE_URL (例 https://tako-karamaru.hatenablog.com/), GOOGLE_APPLICATION_CREDENTIALS
"""

from __future__ import annotations

import os

from google.oauth2 import service_account
from googleapiclient.discovery import build

SCOPES = [
    'https://www.googleapis.com/auth/siteverification',
    'https://www.googleapis.com/auth/webmasters',
]


def _creds():
    return service_account.Credentials.from_service_account_file(
        os.environ['GOOGLE_APPLICATION_CREDENTIALS'], scopes=SCOPES)


def _site() -> dict:
    return {'type': 'SITE', 'identifier': os.environ['GSC_SITE_URL'].strip()}


def get_token() -> str:
    svc = build('siteVerification', 'v1', credentials=_creds(), cache_discovery=False)
    resp = svc.webResource().getToken(body={'site': _site(), 'verificationMethod': 'META'}).execute()
    return resp['token']


def verify() -> str:
    creds = _creds()
    sv = build('siteVerification', 'v1', credentials=creds, cache_discovery=False)
    sv.webResource().insert(verificationMethod='META', body={'site': _site()}).execute()
    sc = build('searchconsole', 'v1', credentials=creds, cache_discovery=False)
    url = _site()['identifier']
    sc.sites().add(siteUrl=url).execute()
    return url
