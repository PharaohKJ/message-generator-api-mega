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


# ストーリー: 箇条書きのメモから投稿文をつくる（イベント情報は不要）
status, json = post("/v1/generation-jobs", {
  generation_mode: "from_bullets",
  owner_id: "example-user-1",
  platform: "instagram",
  idempotency_key: SecureRandom.uuid,
  correlation_id: "example-02",
  bullet_points: ["来場者全員に記念品をプレゼント", "雨天でも開催"],
  candidate_count: 2
})
fail_if_error(status, json)

json["candidates"].each_with_index do |c, i|
  puts "--- 案#{i + 1}"
  puts c["body"]
  # 箇条書きの各項目が文面に入ったかどうか（項目と同じ順で返る）
  c["bullet_reflections"].each { |r| puts "  項目#{r["index"]}: #{r["status"]}" }
end
