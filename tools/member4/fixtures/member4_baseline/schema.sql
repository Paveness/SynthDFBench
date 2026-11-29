-- Small fixed fixture for setup checks only. Not a realistic browsing scenario.
PRAGMA page_size=4096;
PRAGMA journal_mode=DELETE;
CREATE TABLE urls (
    id INTEGER PRIMARY KEY,
    url LONGVARCHAR,
    title LONGVARCHAR,
    visit_count INTEGER NOT NULL,
    typed_count INTEGER NOT NULL,
    last_visit_time INTEGER NOT NULL,
    hidden INTEGER NOT NULL
);
CREATE TABLE visits (
    id INTEGER PRIMARY KEY,
    url INTEGER NOT NULL,
    visit_time INTEGER NOT NULL,
    from_visit INTEGER,
    transition INTEGER NOT NULL,
    segment_id INTEGER,
    visit_duration INTEGER NOT NULL
);
INSERT INTO urls VALUES
    (1, 'https://example.com/', 'Example home', 1, 1, 13411699200000000, 0),
    (2, 'https://example.org/guide', 'Example guide', 1, 0, 13411699260000000, 0);
INSERT INTO visits VALUES
    (1, 1, 13411699200000000, 0, 1, NULL, 1000000),
    (2, 2, 13411699260000000, 1, 0, NULL, 2000000);
