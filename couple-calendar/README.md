# りまいんたろう — 夫婦のスケジュール・コンシェルジュ

夫婦で使う **Googleの共有カレンダー** を、そのまま予定の保管場所として使います。
その上に入り口を2つ用意しました。

- **Claude Code** から「来週土曜の18時から、ふたりで焼肉を入れて」と頼む（MCPサーバー）
- **LINE** でコンシェルジュの「りまいんたろう」と会話して、予定の確認・登録・変更・空き時間探しをする（Webhookサーバー）

スマホのGoogleカレンダーアプリからも、これまでどおり直接予定を入れられます。どの入り口から入れても、同じ1つのカレンダーに集まります。

```
 Claude Code ──(MCP)──┐
                      ├──> 共通のカレンダー操作 (tools.py) ──> Google 共有カレンダー <── カレンダーアプリ
 LINE ──> Cloud Run ──┘        ↑
          (Webhook)       Claude API（コンシェルジュ）
```

## できること

| 機能 | 例 |
| --- | --- |
| 予定の確認 | 「今週の予定は？」「はなこの来月の予定を教えて」 |
| 登録 | 「金曜19時から21時、ふたりでディナー」「23日は結婚記念日（終日）」「毎週火曜7:30にゴミ出し」 |
| 変更・削除 | 「ディナーを土曜に変えて」「歯医者キャンセルになった」 |
| 空き時間探し | 「来週、ふたりとも空いてる夜は？」（各自の個人カレンダーも見られます） |
| 画像から登録 | 学校のお便り・チラシ・招待状・予約完了画面のスクショを送ると、日時を読み取って登録 |
| 文章から登録 | 予定が書かれたメールやメッセージを貼り付けて送ると、そこから登録 |
| 仕事の出張・外出・移動 | 仕事のカレンダーから出張・外出・移動だけを毎朝自動で写す。「仕事の出張を入れて」と頼めばすぐ写す（任意） |
| リマインド | 「明日の7時に燃えるごみって教えて」「歯医者の1時間前に声かけて」「はなこに18時に牛乳って送って」 |
| カレンダーの画像 | 「今週の予定を画像で」「来月のカレンダー見せて」（週の予定表・月のカレンダーを画像で送る） |
| メールを送る | 「不動産屋に日曜希望ってメールして」→ 下書きを見せて「送って」で送信（Gmail の持ち主だけ・任意） |
| 乗換案内・経路 | 「新宿から箱根湯本まで何時の電車に乗ればいい？」（Web で調べて答える） |
| ブラウザでページを見る | 「https://… これ見て」「運行情報の画面を見せて」（見るだけ。ログイン・予約・購入はしない） |

予定には **担当者**（夫・妻・ふたり）が付きます。担当者ごとに予定の色が変わるので、カレンダーアプリでもひと目で分かります。カレンダーアプリから直接入れた予定も、色か作成者のアカウントで担当者を見分けます。

LINEでは、1対1のトークでも、夫婦＋ボットのグループトークでも使えます。

- **1対1のトーク**: テキストや画像を送ると、すぐに答えます。画像を何枚かまとめて送ったときは、全部届いてから1回で読みます。
- **グループトーク**: 呼びかけなくても、グループに書かれたテキストすべてに答えます（「りまいんたろう、〜」やメンションで呼んでも構いません）。グループに送った画像にはその場では反応せず、15分以内に「これ入れて」などと書くと、その画像を読んで登録します（家族写真などに勝手に反応しないため）。

画像や文章から登録するときは、同じ日の予定を確かめてから入れるので、同じお便りを2回送っても二重には登録されません。読み取れなかった日時は登録せずに聞き返します。

## LINE公式アカウント（Messaging API）の仕組み

**LINE公式アカウント** は、お店や企業が使っている「ビジネス用のLINEアカウント」です。ふつうの友だちと同じように友だち追加してトークできます。今回はこれを、夫婦専用のコンシェルジュの「顔」として使います。

**Messaging API** は、公式アカウントに届いたメッセージを自分のプログラムで受け取り、返事を送るための仕組みです。流れは次のとおりです。

```
 夫・妻のLINE  --①送信-->  LINEのサーバー  --②Webhook-->  このプログラム(Cloud Run)
                                                          ③本物のLINEからか確認
                                                          ④画像ならLINEから本体を取得
                                                          ⑤Claudeが考えてカレンダーを読み書き
 夫・妻のLINE  <--⑦表示--  LINEのサーバー  <--⑥返信API--  返信トークンを付けて送る
```

1. 夫婦がボットにテキストや画像を送ります。
2. LINEのサーバーが、あらかじめ登録したURL（**Webhook URL**。このプログラムの `/callback`）に、メッセージの内容をJSONで送ってきます。
3. 送られてきたデータには、**チャネルシークレット** を使った署名が付いています。プログラムはこれを確かめて、本当にLINEから来たものだけを受け付けます。
4. 画像のとき、Webhookに入っているのは「メッセージID」だけです。プログラムがそのIDを使って、LINEのサーバーから画像の本体をダウンロードします。
5. プログラムがClaudeに考えてもらい、Googleカレンダーを読み書きします。
6. Webhookに付いてくる **返信トークン** と **チャネルアクセストークン** を使って返信APIを呼びます。
7. トーク画面に返事が表示されます。

鍵は2つあります。

| 鍵 | 向き | 使い道 |
| --- | --- | --- |
| チャネルシークレット | LINE → プログラム | 届いたWebhookが本物か確かめる |
| チャネルアクセストークン | プログラム → LINE | 返信を送る、画像をダウンロードする |

メッセージの送り方も2種類あります。

- **返信**: 届いたメッセージへの返事です。返信トークンは1回だけ使え、受け取ってから時間がたつと使えなくなります。**無料で、月の通数にも数えられません。**
- **プッシュ**: プログラムから好きなときに送るメッセージです。月の無料通数（無料プランは200通）を使います。

このプログラムは返信だけで動きます。考えるのに時間がかかって返信トークンが使えなかったときだけ、プッシュで届けます。

グループにボットを招待すると、グループ内のメッセージもすべてWebhookで届き、テキストにはすべて答えます。また、1対1のトークでは、考えている間に「…」のアニメーションを表示しています（グループではLINEの仕様で表示できません）。

---

## セットアップ

所要時間の目安は1時間ほどです。手順1〜2でClaude Codeから使えるようになり、手順3〜5でLINEのコンシェルジュが動きます。

### 1. Googleカレンダーの準備

#### 1-1. Google Cloud プロジェクトとサービスアカウント

プログラムがカレンダーを読み書きするための「ロボット用のGoogleアカウント」（サービスアカウント）を作ります。

```bash
PROJECT_ID=my-couple-calendar   # 好きなIDに
gcloud projects create $PROJECT_ID   # 既存のプロジェクトを使うなら不要
gcloud config set project $PROJECT_ID
gcloud services enable calendar-json.googleapis.com

gcloud iam service-accounts create couple-calendar --display-name "夫婦カレンダー"
SA=couple-calendar@${PROJECT_ID}.iam.gserviceaccount.com
echo $SA   # このメールアドレスを次の手順で使う
```

#### 1-2. 共有カレンダーを作って共有する

1. パソコンのGoogleカレンダーで、左の「他のカレンダー」の「＋」→「新しいカレンダーを作成」（名前は「夫婦」など）
2. 作ったカレンダーの「設定と共有」→「特定のユーザーまたはグループと共有する」で、次の2人を追加
   - 配偶者のGoogleアカウント … 権限「予定の変更」
   - 上のサービスアカウントのメールアドレス（`$SA`） … 権限「予定の変更」
3. 同じ画面の「カレンダーの統合」にある **カレンダーID**（`xxxx@group.calendar.google.com`）を控える

> すでに二人で使っている共有カレンダーがあれば、それにサービスアカウントを追加するだけで大丈夫です。

#### 1-3. （任意）個人カレンダーの空き時間も見る

空き時間探しで、それぞれの個人カレンダー（仕事の予定など）も考慮したい場合は、各自の個人カレンダーを
サービスアカウントに **「予定の表示（時間枠のみ、詳細は非表示）」** で共有し、`.env` の
`MEMBERx_PERSONAL_CALENDAR_ID` にそのGmailアドレスを入れます。中身（タイトルなど）は見えず、「埋まっている時間」だけが使われます。

#### 1-4. （任意）仕事のカレンダーから出張・外出・移動を入れる

別のGoogleアカウント（会社のアカウントなど）のカレンダーを読んで、出張・外出・移動の予定を共有カレンダーに写せます。アカウントを切り替える必要はなく、個人カレンダーと同じく、サービスアカウントに共有するだけです。

1. **仕事のアカウント** でパソコンのGoogleカレンダーを開き、自分のカレンダーの「設定と共有」→「特定のユーザーまたはグループと共有する」で、サービスアカウントのメールアドレス（`$SA`）を追加
2. 権限で **「予定の表示（すべての予定の詳細）」** を選ぶ
3. `.env`（LINEでも使うなら `deploy/env.yaml` も）の `MEMBERx_WORK_CALENDAR_ID` に、仕事のメールアドレスを入れる

> **手順2で「すべての予定の詳細」が選べないとき**: 会社の設定で、社外への共有が「時間枠のみ」に制限されています。この場合、空き時間探しには使えますが、どれが出張かは読み取れません。仕事のカレンダーの画面をスクショしてLINEで送れば、画像から登録できます。
>
> 仕事の予定のタイトルや場所は、出張かどうかを判断するためにClaude APIに送られます。会社のルール上問題ないかを確認してから設定してください。

使い方は、LINEかClaude Codeで「仕事の出張を入れて」「来月の出張を反映して」と頼むだけです（期間を言わなければ8週間先まで見ます）。

- 写すのは出張・前泊・移動（新幹線・飛行機など）だけで、ふつうの会議は写しません。
- 取引先名や会議の中身は書かず、「出張（大阪）」「移動（東京→新大阪）」のように写します。
- 同じ出張をもう一度写すと、新しく作らずに上書きします。日程が変わったら、もう一度頼めば直ります。
- 空き時間探しでも、仕事の予定で埋まっている時間を考慮します。
- 手順6を設定すると、毎朝自動で取り込みます。

### 2. Claude Code から使う

```bash
cd couple-calendar
cp .env.example .env   # GOOGLE_CALENDAR_ID、二人の名前、MCP_USER_NAME などを記入

# ローカル用の鍵ファイル（このファイルはパスワードと同じ扱いで。git には入りません）
mkdir -p ~/.config/couple-calendar
gcloud iam service-accounts keys create ~/.config/couple-calendar/sa-key.json --iam-account=$SA
```

Claude Code に登録します。`--scope user` にしておくと、どのフォルダでClaude Codeを開いても使えます。

```bash
claude mcp add couple-calendar --scope user -- uv run --directory "$(pwd)" couple-calendar-mcp
```

（このリポジトリを開いたときだけ使うなら、リポジトリ直下の `.mcp.json` がそのまま使えます。）

Claude Code で話しかけてみてください。

```
> 来週土曜の18時から、ふたりで焼肉を入れておいて
> 今月、はなこが空いてる平日の夜は？
> 歯医者の予定を30分後ろにずらして
```

Claude Code には画像も貼り付けられるので、お便りの写真を貼って「この予定を入れて」と頼むこともできます。

夫婦それぞれがClaude Codeを使う場合は、各自のパソコンで同じ手順を行い、`MCP_USER_NAME` を自分の名前にします。

### 3. LINE公式アカウント（Messaging API）を作る

1. [LINE Official Account Manager](https://manager.line.biz/) で公式アカウントを作り（アカウント名は「りまいんたろう」。グループでメンションするときの名前にもなります）、「設定」→「Messaging API」で Messaging API を有効にする
2. [LINE Developers コンソール](https://developers.line.biz/console/) で、そのチャネルの
   - 「チャネル基本設定」→ **チャネルシークレット**
   - 「Messaging API設定」→ **チャネルアクセストークン（長期）** を発行
   を控える
3. LINE Official Account Manager の「応答設定」で
   - 応答メッセージ: オフ（定型文の自動返信を止める）
   - Webhook: オン
4. グループで使う場合は「Messaging API設定」→「グループトーク・複数人トークへの参加を許可する」をオン

あわせて [Claude Console](https://console.anthropic.com/) で **APIキー** を発行しておきます。

### 4. Cloud Run にデプロイする

```bash
REGION=asia-northeast1
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com

# 秘密情報は Secret Manager へ（値は自分のものに置き換え）
printf '%s' 'sk-ant-...'               | gcloud secrets create anthropic-api-key --data-file=-
printf '%s' 'チャネルシークレット'        | gcloud secrets create line-channel-secret --data-file=-
printf '%s' 'チャネルアクセストークン'    | gcloud secrets create line-channel-access-token --data-file=-
printf '%s' "$(openssl rand -hex 24)"  | gcloud secrets create cron-secret --data-file=-   # 自動取り込み用の合言葉
for s in anthropic-api-key line-channel-secret line-channel-access-token cron-secret; do
  gcloud secrets add-iam-policy-binding $s --member=serviceAccount:$SA --role=roles/secretmanager.secretAccessor
done

# 秘密情報以外の設定
cp deploy/env.example.yaml deploy/env.yaml   # カレンダーIDと二人の名前を記入

gcloud run deploy couple-concierge \
  --source . --region $REGION \
  --service-account $SA \
  --allow-unauthenticated \
  --max-instances 1 --timeout 600 --memory 2Gi \
  --env-vars-file deploy/env.yaml \
  --set-secrets ANTHROPIC_API_KEY=anthropic-api-key:latest,LINE_CHANNEL_SECRET=line-channel-secret:latest,LINE_CHANNEL_ACCESS_TOKEN=line-channel-access-token:latest,CRON_SECRET=cron-secret:latest
```

- Cloud Run ではサービスアカウントがそのまま使われるので、鍵ファイルは要りません。
- `--allow-unauthenticated` はLINEから呼べるようにするためです。LINEの署名を検証し、夫婦以外のLINEユーザーには応答しないので、他人がカレンダーを操作することはできません。
- `--max-instances 1` は、会話の流れをサーバーのメモリに覚えているためです（複数台に分かれると話がつながらなくなります）。

### 5. LINEとつなぐ

1. デプロイ後に表示されたURLの末尾に `/callback` を付けて、LINE Developers の「Webhook URL」に設定し「検証」→ 成功を確認、「Webhookの利用」をオン
2. 夫婦それぞれがボットを友だち追加し、何か送る → **ユーザーID**（`U...`）が返ってくる（セットアップモード）
3. `deploy/env.yaml` の `MEMBER1_LINE_USER_ID` / `MEMBER2_LINE_USER_ID` に入れ、`LINE_SETUP_MODE: "false"` にして、手順4の `gcloud run deploy` をもう一度実行

これで完成です。LINEで「今週の予定は？」と送ったり、お便りの写真を送ったりしてみてください。

### 6. （任意）仕事のカレンダーを毎朝自動で取り込む

手順1-4で仕事のカレンダーを設定していれば、Cloud Scheduler から毎朝、出張・外出・移動を自動で取り込めます。LINEには何も送らず、カレンダーに反映するだけです。

1回ごとに、次の2つを行います。

- **片付け**: 写した予定のうち、仕事のカレンダーで消された・取り消された・欠席にした・8週間より先へ延期されたものを削除する（プログラムで確実に行う）
- **取り込み**: 今日から8週間先までの仕事の予定を読み、出張・外出・移動を写す。前に写したものは、日時や行き先が変わったときだけ上書きする（Claudeが判断。自動なので質問はせず、迷うものは写さない）

```bash
gcloud services enable cloudscheduler.googleapis.com
URL=$(gcloud run services describe couple-concierge --region $REGION --format 'value(status.url)')
gcloud scheduler jobs create http couple-work-trips \
  --location $REGION --schedule "0 6 * * *" --time-zone "Asia/Tokyo" \
  --uri "$URL/tasks/sync-work-trips" --http-method POST \
  --headers "X-Cron-Secret=$(gcloud secrets versions access latest --secret cron-secret)" \
  --attempt-deadline 600s

# すぐに1回動かして確かめる
gcloud scheduler jobs run couple-work-trips --location $REGION
```

- `0 6 * * *` は「毎朝6時」です。外出は直前に入ることが多いので毎日にしています。
- 結果は Cloud Run のログに「仕事のカレンダーの自動取り込み」として残ります。
- 手元で1回だけ試すときは `uv run couple-calendar-sync`（`.env` に `ANTHROPIC_API_KEY` が必要）。
- 見る期間は `WORK_SYNC_DAYS`（日数、既定56日＝8週間）で変えられます。

### 7. リマインド・カレンダー画像・メール送信を使う

リマインドの予約・メールの下書き・送るカレンダー画像は、Cloud Storage のバケットに置きます（Cloud Run はインスタンスが入れ替わるとメモリの中身が消えるため）。

```bash
BUCKET=${PROJECT_ID}-state
SA=couple-calendar@${PROJECT_ID}.iam.gserviceaccount.com
gcloud storage buckets create gs://$BUCKET --location $REGION --uniform-bucket-level-access --public-access-prevention
# 画像とメールの下書きは7日、トークの履歴は90日で自動で消す
echo '{"rule":[{"action":{"type":"Delete"},"condition":{"age":7,"matchesPrefix":["media/","drafts/"]}},{"action":{"type":"Delete"},"condition":{"age":90,"matchesPrefix":["history/","messages/"]}}]}' > lifecycle.json
gcloud storage buckets update gs://$BUCKET --lifecycle-file lifecycle.json
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member serviceAccount:$SA --role roles/storage.objectAdmin

URL=$(gcloud run services describe couple-concierge --region $REGION --format 'value(status.url)')
gcloud run services update couple-concierge --region $REGION \
  --update-env-vars STATE_BUCKET=$BUCKET,PUBLIC_BASE_URL=$URL

# リマインドを送るために、毎分 /tasks/send-reminders を呼ぶ
gcloud scheduler jobs create http couple-reminders \
  --location $REGION --schedule "* * * * *" --time-zone "Asia/Tokyo" \
  --uri "$URL/tasks/send-reminders" --http-method POST \
  --headers "X-Cron-Secret=$(gcloud secrets versions access latest --secret cron-secret)" \
  --attempt-deadline 60s
```

- **トークの履歴**（夫婦の発言・りまいんたろうの返信・リマインド）もこのバケットに記録します（`history/` と `messages/`、90日で消える）。会話が途切れたあとに直近のやりとりを読み直したり、リプライで引用されたメッセージを探したりするのに使います。
- **リマインド** はプッシュメッセージで届くので、LINE の無料プランの月200通に数えられます（返信は数えられません）。
- **カレンダー画像** は `PUBLIC_BASE_URL/media/<推測できない名前>.png` で LINE に渡します。画像の URL を知っている人なら見られるので、トークの外には貼らないでください（7日で消えます）。
- **メール送信**（任意）は、Gmail の **アプリパスワード** で送ります（Google アカウントの2段階認証をオンにしてから、<https://myaccount.google.com/apppasswords> で作る）。送れるのは `EMAIL_SENDER`（既定 `member1`）の人の依頼だけで、下書きを見せて、次の発言で本人が「送って」と言ったときだけ送ります（同じ発言の中では送れないよう、プログラムで止めています）。

```bash
# アプリパスワードは画面に出さずに Secret Manager へ
read -rsp "Gmail のアプリパスワード: " P && printf %s "$P" | gcloud secrets create gmail-app-password --data-file=- && unset P
gcloud secrets add-iam-policy-binding gmail-app-password --member serviceAccount:$SA --role roles/secretmanager.secretAccessor
gcloud run services update couple-concierge --region $REGION \
  --update-env-vars GMAIL_ADDRESS=あなた@gmail.com \
  --update-secrets GMAIL_APP_PASSWORD=gmail-app-password:latest
```

- **乗換案内・経路** は Claude の Web 検索（`web_search` / `web_fetch`）で調べます。設定は不要です。止めるときは `WEB_SEARCH=false`。
- **ブラウザ** は、サーバーの中の画面なし Chromium でページを開きます。メモリが 2GiB 必要です（`--memory 2Gi`）。止めるときは `BROWSER=false`。
  - 見るだけです。Cookie やログイン情報は持たず、毎回まっさらな状態で開きます。
  - 開けるのは、二人の発言・Web 検索の結果・開いたページのリンクに出てきた URL だけです（ページに書かれた偽の指示で、予定などが URL に埋めこまれて外に送られるのを防ぐため）。
  - サーバー内部のアドレスにはつながりません。
  - クラウドや自動のブラウザからの表示を断るサイトは見られません（2026/12 時点でホームズ、アットホーム、ナビタイム、JR東日本など）。そのときは別のサイトで探すか、スクショをお願いします。
  - **普段使いの Chrome（任意）**: `extension/` の拡張機能を入れると、許可したサイトだけを PC の Chrome で見られます（ログイン中の内容も。文章だけで写真は撮れません）。
    - 頼めるのは `EMAIL_SENDER` のメンバー本人だけ。クリックや入力はしません。許可は拡張機能のボタンで付け外しでき、許可していないサイトは Chrome の権限で読めません。
    - 準備: 乱数の合言葉を `PC_AGENT_SECRET` に設定し、`extension/` を PC に写して、`manifest.json` の `__SERVER__` をこのサービスの URL に書き換え、`config.json` に `{"url": "https://…run.app", "secret": "合言葉"}` を置く。`chrome://extensions` でデベロッパーモードにして「パッケージ化されていない拡張機能を読み込む」。
  - 手元で試すときは `pip install -e ".[browser]"` と `playwright install --only-shell chromium`。

---

## LINEでの使い方のコツ

- 「私」「自分」は送った人のこと、と理解します。「ふたりで」「一緒に」は二人の予定になります。
- 画像を送ったあとに「これは、はなこの予定」「年は来年」などと続けて送ると、登録した内容を直してくれます。
- 文字の多いお便りは、紙全体がまっすぐ写るように撮ると読み取りが正確になります。
- 話の流れは30分覚えています（「それ19時に変えて」が通じます）。30分以上あいても、トークの履歴（直近2日分）を読み直してから答えるので、「これで入れといて」が通じます。話題を変えたいときは「リセット」と送ります。
- LINE の「リプライ」（メッセージを長押し →「リプライ」）で返事をすると、どのメッセージへの返事かを正確に読みます。
- **Claude へのお願い（任意）**: `CLAUDE_REQUESTS=true` にすると、持ち主（`EMAIL_SENDER`）が「Claudeに頼んで」と言った内容を `requests/` に置きます。
  - PC の Claude Code が `python -m couple_calendar.request_cli watch --bucket $BUCKET` で待ち、作業のあと `reply ID FILE` で LINE に返します（gcloud のログインを使うので鍵は不要。届くまで最大1分）。
  - PC で Claude Code が動いていない間のお願いは、箱に残ります。返事はプッシュなので、月の無料通数に数えられます。
- リマインドを予約すると「⏰ リマインドを予約しました」と日時・送り先・内容が必ず届きます。これが届かなければ予約されていません。
- 「ID」と送ると、自分のユーザーIDとトークのIDを返します。

## 料金の目安

- **LINE**: 無料プランで使えます。コンシェルジュの返事はすべて「返信」なので、月の通数に数えられません（返信が間に合わなかったときのプッシュと、リマインドだけが数に入ります。無料プランは月200通）。
- **Cloud Run / Secret Manager / Cloud Scheduler**: 夫婦で使う程度なら、ほぼ無料枠に収まります（Cloud Scheduler は3ジョブまで無料）。
- **Cloud Storage**: リマインド・画像は小さいので、ほぼ無料です。
- **Claude API**: やりとり1回ごとに使った分だけかかります。乗換案内などで Web 検索を使うと、検索1回ごとに少し上乗せされます（1,000回で10ドル）。画像は文字だけより多めにかかります。仕事のカレンダーの自動取り込みも、毎朝その分がかかります。安くしたいときは `CLAUDE_EFFORT=low` にするか、`CLAUDE_MODEL` をより安いモデルに変えてください。

## ファイル構成

```
couple-calendar/
├── src/couple_calendar/
│   ├── config.py      設定（.env / 環境変数）
│   ├── gcal.py        Googleカレンダーの読み書き、担当者の判定、空き時間の計算
│   ├── tools.py       カレンダー操作ツール（Claude Code と LINE で共通）
│   ├── concierge.py   LINEのコンシェルジュ（Claude API + ツール + Web 検索）
│   ├── pc_relay.py    許可したサイトを PC の Chrome で見る（クラウド側。PC 側は extension/）
│   ├── browser.py     Web ページをブラウザで開いて見る（閲覧専用）
│   ├── extras.py      LINE専用のツール（リマインド・カレンダー画像・メール送信）
│   ├── reminders.py   リマインドの予約帳
│   ├── requests.py    Claude Code への「お願い箱」（request_cli.py は PC 側）
│   ├── calimage.py    カレンダーの画像を描く
│   ├── history.py     トークの履歴の記録
│   ├── store.py       リマインドなどの置き場所（Cloud Storage）
│   ├── images.py      LINEで受け取った画像の縮小・向きの補正
│   ├── line_app.py    LINEのWebhookサーバー（FastAPI）
│   ├── mcp_server.py  Claude Code用のMCPサーバー
│   └── work_sync.py   仕事のカレンダーの自動取り込み（毎朝）
├── tests/             テスト（Googleカレンダー・Claude API・LINEはモックで確認）
├── deploy/env.example.yaml
├── Dockerfile
└── .env.example
```

## 開発

```bash
uv run --extra dev pytest
```

## うまくいかないとき

| 症状 | 確認すること |
| --- | --- |
| 「カレンダーへのアクセス権がありません」 | 共有カレンダーの共有設定に、サービスアカウントのメールアドレスが「予定の変更」で入っているか |
| 「予定が見つかりませんでした」 | `GOOGLE_CALENDAR_ID` が共有カレンダーのIDになっているか（`primary` などではなく） |
| LINEで返事がない | Webhookがオンか、応答メッセージがオフか、`MEMBERx_LINE_USER_ID` が正しいか。Cloud Run のログを確認 |
| グループで返事がない | ボットがグループに参加しているか、送った人が `MEMBERx_LINE_USER_ID` に登録されているか |
| グループで画像を読んでくれない | 画像を送ってから15分以内にテキストを書いているか（画像だけでは反応しません） |
| Claude Code で「まだ設定されていません」と出る | `couple-calendar/.env` を作り、`GOOGLE_CALENDAR_ID` などを入れたか |
| 個人カレンダーの空き時間が反映されない | 個人カレンダーをサービスアカウントに共有したか（返信に「参照できませんでした」と出ます） |
| リマインドが届かない | Cloud Scheduler の `couple-reminders` が動いているか、LINE の月の無料通数が残っているか |
| カレンダー画像が届かない | `PUBLIC_BASE_URL` がこのサービスの URL か、`STATE_BUCKET` にサービスアカウントの権限があるか |
| メールが送れない | アプリパスワードが正しいか（2段階認証がオンか）、`GMAIL_ADDRESS` が合っているか |
| 「仕事のカレンダーを読めません」 | 仕事のカレンダーをサービスアカウントに「すべての予定の詳細」で共有したか、`MEMBERx_WORK_CALENDAR_ID` が正しいか |
