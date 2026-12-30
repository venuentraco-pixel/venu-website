-- Drawing Transmittal App: database schema (SQLite)

CREATE TABLE IF NOT EXISTS users (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    username          TEXT NOT NULL UNIQUE,
    full_name         TEXT NOT NULL,
    email             TEXT NOT NULL,
    password_hash     TEXT NOT NULL,
    role              TEXT NOT NULL CHECK (role IN ('engineer', 'lead', 'admin', 'dept')),
    region            TEXT,
    designation       TEXT,
    department        TEXT,              -- for role 'dept': Production, Purchase, Projects/Sales, ...
    release_perms     TEXT,              -- comma list: production,qvs,circulation
    smtp_password_enc TEXT,              -- lead's mail password, encrypted
    active            INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS requests (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    tr_no        TEXT NOT NULL UNIQUE,
    region       TEXT NOT NULL,
    created_by   INTEGER NOT NULL REFERENCES users(id),
    project      TEXT NOT NULL,
    party_name   TEXT NOT NULL,
    purpose      TEXT NOT NULL,
    to_emails    TEXT NOT NULL,
    cc_emails    TEXT,
    subject      TEXT NOT NULL,
    message      TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'rejected', 'failed', 'withdrawn')),
    lead_id      INTEGER REFERENCES users(id),
    lead_remarks TEXT,
    error        TEXT,
    created_at   TEXT NOT NULL,
    decided_at   TEXT,
    sent_at      TEXT
);

CREATE TABLE IF NOT EXISTS drawings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL REFERENCES requests(id),
    drawing_no TEXT NOT NULL,
    revision   TEXT NOT NULL,
    title      TEXT
);

CREATE TABLE IF NOT EXISTS attachments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  INTEGER NOT NULL REFERENCES requests(id),
    orig_name   TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    size        INTEGER NOT NULL,
    sha256      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    user_id    INTEGER REFERENCES users(id),
    request_id INTEGER REFERENCES requests(id),
    release_id INTEGER,
    action     TEXT NOT NULL,
    details    TEXT
);

CREATE INDEX IF NOT EXISTS idx_requests_region_status ON requests(region, status);
CREATE INDEX IF NOT EXISTS idx_drawings_no ON drawings(drawing_no);

-- ---------------------------------------------------------------------------
-- Design output door: customer approvals and internal releases
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS customer_approvals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id    INTEGER REFERENCES requests(id),     -- the customer transmittal it answers
    drawing_no    TEXT NOT NULL,
    revision      TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('approved', 'approved_comments', 'rejected')),
    approval_date TEXT NOT NULL,
    remarks       TEXT,
    file_stored   TEXT,
    file_name     TEXT,
    recorded_by   INTEGER REFERENCES users(id),
    recorded_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_capp_dwg ON customer_approvals(drawing_no, revision);

CREATE TABLE IF NOT EXISTS releases (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_no          TEXT NOT NULL UNIQUE,
    rtype           TEXT NOT NULL CHECK (rtype IN ('production', 'qvs', 'circulation')),
    region          TEXT NOT NULL,
    created_by      INTEGER NOT NULL REFERENCES users(id),
    project         TEXT NOT NULL,
    notes           TEXT,
    departments     TEXT,                 -- circulation: comma list of target departments
    status          TEXT NOT NULL CHECK (status IN ('pending', 'released', 'rejected', 'withdrawn')),
    released_by     INTEGER REFERENCES users(id),
    released_at     TEXT,
    release_remarks TEXT,
    override_reason TEXT,                 -- released before customer approval (HoD only)
    override_by     INTEGER REFERENCES users(id),
    override_at     TEXT,
    supersede_note  TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS release_drawings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id INTEGER NOT NULL REFERENCES releases(id),
    drawing_no TEXT NOT NULL,
    revision   TEXT NOT NULL,
    title      TEXT,
    is_bo      INTEGER NOT NULL DEFAULT 0  -- bought-out item: goes to Purchase after Production acknowledges
);
CREATE INDEX IF NOT EXISTS idx_rdwg_no ON release_drawings(drawing_no);

CREATE TABLE IF NOT EXISTS release_files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id  INTEGER NOT NULL REFERENCES releases(id),
    orig_name   TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    size        INTEGER NOT NULL,
    sha256      TEXT NOT NULL,
    audience    TEXT NOT NULL DEFAULT 'all' CHECK (audience IN ('all', 'bo'))
);

CREATE TABLE IF NOT EXISTS release_acks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id INTEGER NOT NULL REFERENCES releases(id),
    department TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('waiting', 'pending', 'acknowledged', 'query')),
    user_id    INTEGER REFERENCES users(id),
    ts         TEXT,
    remarks    TEXT,
    opened_at  TEXT                      -- when it became pending (for the overdue report)
);
CREATE INDEX IF NOT EXISTS idx_acks_dept ON release_acks(department, status);
