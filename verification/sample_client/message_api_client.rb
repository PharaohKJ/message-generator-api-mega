# frozen_string_literal: true

# Message_API の Sample_Client（要件 26.2〜26.4）。
#
# Rails_Job の実装の手本として、そのまま読めるように書いている。
# Ruby の標準ライブラリだけを使い、gem には依存しない。
# Rails 側に貼り付けるときは、このファイルをコピーして `MessageApiClient` を使えばよい。
#
# 押さえている点:
#   - 認証は `Authorization: Bearer <token>` ヘッダ（要件 26.2）。
#   - `owner_id` はクライアントの設定で 1 回だけ渡し、すべての呼び出しにクエリで付ける
#     （`DELETE /v1/owners/{owner_id}` はパスに入れる）。
#   - 生成・再生成では、依頼ごとに `Idempotency-Key` ヘッダを採番し、再試行では同じキーを使い回す
#     （要件 26.3）。Project・Event・Document の作成は Idempotency-Key を使えないので、
#     応答が得られなかった場合（接続エラー）は再送せずに ConnectionError を上げる（二重に作らないため）。
#     Owner の削除も、受付の時点が再送のたびに変わり、後から作った Project まで消えうるので、
#     接続エラーでは再送しない。
#   - Correlation_ID は呼び出し側が渡せる。省略時は `sample-<uuid>` を使う。
#     Rails では ActiveJob の job_id を渡すとよい。
#   - retryable=true のエラー（429、503、504 など）は、Retry-After があればその秒数、
#     なければ指数バックオフで待ち、同じ Idempotency-Key で再試行する（要件 26.4）。
#   - retryable=false のエラー（400 系、409、422 など）は再試行しない。
#   - Info の key と Tag は URL エンコードして送る（日本語も使える）。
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

  # HTTP 層の失敗として扱い、同じ Idempotency-Key で再送する例外
  NETWORK_ERRORS = [
    SocketError, EOFError, IOError, Timeout::Error, SystemCallError,
    Net::OpenTimeout, Net::ReadTimeout, OpenSSL::SSL::SSLError
  ].freeze

  # 接続エラーやタイムアウトで、応答が得られなかったとき（再送できる操作は最大試行回数まで再送した後）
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
  #   idempotency_key : 使った Idempotency-Key（付けない操作は nil）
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

    # 一覧の応答の items（Project、Event、Info、Document、Candidate の配列）
    def items
      (body["items"] if body.is_a?(Hash)) || []
    end

    # 一覧の応答の next_cursor（次のページがないときは nil）
    def next_cursor
      body["next_cursor"] if body.is_a?(Hash)
    end

    # Result_Envelope の候補（Candidate の配列）
    def candidates
      (body["candidates"] if body.is_a?(Hash)) || []
    end
  end

  attr_reader :base_url, :owner_id

  # base_url / token は環境変数 MESSAGE_API_BASE_URL / MESSAGE_API_TOKEN が既定値。
  # owner_id は、このクライアントが扱う Owner（Rails_App の利用者）の ID。省略すると
  # 環境変数 MESSAGE_API_OWNER_ID を読む。
  # http_adapter は HTTP 層を差し替える口（テスト用）。
  #   call(method, uri, headers, body, open_timeout:, read_timeout:) -> [status, headers, body_string]
  # sleeper は待つ処理の差し替え口。テストでは実時間を使わないよう、渡された秒数を記録するだけにできる。
  def initialize(base_url: ENV["MESSAGE_API_BASE_URL"], token: ENV["MESSAGE_API_TOKEN"],
                 owner_id: ENV["MESSAGE_API_OWNER_ID"],
                 open_timeout: DEFAULT_OPEN_TIMEOUT, read_timeout: DEFAULT_READ_TIMEOUT,
                 max_attempts: DEFAULT_MAX_ATTEMPTS, base_delay: DEFAULT_BASE_DELAY,
                 max_delay: DEFAULT_MAX_DELAY, http_adapter: nil, sleeper: nil)
    raise ArgumentError, "base_url が必要です（MESSAGE_API_BASE_URL）" if base_url.nil? || base_url.empty?

    @base_url = base_url.chomp("/")
    @token = token
    @owner_id = owner_id
    @open_timeout = open_timeout
    @read_timeout = read_timeout
    @max_attempts = max_attempts
    @base_delay = base_delay
    @max_delay = max_delay
    @http_adapter = http_adapter || method(:net_http_call)
    @sleeper = sleeper || ->(seconds) { sleep(seconds) }
  end

  # ---- 稼働確認・一覧 ----

  # GET /health（認証は不要）
  def health
    request(:get, "/health", auth: false, owner: false)
  end

  # GET /v1/platforms
  def platforms
    request(:get, "/v1/platforms", owner: false)
  end

  # GET /v1/style-presets
  def style_presets
    request(:get, "/v1/style-presets", owner: false)
  end

  # ---- Project ----

  # POST /v1/projects。tags は文字列の配列、info は { "key" => "value" } の Hash（最初の Info）。
  def create_project(name:, tags: nil, info: nil)
    request(:post, "/v1/projects", body: { name: name, tags: tags, info: info }.compact, idempotent: false)
  end

  # GET /v1/projects。tags を渡すと、すべての Tag を持つ Project だけに絞る（AND）。
  def list_projects(tags: nil, limit: nil, cursor: nil)
    request(:get, "/v1/projects", query: list_query(tags, limit, cursor))
  end

  # GET /v1/projects/{project_id}
  def get_project(project_id)
    request(:get, "/v1/projects/#{escape(project_id)}")
  end

  # PATCH /v1/projects/{project_id}。渡した項目（name、tags）だけを変える。
  def update_project(project_id, **changes)
    request(:patch, "/v1/projects/#{escape(project_id)}", body: changes)
  end

  # DELETE /v1/projects/{project_id}
  def delete_project(project_id)
    request(:delete, "/v1/projects/#{escape(project_id)}")
  end

  # ---- Event ----

  # POST /v1/projects/{project_id}/events。starts_at、ends_at はタイムゾーンつきの ISO 8601 の文字列。
  def create_event(project_id, name:, starts_at: nil, ends_at: nil, tags: nil, info: nil)
    body = { name: name, starts_at: starts_at, ends_at: ends_at, tags: tags, info: info }.compact
    request(:post, "/v1/projects/#{escape(project_id)}/events", body: body, idempotent: false)
  end

  # GET /v1/projects/{project_id}/events
  def list_events(project_id, tags: nil, limit: nil, cursor: nil)
    request(:get, "/v1/projects/#{escape(project_id)}/events", query: list_query(tags, limit, cursor))
  end

  # GET /v1/events。Project をまたいで、すべての Tag を持つ Event を探す（tags は 1 個以上必須）。
  def search_events(tags:, limit: nil, cursor: nil)
    request(:get, "/v1/events", query: list_query(tags, limit, cursor))
  end

  # GET /v1/projects/{project_id}/events/{event_id}
  def get_event(project_id, event_id)
    request(:get, event_path(project_id, event_id))
  end

  # PATCH /v1/projects/{project_id}/events/{event_id}。starts_at と ends_at には nil を渡して消せる。
  def update_event(project_id, event_id, **changes)
    request(:patch, event_path(project_id, event_id), body: changes)
  end

  # DELETE /v1/projects/{project_id}/events/{event_id}
  def delete_event(project_id, event_id)
    request(:delete, event_path(project_id, event_id))
  end

  # ---- Info（event_id を渡すと Event の Info、省略すると Project の Info） ----

  # GET .../info
  def list_info(project_id, event_id: nil)
    request(:get, "#{target_path(project_id, event_id)}/info")
  end

  # GET .../info/{key}
  def get_info(project_id, key, event_id: nil)
    request(:get, "#{target_path(project_id, event_id)}/info/#{escape(key)}")
  end

  # PUT .../info/{key}。同じ key があれば上書きする（新規は 201、上書きは 200）。
  def put_info(project_id, key, value, event_id: nil)
    request(:put, "#{target_path(project_id, event_id)}/info/#{escape(key)}", body: { value: value })
  end

  # DELETE .../info/{key}
  def delete_info(project_id, key, event_id: nil)
    request(:delete, "#{target_path(project_id, event_id)}/info/#{escape(key)}")
  end

  # ---- Document（event_id を渡すと Event の Document、省略すると Project の Document） ----

  # POST .../documents
  def create_document(project_id, title:, body:, event_id: nil)
    request(:post, "#{target_path(project_id, event_id)}/documents",
            body: { title: title, body: body }, idempotent: false)
  end

  # GET .../documents（各件は本文の代わりに body_length を持つ）
  def list_documents(project_id, event_id: nil)
    request(:get, "#{target_path(project_id, event_id)}/documents")
  end

  # GET .../documents/{document_id}
  def get_document(project_id, document_id, event_id: nil)
    request(:get, "#{target_path(project_id, event_id)}/documents/#{escape(document_id)}")
  end

  # PATCH .../documents/{document_id}。渡した項目（title、body）だけを変える。
  def update_document(project_id, document_id, event_id: nil, **changes)
    request(:patch, "#{target_path(project_id, event_id)}/documents/#{escape(document_id)}", body: changes)
  end

  # DELETE .../documents/{document_id}
  def delete_document(project_id, document_id, event_id: nil)
    request(:delete, "#{target_path(project_id, event_id)}/documents/#{escape(document_id)}")
  end

  # ---- 生成・校正・再生成 ----

  # generate（instruction だけ）。event_id を渡すと、その Event の情報も背景資料に使う。
  # options には platform、candidate_count、max_length、style_preset_id、style_parameters、
  # reference_messages などを渡せる。
  # wait: true なら 202（処理中）のとき get_job で結果を待つ。
  def generate(project_id, instruction:, event_id: nil, idempotency_key: nil, correlation_id: nil,
               wait: false, **options)
    create_job(project_id, { instruction: instruction, event_id: event_id }.merge(options),
               idempotency_key: idempotency_key, correlation_id: correlation_id, wait: wait)
  end

  # from_bullets（instruction と bullet_points）。bullet_points は文字列の配列。
  def from_bullets(project_id, instruction:, bullet_points:, event_id: nil, idempotency_key: nil,
                   correlation_id: nil, wait: false, **options)
    create_job(project_id,
               { instruction: instruction, bullet_points: bullet_points, event_id: event_id }.merge(options),
               idempotency_key: idempotency_key, correlation_id: correlation_id, wait: wait)
  end

  # proofread（draft_message）。instruction は校正の方針（任意）、proofread_level は省略できる。
  def proofread(project_id, draft_message:, instruction: nil, proofread_level: nil, event_id: nil,
                idempotency_key: nil, correlation_id: nil, wait: false, **options)
    extra = { draft_message: draft_message, instruction: instruction, proofread_level: proofread_level,
              event_id: event_id }
    create_job(project_id, extra.merge(options),
               idempotency_key: idempotency_key, correlation_id: correlation_id, wait: wait)
  end

  # POST /v1/projects/{project_id}/generation-jobs/{job_id}/regenerations
  # instruction は追加の指示（任意）。元の Generation_Job を親に新しい Job を作る。
  def regenerate(project_id, job_id, instruction: nil, idempotency_key: nil, correlation_id: nil,
                 wait: false, **options)
    body = { instruction: instruction, correlation_id: correlation_id || default_correlation_id }
           .merge(options).compact
    key = idempotency_key || SecureRandom.uuid
    response = request(:post, "#{job_path(project_id, job_id)}/regenerations", body: body, idempotency_key: key)
    wait ? wait_if_pending(project_id, response) : response
  end

  # GET /v1/projects/{project_id}/generation-jobs/{job_id}
  def get_job(project_id, job_id)
    request(:get, job_path(project_id, job_id))
  end

  # 202 の応答の Job_ID で get_job を繰り返し、結果が出るまで待つ。
  # 待つのは最大 max_polls 回。上限を超えたら、最後の（処理中の）応答を返す。
  def wait_for_job(project_id, job_id, max_polls: 30, interval: 2.0)
    response = nil
    max_polls.times do
      response = get_job(project_id, job_id)
      return response unless response.pending?

      @sleeper.call(interval)
    end
    response
  end

  # ---- 生成履歴（Candidate） ----

  # GET /v1/projects/{project_id}/candidates。cursor に前のページの next_cursor を渡すと続きを取れる。
  def list_candidates(project_id, event_id: nil, platform: nil, created_from: nil, created_to: nil,
                      q: nil, limit: nil, cursor: nil)
    query = {
      event_id: event_id, platform: platform, created_from: created_from, created_to: created_to,
      q: q, limit: limit, cursor: cursor
    }.compact
    request(:get, "/v1/projects/#{escape(project_id)}/candidates", query: query)
  end

  # next_cursor をたどって、すべてのページを順に yield する（上限 max_pages ページ）。
  # エラー応答が返ったらそこで止めて、その応答を返す。
  def each_candidate_page(project_id, max_pages: 50, **filters)
    cursor = filters.delete(:cursor)
    max_pages.times do
      response = list_candidates(project_id, cursor: cursor, **filters)
      return response if response.error?

      yield response
      cursor = response.next_cursor
      return response if cursor.nil?
    end
    nil
  end

  # GET /v1/projects/{project_id}/candidates/{candidate_id}
  def get_candidate(project_id, candidate_id)
    request(:get, "/v1/projects/#{escape(project_id)}/candidates/#{escape(candidate_id)}")
  end

  # ---- Owner ----

  # DELETE /v1/owners/{owner_id}（退会時の Owner 単位のデータ削除）。このクライアントの owner_id を削除する。
  # 削除の対象は、受付の時点までに作られた Project。再送するたびに受付の時点が新しくなるので、
  # 最初の 202 が通信断で届かなかったときに自動で再送すると、その間に作られた Project まで消える。
  # そのため、通信の失敗は再送せずに ConnectionError（結果不明）を上げる。呼び出し側は、退会の
  # 手続きを確かめてから、必要なら改めて呼ぶ。503 などの retryable なエラー応答は、受付を終えて
  # いないことが分かっているので、これまでどおり再試行する。
  def delete_owner
    request(:delete, "/v1/owners/#{escape(require_owner_id)}", owner: false, resend_on_connection_error: false)
  end

  private

  def event_path(project_id, event_id)
    "/v1/projects/#{escape(project_id)}/events/#{escape(event_id)}"
  end

  def target_path(project_id, event_id)
    base = "/v1/projects/#{escape(project_id)}"
    event_id.nil? ? base : "#{base}/events/#{escape(event_id)}"
  end

  def job_path(project_id, job_id)
    "/v1/projects/#{escape(project_id)}/generation-jobs/#{escape(job_id)}"
  end

  def list_query(tags, limit, cursor)
    pairs = Array(tags).map { |tag| [:tag, tag] }
    pairs << [:limit, limit] unless limit.nil?
    pairs << [:cursor, cursor] unless cursor.nil?
    pairs
  end

  # 生成・校正の依頼を組み立てて送る。Idempotency-Key はここで 1 回だけ採番し、
  # request の再試行ループの中では変えない（同じ依頼の再送だと Message_API に伝えるため）。
  def create_job(project_id, extra, idempotency_key:, correlation_id:, wait:)
    body = { correlation_id: correlation_id || default_correlation_id }.merge(extra).compact
    key = idempotency_key || SecureRandom.uuid
    path = "/v1/projects/#{escape(project_id)}/generation-jobs"
    response = request(:post, path, body: body, idempotency_key: key)
    wait ? wait_if_pending(project_id, response) : response
  end

  def wait_if_pending(project_id, response)
    return response unless response.pending? && response.job_id

    wait_for_job(project_id, response.job_id)
  end

  def default_correlation_id
    "sample-#{SecureRandom.uuid}"
  end

  def escape(value)
    ERB::Util.url_encode(value.to_s)
  end

  def require_owner_id
    raise ArgumentError, "owner_id が必要です（MessageApiClient.new の owner_id: か MESSAGE_API_OWNER_ID）" if @owner_id.nil? || @owner_id.empty?

    @owner_id
  end

  # 1 回の呼び出し（再試行を含む）。body と Idempotency-Key は毎回同じものを送る。
  # Idempotency-Key のない POST（Project・Event・Document の作成）は、応答が得られなかったときに
  # 再送しない。idempotent: false にすると、429 以外の retryable なエラーも再試行しない。
  # resend_on_connection_error: false にすると、応答が得られなかったときに再送しない（Owner の削除）。
  def request(verb, path, body: nil, query: nil, auth: true, owner: true, idempotency_key: nil, idempotent: true,
              resend_on_connection_error: true)
    raise ArgumentError, "token が必要です（MESSAGE_API_TOKEN）" if auth && (@token.nil? || @token.empty?)

    uri = URI.parse("#{@base_url}#{path}")
    pairs = owner ? [[:owner_id, require_owner_id]] : []
    pairs += query.is_a?(Hash) ? query.to_a : Array(query)
    uri.query = URI.encode_www_form(pairs) unless pairs.empty?
    headers = { "Accept" => "application/json" }
    headers["Authorization"] = "Bearer #{@token}" if auth
    headers["Idempotency-Key"] = idempotency_key if idempotency_key
    payload = nil
    unless body.nil?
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
        # HTTP 層の失敗は、同じ Idempotency-Key で再送してよいものとして扱う（取得、更新、削除も同じ結果になる）。
        # 再送できない操作（キーなしの作成、Owner の削除）と、試行を使い果たしたときは、例外にする。
        if last_attempt || !resend_on_connection_error || !(idempotency_key || safe_to_repeat?(verb))
          raise ConnectionError.new("#{e.class}: #{e.message}", attempts: attempts,
                                    idempotency_key: idempotency_key,
                                    correlation_id: body.is_a?(Hash) ? body[:correlation_id] : nil)
        end
        @sleeper.call(backoff(attempts))
        next
      end
      response = build_response(status, resp_headers, resp_body, attempts, idempotency_key, body)
      return response unless response.retryable? && !last_attempt && (idempotent || response.status == 429)

      # Retry-After があればその秒数、なければ指数バックオフで待つ
      @sleeper.call(response.retry_after || backoff(attempts))
    end
  end

  # キーがなくても、同じ結果になる操作（取得、更新、削除、PUT）
  def safe_to_repeat?(verb)
    %i[get put patch delete].include?(verb)
  end

  # 試行回数 n 回目の失敗のあとの待ち時間: base * 2^(n-1)、上限つき
  def backoff(attempts)
    [@base_delay * (2**(attempts - 1)), @max_delay].min
  end

  def build_response(status, resp_headers, resp_body, attempts, idempotency_key, body)
    headers = (resp_headers || {}).to_h { |k, v| [k.to_s.downcase, v.is_a?(Array) ? v.first : v] }
    Response.new(
      status: status.to_i, body: parse_json(resp_body), headers: headers,
      retry_after: parse_retry_after(headers["retry-after"]), attempts: attempts,
      idempotency_key: idempotency_key, correlation_id: body.is_a?(Hash) ? body[:correlation_id] : nil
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
    klass = {
      get: Net::HTTP::Get, post: Net::HTTP::Post, put: Net::HTTP::Put,
      patch: Net::HTTP::Patch, delete: Net::HTTP::Delete
    }.fetch(verb)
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
