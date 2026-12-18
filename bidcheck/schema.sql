CREATE TABLE IF NOT EXISTS audit_order (
    order_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES tenders(id),
    project_key TEXT NOT NULL, project_number TEXT NOT NULL,
    title TEXT, purchaser TEXT, region TEXT, url TEXT, category TEXT,
    customer_id TEXT NOT NULL, package_id TEXT, plan INTEGER NOT NULL,
    fee TEXT, payment_method TEXT, paid_at TEXT,
    page_count INTEGER, bid_version TEXT,
    bid_deadline TEXT, delivery_deadline TEXT, delivered_at TEXT,
    review_quota INTEGER NOT NULL, review_used INTEGER NOT NULL DEFAULT 0,
    first_review_at TEXT, second_review_at TEXT,
    reviewer_id TEXT, checker_id TEXT, status TEXT NOT NULL,
    created_at TEXT NOT NULL, delete_after TEXT, formal_file_id INTEGER,
    CHECK(review_used BETWEEN 0 AND review_quota)
);

CREATE TABLE IF NOT EXISTS project_exclusivity (
    lock_id INTEGER PRIMARY KEY, project_key TEXT NOT NULL,
    project_number TEXT, purchaser TEXT, related_project_key TEXT,
    project_id TEXT NOT NULL, customer_id TEXT NOT NULL,
    service_type TEXT NOT NULL, order_id TEXT REFERENCES audit_order,
    status TEXT NOT NULL, locked_at TEXT NOT NULL, reviewed_by TEXT,
    released_at TEXT, released_by TEXT, reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_project
    ON project_exclusivity(project_key) WHERE released_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_active_tender
    ON project_exclusivity(project_id) WHERE released_at IS NULL;

CREATE TABLE IF NOT EXISTS audit_file (
    file_id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES audit_order,
    category TEXT NOT NULL, filename TEXT NOT NULL, version INTEGER NOT NULL,
    sha256 TEXT NOT NULL, uploaded_at TEXT NOT NULL, deleted_at TEXT,
    UNIQUE(order_id,category,version)
);

CREATE TABLE IF NOT EXISTS audit_finding (
    finding_id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL REFERENCES audit_order,
    rule_id TEXT NOT NULL, requirement_id TEXT, risk_level TEXT NOT NULL,
    source_reference TEXT, bid_reference TEXT, issue TEXT NOT NULL, recommendation TEXT,
    mandatory INTEGER NOT NULL, human_confirmed INTEGER NOT NULL DEFAULT 0,
    confirmed_by TEXT, rectification_status TEXT NOT NULL, origin TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_analysis (
    order_id TEXT NOT NULL REFERENCES audit_order, kind TEXT NOT NULL,
    result TEXT NOT NULL, PRIMARY KEY(order_id,kind)
);

CREATE TABLE IF NOT EXISTS audit_review (
    order_id TEXT NOT NULL REFERENCES audit_order,
    round INTEGER NOT NULL, file_id INTEGER NOT NULL REFERENCES audit_file UNIQUE,
    conclusion TEXT NOT NULL, reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL,
    PRIMARY KEY(order_id,round)
);

CREATE TABLE IF NOT EXISTS audit_log (
    log_id INTEGER PRIMARY KEY, order_id TEXT, actor TEXT NOT NULL,
    ts TEXT NOT NULL, action TEXT NOT NULL, before_value TEXT, after_value TEXT
);
