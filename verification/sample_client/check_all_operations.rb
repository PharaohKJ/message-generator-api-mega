#!/usr/bin/env ruby
# frozen_string_literal: true

# Sample_Client の全操作を、起動中の Message_API に対して順に実行して確かめる（要件 26.1、26.8）。
#
#   MESSAGE_API_BASE_URL=http://127.0.0.1:3000 MESSAGE_API_TOKEN=local-token-main \
#     ruby verification/sample_client/check_all_operations.rb
#
# Mock_Model のしるし（[mock:unavailable]）を使う確認があるため、Mock_Model で起動した
# Message_API に向けて使う。1 件でも失敗すると終了コード 1 で終わる。

require "securerandom"
require_relative "message_api_client"

$results = []

def check(name)
  detail = yield
  $results << [name, true, detail]
  puts "[OK]  #{name}#{detail ? "（#{detail}）" : ''}"
rescue StandardError => e
  $results << [name, false, "#{e.class}: #{e.message}"]
  puts "[NG]  #{name}: #{e.class}: #{e.message}"
end

def expect_status(response, expected)
  return if response.status == expected

  raise "HTTP #{response.status}（期待 #{expected}）error_code=#{response.error_code.inspect} " \
        "message=#{response.message.inspect}"
end

owner = "check-#{SecureRandom.hex(4)}"

begin
  client = MessageApiClient.new(owner_id: owner)
  raise ArgumentError, "MESSAGE_API_TOKEN が必要です" if ENV["MESSAGE_API_TOKEN"].to_s.empty?

  client.health
rescue ArgumentError, MessageApiClient::ConnectionError => e
  warn "設定の誤り: #{e.message}"
  exit 2
end

project_id = nil
event_id = nil
job_id = nil
candidate_id = nil

check("health") do
  r = client.health
  expect_status(r, 200)
  "status=#{r.body['status']}"
end

check("platforms") do
  r = client.platforms
  expect_status(r, 200)
  "#{r.items.size} 件"
end

check("style_presets") do
  r = client.style_presets
  expect_status(r, 200)
  nil
end

check("create_project / get_project / update_project / list_projects") do
  r = client.create_project(name: "夏祭り", tags: %w[Music 夏], info: { "会場" => "中央公園" })
  expect_status(r, 201)
  project_id = r.body["project_id"]
  expect_status(client.get_project(project_id), 200)
  r = client.update_project(project_id, name: "夏祭り 2026")
  expect_status(r, 200)
  r = client.list_projects(tags: ["music"])
  expect_status(r, 200)
  raise "Tag で検索できない" unless r.items.map { |i| i["project_id"] }.include?(project_id)

  "project_id=#{project_id}"
end

check("create_event / get_event / update_event / list_events / search_events") do
  r = client.create_event(project_id, name: "前夜祭", starts_at: "2026-05-10T18:00:00+09:00",
                                      ends_at: "2026-05-10T20:00:00+09:00", tags: ["live"])
  expect_status(r, 201)
  event_id = r.body["event_id"]
  expect_status(client.get_event(project_id, event_id), 200)
  r = client.update_event(project_id, event_id, ends_at: nil)
  expect_status(r, 200)
  raise "ends_at を消せない" unless r.body["ends_at"].nil?

  expect_status(client.list_events(project_id), 200)
  r = client.search_events(tags: ["live"])
  expect_status(r, 200)
  raise "Owner 全体の Tag 検索で見つからない" if r.items.empty?

  "event_id=#{event_id}"
end

check("put_info / get_info / list_info / delete_info（Project と Event）") do
  expect_status(client.put_info(project_id, "参加費", "無料"), 201)
  expect_status(client.put_info(project_id, "参加費", "500円"), 200)
  expect_status(client.put_info(project_id, "出演", "吹奏楽部", event_id: event_id), 201)
  r = client.get_info(project_id, "参加費")
  expect_status(r, 200)
  raise "上書きされていない" unless r.body["value"] == "500円"

  expect_status(client.list_info(project_id, event_id: event_id), 200)
  expect_status(client.delete_info(project_id, "参加費"), 204)
  expect_status(client.get_info(project_id, "参加費"), 404)
  nil
end

check("create_document / get_document / update_document / list_documents / delete_document") do
  r = client.create_document(project_id, title: "説明文", body: "夏の音楽祭です。")
  expect_status(r, 201)
  document_id = r.body["document_id"]
  expect_status(client.create_document(project_id, title: "詳細", body: "前夜祭の説明", event_id: event_id), 201)
  expect_status(client.get_document(project_id, document_id), 200)
  expect_status(client.update_document(project_id, document_id, body: "夏の音楽祭です。入場無料。"), 200)
  r = client.list_documents(project_id)
  expect_status(r, 200)
  raise "一覧に body_length がない" unless r.items.first.key?("body_length")

  expect_status(client.delete_document(project_id, document_id), 204)
  nil
end

check("generate（Event の情報つき）") do
  r = client.generate(project_id, instruction: "前夜祭の開催を告知する", event_id: event_id, wait: true)
  expect_status(r, 200)
  raise "candidates が空" if r.candidates.empty?

  job_id = r.job_id
  candidate_id = r.candidates.first["candidate_id"]
  "job_id=#{job_id}、候補 #{r.candidates.size} 件、context=#{r.body['context']['included_counts']}"
end

check("from_bullets") do
  r = client.from_bullets(project_id, instruction: "告知する", bullet_points: %w[春の音楽祭 入場無料 中央公園],
                                      wait: true)
  expect_status(r, 200)
  "候補 #{r.candidates.size} 件"
end

check("proofread") do
  r = client.proofread(project_id, draft_message: "春の音楽祭をかいさいします", wait: true)
  expect_status(r, 200)
  "候補 #{r.candidates.size} 件"
end

check("regenerate") do
  r = client.regenerate(project_id, job_id, instruction: "もう少し短く", wait: true)
  expect_status(r, 200)
  "候補 #{r.candidates.size} 件"
end

check("get_job") do
  r = client.get_job(project_id, job_id)
  expect_status(r, 200)
  "status=#{r.body['status']}"
end

check("list_candidates / each_candidate_page") do
  r = client.list_candidates(project_id, limit: 2)
  expect_status(r, 200)
  pages = 0
  total = 0
  last = client.each_candidate_page(project_id, limit: 2) do |page|
    pages += 1
    total += page.items.size
  end
  raise "ページ送りで取得できない: #{last.inspect}" if total.zero? || pages < 2

  "#{pages} ページ、計 #{total} 件"
end

check("get_candidate") do
  r = client.get_candidate(project_id, candidate_id)
  expect_status(r, 200)
  nil
end

check("Idempotency-Key の再送で同じ結果が返る") do
  key = SecureRandom.uuid
  # 再送では Idempotency-Key だけでなく、依頼の本文（Correlation_ID を含む）も同じにする
  args = { instruction: "告知する", event_id: event_id, idempotency_key: key,
           correlation_id: "check-#{key}", wait: true }
  first = client.generate(project_id, **args)
  second = client.generate(project_id, **args)
  expect_status(first, 200)
  expect_status(second, 200)
  ids1 = first.candidates.map { |c| c["candidate_id"] }
  ids2 = second.candidates.map { |c| c["candidate_id"] }
  raise "候補が一致しない: #{ids1} / #{ids2}" unless ids1 == ids2

  "同じ候補 #{ids1.size} 件"
end

check("retryable（[mock:unavailable] → 503）を指定回数まで再試行して返す") do
  sleeps = []
  retry_client = MessageApiClient.new(owner_id: owner, max_attempts: 3, sleeper: ->(s) { sleeps << s })
  r = retry_client.generate(project_id, instruction: "[mock:unavailable] 告知する")
  raise "HTTP #{r.status}（期待 503）" unless r.status == 503
  raise "retryable? が false" unless r.retryable?
  raise "送信回数 #{r.attempts}（期待 3）" unless r.attempts == 3
  raise "待ち時間の記録が #{sleeps.size} 回（期待 2）" unless sleeps.size == 2

  "error_code=#{r.error_code}、送信 #{r.attempts} 回、待ち #{sleeps.inspect}"
end

check("retryable=false（400）は再試行しない") do
  r = client.generate(project_id, instruction: "告知する", platform: "no-such-platform")
  raise "HTTP #{r.status}（期待 400 系）" unless r.status >= 400 && r.status < 500
  raise "送信回数 #{r.attempts}（期待 1）" unless r.attempts == 1

  "HTTP #{r.status} error_code=#{r.error_code}"
end

check("delete_event / delete_project") do
  expect_status(client.delete_event(project_id, event_id), 204)
  expect_status(client.get_event(project_id, event_id), 404)
  expect_status(client.delete_project(project_id), 204)
  expect_status(client.get_project(project_id), 404)
  nil
end

check("delete_owner") do
  other = client.create_project(name: "退会する利用者の企画")
  expect_status(other, 201)
  r = client.delete_owner
  expect_status(r, 202)
  after = client.get_project(other.body["project_id"])
  expect_status(after, 404)
  "HTTP #{r.status}、削除後の Project は 404"
end

failed = $results.count { |_, ok, _| !ok }
puts "結果: 成功 #{$results.size - failed} 件、失敗 #{failed} 件"
exit(failed.zero? ? 0 : 1)
