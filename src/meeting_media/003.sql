-- The caption index is intentionally independent of canonical ASR selection.
CREATE TABLE archive_audio (
    asset TEXT REFERENCES media_assets(id), revision TEXT, manifest TEXT NOT NULL,
    PRIMARY KEY(asset,revision)
);
CREATE TABLE audio_work (
    asset TEXT PRIMARY KEY REFERENCES media_assets(id), item TEXT NOT NULL,
    manifest_revision TEXT, job TEXT, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    updated TEXT NOT NULL, error TEXT,
    FOREIGN KEY(asset,manifest_revision) REFERENCES archive_audio(asset,revision)
);
CREATE TABLE asr_revisions (
    asset TEXT REFERENCES media_assets(id), revision TEXT,
    manifest_revision TEXT NOT NULL, job TEXT NOT NULL, document TEXT NOT NULL,
    PRIMARY KEY(asset,revision),
    FOREIGN KEY(asset,manifest_revision) REFERENCES archive_audio(asset,revision)
);
CREATE TABLE canonical_heads (
    asset TEXT PRIMARY KEY, revision TEXT NOT NULL,
    FOREIGN KEY(asset,revision) REFERENCES asr_revisions(asset,revision)
);
CREATE TABLE marker_snapshots (
    meeting TEXT REFERENCES meetings(key), link_id INTEGER, asset TEXT REFERENCES media_assets(id),
    revision TEXT, events TEXT NOT NULL,
    PRIMARY KEY(meeting,link_id,asset,revision)
);
CREATE TABLE marker_heads (
    meeting TEXT, link_id INTEGER, asset TEXT, revision TEXT NOT NULL,
    PRIMARY KEY(meeting,link_id,asset),
    FOREIGN KEY(meeting,link_id,asset,revision) REFERENCES marker_snapshots(meeting,link_id,asset,revision)
);
PRAGMA user_version=3;
