-- Drawing Transmittal App: database schema (SQLite)

CREATE TABLE IF NOT EXISTS users (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    username          TEXT NOT NULL UNIQUE,
    full_name         TEXT NOT NULL,
    email             TEXT NOT NULL,
    password_hash     TEXT NOT NULL,
    role              TEXT NOT NULL CHECK (role IN ('engineer', 'lead', 'admin')),
    region            TEXT,
    designation       TEXT,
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
    action     TEXT NOT NULL,
    details    TEXT
);

CREATE INDEX IF NOT EXISTS idx_requests_region_status ON requests(region, status);
CREATE INDEX IF NOT EXISTS idx_drawings_no ON drawings(drawing_no);
