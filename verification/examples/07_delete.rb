# frozen_string_literal: true

# イベント、プロジェクト、利用者（Owner）を削除する

require "net/http"
require "json"
require "securerandom"
require "erb"

# 接続先とトークン。未指定ならローカル起動（start_local.sh）の既定値を使う
BASE  = ENV.fetch("MESSAGE_API_BASE_URL", "http://127.0.0.1:3000")
TOKEN = ENV.fetch("MESSAGE_API_TOKEN", "local-token-main")
# Rails 側の利用者の ID。/v1 のすべての操作にクエリ owner_id で付ける。データはこの単位で分かれる。
# この例は最後に Owner を丸ごと削除するので、ほかの例と同じ Owner（既定値や MESSAGE_API_OWNER_ID）は
# 使わず、実行のたびに専用の一時的な Owner を作る（実行前からある Project と履歴を消さないため）
OWNER = "example-delete-#{SecureRandom.hex(8)}"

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

# ストーリー: データを消す。イベント → プロジェクト → 利用者の順に、消える範囲が広がる
project_id = create_example_project
status, event = post("/v1/projects/#{project_id}/events", { name: "前夜祭" })
fail_if_error(status, event)
event_id = event["event_id"]
status, job = post("/v1/projects/#{project_id}/generation-jobs",
                   { instruction: "前夜祭を告知する", event_id: event_id, candidate_count: 1 })
fail_if_error(status, job)

# 1. イベントを消す。そのイベントの情報と説明文も見えなくなる。生成履歴はプロジェクトに残る
status, = delete("/v1/projects/#{project_id}/events/#{event_id}")
puts "イベントの削除: #{status}"
status, = get("/v1/projects/#{project_id}/events/#{event_id}")
puts "削除後の取得: #{status}"
_, page = get("/v1/projects/#{project_id}/candidates")
puts "生成履歴: #{page["items"].size} 件（残る）"

# 2. プロジェクトを消す。配下のイベント、情報、説明文、生成履歴がすべて見えなくなる
status, = delete("/v1/projects/#{project_id}")
puts "プロジェクトの削除: #{status}"
status, = get("/v1/projects/#{project_id}/candidates")
puts "削除後の生成履歴の取得: #{status}"

# 3. 利用者を消す（退会）。その Owner のすべてのプロジェクトが対象。受付後 24 時間以内に物理削除される
create_example_project("退会する利用者の企画")
status, json = send_request(Net::HTTP::Delete, "/v1/owners/#{ERB::Util.url_encode(OWNER)}")
fail_if_error(status, json)
puts "利用者の削除: #{status}（受付: #{json["accepted_at"]}）"
_, projects = get("/v1/projects")
puts "削除後のプロジェクト: #{projects["items"].size} 件"
