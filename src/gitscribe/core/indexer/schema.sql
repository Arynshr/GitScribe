CREATE TABLE IF NOT EXISTS symbols (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('function', 'class', 'method', 'import')),
  file TEXT NOT NULL,
  lineno INTEGER NOT NULL,
  end_lineno INTEGER,
  parent TEXT,
  file_hash TEXT,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  -- v3: docstring (capped) for lexical search; bases for class-chain resolution; import bindings
  doc TEXT,
  bases TEXT,
  bound_as TEXT,
  bind_to TEXT,
  import_level INTEGER NOT NULL DEFAULT 0,
  imp_kind TEXT
);
CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file);
CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);

CREATE TABLE IF NOT EXISTS edges (
  id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES symbols(id) ON DELETE CASCADE,
  target_id INTEGER REFERENCES symbols(id) ON DELETE CASCADE,
  target_name TEXT NOT NULL,
  edge_type TEXT NOT NULL CHECK (edge_type IN ('calls', 'imports', 'inherits')),
  resolved BOOLEAN NOT NULL DEFAULT 0,
  -- v3: call receiver ('' bare, 'self', dotted name, '?') and how the target was resolved
  receiver TEXT NOT NULL DEFAULT '',
  confidence TEXT CHECK (confidence IS NULL OR confidence IN ('exact', 'import', 'heuristic'))
);
CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
CREATE INDEX IF NOT EXISTS idx_edges_target_name ON edges(target_name);

CREATE TABLE IF NOT EXISTS embeddings (
  symbol_id INTEGER PRIMARY KEY REFERENCES symbols(id) ON DELETE CASCADE,
  vector BLOB NOT NULL,
  model TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_hashes (
  path TEXT PRIMARY KEY,
  content_hash TEXT NOT NULL,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  -- v3: stat signature so unchanged files are not re-read (NULL = must hash)
  size INTEGER,
  mtime_ns INTEGER
);

-- v3: file -> file import dependencies (derived from import symbols)
CREATE TABLE IF NOT EXISTS file_deps (
  src_file TEXT NOT NULL,
  dst_file TEXT NOT NULL,
  PRIMARY KEY (src_file, dst_file)
);
CREATE INDEX IF NOT EXISTS idx_file_deps_dst ON file_deps(dst_file);

CREATE TABLE IF NOT EXISTS index_runs (
  id INTEGER PRIMARY KEY,
  root_hash TEXT NOT NULL,
  files_changed INTEGER,
  files_skipped INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS review_findings (
  id INTEGER PRIMARY KEY,
  symbol_id INTEGER,
  source TEXT NOT NULL CHECK (source IN ('lint', 'agentic')),
  severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
  rule_or_reason TEXT NOT NULL,
  message TEXT NOT NULL,
  line_start INTEGER,
  line_end INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (symbol_id) REFERENCES symbols(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_review_findings_symbol ON review_findings(symbol_id);
CREATE INDEX IF NOT EXISTS idx_review_findings_source ON review_findings(source);

-- Index coverage (Batch C): scope, completeness and why it is partial. v2.
CREATE TABLE IF NOT EXISTS index_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
