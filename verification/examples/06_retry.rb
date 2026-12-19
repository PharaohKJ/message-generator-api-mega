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


# ストーリー: 通信エラーや 503 のときに、同じ Idempotency_Key でもう一度送る
# 同じ idempotency_key で同じ内容を送り直しても、二重に生成されない（同じ結果が返る）。
def generate_body(name, key)
  { generation_mode: "generate", owner_id: "example-user-1", platform: "x",
    idempotency_key: key, correlation_id: "example-06",
    event_info: { event_ref: "event-1", event_name: name }, candidate_count: 1 }
end

# 1. 再送が安全なことを見る。キーを 1 回だけ作り、同じ内容を 2 回送る
key = SecureRandom.uuid
_, a = post("/v1/generation-jobs", generate_body("新商品「春のブレンド」発売", key))
_, b = post("/v1/generation-jobs", generate_body("新商品「春のブレンド」発売", key))
puts "1回目 Job: #{a["job_id"]} / 2回目 Job: #{b["job_id"]}（同じなら二重生成なし）"

# 2. 失敗したら最大 3 回まで送り直す。キーはループの外で作り、毎回同じものを使う
key = SecureRandom.uuid
ok = false
3.times do |i|
  begin
    status, json = post("/v1/generation-jobs", generate_body("[mock:unavailable] 新商品", key)) # 503 を再現する印
  rescue SystemCallError, Net::OpenTimeout, Net::ReadTimeout, SocketError => e
    puts "#{i + 1} 回目: 通信エラー #{e.class}"
    sleep(2**i) # 1 秒、2 秒と待つ間隔を延ばす
    next
  end
  if status < 400
    puts "#{i + 1} 回目: 成功 #{json["candidates"].first["body"]}"
    ok = true
    break
  end
  # retryable が true のエラーだけ送り直す。400 などは何度送っても同じなのでやめる
  puts "#{i + 1} 回目: #{status} #{json["error_code"]} retryable=#{json["retryable"]}"
  break unless json["retryable"]
  sleep(2**i) if i < 2
end
puts "3 回送っても成功しませんでした。Rails_Job なら、ここで失敗にして後でやり直す" unless ok
