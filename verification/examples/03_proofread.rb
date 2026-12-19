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


# ストーリー: 書いた下書きを校正して、直した箇所を見る
draft = "春の音楽祭　　を開催します" # 全角スペースが 2 つ続いている

status, json = post("/v1/generation-jobs", {
  generation_mode: "proofread",
  owner_id: "example-user-1",
  platform: "x",
  idempotency_key: SecureRandom.uuid,
  correlation_id: "example-03",
  draft_message: draft,
  proofread_level: "standard"           # minimal / standard。省略すると standard
})
fail_if_error(status, json)

fixed = json["candidates"].first        # 校正では候補は 1 件だけ返る
puts "下書き: #{draft}"
puts "校正後: #{fixed["body"]}"
fixed["changes"].each do |c|            # 直した箇所の一覧（なければ空）
  puts "  直した箇所: 「#{c["before"]}」→「#{c["after"]}」（#{c["kind"]}: #{c["reason"]}）"
end
puts "直す箇所はありませんでした" if fixed["changes"].empty?
