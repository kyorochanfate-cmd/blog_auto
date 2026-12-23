"""Entrypoint for the AI agent loop.

Modes (in execution order for --all):
  --fetch-data  A: GA4 → ①現状データ
  --analyze     B: ①現状データ → Gemini → ②新テイスト方針指示書
  --write       C: ②方針 → Gemini → ③投稿待ち記事
  --publish     D: ③投稿待ち記事 → Hatena AtomPub
  --all         毎日の実行: A → 1製品1記事の解説記事を2本まで (focus_writer) → D
  --scheduled   Cloud Scheduler から毎朝呼ばれる: 月曜だけ先に週1回の分析、URLの復旧、そのあと --all
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / '.env')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Hatena auto-agent loop')
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument('--fetch-data', action='store_true', help='A: GA4 を集計してシートに追記')
    g.add_argument('--analyze', action='store_true', help='B: 傾向分析 → 方針更新')
    g.add_argument('--write', action='store_true', help='C (旧方式): 方針 → ニュース解説記事 → 投稿待ち追記')
    g.add_argument('--write-products', action='store_true', help='C: 楽天の人気商品を選んで紹介記事 → 投稿待ち追記')
    g.add_argument('--cleanup-drafts', action='store_true',
                   help='このシステムが送った Hatena の下書きを削除 (HATENA_CLEANUP_CONFIRM=1 の時だけ実際に削除)')
    g.add_argument('--tidy-list', action='store_true',
                   help='公開中の全記事を ⑩記事の整理 に書き出し、「下書きに戻す」候補を提案')
    g.add_argument('--tidy-run', action='store_true',
                   help='⑩で判断=下書き の記事を下書きに戻す (HATENA_CLEANUP_CONFIRM=1 の時だけ実際に変更)')
    g.add_argument('--write-focus', action='store_true', help='C: ニュースから1製品を選んで解説記事 → 投稿待ち追記')
    g.add_argument('--restore-urls', action='store_true',
                   help='公開に戻した時にURLが変わった記事を、元のURLに戻す (⑩の結果に「URL変更:」とある記事)')
    g.add_argument('--publish', action='store_true', help='D: 投稿待ち記事を公開')
    g.add_argument('--weekly-review', action='store_true', help='週1回: 記事ごとの成績を分析し、テーマ・タイトルを改善')
    g.add_argument('--gsc-token', action='store_true', help='Search Console 所有権確認用の meta タグを表示 (一度だけ)')
    g.add_argument('--gsc-verify', action='store_true', help='meta タグを貼った後、所有権を確認して登録 (一度だけ)')
    g.add_argument('--backfill', action='store_true', help='既存の posted 記事を④公開済みに取り込む (一度だけ実行)')
    g.add_argument('--all', action='store_true', help='毎日の実行: GA4集計 → 1製品の解説記事 → 公開')
    g.add_argument('--scheduled', action='store_true',
                   help='毎朝の自動実行: 月曜 (日本時間) は週1回の分析を先に行い、そのあと --all')
    parser.add_argument('--verbose', '-v', action='store_true')
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    )

    import os

    from . import (analytics_hub, article_writer, hatena_cleanup, hatena_publisher,
                   product_writer, sheets, trend_analyzer)

    rc = 0

    if args.scheduled:
        from datetime import datetime, timedelta, timezone
        weekly_rc = 0
        if datetime.now(timezone(timedelta(hours=9))).weekday() == 0:  # 月曜
            weekly_rc = main(['--weekly-review'] + (['-v'] if args.verbose else []))
        # 公開に戻した時に変わってしまったURLを元に戻す (対象が無ければ何もしない)。
        # 失敗してもその日の記事は書く
        main(['--restore-urls'] + (['-v'] if args.verbose else []))
        # 週1回の分析が失敗しても、その日の記事は書く
        return max(main(['--all'] + (['-v'] if args.verbose else [])), weekly_rc)

    if args.gsc_token or args.gsc_verify:
        from . import gsc_verify
        try:
            if args.gsc_token:
                print('[gsc] はてなブログの「headに要素を追加」に貼るタグ:')
                print(gsc_verify.get_token())
            else:
                print(f'[gsc] 所有権を確認し、Search Console に登録しました: {gsc_verify.verify()}')
        except Exception as e:
            logging.exception('gsc setup failed')
            print(f'[gsc] ERROR: {e}', file=sys.stderr)
            return 1
        return 0

    if args.weekly_review:
        from . import performance
        try:
            r = performance.run()
            print('[weekly] ' + ' | '.join(str(x) for x in r['row']))
        except Exception as e:
            logging.exception('weekly review failed')
            print(f'[weekly] ERROR: {e}', file=sys.stderr)
            return 1
        return 0

    if args.cleanup_drafts:
        hatena_cleanup.run(confirm=os.environ.get('HATENA_CLEANUP_CONFIRM') == '1')
        return 0

    if args.restore_urls:
        from . import tidy
        try:
            msg = tidy.restore_urls()
            print(f'[restore-urls] {msg or "対象なし"}')
        except Exception as e:
            logging.exception('restore-urls failed')
            print(f'[restore-urls] ERROR: {e}', file=sys.stderr)
            return 1
        return 0

    if args.tidy_list or args.tidy_run:
        from . import tidy
        try:
            if args.tidy_list:
                return tidy.run_list()
            return tidy.run_apply(confirm=os.environ.get('HATENA_CLEANUP_CONFIRM') == '1')
        except Exception as e:
            logging.exception('tidy failed')
            print(f'[tidy] ERROR: {e}', file=sys.stderr)
            return 1

    if args.backfill:
        try:
            sheets.ensure_headers()
            n = sheets.backfill_published_from_queue()
            print(f'[backfill] copied {n} rows from ③ to ④')
        except Exception as e:
            logging.exception('backfill failed')
            print(f'[backfill] ERROR: {e}', file=sys.stderr)
            return 1
        return 0

    if args.fetch_data or args.all:
        try:
            n = analytics_hub.run()
            print(f'[fetch-data] appended_rows={n}')
        except Exception as e:
            logging.exception('fetch-data failed')
            print(f'[fetch-data] ERROR: {e}', file=sys.stderr)
            rc = 1

    if args.analyze:
        try:
            text = trend_analyzer.run()
            print(f'[analyze] policy_chars={len(text)}')
        except Exception as e:
            logging.exception('analyze failed')
            print(f'[analyze] ERROR: {e}', file=sys.stderr)
            rc = 1

    if args.write:
        try:
            title = article_writer.run()
            print(f'[write] title={title!r}')
        except Exception as e:
            logging.exception('write failed')
            print(f'[write] ERROR: {e}', file=sys.stderr)
            rc = 1

    if args.write_focus or args.all:
        from . import focus_writer
        try:
            titles = focus_writer.run()
            print(f'[write-focus] titles={titles!r}')
        except Exception as e:
            logging.exception('write-focus failed')
            print(f'[write-focus] ERROR: {e}', file=sys.stderr)
            rc = 1

    if args.write_products:
        try:
            title = product_writer.run()
            print(f'[write-products] title={title!r}')
        except Exception as e:
            logging.exception('write-products failed')
            print(f'[write-products] ERROR: {e}', file=sys.stderr)
            rc = 1

    if args.publish or args.all:
        try:
            ok, ng = hatena_publisher.run()
            print(f'[publish] success={ok} failed={ng}')
            if ng:
                rc = max(rc, 2)
        except Exception as e:
            logging.exception('publish failed')
            print(f'[publish] ERROR: {e}', file=sys.stderr)
            rc = 1

    return rc


if __name__ == '__main__':
    sys.exit(main())
