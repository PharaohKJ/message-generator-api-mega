#!/usr/bin/env ruby
# frozen_string_literal: true

# MessageApiClient の使い方の例。Rails_App 側の流れを順にたどる。
#
#   MESSAGE_API_BASE_URL=http://127.0.0.1:3000 MESSAGE_API_TOKEN=xxxx MESSAGE_API_OWNER_ID=user-123 \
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
  client = MessageApiClient.new # 接続先、トークン、Owner は環境変数から読む
  raise ArgumentError, "MESSAGE_API_TOKEN が必要です" if ENV["MESSAGE_API_TOKEN"].to_s.empty?
  raise ArgumentError, "MESSAGE_API_OWNER_ID が必要です" if ENV["MESSAGE_API_OWNER_ID"].to_s.empty?

  client.health # 接続先に届くかを先に確かめる（認証は不要）
rescue ArgumentError, MessageApiClient::ConnectionError => e
  warn "接続の準備ができません: #{e.message}"
  warn "MESSAGE_API_BASE_URL、MESSAGE_API_TOKEN、MESSAGE_API_OWNER_ID を設定し、Message_API を起動してください。"
  exit 2
end

# 1. プロジェクトを作る。Info（key と value）と検索用の Tag も同時に登録できる
project = client.create_project(name: "春の音楽祭", tags: %w[音楽祭 野外],
                                info: { "会場" => "中央公園", "主催" => "地元バンド連盟" })
show("create_project", project)
exit 1 unless project.success?
project_id = project.body["project_id"]

# 2. プロジェクトの説明文（Document）を登録する。生成のときに背景資料として使われる
show("create_document", client.create_document(project_id, title: "説明文",
                                                            body: "地元バンドが集まる野外ライブです。入場は無料です。"))

# 3. イベントを作り、イベントに関する Info を登録する
event = client.create_event(project_id, name: "前夜祭", starts_at: "2026-05-10T18:00:00+09:00",
                                        ends_at: "2026-05-10T20:00:00+09:00", tags: ["前夜祭"])
show("create_event", event)
event_id = event.body["event_id"]
show("put_info", client.put_info(project_id, "出演", "吹奏楽部と軽音部", event_id: event_id))

# 4. 指示文だけで投稿文を生成する。wait: true にすると、202（処理中）のとき Job_ID で結果を待つ。
#    Rails_Job では ActiveJob の job_id を correlation_id に渡すと、ログをたどりやすい。
generated = client.generate(project_id, instruction: "前夜祭の開催を、親しみやすく告知する",
                                        event_id: event_id, candidate_count: 3, wait: true)
show("generate", generated)

# 5. 結果の Candidate と、背景資料の使われ方（context）を表示する
generated.candidates.each do |candidate|
  puts "--- #{candidate['candidate_id']}（#{candidate['length']} 文字）"
  puts candidate["body"]
end
puts "context: #{generated.body['context']}" if generated.body["context"]
exit 1 unless generated.success? && generated.body["status"] == "succeeded"

# 6. 追加の指示で作り直す（再生成）
regenerated = client.regenerate(project_id, generated.job_id,
                                instruction: "もう少しくだけた言い方にしてください", wait: true)
show("regenerate", regenerated)

# 7. これまでに提示した文章（生成履歴）を取り出す。next_cursor をたどってページを順に読む
client.each_candidate_page(project_id, event_id: event_id, limit: 20) do |page|
  page.items.each { |item| puts "#{item['created_at']} #{item['candidate_id']} #{item['body']}" }
end

# 8. 検索用の Tag で、プロジェクトを探す
found = client.list_projects(tags: ["音楽祭"])
puts "Tag 検索: #{found.items.map { |i| i['name'] }}"
