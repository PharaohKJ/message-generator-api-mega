# frozen_string_literal: true
require "net/http"
require "json"
require "securerandom"

# 接続先とトークン。未指定ならローカル起動（start_local.sh）の既定値を使う
BASE  = ENV.fetch("MESSAGE_API_BASE_URL", "http://127.0.0.1:3000")
TOKEN = ENV.fetch("MESSAGE_API_TOKEN", "local-token-main")

# 送って [HTTPステータス, JSON] を返すだけの小さな関数
def send_request(klass, path, body = nil)
  uri = URI("#{BASE}#{path}")
  req = klass.new(uri, "Authorization" => "Bearer #{TOKEN}", "Content-Type" => "application/json")
  req.body = JSON.generate(body) if body
  res = Net::HTTP.start(uri.host, uri.port, use_ssl: uri.scheme == "https", read_timeout: 60) { |h| h.request(req) }
  [res.code.to_i, JSON.parse(res.body)]
end
def post(path, body) = send_request(Net::HTTP::Post, path, body)
def get(path)        = send_request(Net::HTTP::Get, path)

# エラーのときは error_code と message を出して終わる
def fail_if_error(status, json)
  return if status < 400
  puts "エラー HTTP #{status}: #{json["error_code"]} #{json["message"]}"
  exit 1
end


# ストーリー: 新商品のお知らせの文面を 3 案つくって表示する
owner_id = "example-user-1" # Rails 側の利用者 ID。履歴や削除はこの単位で扱われる

status, json = post("/v1/generation-jobs", {
  generation_mode: "generate",
  owner_id: owner_id,
  platform: "x",                        # 投稿先。GET /v1/platforms で一覧が取れる
  idempotency_key: SecureRandom.uuid,   # 依頼ごとに新しく採番。再送するときだけ同じ値を使う
  correlation_id: "example-01",         # ログをたどる印。Rails では ActiveJob の job_id を入れるとよい
  event_info: { event_ref: "event-1", event_name: "新商品「春のブレンド」発売", venue: "全国の店舗" },
  candidate_count: 3
})
fail_if_error(status, json)

puts "状態: #{json["status"]}（Job: #{json["job_id"]}）"
json["candidates"].each_with_index do |c, i|
  puts "--- 案#{i + 1}（#{c["length"]} 文字）"
  puts c["body"]
  c["warnings"].each { |w| puts "  注意: #{w["message"]}" } # 文字数超過などの警告
end
puts "全体の注意: #{json["warnings"].map { |w| w["message"] }.join(" / ")}" unless json["warnings"].empty?
