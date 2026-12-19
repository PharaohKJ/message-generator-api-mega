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


# ストーリー: これまでに出した案を一覧する（重複回避の元になる履歴）
owner_id = "example-user-1"

# 履歴が空だと寂しいので、先に 1 件つくっておく
status, json = post("/v1/generation-jobs", {
  generation_mode: "generate", owner_id: owner_id, platform: "x",
  idempotency_key: SecureRandom.uuid, correlation_id: "example-05",
  event_info: { event_ref: "event-1", event_name: "新商品「春のブレンド」発売" },
  candidate_count: 1
})
fail_if_error(status, json)

# owner_id で自分の利用者の分だけに絞る。新しい順で返り、limit で件数を決める
status, json = get("/v1/candidates?owner_id=#{owner_id}&limit=5")
fail_if_error(status, json)

json["items"].each { |item| puts "#{item["created_at"]} [#{item["platform"]}] #{item["body"]}" }
# 続きがあるときは next_cursor に値が入る。次の呼び出しに &cursor=... を付けると続きが取れる
puts "（続きあり）" if json["next_cursor"]
