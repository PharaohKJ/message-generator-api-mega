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

begin
  client = MessageApiClient.new
  raise ArgumentError, "MESSAGE_API_TOKEN が必要です" if ENV["MESSAGE_API_TOKEN"].to_s.empty?

  client.health
rescue ArgumentError, MessageApiClient::ConnectionError => e
  warn "設定の誤り: #{e.message}"
  exit 2
end

owner = "check-#{SecureRandom.hex(4)}"
event = { event_ref: "event-1", event_name: "春の音楽祭", venue: "中央公園" }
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
  "#{r.body.inspect.length} 文字の応答"
end

check("style_presets") do
  r = client.style_presets
  expect_status(r, 200)
  nil
end

check("generate") do
  r = client.generate(owner_id: owner, platform: "x", event_info: event, wait: true)
  expect_status(r, 200)
  raise "candidates が空" if r.candidates.empty?

  job_id = r.job_id
  candidate_id = r.candidates.first["candidate_id"]
  "job_id=#{job_id}、候補 #{r.candidates.size} 件"
end

check("from_bullets") do
  r = client.from_bullets(owner_id: owner, platform: "x",
                          bullet_points: %w[春の音楽祭 入場無料 中央公園], wait: true)
  expect_status(r, 200)
  "候補 #{r.candidates.size} 件"
end

check("proofread") do
  r = client.proofread(owner_id: owner, platform: "x", draft_message: "春の音楽祭をかいさいします",
                       wait: true)
  expect_status(r, 200)
  "候補 #{r.candidates.size} 件"
end

check("regenerate") do
  r = client.regenerate(job_id, owner_id: owner, additional_instruction: "もう少し短く", wait: true)
  expect_status(r, 200)
  "候補 #{r.candidates.size} 件"
end

check("get_job") do
  r = client.get_job(job_id)
  expect_status(r, 200)
  "status=#{r.body['status']}"
end

check("list_candidates / each_candidate_page") do
  r = client.list_candidates(owner_id: owner, limit: 2)
  expect_status(r, 200)
  pages = 0
  total = 0
  last = client.each_candidate_page(owner_id: owner, limit: 2) do |page|
    pages += 1
    total += page.items.size
  end
  raise "ページ送りで取得できない: #{last.inspect}" if total.zero? || pages < 2

  "#{pages} ページ、計 #{total} 件"
end

check("get_candidate") do
  r = client.get_candidate(candidate_id)
  expect_status(r, 200)
  nil
end

check("Idempotency_Key の再送で同じ結果が返る") do
  key = SecureRandom.uuid
  # 再送では Idempotency_Key だけでなく、依頼の本文（Correlation_ID を含む）も同じにする
  args = { owner_id: owner, platform: "x", event_info: event, idempotency_key: key,
           correlation_id: "check-#{key}", wait: true }
  first = client.generate(**args)
  second = client.generate(**args)
  expect_status(first, 200)
  expect_status(second, 200)
  ids1 = first.candidates.map { |c| c["candidate_id"] }
  ids2 = second.candidates.map { |c| c["candidate_id"] }
  raise "候補が一致しない: #{ids1} / #{ids2}" unless ids1 == ids2

  "同じ候補 #{ids1.size} 件"
end

check("retryable（[mock:unavailable] → 503）を指定回数まで再試行して返す") do
  sleeps = []
  retry_client = MessageApiClient.new(max_attempts: 3, sleeper: ->(s) { sleeps << s })
  r = retry_client.generate(owner_id: owner, platform: "x",
                            event_info: event.merge(event_name: "[mock:unavailable] 春の音楽祭"))
  raise "HTTP #{r.status}（期待 503）" unless r.status == 503
  raise "retryable? が false" unless r.retryable?
  raise "送信回数 #{r.attempts}（期待 3）" unless r.attempts == 3
  raise "待ち時間の記録が #{sleeps.size} 回（期待 2）" unless sleeps.size == 2

  "error_code=#{r.error_code}、送信 #{r.attempts} 回、待ち #{sleeps.inspect}"
end

check("retryable=false（400）は再試行しない") do
  r = client.generate(owner_id: owner, platform: "no-such-platform", event_info: event)
  raise "HTTP #{r.status}（期待 400 系）" unless r.status >= 400 && r.status < 500
  raise "送信回数 #{r.attempts}（期待 1）" unless r.attempts == 1

  "HTTP #{r.status} error_code=#{r.error_code}"
end

check("delete_owner") do
  r = client.delete_owner(owner)
  expect_status(r, 202)

  after = client.list_candidates(owner_id: owner)
  expect_status(after, 200)
  raise "削除後も候補が残っている（#{after.items.size} 件）" unless after.items.empty?

  "HTTP #{r.status}、削除後の候補 0 件"
end

failed = $results.count { |_, ok, _| !ok }
puts "結果: 成功 #{$results.size - failed} 件、失敗 #{failed} 件"
exit(failed.zero? ? 0 : 1)
