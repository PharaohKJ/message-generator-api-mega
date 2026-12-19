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


# ストーリー: 気に入らないので「もう少しカジュアルに」と指示して作り直す
owner_id = "example-user-1"

# まず普通に 1 回つくる（再生成には元の Job_ID が要る）
status, first = post("/v1/generation-jobs", {
  generation_mode: "generate", owner_id: owner_id, platform: "x",
  idempotency_key: SecureRandom.uuid, correlation_id: "example-04",
  event_info: { event_ref: "event-1", event_name: "新商品「春のブレンド」発売" },
  candidate_count: 1
})
fail_if_error(status, first)
puts "最初の案: #{first["candidates"].first["body"]}"

# 元の Job_ID を URL に入れて、追加の指示を送る
status, again = post("/v1/generation-jobs/#{first["job_id"]}/regenerations", {
  owner_id: owner_id,
  idempotency_key: SecureRandom.uuid,   # 再生成も別の依頼なので新しいキーにする
  correlation_id: "example-04",
  additional_instruction: "もう少しカジュアルにしてください"
})
fail_if_error(status, again)

puts "作り直した案（元の Job: #{again["parent_job_id"]}）:"
again["candidates"].each { |c| puts "  #{c["body"]}" }
