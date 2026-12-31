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
    MessageApiClient.new(base_url: "http://api.test/", token: "secret-token", owner_id: "u1",
                         http_adapter: adapter, sleeper: ->(s) { @sleeps << s }, **opts)
  end

  def generate(client, **opts)
    client.generate("prj_1", instruction: "音楽祭を告知する", **opts)
  end

  def key_of(request)
    request[:headers]["Idempotency-Key"]
  end

  def test_認証ヘッダと_owner_id_と必須項目が付く
    adapter = FakeAdapter.new(reply(200, { "job_id" => "j1", "status" => "succeeded", "candidates" => [] }))
    response = generate(build(adapter), correlation_id: "job-42", idempotency_key: "my-key")
    req = adapter.requests.first
    assert_equal "Bearer secret-token", req[:headers]["Authorization"]
    assert_equal "http://api.test/v1/projects/prj_1/generation-jobs?owner_id=u1", req[:uri].to_s
    assert_equal "音楽祭を告知する", req[:body]["instruction"]
    refute req[:body].key?("generation_mode")
    refute req[:body].key?("owner_id")
    refute req[:body].key?("event_id")
    assert_equal "my-key", key_of(req)
    assert_equal "my-key", response.idempotency_key
    assert_equal "job-42", req[:body]["correlation_id"]
    assert_equal 60, req[:read_timeout]
    assert_equal "j1", response.job_id
  end

  def test_owner_id_がないと_リクエストを送る前に_argument_error
    adapter = FakeAdapter.new(reply(200))
    client = MessageApiClient.new(base_url: "http://api.test", token: "t", owner_id: nil, http_adapter: adapter)
    assert_raises(ArgumentError) { client.list_projects }
    assert_raises(ArgumentError) { client.delete_owner }
    assert_empty adapter.requests
  end

  def test_キーと_correlation_id_は省略すると採番される
    adapter = FakeAdapter.new(reply(200, { "status" => "succeeded" }))
    generate(build(adapter))
    req = adapter.requests.first
    assert_match(/\A\h{8}-\h{4}-\h{4}-\h{4}-\h{12}\z/, key_of(req))
    assert_match(/\Asample-\h{8}-/, req[:body]["correlation_id"])
  end

  def test_依頼ごとに別の_idempotency_key_を採番する
    adapter = FakeAdapter.new(reply(200, { "status" => "succeeded" }))
    client = build(adapter)
    2.times { generate(client) }
    refute_equal key_of(adapter.requests[0]), key_of(adapter.requests[1])
  end

  def test_429_は_retry_after_だけ待って同じキーで再試行する
    adapter = FakeAdapter.new(
      reply(429, error_body("rate_limit_exceeded", true), { "Retry-After" => "7" }),
      reply(200, { "status" => "succeeded" })
    )
    response = generate(build(adapter))
    assert_equal [7.0], @sleeps
    assert_equal 2, adapter.requests.length
    assert_equal 1, adapter.requests.map { |r| key_of(r) }.uniq.length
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
    assert_equal 1, adapter.requests.map { |r| key_of(r) }.uniq.length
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
    assert_equal 1, adapter.requests.map { |r| key_of(r) }.uniq.length
    adapter = FakeAdapter.new(Net::OpenTimeout)
    error = assert_raises(MessageApiClient::ConnectionError) { generate(build(adapter, max_attempts: 2)) }
    assert_equal 2, error.attempts
    assert_equal key_of(adapter.requests.first), error.idempotency_key
  end

  def test_キーのない作成は_接続エラーでも再送しない
    adapter = FakeAdapter.new(Net::ReadTimeout, reply(201, { "project_id" => "prj_1" }))
    error = assert_raises(MessageApiClient::ConnectionError) { build(adapter).create_project(name: "夏祭り") }
    assert_equal 1, error.attempts
    assert_equal 1, adapter.requests.length
    assert_nil adapter.requests.first[:headers]["Idempotency-Key"]
  end

  def test_owner_の削除は_接続エラーでは再送せず結果不明として_connection_error
    # 再送すると受付の時点が新しくなり、最初の受付の後に作られた Project まで消えうる
    adapter = FakeAdapter.new(Net::ReadTimeout, reply(202, { "owner_id" => "u1" }))
    error = assert_raises(MessageApiClient::ConnectionError) { build(adapter).delete_owner }
    assert_equal 1, error.attempts
    assert_equal 1, adapter.requests.length
    assert_empty @sleeps
  end

  def test_owner_の削除は_503_の応答なら再試行する
    adapter = FakeAdapter.new(
      reply(503, error_body("service_unavailable", true)),
      reply(202, { "owner_id" => "u1", "accepted_at" => "2026-01-01T00:00:00Z" })
    )
    response = build(adapter).delete_owner
    assert_equal 202, response.status
    assert_equal 2, adapter.requests.length
  end

  def test_キーのない作成は_503_でも再試行しない_429_は再試行する
    adapter = FakeAdapter.new(reply(503, error_body("service_unavailable", true)))
    response = build(adapter).create_project(name: "夏祭り")
    assert_equal 503, response.status
    assert_equal 1, adapter.requests.length
    adapter = FakeAdapter.new(
      reply(429, error_body("rate_limit_exceeded", true), { "Retry-After" => "1" }),
      reply(201, { "project_id" => "prj_1" })
    )
    response = build(adapter).create_project(name: "夏祭り")
    assert_equal 201, response.status
    assert_equal 2, adapter.requests.length
  end

  def test_エラー応答を整形する
    body = error_body("invalid_request", false).merge(
      "errors" => [{ "field" => "instruction", "reason" => "必須です" }], "job_id" => "j5"
    )
    response = generate(build(FakeAdapter.new(reply(400, body, { "X-Foo" => "bar" }))))
    assert response.error?
    assert_equal "invalid_request", response.error_code
    assert_equal "説明文", response.message
    assert_equal "j5", response.job_id
    assert_equal "instruction", response.errors.first["field"]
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
    assert_equal "http://api.test/v1/projects/prj_1/generation-jobs/j1?owner_id=u1",
                 adapter.requests.last[:uri].to_s
    assert_equal [2.0], @sleeps
    assert_equal "本文", response.candidates.first["body"]
  end

  def test_ポーリングには上限がある
    adapter = FakeAdapter.new(reply(200, { "job_id" => "j1", "status" => "processing" }))
    response = build(adapter).wait_for_job("prj_1", "j1", max_polls: 3, interval: 0.5)
    assert_equal 3, adapter.requests.length
    assert_equal [0.5, 0.5, 0.5], @sleeps
    assert response.pending?
  end

  def test_project_の_crud_のパスと形
    adapter = FakeAdapter.new(reply(200, { "project_id" => "prj_1" }))
    client = build(adapter)
    client.create_project(name: "夏祭り", tags: %w[music 夏], info: { "会場" => "公園" })
    client.get_project("prj_1")
    client.update_project("prj_1", name: "秋祭り", tags: [])
    client.delete_project("prj_1")
    verbs = adapter.requests.map { |r| [r[:verb], r[:uri].path] }
    assert_equal [[:post, "/v1/projects"], [:get, "/v1/projects/prj_1"], [:patch, "/v1/projects/prj_1"],
                  [:delete, "/v1/projects/prj_1"]], verbs
    assert_equal({ "name" => "夏祭り", "tags" => %w[music 夏], "info" => { "会場" => "公園" } },
                 adapter.requests[0][:body])
    assert_equal({ "name" => "秋祭り", "tags" => [] }, adapter.requests[2][:body])
    assert(adapter.requests.all? { |r| r[:uri].query.include?("owner_id=u1") })
  end

  def test_tag_は繰り返して_url_エンコードして送る
    adapter = FakeAdapter.new(reply(200, { "items" => [] }))
    client = build(adapter)
    client.list_projects(tags: %w[music 夏], limit: 10)
    client.search_events(tags: ["#rock"])
    assert_equal "owner_id=u1&tag=music&tag=%E5%A4%8F&limit=10", adapter.requests[0][:uri].query
    assert_equal "/v1/events", adapter.requests[1][:uri].path
    assert_equal "owner_id=u1&tag=%23rock", adapter.requests[1][:uri].query
  end

  def test_event_の_crud_は_nil_で日時を消せる
    adapter = FakeAdapter.new(reply(200, { "event_id" => "evt_1" }))
    client = build(adapter)
    client.create_event("prj_1", name: "前夜祭", starts_at: "2026-05-10T18:00:00+09:00")
    client.update_event("prj_1", "evt_1", ends_at: nil)
    client.get_event("prj_1", "evt_1")
    client.delete_event("prj_1", "evt_1")
    client.list_events("prj_1", tags: ["live"])
    assert_equal({ "name" => "前夜祭", "starts_at" => "2026-05-10T18:00:00+09:00" }, adapter.requests[0][:body])
    assert_equal({ "ends_at" => nil }, adapter.requests[1][:body])
    assert_equal :patch, adapter.requests[1][:verb]
    assert_equal "/v1/projects/prj_1/events/evt_1", adapter.requests[2][:uri].path
    assert_equal "/v1/projects/prj_1/events", adapter.requests[4][:uri].path
  end

  def test_info_の_key_は_url_エンコードして_project_と_event_の両方に送る
    adapter = FakeAdapter.new(reply(200, { "key" => "会場" }))
    client = build(adapter)
    client.put_info("prj_1", "会場", "中央公園")
    client.get_info("prj_1", "会場", event_id: "evt_1")
    client.delete_info("prj_1", "a b", event_id: "evt_1")
    client.list_info("prj_1")
    assert_equal :put, adapter.requests[0][:verb]
    assert_equal "/v1/projects/prj_1/info/%E4%BC%9A%E5%A0%B4", adapter.requests[0][:uri].path
    assert_equal({ "value" => "中央公園" }, adapter.requests[0][:body])
    assert_equal "/v1/projects/prj_1/events/evt_1/info/%E4%BC%9A%E5%A0%B4", adapter.requests[1][:uri].path
    assert_equal "/v1/projects/prj_1/events/evt_1/info/a%20b", adapter.requests[2][:uri].path
    assert_equal "/v1/projects/prj_1/info", adapter.requests[3][:uri].path
  end

  def test_document_の_crud_のパス
    adapter = FakeAdapter.new(reply(200, { "document_id" => "doc_1" }))
    client = build(adapter)
    client.create_document("prj_1", title: "説明文", body: "本文")
    client.create_document("prj_1", title: "詳細", body: "本文", event_id: "evt_1")
    client.list_documents("prj_1")
    client.get_document("prj_1", "doc_1", event_id: "evt_1")
    client.update_document("prj_1", "doc_1", body: "直した")
    client.delete_document("prj_1", "doc_1")
    paths = adapter.requests.map { |r| [r[:verb], r[:uri].path] }
    assert_equal [
      [:post, "/v1/projects/prj_1/documents"],
      [:post, "/v1/projects/prj_1/events/evt_1/documents"],
      [:get, "/v1/projects/prj_1/documents"],
      [:get, "/v1/projects/prj_1/events/evt_1/documents/doc_1"],
      [:patch, "/v1/projects/prj_1/documents/doc_1"],
      [:delete, "/v1/projects/prj_1/documents/doc_1"]
    ], paths
    assert_equal({ "title" => "説明文", "body" => "本文" }, adapter.requests[0][:body])
  end

  def test_検索結果は_items_で読める
    client = build(FakeAdapter.new(reply(200, { "items" => [{ "candidate_id" => "c1" }], "next_cursor" => "cur" })))
    response = client.list_candidates("prj_1")
    assert_equal ["c1"], response.items.map { |i| i["candidate_id"] }
    assert_equal "cur", response.next_cursor
    assert_empty response.candidates
  end

  def test_再生成_履歴_カーソル_削除_のパスと形
    adapter = FakeAdapter.new(
      reply(200, { "items" => [{ "candidate_id" => "c1" }], "next_cursor" => "cur1" }),
      reply(200, { "items" => [{ "candidate_id" => "c2" }] }),
      reply(200, { "status" => "succeeded" }),
      reply(202, { "owner_id" => "u1" })
    )
    client = build(adapter)
    ids = []
    client.each_candidate_page("prj_1", platform: "x", event_id: "evt_1", limit: 1) do |page|
      ids += page.body["items"].map { |i| i["candidate_id"] }
    end
    assert_equal %w[c1 c2], ids
    assert_equal "/v1/projects/prj_1/candidates", adapter.requests[0][:uri].path
    assert_equal "owner_id=u1&event_id=evt_1&platform=x&limit=1", adapter.requests[0][:uri].query
    assert_equal "owner_id=u1&event_id=evt_1&platform=x&limit=1&cursor=cur1", adapter.requests[1][:uri].query
    client.regenerate("prj_1", "j1", instruction: "短く")
    regen = adapter.requests[2]
    assert_equal "/v1/projects/prj_1/generation-jobs/j1/regenerations", regen[:uri].path
    assert_equal "短く", regen[:body]["instruction"]
    assert key_of(regen)
    client.delete_owner
    assert_equal :delete, adapter.requests[3][:verb]
    assert_equal "/v1/owners/u1", adapter.requests[3][:uri].path
    assert_nil adapter.requests[3][:uri].query
  end

  def test_health_は認証なしで_owner_id_も付けない
    adapter = FakeAdapter.new(reply(200, { "status" => "ok" }))
    client = build(adapter)
    client.health
    client.platforms
    client.style_presets
    client.get_candidate("prj_1", "c1")
    assert_nil adapter.requests[0][:headers]["Authorization"]
    assert_nil adapter.requests[0][:uri].query
    assert_nil adapter.requests[1][:uri].query
    assert(adapter.requests[1..].all? { |r| r[:headers]["Authorization"] == "Bearer secret-token" })
    assert_equal "/v1/style-presets", adapter.requests[2][:uri].path
    assert_equal "/v1/projects/prj_1/candidates/c1", adapter.requests[3][:uri].path
    assert_equal "owner_id=u1", adapter.requests[3][:uri].query
  end

  def test_from_bullets_と_proofread_の本文
    adapter = FakeAdapter.new(reply(200, { "status" => "succeeded" }))
    client = build(adapter)
    client.from_bullets("prj_1", instruction: "告知", bullet_points: %w[a b], event_id: "evt_1")
    client.proofread("prj_1", draft_message: "下書き", proofread_level: "standard", instruction: "語尾は変えない")
    first, second = adapter.requests.map { |r| r[:body] }
    assert_equal %w[a b], first["bullet_points"]
    assert_equal "evt_1", first["event_id"]
    assert_equal "下書き", second["draft_message"]
    assert_equal "standard", second["proofread_level"]
    assert_equal "語尾は変えない", second["instruction"]
    refute second.key?("bullet_points")
  end
end
