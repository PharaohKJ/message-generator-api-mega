# frozen_string_literal: true

# 「もう少しカジュアルに」と指示して作り直す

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

# ストーリー: 生成した案に追加の指示を出して、作り直してもらう
project_id = create_example_project

status, first = post("/v1/projects/#{project_id}/generation-jobs", { instruction: "開催を告知する", candidate_count: 2 })
fail_if_error(status, first)
puts "最初の案: #{first["candidates"].first["body"]}"

# 本文はすべて任意（{} でもよい）。instruction は追加の指示。元の指示や設定は引き継がれる
status, second = post("/v1/projects/#{project_id}/generation-jobs/#{first["job_id"]}/regenerations",
                      { instruction: "もう少しカジュアルに" })
fail_if_error(status, second)
puts "作り直した案: #{second["candidates"].first["body"]}"
puts "元の Job: #{second["parent_job_id"]}（元の案は変わらない）"

# 作り直した案をさらに作り直せる。追加の指示は積み上がる
status, third = post("/v1/projects/#{project_id}/generation-jobs/#{second["job_id"]}/regenerations",
                     { instruction: "絵文字を足して" })
fail_if_error(status, third)
puts "さらに作り直した案: #{third["candidates"].first["body"]}"
