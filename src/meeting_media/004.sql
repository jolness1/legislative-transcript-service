CREATE TABLE reference_objects(hash TEXT PRIMARY KEY, body BLOB NOT NULL);
CREATE TABLE reference_pairs(
 id TEXT PRIMARY KEY, session INTEGER NOT NULL, manifest BLOB NOT NULL,
 roster TEXT REFERENCES reference_objects, bills TEXT REFERENCES reference_objects);
CREATE TABLE reference_sync(
 session INTEGER PRIMARY KEY, current TEXT REFERENCES reference_pairs, checked TEXT, error TEXT, etag TEXT, origin TEXT);
CREATE TABLE reference_refresh(session INTEGER PRIMARY KEY, requested TEXT, reason TEXT);
CREATE TABLE attribution_runs(
 id TEXT PRIMARY KEY, asset TEXT NOT NULL, revision TEXT NOT NULL, pair TEXT REFERENCES reference_pairs,
 input TEXT NOT NULL, predictions TEXT NOT NULL, created TEXT NOT NULL);
CREATE INDEX attribution_source ON attribution_runs(asset,revision);
CREATE TABLE attribution_reviews(
 run TEXT REFERENCES attribution_runs, version INTEGER, previous INTEGER, reviewer TEXT NOT NULL,
 decided TEXT NOT NULL, seconds INTEGER NOT NULL, edits TEXT NOT NULL, PRIMARY KEY(run,version));
CREATE TABLE attribution_releases(
 id TEXT PRIMARY KEY, asset TEXT, revision TEXT, run TEXT, version INTEGER, mapping TEXT NOT NULL, created TEXT,
 FOREIGN KEY(run,version) REFERENCES attribution_reviews);
CREATE TABLE attribution_heads(asset TEXT, revision TEXT, release TEXT REFERENCES attribution_releases,
 PRIMARY KEY(asset,revision));
CREATE TABLE attribution_revoked(release TEXT PRIMARY KEY REFERENCES attribution_releases, reason TEXT NOT NULL, revoked TEXT NOT NULL);
PRAGMA user_version=4;
