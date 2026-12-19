# frozen_string_literal: true

# MessageApiClient の単体テスト。実際の Message_API には接続しない。
# HTTP 層（http_adapter）と待つ処理（sleeper）を差し替えて、実時間を使わずに確かめる。
#
#   ruby -Itest verification/sample_client/test/message_api_client_test.rb

require "minitest/autorun"
require "json"
require_relative "../message_api_client"

class MessageApiClientTest < Minitest::Test
  # 決めた応答（または例外）を順に返し、受け取ったリクエストを記録する偽の HTTP 層
  class FakeAdapter
    attr_reader :requests

    def initialize(*responses)
      @responses = responses
      @requests = []
    end

    def call(verb, uri, headers, payload, open_timeout:, read_timeout:)
      @requests << { verb: verb, uri: uri, headers: headers, body: payload && JSON.parse(payload),
                     open_timeout: open_timeout, read_timeout: read_timeout }
      response = @responses.length > 1 ? @responses.shift : @responses.first
      raise response if response.is_a?(Class) || response.is_a?(Exception)

      response
    end
  end

  def reply(status, body = {}, headers = {})
    [status, headers, JSON.generate(body)]
  end

  def error_body(code, retryable)
    { "error_code" => code, "message" => "説明文", "retryable" => retryable }
  end

  def build(adapter, **opts)
    @sleeps = []
    MessageApiClient.new(base_url: "http://api.test/", token: "secret-token", http_adapter: adapter,
                         sleeper: ->(s) { @sleeps << s }, **opts)
  end

  def generate(client, **opts)
    client.generate(owner_id: "u1", platform: "x", event_info: { event_name: "祭り" }, **opts)
  end

  def test_認証ヘッダと必須項目が付く
    adapter = FakeAdapter.new(reply(200, { "job_id" => "j1", "status" => "succeeded", "candidates" => [] }))
    response = generate(build(adapter), correlation_id: "job-42", idempotency_key: "my-key")
    req = adapter.requests.first
    assert_equal "Bearer secret-token", req[:headers]["Authorization"]
    assert_equal "http://api.test/v1/generation-jobs", req[:uri].to_s
    assert_equal "generate", req[:body]["generation_mode"]
    assert_equal "my-key", req[:body]["idempotency_key"]
    assert_equal "job-42", req[:body]["correlation_id"]
    assert_equal 60, req[:read_timeout]
    assert_equal "j1", response.job_id
  end

  def test_キーと_correlation_id_は省略すると採番される
    adapter = FakeAdapter.new(reply(200, { "status" => "succeeded" }))
    generate(build(adapter))
    body = adapter.requests.first[:body]
    assert_match(/\A\h{8}-\h{4}-\h{4}-\h{4}-\h{12}\z/, body["idempotency_key"])
    assert_match(/\Asample-\h{8}-/, body["correlation_id"])
  end

  def test_依頼ごとに別の_idempotency_key_を採番する
    adapter = FakeAdapter.new(reply(200, { "status" => "succeeded" }))
    client = build(adapter)
    2.times { generate(client) }
    keys = adapter.requests.map { |r| r[:body]["idempotency_key"] }
    refute_equal keys[0], keys[1]
  end

  def test_429_は_retry_after_だけ待って同じキーで再試行する
    adapter = FakeAdapter.new(
      reply(429, error_body("rate_limit_exceeded", true), { "Retry-After" => "7" }),
      reply(200, { "status" => "succeeded" })
    )
    response = generate(build(adapter))
    assert_equal [7.0], @sleeps
    assert_equal 2, adapter.requests.length
    assert_equal 1, adapter.requests.map { |r| r[:body]["idempotency_key"] }.uniq.length
    assert_equal 1, adapter.requests.map { |r| r[:body]["correlation_id"] }.uniq.length
    assert_equal 200, response.status
    assert_equal 2, response.attempts
  end

  def test_503_と_504_は_バックオフで再試行する
    adapter = FakeAdapter.new(
      reply(503, error_body("service_unavailable", true)),
      reply(504, error_body("timeout", true).merge("job_id" => "j9")),
      reply(200, { "status" => "succeeded" })
    )
    response = generate(build(adapter, base_delay: 1.0, max_delay: 30.0))
    assert_equal [1.0, 2.0], @sleeps
    assert_equal 3, adapter.requests.length
    assert_equal 1, adapter.requests.map { |r| r[:body]["idempotency_key"] }.uniq.length
    assert_equal 200, response.status
  end

  def test_バックオフには上限がある
    adapter = FakeAdapter.new(reply(503, error_body("service_unavailable", true)))
    build(adapter, max_attempts: 5, base_delay: 10.0, max_delay: 25.0).then { |c| generate(c) }
    assert_equal [10.0, 20.0, 25.0, 25.0], @sleeps
  end

  [400, 409, 422].each do |status|
    define_method("test_#{status}_は再試行しない") do
      adapter = FakeAdapter.new(reply(status, error_body("invalid_request", false)))
      response = generate(build(adapter))
      assert_equal 1, adapter.requests.length
      assert_empty @sleeps
      assert_equal status, response.status
      refute response.retryable?
    end
  end

  def test_最大試行回数を超えたら最後のエラー応答を返す
    adapter = FakeAdapter.new(reply(503, error_body("service_unavailable", true)))
    response = generate(build(adapter, max_attempts: 3))
    assert_equal 3, adapter.requests.length
    assert_equal 2, @sleeps.length
    assert_equal 503, response.status
    assert_equal 3, response.attempts
    assert response.retryable?
  end

  def test_接続エラーは同じキーで再送し_使い果たすと_connection_error
    adapter = FakeAdapter.new(Errno::ECONNREFUSED, Net::ReadTimeout, reply(200, { "status" => "succeeded" }))
    response = generate(build(adapter))
    assert_equal 200, response.status
    assert_equal 1, adapter.requests.map { |r| r[:body]["idempotency_key"] }.uniq.length

    adapter = FakeAdapter.new(Net::OpenTimeout)
    error = assert_raises(MessageApiClient::ConnectionError) { generate(build(adapter, max_attempts: 2)) }
    assert_equal 2, error.attempts
    assert_equal adapter.requests.first[:body]["idempotency_key"], error.idempotency_key
  end

  def test_エラー応答を整形する
    body = error_body("invalid_request", false).merge(
      "errors" => [{ "field" => "event_info.event_name", "reason" => "必須です" }], "job_id" => "j5"
    )
    response = generate(build(FakeAdapter.new(reply(400, body, { "X-Foo" => "bar" }))))
    assert response.error?
    assert_equal "invalid_request", response.error_code
    assert_equal "説明文", response.message
    assert_equal "j5", response.job_id
    assert_equal "event_info.event_name", response.errors.first["field"]
    assert_equal "bar", response.headers["x-foo"]
    assert_nil response.retry_after
  end

  def test_202_は_get_job_で結果が出るまで待つ
    adapter = FakeAdapter.new(
      reply(202, { "job_id" => "j1", "status" => "queued" }),
      reply(200, { "job_id" => "j1", "status" => "processing" }),
      reply(200, { "job_id" => "j1", "status" => "succeeded", "candidates" => [{ "body" => "本文" }] })
    )
    response = generate(build(adapter), wait: true)
    assert_equal %i[post get get], adapter.requests.map { |r| r[:verb] }
    assert_equal "http://api.test/v1/generation-jobs/j1", adapter.requests.last[:uri].to_s
    assert_equal [2.0], @sleeps
    assert_equal "本文", response.candidates.first["body"]
  end

  def test_ポーリングには上限がある
    adapter = FakeAdapter.new(reply(200, { "job_id" => "j1", "status" => "processing" }))
    response = build(adapter).wait_for_job("j1", max_polls: 3, interval: 0.5)
    assert_equal 3, adapter.requests.length
    assert_equal [0.5, 0.5, 0.5], @sleeps
    assert response.pending?
  end

  def test_検索結果は_items_で読める
    client = build(FakeAdapter.new(reply(200, { "items" => [{ "candidate_id" => "c1" }], "next_cursor" => nil })))
    response = client.list_candidates(owner_id: "u1")
    assert_equal ["c1"], response.items.map { |i| i["candidate_id"] }
    assert_empty response.candidates
  end
  def test_再生成_一覧_カーソル_削除_のパスと形
    adapter = FakeAdapter.new(
      reply(200, { "items" => [{ "candidate_id" => "c1" }], "next_cursor" => "cur1" }),
      reply(200, { "items" => [{ "candidate_id" => "c2" }], "next_cursor" => nil }),
      reply(200, { "status" => "succeeded" }),
      reply(202, { "owner_id" => "u1" })
    )
    client = build(adapter)
    ids = []
    client.each_candidate_page(owner_id: "u1", platform: "x", limit: 1) do |page|
      ids += page.body["items"].map { |i| i["candidate_id"] }
    end
    assert_equal %w[c1 c2], ids
    assert_equal "owner_id=u1&platform=x&limit=1", adapter.requests[0][:uri].query
    assert_equal "owner_id=u1&platform=x&limit=1&cursor=cur1", adapter.requests[1][:uri].query

    client.regenerate("j1", owner_id: "u1", additional_instruction: "短く")
    regen = adapter.requests[2]
    assert_equal "/v1/generation-jobs/j1/regenerations", regen[:uri].path
    assert_equal "短く", regen[:body]["additional_instruction"]
    assert regen[:body]["idempotency_key"]

    client.delete_owner("u1")
    assert_equal :delete, adapter.requests[3][:verb]
    assert_equal "/v1/owners/u1", adapter.requests[3][:uri].path
  end

  def test_health_は認証なし_その他の一覧は認証あり
    adapter = FakeAdapter.new(reply(200, { "status" => "ok" }))
    client = build(adapter)
    client.health
    client.platforms
    client.style_presets
    client.get_candidate("c1")
    assert_nil adapter.requests[0][:headers]["Authorization"]
    assert(adapter.requests[1..].all? { |r| r[:headers]["Authorization"] == "Bearer secret-token" })
    assert_equal "/v1/style-presets", adapter.requests[2][:uri].path
    assert_equal "/v1/candidates/c1", adapter.requests[3][:uri].path
  end

  def test_from_bullets_と_proofread_の本文
    adapter = FakeAdapter.new(reply(200, { "status" => "succeeded" }))
    client = build(adapter)
    client.from_bullets(owner_id: "u1", platform: "x", bullet_points: %w[a b])
    client.proofread(owner_id: "u1", platform: "x", draft_message: "下書き", proofread_level: "standard")
    assert_equal "from_bullets", adapter.requests[0][:body]["generation_mode"]
    assert_equal %w[a b], adapter.requests[0][:body]["bullet_points"]
    assert_equal "proofread", adapter.requests[1][:body]["generation_mode"]
    assert_equal "standard", adapter.requests[1][:body]["proofread_level"]
  end
end
