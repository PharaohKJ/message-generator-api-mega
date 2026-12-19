# frozen_string_literal: true

# Message_API の Sample_Client（要件 26.2〜26.4）。
#
# Rails_Job の実装の手本として、そのまま読めるように書いている。
# Ruby の標準ライブラリだけを使い、gem には依存しない。
# Rails 側に貼り付けるときは、このファイルをコピーして `MessageApiClient` を使えばよい。
#
# 押さえている点:
#   - 認証は `Authorization: Bearer <token>` ヘッダ（要件 26.2）。
#   - 依頼ごとに Idempotency_Key を採番し、再試行では同じキーを使い回す（要件 26.3）。
#   - Correlation_ID は呼び出し側が渡せる。省略時は `sample-<uuid>` を使う。
#     Rails では ActiveJob の job_id を渡すとよい。
#   - retryable=true のエラー（429、503、504 など）は、Retry-After があればその秒数、
#     なければ指数バックオフで待ち、同じ Idempotency_Key で再試行する（要件 26.4）。
#   - retryable=false のエラー（400 系、409、422 など）は再試行しない。
#   - 採用・不採用は Rails_App 側の管理であり、Message_API には送らない。

require "net/http"
require "json"
require "securerandom"
require "uri"
require "time"
require "erb"
require "openssl"

class MessageApiClient
  # 既定の設定値
  DEFAULT_OPEN_TIMEOUT = 10 # 接続確立の待ち時間（秒）
  DEFAULT_READ_TIMEOUT = 60 # 応答の待ち時間（秒）。Sync_Timeout より長くしておく
  DEFAULT_MAX_ATTEMPTS = 4 # 最初の 1 回を含む最大試行回数
  DEFAULT_BASE_DELAY = 1.0 # 指数バックオフの初期の待ち時間（秒）
  DEFAULT_MAX_DELAY = 30.0 # 指数バックオフの待ち時間の上限（秒）

  # Retry-After などがなく、エラー本文に retryable もないときの再試行対象の HTTP ステータス
  RETRYABLE_STATUSES = [429, 503, 504].freeze

  # HTTP 層の失敗として扱い、同じ Idempotency_Key で再送する例外
  NETWORK_ERRORS = [
    SocketError, EOFError, IOError, Timeout::Error, SystemCallError,
    Net::OpenTimeout, Net::ReadTimeout, OpenSSL::SSL::SSLError
  ].freeze

  # 接続エラーやタイムアウトで、最大試行回数まで再送しても応答が得られなかったとき
  class ConnectionError < StandardError
    attr_reader :attempts, :idempotency_key, :correlation_id

    def initialize(message, attempts:, idempotency_key: nil, correlation_id: nil)
      super(message)
      @attempts = attempts
      @idempotency_key = idempotency_key
      @correlation_id = correlation_id
    end
  end

  # 応答を整形したもの。
  #   status          : HTTP ステータス
  #   body            : JSON を Hash にしたもの（JSON でなければ nil）
  #   headers         : 小文字のヘッダ名の Hash
  #   retry_after     : Retry-After を秒数にしたもの（なければ nil）
  #   attempts        : 実際に送った回数
  #   idempotency_key : 使った Idempotency_Key（GET など付けない操作は nil）
  #   correlation_id  : 使った Correlation_ID（同上）
  Response = Struct.new(
    :status, :body, :headers, :retry_after, :attempts, :idempotency_key, :correlation_id,
    keyword_init: true
  ) do
    def success?
      status >= 200 && status < 300
    end

    # 202 と、Result_Envelope の status が queued / processing のもの
    def pending?
      status == 202 || (success? && body.is_a?(Hash) && %w[queued processing].include?(body["status"]))
    end

    def error?
      status >= 400
    end

    # エラー本文の retryable。なければ HTTP ステータスで判断する
    def retryable?
      return false unless error?

      flag = body.is_a?(Hash) ? body["retryable"] : nil
      flag.nil? ? RETRYABLE_STATUSES.include?(status) : flag == true
    end

    def error_code
      body["error_code"] if error? && body.is_a?(Hash)
    end

    def message
      body["message"] if error? && body.is_a?(Hash)
    end

    # Generation_Job を作った後のエラーや 202 の応答に含まれる Job_ID
    def job_id
      body["job_id"] if body.is_a?(Hash)
    end

    # 入力の検証エラーの一覧（field、reason など）
    def errors
      (body["errors"] if error? && body.is_a?(Hash)) || []
    end

    # GET /v1/candidates の応答の items（検索結果の配列）
    def items
      (body["items"] if body.is_a?(Hash)) || []
    end

    # Result_Envelope の候補（Candidate の配列）
    def candidates
      (body["candidates"] if body.is_a?(Hash)) || []
    end
  end

  attr_reader :base_url

  # base_url / token は環境変数 MESSAGE_API_BASE_URL / MESSAGE_API_TOKEN が既定値。
  # http_adapter は HTTP 層を差し替える口（テスト用）。
  #   call(method, uri, headers, body, open_timeout:, read_timeout:) -> [status, headers, body_string]
  # sleeper は待つ処理の差し替え口。テストでは実時間を使わないよう、渡された秒数を記録するだけにできる。
  def initialize(base_url: ENV["MESSAGE_API_BASE_URL"], token: ENV["MESSAGE_API_TOKEN"],
                 open_timeout: DEFAULT_OPEN_TIMEOUT, read_timeout: DEFAULT_READ_TIMEOUT,
                 max_attempts: DEFAULT_MAX_ATTEMPTS, base_delay: DEFAULT_BASE_DELAY,
                 max_delay: DEFAULT_MAX_DELAY, http_adapter: nil, sleeper: nil)
    raise ArgumentError, "base_url が必要です（MESSAGE_API_BASE_URL）" if base_url.nil? || base_url.empty?

    @base_url = base_url.chomp("/")
    @token = token
    @open_timeout = open_timeout
    @read_timeout = read_timeout
    @max_attempts = max_attempts
    @base_delay = base_delay
    @max_delay = max_delay
    @http_adapter = http_adapter || method(:net_http_call)
    @sleeper = sleeper || ->(seconds) { sleep(seconds) }
  end

  # ---- 一覧・稼働確認 ----

  # GET /health（認証は不要）
  def health
    request(:get, "/health", auth: false)
  end

  # GET /v1/platforms
  def platforms
    request(:get, "/v1/platforms")
  end

  # GET /v1/style-presets
  def style_presets
    request(:get, "/v1/style-presets")
  end

  # ---- 生成・校正・再生成 ----

  # Generation_Mode=generate。event_info は Hash（event_name は必須）。
  # options には style_preset_id、style_parameters、candidate_count、reference_messages などを渡せる。
  # wait: true なら 202（処理中）のとき get_job で結果を待つ。
  def generate(owner_id:, platform:, event_info:, idempotency_key: nil, correlation_id: nil,
               wait: false, **options)
    create_job("generate", { event_info: event_info }.merge(options),
               owner_id: owner_id, platform: platform, idempotency_key: idempotency_key,
               correlation_id: correlation_id, wait: wait)
  end

  # Generation_Mode=from_bullets。bullet_points は文字列の配列。
  def from_bullets(owner_id:, platform:, bullet_points:, idempotency_key: nil, correlation_id: nil,
                   wait: false, **options)
    create_job("from_bullets", { bullet_points: bullet_points }.merge(options),
               owner_id: owner_id, platform: platform, idempotency_key: idempotency_key,
               correlation_id: correlation_id, wait: wait)
  end

  # Generation_Mode=proofread。proofread_level は省略できる。
  def proofread(owner_id:, platform:, draft_message:, proofread_level: nil, idempotency_key: nil,
                correlation_id: nil, wait: false, **options)
    extra = { draft_message: draft_message }
    extra[:proofread_level] = proofread_level if proofread_level
    create_job("proofread", extra.merge(options),
               owner_id: owner_id, platform: platform, idempotency_key: idempotency_key,
               correlation_id: correlation_id, wait: wait)
  end

  # POST /v1/generation-jobs/{job_id}/regenerations
  # 追加指示（additional_instruction）で、元の Generation_Job を親に新しい Job を作る。
  def regenerate(job_id, owner_id:, additional_instruction:, idempotency_key: nil,
                 correlation_id: nil, wait: false, **options)
    idempotency_key ||= SecureRandom.uuid
    correlation_id ||= default_correlation_id
    body = {
      owner_id: owner_id, idempotency_key: idempotency_key, correlation_id: correlation_id,
      additional_instruction: additional_instruction
    }.merge(options)
    response = request(:post, "/v1/generation-jobs/#{escape(job_id)}/regenerations", body: body)
    wait ? wait_if_pending(response) : response
  end

  # GET /v1/generation-jobs/{job_id}
  def get_job(job_id)
    request(:get, "/v1/generation-jobs/#{escape(job_id)}")
  end

  # 202 の応答の Job_ID で get_job を繰り返し、結果が出るまで待つ。
  # 待つのは最大 max_polls 回。上限を超えたら、最後の（処理中の）応答を返す。
  def wait_for_job(job_id, max_polls: 30, interval: 2.0)
    response = nil
    max_polls.times do
      response = get_job(job_id)
      return response unless response.pending?

      @sleeper.call(interval)
    end
    response
  end

  # ---- Message_History ----

  # GET /v1/candidates。cursor に前のページの next_cursor を渡すと続きを取れる。
  def list_candidates(owner_id:, platform: nil, event_ref: nil, created_from: nil, created_to: nil,
                      keyword: nil, limit: nil, cursor: nil)
    query = {
      owner_id: owner_id, platform: platform, event_ref: event_ref, created_from: created_from,
      created_to: created_to, keyword: keyword, limit: limit, cursor: cursor
    }.compact
    request(:get, "/v1/candidates", query: query)
  end

  # next_cursor をたどって、すべてのページを順に yield する（上限 max_pages ページ）。
  # エラー応答が返ったらそこで止めて、その応答を返す。
  def each_candidate_page(max_pages: 50, **filters)
    cursor = filters.delete(:cursor)
    max_pages.times do
      response = list_candidates(cursor: cursor, **filters)
      return response if response.error?

      yield response
      cursor = response.body["next_cursor"]
      return response if cursor.nil?
    end
    nil
  end

  # GET /v1/candidates/{candidate_id}
  def get_candidate(candidate_id)
    request(:get, "/v1/candidates/#{escape(candidate_id)}")
  end

  # DELETE /v1/owners/{owner_id}（退会時の Owner_ID 単位のデータ削除）
  def delete_owner(owner_id)
    request(:delete, "/v1/owners/#{escape(owner_id)}")
  end

  private

  # 生成・校正の依頼を組み立てて送る。Idempotency_Key はここで 1 回だけ採番し、
  # request の再試行ループの中では変えない（同じ依頼の再送だと Message_API に伝えるため）。
  def create_job(mode, extra, owner_id:, platform:, idempotency_key:, correlation_id:, wait:)
    body = {
      generation_mode: mode, owner_id: owner_id, platform: platform,
      idempotency_key: idempotency_key || SecureRandom.uuid,
      correlation_id: correlation_id || default_correlation_id
    }.merge(extra)
    response = request(:post, "/v1/generation-jobs", body: body)
    wait ? wait_if_pending(response) : response
  end

  def wait_if_pending(response)
    return response unless response.pending? && response.job_id

    wait_for_job(response.job_id)
  end

  def default_correlation_id
    "sample-#{SecureRandom.uuid}"
  end

  def escape(value)
    ERB::Util.url_encode(value.to_s)
  end

  # 1 回の呼び出し（再試行を含む）。body は同じものを毎回送るので、Idempotency_Key も変わらない。
  def request(verb, path, body: nil, query: nil, auth: true)
    raise ArgumentError, "token が必要です（MESSAGE_API_TOKEN）" if auth && (@token.nil? || @token.empty?)

    uri = URI.parse("#{@base_url}#{path}")
    uri.query = URI.encode_www_form(query) if query && !query.empty?
    headers = { "Accept" => "application/json" }
    headers["Authorization"] = "Bearer #{@token}" if auth
    payload = nil
    if body
      headers["Content-Type"] = "application/json"
      payload = JSON.generate(body)
    end

    attempts = 0
    loop do
      attempts += 1
      last_attempt = attempts >= @max_attempts
      begin
        status, resp_headers, resp_body = @http_adapter.call(
          verb, uri, headers, payload, open_timeout: @open_timeout, read_timeout: @read_timeout
        )
      rescue *NETWORK_ERRORS => e
        # HTTP 層の失敗は、同じ Idempotency_Key で再送してよいものとして扱う
        if last_attempt
          raise ConnectionError.new("#{e.class}: #{e.message}", attempts: attempts,
                                    idempotency_key: body && body[:idempotency_key],
                                    correlation_id: body && body[:correlation_id])
        end
        @sleeper.call(backoff(attempts))
        next
      end

      response = build_response(status, resp_headers, resp_body, attempts, body)
      return response unless response.retryable? && !last_attempt

      # Retry-After があればその秒数、なければ指数バックオフで待つ
      @sleeper.call(response.retry_after || backoff(attempts))
    end
  end

  # 試行回数 n 回目の失敗のあとの待ち時間: base * 2^(n-1)、上限つき
  def backoff(attempts)
    [@base_delay * (2**(attempts - 1)), @max_delay].min
  end

  def build_response(status, resp_headers, resp_body, attempts, body)
    headers = (resp_headers || {}).to_h { |k, v| [k.to_s.downcase, v.is_a?(Array) ? v.first : v] }
    Response.new(
      status: status.to_i, body: parse_json(resp_body), headers: headers,
      retry_after: parse_retry_after(headers["retry-after"]), attempts: attempts,
      idempotency_key: body && body[:idempotency_key], correlation_id: body && body[:correlation_id]
    )
  end

  def parse_json(text)
    return nil if text.nil? || text.empty?

    JSON.parse(text)
  rescue JSON::ParserError
    nil
  end

  # Retry-After は秒数または HTTP 日付。秒数にそろえる
  def parse_retry_after(value)
    return nil if value.nil? || value.to_s.strip.empty?
    return value.to_s.to_f if value.to_s.match?(/\A\s*\d+(\.\d+)?\s*\z/)

    [Time.httpdate(value.to_s) - Time.now, 0].max
  rescue ArgumentError
    nil
  end

  # 既定の HTTP 層（Net::HTTP）。[ステータス, ヘッダの Hash, 本文の文字列] を返す
  def net_http_call(verb, uri, headers, payload, open_timeout:, read_timeout:)
    klass = { get: Net::HTTP::Get, post: Net::HTTP::Post, delete: Net::HTTP::Delete }.fetch(verb)
    req = klass.new(uri.request_uri, headers)
    req.body = payload if payload
    http = Net::HTTP.new(uri.host, uri.port)
    http.use_ssl = uri.scheme == "https"
    http.open_timeout = open_timeout
    http.read_timeout = read_timeout
    res = http.request(req)
    [res.code.to_i, res.to_hash, res.body]
  end
end
