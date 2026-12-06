"""Google API の認証情報。

- GOOGLE_APPLICATION_CREDENTIALS にサービスアカウントの鍵ファイルがあれば、それを使う (GitHub Actions・手元)
- 無ければ実行環境の認証情報を使う (Cloud Run では、ジョブに設定したサービスアカウント。鍵ファイル不要)
"""

from __future__ import annotations

import os


def credentials(scopes: list[str]):
    path = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS', '')
    if path and os.path.exists(path):
        from google.oauth2 import service_account
        return service_account.Credentials.from_service_account_file(path, scopes=scopes)
    import google.auth
    creds, _ = google.auth.default(scopes=scopes)
    return creds
