# frozen_string_literal: true

# プロジェクトを作り、情報（key と value）、説明文、検索用の Tag を登録する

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

# ストーリー: 企画（プロジェクト）を作り、生成のときに使われる情報を登録する
status, project = post("/v1/projects", { name: "春の音楽祭", tags: ["音楽祭", "野外"], info: { "会場" => "中央公園" } })
fail_if_error(status, project)
project_id = project["project_id"]
puts "プロジェクト: #{project_id}（Tag: #{project["tags"].join(", ")}）"

# 情報は key と value で、あとから追加・上書きできる。同じ key は上書き（新規は 201、上書きは 200）
status, info = put("/v1/projects/#{project_id}/info/#{ERB::Util.url_encode("参加費")}", { value: "無料" })
puts "情報の登録: #{status} #{info["key"]}=#{info["value"]}"
status, info = put("/v1/projects/#{project_id}/info/#{ERB::Util.url_encode("参加費")}", { value: "500 円" })
puts "情報の上書き: #{status} #{info["key"]}=#{info["value"]}"

# 説明文（Document）は、プロジェクトに何件でも（20 件まで）登録できる
status, doc = post("/v1/projects/#{project_id}/documents",
                   { title: "企画の説明", body: "地元のバンドが集まる野外ライブです。" })
fail_if_error(status, doc)
puts "説明文: #{doc["document_id"]}"

# 検索用の Tag で探す。複数指定するとすべてを持つものだけが返る
status, found = get("/v1/projects?tag=#{ERB::Util.url_encode("音楽祭")}")
fail_if_error(status, found)
puts "Tag「音楽祭」のプロジェクト: #{found["items"].map { |p| p["name"] }.join(", ")}"
