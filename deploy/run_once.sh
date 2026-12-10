#!/usr/bin/env bash
# Cloud Run ジョブを1回だけ、指定のモードで動かして、結果 (ログ) を表示する。Cloud Shell で実行。
#
#   bash deploy/run_once.sh all              # 記事を1本書いて公開 (毎朝と同じ)
#   bash deploy/run_once.sh weekly-review    # 週1回の分析
#   bash deploy/run_once.sh gsc-token        # Search Console 用の <meta> タグを表示
#   bash deploy/run_once.sh gsc-verify       # <meta> タグを貼った後の所有権確認
#   bash deploy/run_once.sh cleanup-drafts   # 消す対象の下書きを表示するだけ
#   CONFIRM=1 bash deploy/run_once.sh cleanup-drafts   # 実際に削除
#   bash deploy/run_once.sh tidy-list        # 公開中の記事を ⑩記事の整理 シートに書き出す
#   bash deploy/run_once.sh tidy-run         # 下書きに戻す対象を表示するだけ
#   CONFIRM=1 bash deploy/run_once.sh tidy-run         # 実際に下書きに戻す
set -uo pipefail

PROJECT="${PROJECT:-blog-auto-tool-87676}"
REGION="${REGION:-asia-northeast1}"
JOB="${JOB:-agent-loop}"
MODE="${1:?モードを指定してください (例: bash deploy/run_once.sh all)}"

gcloud config set project "$PROJECT" >/dev/null
echo "▶ $MODE を実行しています (終わるまで数分かかります)…"
EXEC="$(gcloud run jobs execute "$JOB" --region "$REGION" --wait \
  --args="-m,agent_loop.bootstrap,--$MODE" \
  --update-env-vars="HATENA_CLEANUP_CONFIRM=${CONFIRM:-0}" \
  --format='value(metadata.name)')"
status=$?
if [ -z "$EXEC" ]; then
  EXEC="$(gcloud run jobs executions list --job "$JOB" --region "$REGION" --limit 1 --format='value(name)')"
fi
echo "▶ ログ (表示まで少し待ちます)"
sleep 15
gcloud logging read \
  "resource.type=cloud_run_job AND resource.labels.job_name=$JOB AND labels.\"run.googleapis.com/execution_name\"=$EXEC" \
  --order=asc --limit=300 --format='value(textPayload)'
if [ $status -eq 0 ]; then echo "✅ 完了"; else echo "⚠ 途中でエラーがありました (上のログを確認)"; fi
