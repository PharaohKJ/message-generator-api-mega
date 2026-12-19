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


# ストーリー: 利用者を削除したときに、その人のデータを消す
owner_id = "example-user-delete"

# 消す対象を用意する
status, json = post("/v1/generation-jobs", {
  generation_mode: "generate", owner_id: owner_id, platform: "x",
  idempotency_key: SecureRandom.uuid, correlation_id: "example-07",
  event_info: { event_ref: "event-1", event_name: "新商品「春のブレンド」発売" },
  candidate_count: 1
})
fail_if_error(status, json)
_, before = get("/v1/candidates?owner_id=#{owner_id}")
puts "削除前の履歴: #{before["items"].size} 件"

# 削除は受け付けられて（202）から実際に消える。完了は待たない作りになっている
status, json = send_request(Net::HTTP::Delete, "/v1/owners/#{owner_id}")
fail_if_error(status, json)
puts "削除を受け付けました（HTTP #{status}）"

sleep 1 # 反映を少し待つ
_, after = get("/v1/candidates?owner_id=#{owner_id}")
puts "削除後の履歴: #{after["items"].size} 件"
