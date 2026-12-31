# frozen_string_literal: true

# 指示文だけで、プロジェクトとイベントの情報を使って投稿文を 3 案つくる

require "net/http"
require "json"
require "securerandom"
require "erb"

# 接続先とトークン。未指定ならローカル起動（start_local.sh）の既定値を使う
BASE  = ENV.fetch("MESSAGE_API_BASE_URL", "http://127.0.0.1:3000")
TOKEN = ENV.fetch("MESSAGE_API_TOKEN", "local-token-main")
# Rails 側の利用者の ID。/v1 のすべての操作にクエリ owner_id で付ける。データはこの単位で分かれる
OWNER = ENV.fetch("MESSAGE_API_OWNER_ID", "example-user-1")

# 送って [HTTPステータス, JSON（本文がなければ nil）] を返すだけの小さな関数
def send_request(klass, path, body = nil, headers = {})
  separator = path.include?("?") ? "&" : "?"
  uri = URI("#{BASE}#{path}#{separator}owner_id=#{ERB::Util.url_encode(OWNER)}")
  req = klass.new(uri, { "Authorization" => "Bearer #{TOKEN}", "Content-Type" => "application/json" }.merge(headers))
  req.body = JSON.generate(body) if body
  res = Net::HTTP.start(uri.host, uri.port, use_ssl: uri.scheme == "https", read_timeout: 60) { |h| h.request(req) }
  [res.code.to_i, res.body.to_s.empty? ? nil : JSON.parse(res.body)]
end

def post(path, body, headers = {}) = send_request(Net::HTTP::Post, path, body, headers)
def put(path, body)                = send_request(Net::HTTP::Put, path, body)
def patch(path, body)              = send_request(Net::HTTP::Patch, path, body)
def get(path)                      = send_request(Net::HTTP::Get, path)
def delete(path)                   = send_request(Net::HTTP::Delete, path)

# エラーのときは error_code と message を出して終わる
def fail_if_error(status, json)
  return if status < 400

  puts "エラー HTTP #{status}: #{json["error_code"]} #{json["message"]}"
  exit 1
end

# 例で使うプロジェクトを作って project_id を返す（企画の名前、Tag、情報、説明文をまとめて登録する）
def create_example_project(name = "春の音楽祭")
  status, project = post("/v1/projects", { name: name, tags: %w[音楽祭 野外], info: { "会場" => "中央公園", "参加費" => "無料" } })
  fail_if_error(status, project)
  status, document = post("/v1/projects/#{project["project_id"]}/documents",
                          { title: "企画の説明", body: "地元のバンドが集まる野外ライブです。雨天でも開催します。" })
  fail_if_error(status, document)
  project["project_id"]
end

# ストーリー: 「指示文」だけで告知文をつくる。プロジェクトとイベントに登録した情報が背景資料として使われる
project_id = create_example_project
status, event = post("/v1/projects/#{project_id}/events", { name: "前夜祭", starts_at: "2026-05-10T18:00:00+09:00" })
fail_if_error(status, event)

status, json = post("/v1/projects/#{project_id}/generation-jobs", {
  instruction: "前夜祭の開催を、親しみやすい言い方で告知する", # 呼び出し側が決める指示文。これだけで生成できる
  event_id: event["event_id"],                            # 省略するとイベントの内容は使わない
  platform: "x",                                          # 省略すると x。GET /v1/platforms で一覧が取れる
  candidate_count: 3,
  correlation_id: "example-03"                            # ログをたどる印。Rails では ActiveJob の job_id を入れるとよい
})
fail_if_error(status, json)

puts "状態: #{json["status"]}（Job: #{json["job_id"]}）"
json["candidates"].each_with_index do |c, i|
  puts "--- 案#{i + 1}（#{c["length"]} 文字）"
  puts c["body"]
  c["warnings"].each { |w| puts "  注意: #{w["message"]}" }
end
puts "全体の注意: #{json["warnings"].map { |w| w["message"] }.join(" / ")}" unless json["warnings"].empty?
# 背景資料にどれだけ入ったか（12,000 文字を超えると切り詰めて、context_truncated の警告が付く）
ctx = json["context"]
puts "背景資料: #{ctx["used_chars"]}/#{ctx["budget_chars"]} 文字、入れた件数 #{ctx["included_counts"]}、切り詰め #{ctx["truncated"]}"
