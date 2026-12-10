#!/usr/bin/env bash
# 毎朝の記事作成・週1回の分析を Google Cloud (Cloud Run ジョブ + Cloud Scheduler) で動かす設定。
# Cloud Shell で実行する。何度実行しても大丈夫 (2回目以降は更新になる)。
#
# 使い方 (Cloud Shell):
#   SPREADSHEET_ID=... GA4_PROPERTY_ID=... HATENA_USER_ID=... HATENA_BLOG_ID=... GSC_SITE_URL=... \
#     bash deploy/setup_cloud_run.sh
# 2回目以降は値を付けなくてよい (今のジョブに設定されている値を引き継ぐ):
#   bash deploy/setup_cloud_run.sh
#
# ジョブは毎回 GitHub の master の最新コードを取ってきて動く (agent_loop/bootstrap.py)。
# なので、コードの変更をマージするだけで反映され、この設定をやり直す必要はない。
#
# 鍵 (Gemini・はてな・楽天) は途中で聞かれるので、画面に貼り付ける (入力は表示されない)。
# 鍵は Secret Manager に保存され、2回目以降は聞かれない。入れ直すときは RESET_SECRETS=1 を付ける。
set -euo pipefail

PROJECT="${PROJECT:-blog-auto-tool-87676}"
REGION="${REGION:-asia-northeast1}"
JOB="${JOB:-agent-loop}"
SA="${SA:-agent-loop-sa@${PROJECT}.iam.gserviceaccount.com}"
SCHEDULE="${SCHEDULE:-0 7 * * *}"   # 毎朝 7:00 (日本時間)。月曜はこの中で週1回の分析も行う

cd "$(dirname "$0")/.."
gcloud config set project "$PROJECT" >/dev/null

# 指定されていない値は、今のジョブの設定から引き継ぐ
if gcloud run jobs describe "$JOB" --region "$REGION" >/dev/null 2>&1; then
  eval "$(gcloud run jobs describe "$JOB" --region "$REGION" --format=json | python3 -c '
import json, shlex, sys
keep = {"SPREADSHEET_ID", "GA4_PROPERTY_ID", "HATENA_USER_ID", "HATENA_BLOG_ID", "GSC_SITE_URL",
        "HATENA_DRAFT", "AMAZON_AFFILIATE_TAG"}
c = json.load(sys.stdin)["spec"]["template"]["spec"]["template"]["spec"]["containers"][0]
for e in c.get("env", []):
    n, v = e.get("name"), e.get("value")
    if n in keep and v is not None:
        print("export EXISTING_" + n + "=" + shlex.quote(v))
')"
  for v in SPREADSHEET_ID GA4_PROPERTY_ID HATENA_USER_ID HATENA_BLOG_ID GSC_SITE_URL HATENA_DRAFT AMAZON_AFFILIATE_TAG; do
    old="EXISTING_$v"
    if [ -z "${!v:-}" ] && [ -n "${!old:-}" ]; then export "$v=${!old}"; fi
  done
fi

for v in SPREADSHEET_ID GA4_PROPERTY_ID HATENA_USER_ID HATENA_BLOG_ID GSC_SITE_URL; do
  if [ -z "${!v:-}" ]; then echo "❌ $v が指定されていません (使い方はこのファイルの先頭を参照)"; exit 1; fi
done

echo "▶ 1/5 必要な機能を有効にしています (数分かかることがあります)"
gcloud services enable run.googleapis.com cloudscheduler.googleapis.com secretmanager.googleapis.com \
  cloudbuild.googleapis.com artifactregistry.googleapis.com sheets.googleapis.com \
  analyticsdata.googleapis.com siteverification.googleapis.com searchconsole.googleapis.com

if ! gcloud iam service-accounts describe "$SA" >/dev/null 2>&1; then
  echo "❌ サービスアカウント $SA が見つかりません"; exit 1
fi

echo "▶ 2/5 鍵を Secret Manager に保存しています"
# 環境変数名|Secret名|聞くときの説明
SECRETS=(
  "GEMINI_API_KEY|agent-loop-gemini-api-key|Gemini の APIキー"
  "HATENA_API_KEY|agent-loop-hatena-api-key|はてなブログの APIキー (設定→詳細設定→AtomPub)"
  "RAKUTEN_APP_ID|agent-loop-rakuten-app-id|楽天の アプリID (applicationId)"
  "RAKUTEN_ACCESS_KEY|agent-loop-rakuten-access-key|楽天の アクセスキー (pk_ で始まるもの)"
  "RAKUTEN_AFFILIATE_ID|agent-loop-rakuten-affiliate-id|楽天の アフィリエイトID"
)
SECRET_FLAGS=""
for row in "${SECRETS[@]}"; do
  IFS='|' read -r env name label <<<"$row"
  has_value=""
  if gcloud secrets describe "$name" >/dev/null 2>&1; then
    has_value="$(gcloud secrets versions list "$name" --filter='state=ENABLED' --limit=1 --format='value(name)' || true)"
  else
    gcloud secrets create "$name" --replication-policy=automatic >/dev/null
  fi
  if [ -z "$has_value" ] || [ "${RESET_SECRETS:-0}" = "1" ]; then
    value=""
    while [ -z "$value" ]; do
      read -rsp "  $label を貼り付けて Enter: " value; echo
      value="$(printf '%s' "$value" | tr -d '[:space:]')"
    done
    printf '%s' "$value" | gcloud secrets versions add "$name" --data-file=- >/dev/null
    echo "  ✔ $label を保存しました"
  else
    echo "  ✔ $label は保存済み"
  fi
  gcloud secrets add-iam-policy-binding "$name" --member="serviceAccount:$SA" \
    --role=roles/secretmanager.secretAccessor >/dev/null
  SECRET_FLAGS="${SECRET_FLAGS:+$SECRET_FLAGS,}$env=$name:latest"
done

echo "▶ 3/5 プログラムを Cloud Run ジョブとして登録しています (5分ほどかかります)"
ENV_VARS="^|^SPREADSHEET_ID=$SPREADSHEET_ID|GA4_PROPERTY_ID=$GA4_PROPERTY_ID|GA4_LOOKBACK_DAYS=7"
ENV_VARS="$ENV_VARS|GSC_SITE_URL=$GSC_SITE_URL|GSC_LOOKBACK_DAYS=28|GEMINI_MODEL=gemini-3.8-flash"
ENV_VARS="$ENV_VARS|HATENA_USER_ID=$HATENA_USER_ID|HATENA_BLOG_ID=$HATENA_BLOG_ID|HATENA_DRAFT=${HATENA_DRAFT:-0}"
# Amazon アソシエイトを再登録したら AMAZON_AFFILIATE_TAG=xxx-22 を付けて実行し直すと、Amazon ボタンが戻る
if [ -n "${AMAZON_AFFILIATE_TAG:-}" ]; then ENV_VARS="$ENV_VARS|AMAZON_AFFILIATE_TAG=$AMAZON_AFFILIATE_TAG"; fi
ENV_VARS="$ENV_VARS|GOOGLE_OAUTH_CLIENT_ID=dummy.apps.googleusercontent.com|ALLOWED_EMAILS=dummy@example.com"
gcloud run jobs deploy "$JOB" --source . --region "$REGION" --service-account "$SA" \
  --command python --args=-m,agent_loop.bootstrap,--scheduled \
  --task-timeout=3600 --max-retries=0 --memory=1Gi --cpu=1 \
  --set-env-vars="$ENV_VARS" --set-secrets="$SECRET_FLAGS"

echo "▶ 4/5 毎朝 7:00 に自動で動くように設定しています"
gcloud run jobs add-iam-policy-binding "$JOB" --region "$REGION" \
  --member="serviceAccount:$SA" --role=roles/run.invoker >/dev/null
URI="https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/$JOB:run"
SCHED_FLAGS=(--location "$REGION" --schedule "$SCHEDULE" --time-zone "Asia/Tokyo" --uri "$URI"
  --http-method POST --oauth-service-account-email "$SA"
  --oauth-token-scope "https://www.googleapis.com/auth/cloud-platform")
if gcloud scheduler jobs describe "$JOB-daily" --location "$REGION" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "$JOB-daily" "${SCHED_FLAGS[@]}" >/dev/null
else
  gcloud scheduler jobs create http "$JOB-daily" "${SCHED_FLAGS[@]}" >/dev/null
fi

echo "▶ 5/5 完了"
echo "✅ 毎朝 7:00 (日本時間) に記事作成、月曜はその前に週1回の分析が自動で動きます。"
echo "   今すぐ1回動かして確かめるには:  bash deploy/run_once.sh all"
