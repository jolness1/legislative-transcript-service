CREATE TABLE analysis_drafts(
 id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES attribution_runs(id),
 asset TEXT NOT NULL, revision TEXT NOT NULL, section TEXT NOT NULL,
 body TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE analysis_decisions(
 id INTEGER PRIMARY KEY, draft TEXT NOT NULL REFERENCES analysis_drafts(id),
 reviewer TEXT NOT NULL, action TEXT NOT NULL CHECK(action IN ('approve','withdraw')),
 decided TEXT NOT NULL);
CREATE TABLE analysis_heads(
 asset TEXT NOT NULL, revision TEXT NOT NULL, section TEXT NOT NULL,
 draft TEXT NOT NULL REFERENCES analysis_drafts(id), PRIMARY KEY(asset,revision,section));
PRAGMA user_version=5;
