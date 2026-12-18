CREATE TABLE transcript_revisions (
    asset TEXT REFERENCES media_assets(id),
    revision TEXT NOT NULL,
    created_at TEXT NOT NULL,
    caption_status TEXT NOT NULL,
    timeline_status TEXT NOT NULL,
    files INTEGER NOT NULL,
    cues INTEGER NOT NULL,
    transcript_hash TEXT NOT NULL,
    PRIMARY KEY(asset,revision)
);
PRAGMA user_version=2;
