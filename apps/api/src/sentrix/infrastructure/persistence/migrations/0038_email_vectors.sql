CREATE TABLE email_vectors (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL,
    space TEXT NOT NULL CHECK (space = 'email_body'),
    source_type TEXT NOT NULL CHECK (source_type = 'observation'),
    source_id TEXT NOT NULL REFERENCES observations(id) ON DELETE CASCADE,
    model_name TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    vector_json TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(space, source_type, source_id, model_name)
);
CREATE INDEX idx_email_vectors_scope_model ON email_vectors(scope_id, model_name);
