CREATE VIRTUAL TABLE email_body_fts USING fts5(
    body, observation_id UNINDEXED, asset_id UNINDEXED, scope_id UNINDEXED,
    tokenize='porter unicode61'
);
CREATE VIRTUAL TABLE email_body_vocab USING fts5vocab(email_body_fts, instance);
INSERT INTO email_body_fts(body, observation_id, asset_id, scope_id)
SELECT o.source_text, o.id, o.asset_id, o.scope_id
FROM observations o JOIN assets a ON a.id = o.asset_id
WHERE o.source_text != '' AND json_extract(a.metadata_json, '$.source_metadata.document_type') = 'email';
