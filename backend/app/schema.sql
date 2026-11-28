-- 花有数 · 数据库结构（阶段 1）
-- 金额字段一律 INTEGER，单位：分。
-- 日期字段一律 TEXT，格式 YYYY-MM-DD（字典序即时间序，便于直接比较）。

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS plans (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              INTEGER REFERENCES users(id) ON DELETE CASCADE,
    mode                 TEXT    NOT NULL CHECK (mode IN ('total', 'remaining')),
    start_date           TEXT    NOT NULL,
    end_date             TEXT    NOT NULL,
    baseline_date        TEXT    NOT NULL,
    include_baseline_day INTEGER NOT NULL CHECK (include_baseline_day IN (0, 1)),
    opening_cents        INTEGER NOT NULL CHECK (opening_cents >= 0),
    savings_goal_cents   INTEGER NOT NULL DEFAULT 0 CHECK (savings_goal_cents >= 0),
    buffer_cents         INTEGER NOT NULL DEFAULT 0 CHECK (buffer_cents >= 0),
    focus_categories     TEXT    NOT NULL DEFAULT '[]',
    -- 余额口径专用：保存这份余额时的时刻（微秒精度，用于展示与排查）。
    snapshot_at          TEXT,
    -- 余额口径专用：保存那一刻账本里最大的交易 id（快照水位）。
    -- id > 它的记录才算"保存余额之后录入的新支出"；秒级时间分不清同秒先后，序号不会错序。
    snapshot_tx_id       INTEGER,
    is_demo              INTEGER NOT NULL DEFAULT 0,
    created_at           TEXT    NOT NULL,
    updated_at           TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS necessary_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id    INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    name       TEXT    NOT NULL,
    category   TEXT    NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    sort_order INTEGER NOT NULL DEFAULT 0,
    UNIQUE (plan_id, category)   -- 一个类别只能对应一条必要支出，保证统计口径唯一
);

CREATE TABLE IF NOT EXISTS category_budgets (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id    INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    category   TEXT    NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    UNIQUE (plan_id, category)
);

CREATE TABLE IF NOT EXISTS transactions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER REFERENCES users(id) ON DELETE CASCADE,
    trade_date        TEXT    NOT NULL,
    -- 交易发生时间（可空）。和 created_at（录入时间）是两件事：
    -- 余额归属只看录入顺序/"是否已包含"，不看交易时间。
    trade_time        TEXT,
    amount_cents      INTEGER NOT NULL CHECK (amount_cents > 0),
    direction         TEXT    NOT NULL CHECK (direction IN ('expense', 'income', 'refund', 'transfer')),
    status            TEXT    NOT NULL DEFAULT 'success'
                              CHECK (status IN ('success', 'pending', 'failed', 'closed')),
    merchant          TEXT    NOT NULL DEFAULT '',
    -- 商品 / 交易摘要（微信「商品」、支付宝「商品说明」）。和 note（备注）是两列，不能合并
    product           TEXT    NOT NULL DEFAULT '',
    -- 交易性质：消费 / 转账 / 红包 / 退款 / 充值 / 提现 / 账户内部流转 / 其他。
    -- 它回答的是"这笔钱为什么动"，和"是不是消费"不是一回事：
    -- 转账、红包、提现都会影响可用资金，但不是消费，默认不进分类占比。
    nature            TEXT    NOT NULL DEFAULT 'other'
                              CHECK (nature IN ('consumption', 'transfer', 'redpacket', 'refund',
                                                'topup', 'withdraw', 'internal', 'other')),
    category          TEXT    NOT NULL DEFAULT '其他',
    -- 分类是怎么来的：user 手选 / platform 平台分类转换 / rule 关键词规则 / default 没认出来 / model 模型（截图）
    category_source   TEXT    NOT NULL DEFAULT 'default'
                              CHECK (category_source IN ('user', 'user_rule', 'platform', 'rule',
                                                         'default', 'model')),
    category_reason   TEXT    NOT NULL DEFAULT '',
    source            TEXT    NOT NULL CHECK (source IN ('manual', 'excel', 'screenshot', 'purchase_confirm')),
    external_id       TEXT,
    note              TEXT    NOT NULL DEFAULT '',
    is_demo           INTEGER NOT NULL DEFAULT 0,
    -- 余额口径人工覆盖（旧字段，保留兼容；新判断走 transaction_flags，见文件末尾）
    snapshot_excluded INTEGER,
    -- 导入来源：哪一批、Excel 里的第几行、账单来自哪个平台（平台只用来判断"同一个编号是不是同一笔"）
    import_batch_id   INTEGER,
    import_row_no     INTEGER,
    external_platform TEXT,
    client_request_id TEXT    UNIQUE,          -- 防重复提交
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(trade_date);
CREATE INDEX IF NOT EXISTS idx_tx_source ON transactions(source);
CREATE INDEX IF NOT EXISTS idx_tx_external ON transactions(external_platform, external_id);

CREATE TABLE IF NOT EXISTS purchases (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER REFERENCES users(id) ON DELETE CASCADE,
    plan_id           INTEGER,
    name              TEXT    NOT NULL,
    price_cents       INTEGER NOT NULL CHECK (price_cents > 0),
    purpose           TEXT    NOT NULL DEFAULT '',
    urgency           TEXT    NOT NULL DEFAULT '' CHECK (urgency IN ('', 'low', 'medium', 'high')),
    has_alternative   INTEGER NOT NULL DEFAULT 0,
    category          TEXT    NOT NULL,
    planned_date      TEXT,
    status            TEXT    NOT NULL DEFAULT 'preview' CHECK (status IN ('preview', 'bought', 'cancelled')),
    analysis_json     TEXT    NOT NULL DEFAULT '{}',
    transaction_id    INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    purchase_date     TEXT,
    is_demo           INTEGER NOT NULL DEFAULT 0,
    client_request_id TEXT    UNIQUE,
    created_at        TEXT    NOT NULL,
    decided_at        TEXT
);

CREATE TABLE IF NOT EXISTS app_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- 阶段 3 使用：记录每次模型调用的元数据（不含账单明文、不含密钥）
CREATE TABLE IF NOT EXISTS ai_call_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER REFERENCES users(id) ON DELETE CASCADE,
    called_at   TEXT    NOT NULL,
    call_date   TEXT    NOT NULL,
    kind        TEXT    NOT NULL CHECK (kind IN ('text', 'vision')),
    purpose     TEXT    NOT NULL DEFAULT '',
    ok          INTEGER NOT NULL DEFAULT 1,
    error_kind  TEXT    NOT NULL DEFAULT '',
    input_chars INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_ai_call_date ON ai_call_log(call_date);

-- ---------------------------------------------------------------------------
-- 阶段 2B：Excel 确认导入
-- ---------------------------------------------------------------------------

-- 一次导入的"检查快照"与结果。检查阶段就落库，所以刷新页面/重启后端也能接着确认；
-- 原始 Excel 仍然只在内存里，重启后要重新上传（文件过期会明确提示）。
CREATE TABLE IF NOT EXISTS import_batches (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER REFERENCES users(id) ON DELETE CASCADE,
    file_id        TEXT    NOT NULL,
    filename       TEXT    NOT NULL,
    file_sha256    TEXT    NOT NULL DEFAULT '',
    sheet          TEXT    NOT NULL,
    header_row     INTEGER NOT NULL,
    platform       TEXT    NOT NULL,
    -- 用户当时的解析参数与逐行决定（确认时要按同一份参数重算，防止前后端各算一套）
    request_json   TEXT    NOT NULL,
    -- 检查结果（summary、每行结论、归属建议、预算影响）
    summary_json   TEXT    NOT NULL,
    check_key      TEXT    NOT NULL,          -- 幂等键：同一份检查只落一条
    request_key    TEXT,                      -- 确认时客户端给的幂等键
    status         TEXT    NOT NULL DEFAULT 'checked'
                           CHECK (status IN ('checked', 'committed', 'failed')),
    new_count      INTEGER NOT NULL DEFAULT 0,
    skipped_count  INTEGER NOT NULL DEFAULT 0,
    conflict_count INTEGER NOT NULL DEFAULT 0,
    failed_count   INTEGER NOT NULL DEFAULT 0,
    result_json    TEXT,
    error_text     TEXT    NOT NULL DEFAULT '',
    created_at     TEXT    NOT NULL,
    committed_at   TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_import_check_key ON import_batches(check_key);
CREATE UNIQUE INDEX IF NOT EXISTS idx_import_request_key ON import_batches(request_key);

-- 某笔账单在"某份计划的某个余额快照"下算不算已包含在余额里。
-- 为什么不能只留 transactions.snapshot_excluded：那个字段不分计划——换一份计划、
-- 或者重新填了余额（快照变了），旧判断会被当成新的继续套用，正是复测里指出的跨计划污染。
CREATE TABLE IF NOT EXISTS transaction_flags (
    tx_id          INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    plan_id        INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    -- 这个判断针对哪个快照水位；和 plans.snapshot_tx_id 不一致时视为过期，回到自动判断
    snapshot_tx_id INTEGER,
    excluded       INTEGER NOT NULL CHECK (excluded IN (0, 1)),
    updated_at     TEXT    NOT NULL,
    UNIQUE (tx_id, plan_id)
);

CREATE INDEX IF NOT EXISTS idx_tx_flags_plan ON transaction_flags(plan_id);

-- 阶段 3A：按用户过滤的索引（每条私有数据都带 user_id）
CREATE INDEX IF NOT EXISTS idx_plans_user ON plans(user_id);
CREATE INDEX IF NOT EXISTS idx_tx_user ON transactions(user_id, trade_date);
CREATE INDEX IF NOT EXISTS idx_purchases_user ON purchases(user_id);
CREATE INDEX IF NOT EXISTS idx_import_batches_user ON import_batches(user_id);
CREATE INDEX IF NOT EXISTS idx_ai_call_user ON ai_call_log(user_id, call_date);


-- ---------------------------------------------------------------------------
-- 阶段 3A：邀请制账号与用户数据隔离
-- ---------------------------------------------------------------------------

-- 账号。密码只存 PBKDF2 哈希（不可逆），不存明文、不存可逆加密。
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at    TEXT    NOT NULL,
    last_login_at TEXT
);

-- 登录会话：只存 token 的 SHA-256，浏览器里放 HttpOnly Cookie。
CREATE TABLE IF NOT EXISTS user_sessions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash   TEXT    NOT NULL UNIQUE,
    created_at   TEXT    NOT NULL,
    expires_at   TEXT    NOT NULL,
    last_seen_at TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_user ON user_sessions(user_id);

-- 邀请码：只存 HMAC 哈希，明文只在创建时返回一次。
CREATE TABLE IF NOT EXISTS invites (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    code_hash  TEXT    NOT NULL UNIQUE,
    code_hint  TEXT    NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT    NOT NULL,
    expires_at TEXT,
    max_uses   INTEGER NOT NULL DEFAULT 1 CHECK (max_uses >= 1),
    used_count INTEGER NOT NULL DEFAULT 0 CHECK (used_count >= 0),
    revoked_at TEXT,
    note       TEXT    NOT NULL DEFAULT ''
);

-- 登录失败记录（限速用）：只记用户名、来源键与时间，不记密码。
CREATE TABLE IF NOT EXISTS login_attempts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    username_key TEXT    NOT NULL,
    client_key   TEXT    NOT NULL DEFAULT '',
    attempted_at TEXT    NOT NULL,
    ok           INTEGER NOT NULL DEFAULT 0 CHECK (ok IN (0, 1))
);

CREATE INDEX IF NOT EXISTS idx_login_attempts ON login_attempts(username_key, attempted_at);

-- 用户偏好与设置（例如默认口径）。公共只读数据（分类字典）不放在这里。
CREATE TABLE IF NOT EXISTS user_settings (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key        TEXT    NOT NULL,
    value      TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    UNIQUE (user_id, key)
);

-- ---------------------------------------------------------------------------
-- 阶段 3B：AI 建议与人设
-- ---------------------------------------------------------------------------

-- 创作者（管理员）填写的人设。提示词只存在服务端，普通用户接口不会返回。
-- version 每次保存 +1：用户拿到的建议缓存按版本失效，旧缓存不会伪装成新结果。
CREATE TABLE IF NOT EXISTS personas (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    summary     TEXT    NOT NULL DEFAULT '',
    prompt      TEXT    NOT NULL DEFAULT '',
    is_active   INTEGER NOT NULL DEFAULT 1,
    is_default  INTEGER NOT NULL DEFAULT 0,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    version     INTEGER NOT NULL DEFAULT 1,
    is_seeded   INTEGER NOT NULL DEFAULT 0,
    created_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_personas_active ON personas(is_active, sort_order, id);

-- 每个用户自己的选择与同意状态。同意由后端校验：没同意就绝不发数据给模型服务商。
CREATE TABLE IF NOT EXISTS user_ai_prefs (
    user_id         INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    persona_id      INTEGER REFERENCES personas(id) ON DELETE SET NULL,
    consent         INTEGER NOT NULL DEFAULT 0,
    consent_at      TEXT,
    consent_version TEXT    NOT NULL DEFAULT '',
    -- 图片识别同意（和文字同意分开）：原始截图要发给视觉模型服务商，
    -- 所以必须单独征得同意，文字同意不能顶替。
    screenshot_consent         INTEGER NOT NULL DEFAULT 0,
    screenshot_consent_at      TEXT,
    screenshot_consent_version TEXT    NOT NULL DEFAULT '',
    updated_at      TEXT    NOT NULL
);

-- AI 建议的缓存/存档。只存"表达"（模型回来的文字），不存任何财务事实。
CREATE TABLE IF NOT EXISTS ai_results (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER REFERENCES users(id) ON DELETE CASCADE,
    kind            TEXT    NOT NULL CHECK (kind IN ('consumption', 'budget', 'purchase', 'classify')),
    persona_id      INTEGER,
    persona_version INTEGER NOT NULL DEFAULT 0,
    facts_hash      TEXT    NOT NULL,
    request_key     TEXT    NOT NULL,
    created_at      TEXT    NOT NULL,
    expires_at      TEXT    NOT NULL,
    payload_json    TEXT    NOT NULL,
    UNIQUE (user_id, request_key)
);

CREATE INDEX IF NOT EXISTS idx_ai_results_user ON ai_results(user_id, kind, created_at);

-- 个人分类记忆（阶段 3B.1）。
-- 只有"用户明确做出的决定"才写这里：手动改分类、确认 AI 候选、导入时明确改过的行。
-- AI 未确认的猜测、Excel 原始分类、平台映射、程序规则分类一律不写。
-- scope 区分两种键：
--   merchant_product = 商户 + 商品（精确匹配，可以自动预填）
--   merchant         = 只有商户（商品名缺失时兜底，必须给用户"采用/修改/本次不采用"）
CREATE TABLE IF NOT EXISTS category_memory (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    scope        TEXT    NOT NULL CHECK (scope IN ('merchant_product', 'merchant')),
    merchant_key TEXT    NOT NULL,
    product_key  TEXT    NOT NULL DEFAULT '',
    merchant_raw TEXT    NOT NULL DEFAULT '',
    product_raw  TEXT    NOT NULL DEFAULT '',
    category     TEXT    NOT NULL,
    source       TEXT    NOT NULL DEFAULT 'manual'
                 CHECK (source IN ('manual', 'ai_confirmed', 'import_confirmed')),
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL,
    -- 一个用户对同一个规则键只能有一条记忆，靠约束而不是靠代码自觉
    UNIQUE (user_id, scope, merchant_key, product_key)
);

CREATE INDEX IF NOT EXISTS idx_category_memory_user
    ON category_memory(user_id, scope, merchant_key);
