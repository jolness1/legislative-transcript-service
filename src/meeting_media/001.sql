CREATE TABLE meetings (
 key TEXT PRIMARY KEY, kind TEXT, meeting_id INTEGER, session_id INTEGER,
 legislature_id INTEGER, coverage TEXT, code TEXT, title TEXT, scheduled_raw TEXT,
 scheduled_utc TEXT, day TEXT, status TEXT, observed TEXT
);
CREATE TABLE stream_items (
 id TEXT PRIMARY KEY, slug TEXT, title TEXT, code TEXT, day TEXT, state TEXT,
 observed TEXT, end_candidate TEXT, asset TEXT
);
CREATE TABLE media_assets (id TEXT PRIMARY KEY);
CREATE TABLE item_assets (
 item TEXT REFERENCES stream_items, asset TEXT REFERENCES media_assets,
 observed TEXT, PRIMARY KEY(item,asset)
);
CREATE TABLE meeting_asset_links (
 meeting TEXT REFERENCES meetings, link_id INTEGER, asset TEXT REFERENCES media_assets,
 observed TEXT, PRIMARY KEY(meeting,link_id,asset)
);
CREATE TABLE candidates (
 item TEXT REFERENCES stream_items, meeting TEXT REFERENCES meetings,
 PRIMARY KEY(item,meeting)
);
CREATE TABLE source_observations (
 id INTEGER PRIMARY KEY, observed TEXT, method TEXT, url TEXT, body TEXT, status INTEGER,
 hash TEXT, outcome TEXT, target TEXT, state TEXT,
 UNIQUE(observed,method,url,body,status,hash)
);
CREATE TABLE jobs (
 id INTEGER PRIMARY KEY, type TEXT, target TEXT, input_revision TEXT, parameters_hash TEXT,
 parameters TEXT, state TEXT DEFAULT 'queued', priority INTEGER, attempts INTEGER DEFAULT 0,
 available_at REAL, owner TEXT, expires REAL, last_error TEXT, created REAL, updated REAL,
 UNIQUE(type,target,input_revision,parameters_hash)
);
CREATE INDEX runnable ON jobs(state,available_at,expires);
CREATE TABLE searches (
 id INTEGER PRIMARY KEY, job INTEGER REFERENCES jobs, endpoint TEXT,
 attempt INTEGER, complete INTEGER NOT NULL DEFAULT 0
);
PRAGMA user_version=1;
