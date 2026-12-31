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
            path: "/v1/projects/prj_1/generation-jobs?owner_id=o-${RANDOM_ID}"
            headers: {Authorization: "Bearer ${TOKEN}", Idempotency-Key: "${IDEMPOTENCY_KEY:k}"}
            body: {instruction: "告知する"}
          expect:
            status: 200
            json:
              $.status: succeeded
          capture:
            job_id: $.job_id
            n: {count_of: $.candidates}
        - request:
            method: GET
            path: "/v1/projects/prj_1/generation-jobs/{job_id}?owner_id=o-${RANDOM_ID}"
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
    assert_match %r{\Ahttp://x\.test/v1/projects/prj_1/generation-jobs/j%2F1\?owner_id=o-\w+\z},
                 http.requests[1][:uri].to_s
    assert_equal "Bearer secret-token", http.requests[0][:headers]["Authorization"]
    assert_match(/\A[\h-]{36}\z/, http.requests[0][:headers]["Idempotency-Key"])
    assert_match %r{\?owner_id=o-\w+\z}, http.requests[0][:uri].to_s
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
        - request: {method: POST, path: /v1/x, headers: {Idempotency-Key: "${IDEMPOTENCY_KEY:k}"}, body: {a: 1}}
          expect: {status: 200}
        - reuse_idempotency_key: k
          request: {method: POST, path: /v1/x, body: {a: 1}}
          expect: {status: 200}
        - reuse_idempotency_key: other
          request: {method: POST, path: /v1/x, body: {a: 1}}
          expect: {status: 200}
    YAML
    http = FakeHttp.new([200, {}], [200, {}], [200, {}])
    code, = run_yaml(yaml, http)
    assert_equal 0, code
    keys = http.requests.map { |r| r[:headers]["Idempotency-Key"] }
    assert_equal keys[0], keys[1]
    refute_equal keys[0], keys[2]
    assert(http.requests.none? { |r| r[:payload].include?("idempotency_key") })
  end

  def test_put_and_patch_methods_are_sent_with_a_body
    yaml = <<~YAML
      name: s2b
      description: d
      operation: putProjectInfo
      category: normal
      requirements: ["1.1"]
      steps:
        - request: {method: PUT, path: "/v1/projects/p/info/会場?owner_id=o", body: {value: "公園"}}
          expect: {status: 201}
        - request: {method: PATCH, path: "/v1/projects/p", body: {name: "x"}}
          expect: {status: 200}
        - request: {method: DELETE, path: "/v1/projects/p/info/会場"}
          expect: {status: 204}
    YAML
    http = FakeHttp.new([201, {}], [200, {}], [204, nil])
    code, out = run_yaml(yaml, http)
    assert_equal 0, code, out
    assert_equal %w[PUT PATCH DELETE], http.requests.map { |r| r[:verb] }
    assert_equal "/v1/projects/p/info/%E4%BC%9A%E5%A0%B4", http.requests[0][:uri].path
    assert_equal({ "value" => "公園" }, JSON.parse(http.requests[0][:payload]))
    assert_equal "application/json", http.requests[1][:headers]["Content-Type"]
  end

  def test_unknown_method_is_config_error
    yaml = <<~YAML
      name: s2c
      description: d
      operation: getHealth
      category: normal
      requirements: ["1.1"]
      steps:
        - request: {method: TRACE, path: /health}
          expect: {status: 200}
    YAML
    code, = run_yaml(yaml, FakeHttp.new([200, {}]))
    assert_equal 2, code
  end

  def test_shows_diff_for_status_error_code_and_fields
    yaml = <<~YAML
      name: s3
      description: 入力の検証の失敗
      operation: createGenerationJob
      category: invalid_input
      requirements: ["1.1"]
      steps:
        - request: {method: POST, path: /v1/projects/prj_1/generation-jobs, body: {}}
          expect:
            status: 400
            json:
              $.error_code: validation_error
              $.errors[*].field: {contains: instruction}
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

  def test_unexpected_401_shows_auth_hint
    yaml = <<~YAML
      name: s6
      description: d
      operation: getHealth
      category: normal
      requirements: ["1.1"]
      steps:
        - request: {method: GET, path: /health}
          expect: {status: 200}
    YAML
    http = FakeHttp.new([401, { "error_code" => "unauthorized", "message" => "m" }])
    code, out = run_yaml(yaml, http)
    assert_equal 1, code
    assert_includes out, "ヒント: 認証・認可に失敗しています"
  end
  def test_invalid_base_url_is_config_error
    err = StringIO.new
    code = ScenarioRunner.main(["--base-url", "notaurl"], env: ENV_TOKENS, out: StringIO.new, err: err)
    assert_equal 2, code
    assert_includes err.string, "http://"
  end
  def test_unreachable_base_url_is_config_error_before_running
    err = StringIO.new
    out = StringIO.new
    # ポート 1 は通常どこも待ち受けていないので、接続が拒否される（ローカルの接続だけを使う）
    code = ScenarioRunner.main(["--base-url", "http://127.0.0.1:1", "--timeout", "2"], env: ENV_TOKENS, out: out, err: err)
    assert_equal 2, code
    assert_includes err.string, "接続できません"
    refute_includes out.string, "[NG]"
  end
  GATEWAY_YAML = <<~YAML
    name: gw
    description: d
    operation: getHealth
    category: auth_failure
    requirements: ["1.2"]
    steps:
      - request: {method: GET, path: /health}
        gateway: true
        expect: {status: 401}
      - request: {method: GET, path: /health}
        expect: {status: 200}
    ---
    name: gw_all
    description: d
    operation: getHealth
    category: auth_failure
    requirements: ["1.2"]
    steps:
      - request: {method: GET, path: /health}
        gateway: true
        expect: {status: 403}
  YAML

  def run_gateway(args, http)
    Dir.mktmpdir do |dir|
      File.write(File.join(dir, "a.yaml"), GATEWAY_YAML)
      out = StringIO.new
      code = ScenarioRunner.main(["--dir", dir, "--base-url", "http://x.test"] + args, env: ENV_TOKENS, out: out,
                                                                                         err: StringIO.new, http: http)
      [code, out.string]
    end
  end

  def test_skip_gateway_excludes_marked_steps_and_scenarios
    http = FakeHttp.new([200, { ok: true }])
    code, out = run_gateway(["--skip-gateway"], http)
    assert_equal 0, code
    assert_equal 1, http.requests.size
    assert_includes out, "[除外] gw_all"
    assert_includes out, "結果: 成功 1 件、失敗 0 件"
    assert_includes out, "除外: ステップ 2 件（シナリオ 1 件は全ステップが対象）"
  end

  def test_without_skip_gateway_runs_marked_steps
    http = FakeHttp.new([401, {}], [200, {}], [502, {}])
    code, out = run_gateway([], http)
    assert_equal 1, code
    assert_equal 3, http.requests.size
    refute_includes out, "除外:"
    assert_includes out, "失敗 1 件"
  end

  REAL_MODEL_YAML = <<~YAML
    name: fixed_text
    real_model: skip
    description: d
    operation: getHealth
    category: normal
    requirements: ["1.2"]
    steps:
      - request: {method: GET, path: /health}
        expect: {status: 200}
    ---
    name: plain
    description: d
    operation: getHealth
    category: normal
    requirements: ["1.2"]
    steps:
      - request: {method: GET, path: /health}
        expect: {status: 200}
  YAML

  def run_real_model(args, http, yaml = REAL_MODEL_YAML)
    Dir.mktmpdir do |dir|
      File.write(File.join(dir, "a.yaml"), yaml)
      out = StringIO.new
      err = StringIO.new
      code = ScenarioRunner.main(["--dir", dir, "--base-url", "http://x.test"] + args, env: ENV_TOKENS, out: out,
                                                                                         err: err, http: http)
      [code, out.string, err.string]
    end
  end

  def test_skip_nondeterministic_excludes_real_model_skip
    http = FakeHttp.new([200, {}])
    code, out, err = run_real_model(["--skip-nondeterministic"], http)
    assert_equal 0, code
    assert_equal 1, http.requests.size
    refute_includes out, "fixed_text"
    assert_includes err, "fixed_text"
  end

  def test_real_model_skip_still_runs_without_option
    http = FakeHttp.new([200, {}], [200, {}])
    code, out, = run_real_model([], http)
    assert_equal 0, code
    assert_equal 2, http.requests.size
    assert_includes out, "fixed_text"
  end

  def test_real_model_must_be_skip
    assert_raises(ScenarioRunner::ConfigError) do
      Dir.mktmpdir do |dir|
        File.write(File.join(dir, "a.yaml"), REAL_MODEL_YAML.sub("real_model: skip", "real_model: maybe"))
        ScenarioRunner::Loader.load_dir(dir)
      end
    end
  end

  def test_gateway_must_be_boolean
    yaml = GATEWAY_YAML.sub("gateway: true", "gateway: yes please")
    assert_raises(ScenarioRunner::ConfigError) do
      Dir.mktmpdir do |dir|
        File.write(File.join(dir, "a.yaml"), yaml)
        ScenarioRunner::Loader.load_dir(dir)
      end
    end
  end

  def test_bundled_scenarios_load
    scenarios = ScenarioRunner::Loader.load_dir(ScenarioRunner::DEFAULT_DIR)
    refute_empty scenarios
    assert_equal scenarios.map(&:name).uniq.size, scenarios.size
  end
end
