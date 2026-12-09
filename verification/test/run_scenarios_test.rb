# frozen_string_literal: true

# run_scenarios.rb の単体テスト。実際の Message_API には接続せず、HTTP 層を差し替えて確かめる。
#
#   ruby verification/test/run_scenarios_test.rb
require "minitest/autorun"
require "stringio"
require "tmpdir"
require_relative "../run_scenarios"

class RunScenariosTest < Minitest::Test
  ENV_TOKENS = { "TOKEN" => "secret-token", "TOKEN_NO_PERMISSION" => "t2", "TOKEN_OTHER" => "t3" }.freeze

  # 決めた応答を順に返し、受け取ったリクエストを記録する偽の HTTP 層
  class FakeHttp
    attr_reader :requests

    def initialize(*responses)
      @responses = responses
      @requests = []
    end

    def call(verb, uri, headers, payload)
      @requests << { verb: verb, uri: uri, headers: headers, payload: payload }
      status, body, headers_out = @responses.shift
      [status, headers_out || {}, body.nil? ? nil : JSON.generate(body)]
    end
  end

  def run_yaml(yaml, http, env: ENV_TOKENS)
    Dir.mktmpdir do |dir|
      File.write(File.join(dir, "a.yaml"), yaml)
      out = StringIO.new
      code = ScenarioRunner.main(["--dir", dir, "--base-url", "http://x.test"], env: env, out: out,
                                                                                err: StringIO.new, http: http)
      [code, out.string]
    end
  end

  def test_jsonpath_collects_wildcard_and_negative_index
    doc = { "errors" => [{ "field" => "a" }, { "field" => "b" }, {}], "xs" => [1, 2, 3] }
    assert_equal [true, %w[a b]], ScenarioRunner::JsonPath.resolve(doc, "$.errors[*].field")
    assert_equal [true, 3], ScenarioRunner::JsonPath.resolve(doc, "$.xs[-1]")
    assert_equal [false, nil], ScenarioRunner::JsonPath.resolve(doc, "$.nothing")
    assert_equal [true, nil], ScenarioRunner::JsonPath.resolve({ "error" => nil }, "$.error")
  end

  def test_matcher_operators
    m = ScenarioRunner::Matcher
    assert_empty m.check(true, "春の音楽祭です", { "contains" => "音楽祭" })
    assert_empty m.check(true, [1, 2], { "count" => 2, "type" => "array" })
    assert_empty m.check(false, nil, { "exists" => false })
    refute_empty m.check(false, nil, { "exists" => false, "eq" => 1 })
    refute_empty m.check(true, 3, { "gte" => 4 })
    refute_empty m.check(true, 1, "x")
  end

  def test_passes_and_substitutes_capture_and_idempotency_key
    yaml = <<~YAML
      name: s1
      description: d
      operation: createGenerationJob
      category: idempotent_retry
      requirements: ["15.3"]
      steps:
        - request:
            method: POST
            path: /v1/generation-jobs
            headers: {Authorization: "Bearer ${TOKEN}"}
            body: {owner_id: "o-${RANDOM_ID}", idempotency_key: "${IDEMPOTENCY_KEY:k}"}
          expect:
            status: 200
            json:
              $.status: succeeded
          capture:
            job_id: $.job_id
            n: {count_of: $.candidates}
        - request:
            method: GET
            path: "/v1/generation-jobs/{job_id}"
          expect:
            status: 200
            json:
              $.job_id: "{job_id}"
              $.count: "{n}"
            headers:
              Retry-After: {exists: false}
    YAML
    http = FakeHttp.new([200, { "status" => "succeeded", "job_id" => "j/1", "candidates" => [1, 2, 3] }],
                        [200, { "job_id" => "j/1", "count" => 3 }])
    code, out = run_yaml(yaml, http)
    assert_equal 0, code, out
    assert_equal "http://x.test/v1/generation-jobs/j%2F1", http.requests[1][:uri].to_s
    assert_equal "Bearer secret-token", http.requests[0][:headers]["Authorization"]
    refute_includes out, "secret-token"
  end

  def test_reuse_idempotency_key_sends_same_key
    yaml = <<~YAML
      name: s2
      description: d
      operation: createGenerationJob
      category: idempotent_retry
      requirements: ["15.3"]
      steps:
        - request: {method: POST, path: /v1/x, body: {idempotency_key: "${IDEMPOTENCY_KEY:k}"}}
          expect: {status: 200}
        - reuse_idempotency_key: k
          request: {method: POST, path: /v1/x, body: {a: 1}}
          expect: {status: 200}
    YAML
    http = FakeHttp.new([200, {}], [200, {}])
    code, = run_yaml(yaml, http)
    assert_equal 0, code
    keys = http.requests.map { |r| JSON.parse(r[:payload])["idempotency_key"] }
    assert_equal keys[0], keys[1]
  end

  def test_shows_diff_for_status_error_code_and_fields
    yaml = <<~YAML
      name: s3
      description: 入力の検証の失敗
      operation: createGenerationJob
      category: invalid_input
      requirements: ["1.1"]
      steps:
        - request: {method: POST, path: /v1/generation-jobs, body: {}}
          expect:
            status: 400
            json:
              $.error_code: validation_error
              $.errors[*].field: {contains: owner_id}
    YAML
    http = FakeHttp.new([422, { "error_code" => "unprocessable", "message" => "m", "errors" => [{ "field" => "platform" }] }])
    code, out = run_yaml(yaml, http)
    assert_equal 1, code
    assert_includes out, "[NG]  s3"
    assert_includes out, "HTTP ステータス"
    assert_includes out, "期待: 400"
    assert_includes out, "実際: 422"
    assert_includes out, "期待: \"validation_error\""
    assert_includes out, "実際: \"unprocessable\""
    assert_includes out, "error_code=unprocessable"
  end

  def test_missing_token_makes_step_unexecuted_and_nonzero
    yaml = <<~YAML
      name: s4
      description: d
      operation: getHealth
      category: normal
      requirements: ["1.1"]
      steps:
        - request: {method: GET, path: /health, headers: {Authorization: "Bearer ${TOKEN}"}}
          expect: {status: 200}
    YAML
    http = FakeHttp.new
    code, out = run_yaml(yaml, http, env: {})
    assert_equal 1, code
    assert_includes out, "未実行"
    assert_empty http.requests
  end

  def test_connection_error_is_reported_as_failure
    yaml = <<~YAML
      name: s5
      description: d
      operation: getHealth
      category: normal
      requirements: ["1.1"]
      steps:
        - request: {method: GET, path: /health}
          expect: {status: 200}
    YAML
    http = Object.new
    def http.call(*) = raise(Errno::ECONNREFUSED, "refused")
    code, out = run_yaml(yaml, http)
    assert_equal 1, code
    assert_includes out, "ECONNREFUSED"
  end

  def test_bundled_scenarios_load
    scenarios = ScenarioRunner::Loader.load_dir(ScenarioRunner::DEFAULT_DIR)
    refute_empty scenarios
    assert_equal scenarios.map(&:name).uniq.size, scenarios.size
  end
end
