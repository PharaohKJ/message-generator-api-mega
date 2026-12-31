#!/usr/bin/env ruby
# frozen_string_literal: true

# Test_Scenario の実行器（要件 26.8）。
#
# verification/scenarios/*.yaml を読み、Message_API に実際に HTTP リクエストを送って、
# 期待する HTTP ステータス、Result_Envelope の主な項目、エラーコードと突き合わせる。
# 食い違いは、シナリオ名・ステップ・パスごとに「期待」と「実際」の差分として表示する。
# 形式は scenarios/SCHEMA.md に従う。Ruby の標準ライブラリだけを使う（gem には依存しない）。
#
# 使い方:
#   MESSAGE_API_BASE_URL=http://127.0.0.1:3000 TOKEN=... TOKEN_NO_PERMISSION=... TOKEN_OTHER=... \
#     ruby verification/run_scenarios.rb [オプション]
#
# オプション:
#   --base-url URL      接続先（既定は環境変数 MESSAGE_API_BASE_URL）
#   --dir DIR           シナリオのディレクトリ（既定は scenarios/）
#   --only PATTERN      シナリオ名またはファイル名に PATTERN（部分一致）を含むものだけ実行する
#   --skip-mock         名前に mock を含むシナリオを外す（実際の生成モデルに向けるとき）
#   --skip-nondeterministic  real_model: skip の印があるシナリオを外す（実際の生成モデルは文面が毎回変わり、
#                       固定の文面や変更一覧を期待するシナリオが成立しないため）。外した件数を表示する
#   --skip-gateway      gateway: true の印があるステップ（API Gateway の 401・403 の応答に依存するもの）を
#                       外す（SAM Local は本物の API Gateway と違う応答を返すため）。外した件数と理由を表示する
#   --list              実行せず、シナリオの一覧を表示する
#   --timeout SECONDS   1 リクエストの待ち時間（既定 60 秒）
#   --verbose           成功したステップも、送ったリクエストと応答の要約を表示する
#
# 終了コード: 0 = すべて成功、1 = 失敗または未実行のステップがある、2 = 起動の設定の誤り。
# トークンは表示しない（Authorization ヘッダは *** に置き換える）。
require "json"
require "net/http"
require "optparse"
require "securerandom"
require "uri"
require "yaml"
require "erb"

module ScenarioRunner
  # 起動の設定やシナリオの形式の誤り
  class ConfigError < StandardError; end

  # 取り込んだ値や環境変数が足りず、ステップを実行できない
  class Unresolved < StandardError; end

  DEFAULT_DIR = File.join(__dir__, "scenarios")
  DEFAULT_TIMEOUT = 60
  TOKEN_VARS = %w[TOKEN TOKEN_NO_PERMISSION TOKEN_OTHER].freeze
  CATEGORIES = %w[normal invalid_input idempotent_retry auth_failure behavior].freeze
  REAL_MODEL_VALUES = %w[skip].freeze
  METHODS = %w[GET POST PUT PATCH DELETE].freeze

  # JSONPath の小さな部分集合（$、.名前、[添字]、[*]）
  module JsonPath
    TOKEN = /\.([A-Za-z_][\w-]*)|\[(-?\d+)\]|\[\*\]/

    def self.parse(path)
      raise ConfigError, "パスは $ で始めてください: #{path.inspect}" unless path.is_a?(String) && path.start_with?("$")

      rest = path[1..]
      tokens = []
      until rest.empty?
        m = TOKEN.match(rest)
        raise ConfigError, "パスを解釈できません: #{path.inspect}" unless m && m.begin(0).zero?

        tokens << if m[1] then [:key, m[1]]
                  elsif m[2] then [:index, m[2].to_i]
                  else [:all]
                  end
        rest = m.post_match
      end
      tokens
    end

    # [見つかったか, 値] を返す。[*] を含むときは、集めた配列を値にする。
    def self.resolve(doc, path)
      nodes = [doc]
      multi = false
      parse(path).each do |kind, arg|
        case kind
        when :key
          nodes = nodes.select { |n| n.is_a?(Hash) && n.key?(arg) }.map { |n| n[arg] }
        when :index
          nodes = nodes.filter_map do |n|
            next unless n.is_a?(Array)

            i = arg.negative? ? n.size + arg : arg
            i >= 0 && i < n.size ? [n[i]] : nil
          end.flatten(1)
        when :all
          arrays = nodes.select { |n| n.is_a?(Array) }
          return [false, nil] if arrays.empty?

          nodes = arrays.flatten(1)
          multi = true
        end
        return [false, nil] if nodes.empty? && !multi
      end
      multi ? [true, nodes] : [true, nodes.first]
    end
  end

  # 条件（スカラー = eq の省略形、または演算子の組）との突き合わせ
  module Matcher
    TYPES = {
      "string" => ->(v) { v.is_a?(String) },
      "integer" => ->(v) { v.is_a?(Integer) },
      "number" => ->(v) { v.is_a?(Numeric) },
      "boolean" => ->(v) { v == true || v == false },
      "array" => ->(v) { v.is_a?(Array) },
      "object" => ->(v) { v.is_a?(Hash) },
      "null" => ->(v) { v.nil? }
    }.freeze

    module_function

    # 失敗の説明（[期待, 実際] の文字列の組）の配列を返す。空なら条件を満たしている。
    def check(found, actual, cond)
      cond = { "eq" => cond } unless cond.is_a?(Hash)
      cond.flat_map { |op, expected| check_op(found, actual, op.to_s, expected) }
    end

    def check_op(found, actual, op, expected)
      return [[describe_op(op, expected), found ? "存在する（#{show(actual)}）" : "存在しない"]] if op == "exists" && found != (expected == true)
      return [] if op == "exists"
      return [[describe_op(op, expected), "項目が存在しない"]] unless found

      ok = case op
           when "eq" then equal?(actual, expected)
           when "ne" then !equal?(actual, expected)
           when "type" then (TYPES[expected.to_s] || raise(ConfigError, "未知の type: #{expected}")).call(actual)
           when "contains" then contains?(actual, expected)
           when "not_contains" then !contains?(actual, expected)
           when "contains_all" then Array(expected).all? { |e| contains?(actual, e) }
           when "count" then actual.is_a?(Array) && actual.size == expected
           when "count_gte" then actual.is_a?(Array) && actual.size >= expected
           when "count_lte" then actual.is_a?(Array) && actual.size <= expected
           when "gt" then actual.is_a?(Numeric) && actual > expected
           when "gte" then actual.is_a?(Numeric) && actual >= expected
           when "lt" then actual.is_a?(Numeric) && actual < expected
           when "lte" then actual.is_a?(Numeric) && actual <= expected
           else raise ConfigError, "未知の演算子: #{op}"
           end
      return [] if ok

      detail = if op.start_with?("count") && actual.is_a?(Array) then "件数 #{actual.size}（#{show(actual)}）"
               elsif op == "type" then "#{type_name(actual)}（#{show(actual)}）"
               else show(actual)
               end
      [[describe_op(op, expected), detail]]
    end

    def equal?(actual, expected)
      return actual == expected unless actual.is_a?(Numeric) && expected.is_a?(Numeric)

      actual == expected
    end

    def contains?(actual, expected)
      case actual
      when String then expected.is_a?(String) && actual.include?(expected)
      when Array then actual.any? { |e| equal?(e, expected) }
      else false
      end
    end

    def type_name(value)
      case value
      when nil then "null"
      when true, false then "boolean"
      when Integer then "integer"
      when Numeric then "number"
      when String then "string"
      when Array then "array"
      when Hash then "object"
      else value.class.to_s
      end
    end

    def describe_op(op, expected)
      op == "eq" ? show(expected) : "#{op} #{show(expected)}"
    end

    def show(value, limit = 200)
      text = value.is_a?(String) ? value.inspect : JSON.generate(value) rescue value.inspect
      text.length > limit ? "#{text[0, limit]}…（#{text.length} 文字）" : text
    end
  end

  Step = Struct.new(:index, :request, :expect, :capture, :reuse_key, :gateway, keyword_init: true)
  Scenario = Struct.new(:name, :description, :operation, :category, :requirements, :steps, :file, :real_model,
                        keyword_init: true)

  # ステップ 1 件の結果。state は :passed / :failed / :unexecuted / :skipped（--skip-gateway で除外）
  StepResult = Struct.new(:index, :state, :failures, :note, :summary, keyword_init: true)
  # failures の要素: { label:, expected:, actual: }

  # シナリオ（YAML）の読み込みと形式の確認
  module Loader
    module_function

    def load_dir(dir)
      files = Dir.glob(File.join(dir, "*.yaml")).sort
      raise ConfigError, "シナリオのファイルがありません: #{dir}" if files.empty?

      files.flat_map { |f| load_file(f) }
    end

    def load_file(file)
      docs = Psych.parse_stream(File.read(file, encoding: "UTF-8")).children.map(&:to_ruby)
      docs.compact.map { |doc| build(doc, file) }
    rescue Psych::Exception => e
      raise ConfigError, "#{File.basename(file)}: YAML を読めません（#{e.message}）"
    end

    def build(doc, file)
      base = File.basename(file)
      raise ConfigError, "#{base}: シナリオは連想配列で書いてください" unless doc.is_a?(Hash)

      %w[name description operation category requirements steps].each do |key|
        raise ConfigError, "#{base}: #{doc['name'] || '(名前なし)'} に #{key} がありません" unless doc.key?(key)
      end
      unless CATEGORIES.include?(doc["category"])
        raise ConfigError, "#{base}: #{doc['name']} の category が不正です: #{doc['category'].inspect}"
      end
      unless doc["real_model"].nil? || REAL_MODEL_VALUES.include?(doc["real_model"])
        raise ConfigError, "#{base}: #{doc['name']} の real_model が不正です: #{doc['real_model'].inspect}（使えるのは skip だけ）"
      end
      raw_steps = doc["steps"]
      raise ConfigError, "#{base}: #{doc['name']} の steps は 1 件以上の配列にしてください" unless raw_steps.is_a?(Array) && !raw_steps.empty?

      steps = raw_steps.each_with_index.map do |s, i|
        unless s.is_a?(Hash) && s["request"].is_a?(Hash) && s["expect"].is_a?(Hash) && s["expect"]["status"].is_a?(Integer)
          raise ConfigError, "#{base}: #{doc['name']} のステップ #{i + 1} に request と expect（status は整数）が必要です"
        end

        unless [nil, true, false].include?(s["gateway"])
          raise ConfigError, "#{base}: #{doc['name']} のステップ #{i + 1} の gateway は true か false にしてください"
        end

        Step.new(index: i + 1, request: s["request"], expect: s["expect"], capture: s["capture"] || {},
                 reuse_key: s["reuse_idempotency_key"], gateway: s["gateway"] == true)
      end
      Scenario.new(name: doc["name"], description: doc["description"], operation: doc["operation"],
                   category: doc["category"], requirements: doc["requirements"], steps: steps, file: base,
                   real_model: doc["real_model"])
    end
  end

  # 既定の HTTP 層（Net::HTTP）。[ステータス, 小文字のヘッダ名の Hash, 本文の文字列] を返す。
  # 再試行はしない（503 などを期待するシナリオがあるため、応答をそのまま突き合わせる）。
  class NetHttp
    def initialize(timeout: DEFAULT_TIMEOUT)
      @timeout = timeout
    end

    def call(verb, uri, headers, payload)
      klass = {
        "GET" => Net::HTTP::Get, "POST" => Net::HTTP::Post, "PUT" => Net::HTTP::Put,
        "PATCH" => Net::HTTP::Patch, "DELETE" => Net::HTTP::Delete
      }.fetch(verb)
      req = klass.new(uri.request_uri, headers)
      req.body = payload if payload
      http = Net::HTTP.new(uri.host, uri.port)
      http.use_ssl = uri.scheme == "https"
      http.open_timeout = @timeout
      http.read_timeout = @timeout
      res = http.request(req)
      [res.code.to_i, res.to_hash.to_h { |k, v| [k.downcase, v.is_a?(Array) ? v.join(", ") : v] }, res.body]
    end
  end

  # 1 つのシナリオを実行する。置き換え（${...}、{名前}）はシナリオごとの状態を持つ。
  class ScenarioRun
    DOLLAR = /\$\{(TOKEN_NO_PERMISSION|TOKEN_OTHER|TOKEN|RANDOM_ID|IDEMPOTENCY_KEY:[^}]+)\}/
    REF = /\{([A-Za-z_]\w*)\}/

    def initialize(scenario, base_url:, env:, http:, skip_gateway: false)
      @scenario = scenario
      @skip_gateway = skip_gateway
      @base_url = base_url.chomp("/")
      @env = env
      @http = http
      @random_id = Array.new(16) { [*"a".."z", *"0".."9"].sample(random: SecureRandom) }.join
      @keys = Hash.new { |h, name| h[name] = SecureRandom.uuid }
      @captured = {}
      # capture で取り込まれる名前。これ以外の {名前} は、文字列の一部としてそのまま扱う
      @capture_names = scenario.steps.flat_map { |s| s.capture.keys.map(&:to_s) }
    end

    def run
      @scenario.steps.map do |step|
        if @skip_gateway && step.gateway
          StepResult.new(index: step.index, state: :skipped, failures: [], note: "ゲートウェイ依存のため除外")
        else
          run_step(step)
        end
      end
    end

    private

    def run_step(step)
      request = build_request(step)
      status, headers, raw = @http.call(request[:verb], request[:uri], request[:headers], request[:payload])
      body = parse_json(raw)
      summary = { request: "#{request[:verb]} #{request[:display]}", status: status, body: body, raw: raw }
      failures = []
      expect = substitute(step.expect)
      compare_status(expect, status, failures)
      compare_json(expect["json"], body, raw, failures)
      compare_headers(expect["headers"], headers, failures)
      failures.concat(capture(step, body))
      StepResult.new(index: step.index, state: failures.empty? ? :passed : :failed, failures: failures,
                     summary: summary)
    rescue Unresolved => e
      StepResult.new(index: step.index, state: :unexecuted, failures: [], note: e.message)
    rescue ConfigError
      raise
    rescue StandardError => e
      StepResult.new(index: step.index, state: :failed, note: "リクエストに失敗しました（#{e.class}: #{e.message}）",
                     failures: [{ label: "HTTP 応答", expected: "応答を受け取る", actual: "#{e.class}: #{e.message}" }])
    end

    def build_request(step)
      req = step.request
      verb = req["method"].to_s.upcase
      raise ConfigError, "#{@scenario.name}: method が不正です: #{verb}" unless METHODS.include?(verb)

      body = req["body"]
      body = deep_copy(body)
      path = substitute(req["path"].to_s, encode: true)
      raise ConfigError, "#{@scenario.name}: path は / で始めてください" unless path.start_with?("/")

      path = path.gsub(/[^\x21-\x7e]/) { |c| c.bytes.map { |b| format("%%%02X", b) }.join }
      headers = { "Accept" => "application/json" }
      (req["headers"] || {}).each { |k, v| headers[k.to_s] = substitute(v.to_s) }
      # 再送: 前のステップと同じ名前の Idempotency-Key ヘッダを付ける
      headers["Idempotency-Key"] = substitute("${IDEMPOTENCY_KEY:#{step.reuse_key}}") if step.reuse_key
      payload = nil
      unless body.nil?
        headers["Content-Type"] ||= "application/json"
        payload = JSON.generate(substitute(body))
      end
      { verb: verb, uri: URI.parse("#{@base_url}#{path}"), headers: headers, payload: payload, display: path }
    end

    def deep_copy(value)
      Marshal.load(Marshal.dump(value))
    end

    # ${...} と {名前} を置き換える。encode: true のときは、取り込んだ値を URL エンコードする。
    def substitute(value, encode: false)
      case value
      when String then substitute_string(value, encode)
      when Array then value.map { |v| substitute(v, encode: encode) }
      when Hash then value.to_h { |k, v| [k, substitute(v, encode: encode)] }
      else value
      end
    end

    def substitute_string(text, encode)
      text = text.gsub(DOLLAR) { dollar_value(Regexp.last_match(1)) }
      if (m = /\A\{([A-Za-z_]\w*)\}\z/.match(text)) && reference?(m[1]) && !encode
        return captured(m[1])
      end

      text.gsub(REF) do
        name = Regexp.last_match(1)
        next Regexp.last_match(0) unless reference?(name)

        value = captured(name).to_s
        encode ? ERB::Util.url_encode(value) : value
      end
    end

    def reference?(name)
      @capture_names.include?(name)
    end

    def captured(name)
      raise Unresolved, "取り込んだ値 {#{name}} がない（前のステップが失敗したか、値を取り込めなかった）" unless @captured.key?(name)

      @captured[name]
    end

    def dollar_value(token)
      case token
      when "RANDOM_ID" then @random_id
      when /\AIDEMPOTENCY_KEY:(.+)\z/ then @keys[Regexp.last_match(1)]
      else
        value = @env[token]
        raise Unresolved, "環境変数 #{token} が設定されていない" if value.nil? || value.empty?

        value
      end
    end

    def parse_json(raw)
      return nil if raw.nil? || raw.empty?

      JSON.parse(raw)
    rescue JSON::ParserError
      nil
    end

    def compare_status(expect, status, failures)
      return if status == expect["status"]

      failures << { label: "HTTP ステータス", expected: expect["status"].to_s, actual: status.to_s }
    end

    def compare_json(conds, body, raw, failures)
      return if conds.nil? || conds.empty?

      if body.nil?
        failures << { label: "応答本文", expected: "JSON", actual: raw.to_s.empty? ? "（空）" : Matcher.show(raw.to_s, 120) }
        return
      end
      conds.each do |path, cond|
        found, actual = JsonPath.resolve(body, path)
        Matcher.check(found, actual, cond).each do |expected, got|
          failures << { label: path, expected: expected, actual: got }
        end
      end
    end

    def compare_headers(conds, headers, failures)
      return if conds.nil?

      conds.each do |name, cond|
        value = headers[name.to_s.downcase]
        Matcher.check(!value.nil?, value, cond).each do |expected, got|
          failures << { label: "ヘッダ #{name}", expected: expected, actual: got }
        end
      end
    end

    def capture(step, body)
      failures = []
      step.capture.each do |name, spec|
        path, counter = spec.is_a?(Hash) ? [spec["count_of"], true] : [spec, false]
        found, value = body.nil? ? [false, nil] : JsonPath.resolve(body, path.to_s)
        if !found || (counter && !value.is_a?(Array))
          failures << { label: "取り込み #{name}", expected: "#{path} の値", actual: found ? "配列ではない" : "存在しない" }
          next
        end
        @captured[name.to_s] = counter ? value.size : value
      end
      failures
    end
  end

  # 全体の実行と表示
  class Runner
    def initialize(scenarios, base_url:, env: ENV, http: nil, out: $stdout, verbose: false, skip_gateway: false)
      @scenarios = scenarios
      @skip_gateway = skip_gateway
      @base_url = base_url
      @env = env
      @http = http || NetHttp.new
      @out = out
      @verbose = verbose
    end

    # 失敗または未実行があれば false
    def run
      totals = Hash.new(0)
      failed_names = []
      @out.puts "接続先: #{@base_url}"
      @out.puts "シナリオ: #{@scenarios.size} 件"
      @scenarios.each do |scenario|
        results = ScenarioRun.new(scenario, base_url: @base_url, env: @env, http: @http,
                                            skip_gateway: @skip_gateway).run
        report(scenario, results)
        states = results.map(&:state)
        totals[:skipped_steps] += states.count(:skipped)
        if states.all?(:skipped)
          totals[:excluded] += 1
          next
        end
        totals[:steps] += results.size - states.count(:skipped)
        totals[:failed_steps] += states.count(:failed)
        totals[:unexecuted_steps] += states.count(:unexecuted)
        if states.all? { |st| st == :passed || st == :skipped }
          totals[:passed] += 1
        else
          totals[:failed] += 1
          failed_names << scenario.name
        end
      end
      summary(totals, failed_names)
      totals[:failed].zero?
    end

    private

    def report(scenario, results)
      excluded = results.all? { |r| r.state == :skipped }
      ok = results.all? { |r| %i[passed skipped].include?(r.state) }
      mark = excluded ? "[除外] " : (ok ? "[OK]  " : "[NG]  ")
      @out.puts "#{mark}#{scenario.name}（#{scenario.file}、#{scenario.operation}、#{scenario.category}）"
      results.each do |r|
        next if %i[passed skipped].include?(r.state) && !@verbose

        print_step(scenario, r)
      end
    end

    def print_step(scenario, result)
      mark = { passed: "ok", failed: "NG", unexecuted: "未実行", skipped: "除外" }.fetch(result.state)
      @out.puts "    ステップ #{result.index}: #{mark}#{" — #{result.note}" if result.note}"
      if result.summary
        s = result.summary
        @out.puts "      送信: #{s[:request]} → HTTP #{s[:status]}#{error_info(s[:body])}"
      end
      hint = auth_hint(result)
      @out.puts "      ヒント: #{hint}" if hint
      result.failures.each do |f|
        @out.puts "      差分 #{f[:label]}"
        @out.puts "        期待: #{f[:expected]}"
        @out.puts "        実際: #{f[:actual]}"
      end
      @out.puts "      説明: #{scenario.description}" if result.state != :passed && result.index == 1 && scenario.description
    end

    # 期待しない 401・403 が返ったときの手がかり（トークンの誤りは差分が多く出て原因が埋もれやすい）
    def auth_hint(result)
      status = result.summary && result.summary[:status]
      diff = result.failures.find { |f| f[:label] == "HTTP ステータス" }
      return nil unless diff && [401, 403].include?(status)

      "認証・認可に失敗しています。環境変数 TOKEN、TOKEN_NO_PERMISSION、TOKEN_OTHER の値と接続先を確かめてください。"
    end

    # エラー応答なら、error_code と message を添える
    def error_info(body)
      return "" unless body.is_a?(Hash) && body["error_code"]

      " error_code=#{body['error_code']} message=#{Matcher.show(body['message'].to_s, 120)}"
    end

    def summary(totals, failed_names)
      @out.puts
      @out.puts "結果: 成功 #{totals[:passed]} 件、失敗 #{totals[:failed]} 件（ステップ #{totals[:steps]} 件のうち、" \
                "失敗 #{totals[:failed_steps]} 件、未実行 #{totals[:unexecuted_steps]} 件）"
      if totals[:skipped_steps].positive?
        @out.puts "除外: ステップ #{totals[:skipped_steps]} 件（シナリオ #{totals[:excluded]} 件は全ステップが対象）" \
                  "（理由: --skip-gateway。API Gateway の 401・403 の応答に依存するステップで、" \
                  "SAM Local は本物と違う応答を返す。local_gateway.py 経由と CDK のテストで確かめる）"
      end
      return if failed_names.empty?

      @out.puts "失敗したシナリオ:"
      failed_names.each { |n| @out.puts "  - #{n}" }
    end
  end

  # 接続先が http(s)://ホスト の形かを確かめる
  def self.validate_base_url!(base_url)
    uri = URI.parse(base_url)
    return if uri.is_a?(URI::HTTP) && uri.host && !uri.host.empty?

    raise ConfigError, "接続先は http:// か https:// で始まる URL にしてください: #{base_url}"
  rescue URI::InvalidURIError
    raise ConfigError, "接続先の URL を解釈できません: #{base_url}"
  end

  # 接続できない接続先に、全シナリオ分の同じ接続エラーを出さないよう、先に 1 回だけ確かめる。
  # HTTP の応答が返れば（404 や 500 でも）接続はできているので、そのまま実行する。
  def self.preflight!(http, base_url)
    http.call("GET", URI.parse("#{base_url.chomp('/')}/health"), { "Accept" => "application/json" }, nil)
  rescue StandardError => e
    raise ConfigError, "接続先 #{base_url} に接続できません（#{e.class}）。Message_API を起動しているか、" \
                       "URL とポートが正しいかを確かめてください。"
  end

  # コマンドライン。終了コードを返す。
  def self.main(argv, env: ENV, out: $stdout, err: $stderr, http: nil)
    opts = { dir: DEFAULT_DIR, base_url: env["MESSAGE_API_BASE_URL"], timeout: DEFAULT_TIMEOUT }
    parser = OptionParser.new do |o|
      o.banner = "使い方: ruby verification/run_scenarios.rb [オプション]"
      o.on("--base-url URL") { |v| opts[:base_url] = v }
      o.on("--dir DIR") { |v| opts[:dir] = v }
      o.on("--only PATTERN") { |v| opts[:only] = v }
      o.on("--skip-mock") { opts[:skip_mock] = true }
      o.on("--skip-nondeterministic") { opts[:skip_nondeterministic] = true }
      o.on("--skip-gateway") { opts[:skip_gateway] = true }
      o.on("--list") { opts[:list] = true }
      o.on("--timeout SECONDS", Float) { |v| opts[:timeout] = v }
      o.on("--verbose") { opts[:verbose] = true }
    end
    parser.parse!(argv.dup)

    scenarios = Loader.load_dir(opts[:dir])
    names = scenarios.map(&:name)
    dup = names.select { |n| names.count(n) > 1 }.uniq
    raise ConfigError, "シナリオ名が重複しています: #{dup.join(', ')}" unless dup.empty?

    scenarios = scenarios.select { |s| s.name.include?(opts[:only]) || s.file.include?(opts[:only]) } if opts[:only]
    scenarios = scenarios.reject { |s| s.name.include?("mock") } if opts[:skip_mock]
    if opts[:skip_nondeterministic]
      excluded = scenarios.select { |s| s.real_model == "skip" }
      scenarios -= excluded
      unless excluded.empty?
        err.puts "除外: --skip-nondeterministic により #{excluded.size} 件（#{excluded.map(&:name).join(', ')}）。" \
                 "実際の生成モデルでは文面が固定でないため成立しない。"
      end
    end
    raise ConfigError, "実行するシナリオがありません" if scenarios.empty?

    if opts[:list]
      scenarios.each { |s| out.puts "#{s.file}\t#{s.name}\t#{s.operation}\t#{s.category}" }
      return 0
    end
    if opts[:base_url].nil? || opts[:base_url].empty?
      raise ConfigError, "接続先がありません（環境変数 MESSAGE_API_BASE_URL か --base-url）"
    end

    validate_base_url!(opts[:base_url])

    missing = TOKEN_VARS.reject { |v| env[v] && !env[v].empty? }
    err.puts "注意: 環境変数 #{missing.join(', ')} がないため、使うステップは未実行になります。" unless missing.empty?

    unless http
      http = NetHttp.new(timeout: opts[:timeout])
      preflight!(http, opts[:base_url])
    end
    Runner.new(scenarios, base_url: opts[:base_url], env: env, verbose: opts[:verbose], out: out, http: http,
                  skip_gateway: opts[:skip_gateway] || false).run ? 0 : 1
  rescue ConfigError, OptionParser::ParseError => e
    err.puts "エラー: #{e.message}"
    2
  end
end

exit(ScenarioRunner.main(ARGV)) if $PROGRAM_NAME == __FILE__
