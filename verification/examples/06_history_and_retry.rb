# frozen_string_literal: true

# これまでに出した案（生成履歴）を一覧する。同じ Idempotency-Key で再送する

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

# ストーリー 1: 生成履歴。プロジェクトごとに、これまでに出した案を新しい順に見る
project_id = create_example_project
3.times { |i| post("/v1/projects/#{project_id}/generation-jobs", { instruction: "告知文 #{i + 1}", candidate_count: 2 }) }

cursor = nil
page_number = 0
loop do
  query = "limit=4#{"&cursor=#{ERB::Util.url_encode(cursor)}" if cursor}"
  status, page = get("/v1/projects/#{project_id}/candidates?#{query}")
  fail_if_error(status, page)
  page_number += 1
  puts "ページ #{page_number}: #{page["items"].map { |i| i["candidate_id"][-6..] }.join(", ")}"
  cursor = page["next_cursor"] # 次のページがあるときだけ入る
  break if cursor.nil?
end

# ストーリー 2: 通信エラーや 503 のときに、同じ Idempotency-Key でもう一度送る。
# 同じキーで同じ内容を送り直しても、二重に生成されない（同じ結果が返る）
def generation_body(instruction) = { instruction: instruction, candidate_count: 1 }

key = SecureRandom.uuid
path = "/v1/projects/#{project_id}/generation-jobs"
_, a = post(path, generation_body("告知する"), { "Idempotency-Key" => key })
_, b = post(path, generation_body("告知する"), { "Idempotency-Key" => key })
puts "1回目 Job: #{a["job_id"]} / 2回目 Job: #{b["job_id"]}（同じなら二重生成なし）"

# 失敗したら最大 3 回まで送り直す。キーはループの外で作り、毎回同じものを使う
key = SecureRandom.uuid
ok = false
3.times do |i|
  begin
    status, json = post(path, generation_body("[mock:unavailable] 告知する"), { "Idempotency-Key" => key }) # 503 を再現する印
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
