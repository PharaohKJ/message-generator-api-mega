# frozen_string_literal: true

# プロジェクトにイベントを作り、イベントの情報と説明文を登録して、Tag で探す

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

# ストーリー: 企画の中のイベント（前夜祭）を作り、イベントに関する情報を登録する
project_id = create_example_project

# 日時はタイムゾーンつき。渡したオフセットのまま返る（曜日は生成のとき自動で補われる）
status, event = post("/v1/projects/#{project_id}/events",
                     { name: "前夜祭", starts_at: "2026-05-10T18:00:00+09:00", ends_at: "2026-05-10T20:00:00+09:00",
                       tags: ["前夜祭"], info: { "出演" => "吹奏楽部と軽音部" } })
fail_if_error(status, event)
event_id = event["event_id"]
puts "イベント: #{event_id}（#{event["starts_at"]} 〜 #{event["ends_at"]}）"

# イベントの説明文
status, doc = post("/v1/projects/#{project_id}/events/#{event_id}/documents",
                   { title: "当日の流れ", body: "18 時開演。最初に吹奏楽部、続いて軽音部が演奏します。" })
fail_if_error(status, doc)
puts "イベントの説明文: #{doc["document_id"]}"

# 日時を消すときは null を渡す（Event の starts_at と ends_at だけ null にできる）
status, event = patch("/v1/projects/#{project_id}/events/#{event_id}", { ends_at: nil })
fail_if_error(status, event)
puts "終了日時を消した: ends_at=#{event["ends_at"].inspect}"

# プロジェクトをまたいで、Tag でイベントを探す（Tag は 1 個以上必要）
status, found = get("/v1/events?tag=#{ERB::Util.url_encode("前夜祭")}")
fail_if_error(status, found)
puts "Tag「前夜祭」のイベント: #{found["items"].map { |e| "#{e["name"]}（#{e["project_id"]}）" }.join(", ")}"
