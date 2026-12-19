#!/usr/bin/env ruby
# frozen_string_literal: true

# MessageApiClient の使い方の例。Rails_App 側の流れを順にたどる。
#
#   MESSAGE_API_BASE_URL=http://127.0.0.1:3000 MESSAGE_API_TOKEN=xxxx \
#     ruby verification/sample_client/example.rb
#
# 採用・不採用は Rails_App 側の管理であり、Message_API には送らない。
# 表示された Candidate のどれを採用するかは、Rails_App のデータベースに記録する。

require_relative "message_api_client"

# 応答を 1 行で表示する補助
def show(label, response)
  puts "[#{label}] HTTP #{response.status}（送信 #{response.attempts} 回）"
  return unless response.error?

  puts "  error_code=#{response.error_code} retryable=#{response.retryable?} message=#{response.message}"
  response.errors.each { |e| puts "  - #{e['field']}: #{e['reason']}" }
end

begin
  client = MessageApiClient.new # 接続先とトークンは環境変数から読む
  raise ArgumentError, "MESSAGE_API_TOKEN が必要です" if ENV["MESSAGE_API_TOKEN"].to_s.empty?

  client.health # 接続先に届くかを先に確かめる（認証は不要）
rescue ArgumentError, MessageApiClient::ConnectionError => e
  warn "接続の準備ができません: #{e.message}"
  warn "MESSAGE_API_BASE_URL と MESSAGE_API_TOKEN を設定し、Message_API を起動してください。"
  exit 2
end
owner_id = "user-123" # Rails_App の利用者の ID

# 1. Platform の一覧を取得する
platforms = client.platforms
show("platforms", platforms)
platform_id = platforms.body["items"].first["id"]

# 2. イベント情報から投稿文を生成する。
#    wait: true にすると、202（処理中）のとき Job_ID で結果を待つ。
#    Rails_Job では ActiveJob の job_id を correlation_id に渡すと、ログをたどりやすい。
generated = client.generate(
  owner_id: owner_id,
  platform: platform_id,
  event_info: { event_ref: "event-1", event_name: "春の音楽祭", venue: "中央公園", summary: "地元バンドが集まる野外ライブ" },
  candidate_count: 3,
  wait: true
)
show("generate", generated)

# 3. 結果の Candidate を表示する
generated.candidates.each do |candidate|
  puts "--- #{candidate['candidate_id']}（#{candidate['length']} 文字）"
  puts candidate["body"]
end
exit 1 unless generated.success? && generated.body["status"] == "succeeded"

# 4. 追加の指示で作り直す（再生成）
regenerated = client.regenerate(
  generated.job_id,
  owner_id: owner_id,
  additional_instruction: "もう少しくだけた言い方にしてください",
  wait: true
)
show("regenerate", regenerated)

# 5. これまでに提示した文章を取り出す。next_cursor をたどってページを順に読む
client.each_candidate_page(owner_id: owner_id, platform: platform_id, limit: 20) do |page|
  page.body["items"].each { |item| puts "#{item['created_at']} #{item['candidate_id']} #{item['body']}" }
end
