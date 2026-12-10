"""Cloud Run ジョブの入口。GitHub の master にある最新のコードを取ってきて実行する。

これで、変更を master にマージするだけで次の実行から反映される
(Cloud Shell での再デプロイが要らない)。取ってこられなかった時は、
イメージに入っているコードでそのまま実行する。

  python -m agent_loop.bootstrap --scheduled   (引数は agent_loop.main にそのまま渡す)
  CODE_AUTO_UPDATE=0 にすると、イメージ内のコードだけで動く
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

REPO = os.environ.get('CODE_REPO', 'kyorochanfate-cmd/blog_auto')
BRANCH = os.environ.get('CODE_BRANCH', 'master')


def fetch_latest(here: Path) -> Path | None:
    url = f'https://codeload.github.com/{REPO}/tar.gz/refs/heads/{BRANCH}'
    with urllib.request.urlopen(url, timeout=60) as r:
        data = r.read()
    dest = Path(tempfile.mkdtemp(prefix='code-'))
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        try:
            tf.extractall(dest, filter='data')
        except TypeError:  # 古い Python
            tf.extractall(dest)
    root = next(p for p in dest.iterdir() if p.is_dir())
    if not (root / 'agent_loop' / 'main.py').exists():
        raise RuntimeError('agent_loop/main.py が見つからない')
    new_req = root / 'requirements.txt'
    old_req = here / 'requirements.txt'
    if new_req.exists() and (not old_req.exists() or new_req.read_bytes() != old_req.read_bytes()):
        print('[bootstrap] 必要なライブラリが変わったので入れ直します', flush=True)
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-q', '--no-cache-dir', '-r', str(new_req)],
                       check=True, timeout=900)
    return root


def main() -> None:
    here = Path(__file__).resolve().parent.parent
    target = here
    if os.environ.get('CODE_AUTO_UPDATE', '1') == '1':
        try:
            target = fetch_latest(here)
            print(f'[bootstrap] GitHub ({REPO} の {BRANCH}) の最新コードで実行します', flush=True)
        except Exception as e:
            print(f'[bootstrap] 最新コードを取れませんでした ({e})。イメージ内のコードで実行します', flush=True)
            target = here
    os.chdir(target)
    env = {**os.environ, 'PYTHONPATH': str(target)}
    os.execve(sys.executable, [sys.executable, '-m', 'agent_loop.main', *sys.argv[1:]], env)


if __name__ == '__main__':
    main()
