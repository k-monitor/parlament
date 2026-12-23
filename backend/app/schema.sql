-- Parlamonitor — normalized SQLite schema (DB-1).
--
-- The runtime DB is a regenerable cache built from the scraper's session and
-- representative records (DB-3). The loader is the only writer (ING-2); the
-- API opens this file read-only.
--
-- Identifiers mirror the pipeline's stable keys: sessions are "<cycle><sitting>"
-- (e.g. 43001), speeches are "<term>-<sitting>-<speech>" (originID), people are
-- the Felicitas kepviseloId (e.g. "r023").

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Core entities (shared across all modules — EXT-2)
-- ---------------------------------------------------------------------------

CREATE TABLE electoral_period (
    number      INTEGER PRIMARY KEY,
    label       TEXT,
    date_start  TEXT,
    date_end    TEXT
);

CREATE TABLE faction (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ext_id      INTEGER,                 -- Felicitas frakcioId when known
    label       TEXT NOT NULL UNIQUE,    -- e.g. "Fidesz", "KDNP"
    color       TEXT                     -- hex, for charts (REP-4)
);

CREATE TABLE person (
    person_id         TEXT PRIMARY KEY,  -- Felicitas kepviseloId / speaker id
    label             TEXT NOT NULL,
    label_full        TEXT,
    firstname         TEXT,
    lastname          TEXT,
    wikidata_id       TEXT,              -- Wikidata QID, joined via P4966 (EXT-2)
    wikipedia_url     TEXT,              -- preferred (hu, else en) Wikipedia article
    -- Birth date from Wikidata (P569, day-precision only) and the two signs the
    -- scraper derives from it. The **signs** are served by the profile and the
    -- comparison (REP-16); the date itself stays internal — it is the input the
    -- signs are derived from, not a field any page publishes.
    date_of_birth     TEXT,              -- YYYY-MM-DD
    zodiac_sign       TEXT,              -- sun sign, lowercase Latin, e.g. "taurus"
    chinese_zodiac_sign TEXT,            -- lunar-year animal, e.g. "dragon"
    kmonitor_url      TEXT,              -- K-Monitor adatbázis tag page (matched by name)
    cv_url            TEXT,              -- the CV PDF they had published (REP-13)
    photo_uri         TEXT,
    photo_file        TEXT,
    constituency      TEXT,
    seat              TEXT,
    email             TEXT,
    website           TEXT,
    highest_education TEXT,
    active            INTEGER,           -- 0/1/NULL
    is_mp             INTEGER DEFAULT 0, -- 1 when present in an MP roster
    -- Nationality advocate (nemzetiségi szószóló): sits and speaks in the House
    -- but holds no representative mandate, so they are never in the MP roster and
    -- have no faction/constituency — `nationality` is their affiliation instead.
    is_advocate       INTEGER DEFAULT 0, -- 1 when present in an advocate roster
    nationality       TEXT,              -- e.g. "roma", "szerb" (advocates only)
    -- Richer enrichment kept as JSON for the profile page (arrays of objects):
    education_json        TEXT,
    committees_json       TEXT,
    offices_json          TEXT,
    faction_history_json  TEXT,
    election_history_json TEXT,
    external_stats_json   TEXT,          -- upstream per-cycle counts (bills, etc.)
    -- Asset declarations (vagyonnyilatkozatok, REP-13): one entry per filing,
    -- newest first, each linking to its PDF on parlament.hu (never mirrored).
    asset_declarations_json TEXT,
    -- The published monthly gross remuneration (REP-17): one entry per month,
    -- newest first, as parlament.hu reports it. The official figure, not one we
    -- derive — the statute is only used to explain it.
    remuneration_json TEXT
);

-- person <-> faction <-> period: factions change over time (membership table).
CREATE TABLE membership (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id     TEXT NOT NULL REFERENCES person(person_id),
    faction_id    INTEGER REFERENCES faction(id),
    period_number INTEGER,
    position      TEXT,
    date_start    TEXT,
    date_end      TEXT
);
CREATE INDEX idx_membership_person ON membership(person_id);

-- person <-> mandate <-> period (REP-14): the seat someone held in ONE cycle. The
-- upstream roster is a point-in-time listing, so this is what separates a cycle's
-- roster from its actual membership — the mandates that ended before the term did
-- (a death, a resignation, an incompatibility) and the handovers that followed.
CREATE TABLE person_mandate (
    person_id      TEXT NOT NULL REFERENCES person(person_id),
    period_number  INTEGER,
    date_start     TEXT,
    date_end       TEXT,
    -- 1 when the mandate ended BEFORE the term did. Upstream's own verdict (the
    -- person is named by the composition-changes registry), never a date comparison
    -- of ours; `end_reason` is its wording, e.g. "elhunyt".
    terminated     INTEGER NOT NULL DEFAULT 0,
    end_reason     TEXT,
    constituency   TEXT,               -- the seat or list it was won on
    -- The two sides of a handover. The label is stored beside the id because the
    -- other person need not be in `person` at all — a successor seated after the
    -- last roster scrape, a predecessor from a cycle this DB was never loaded with.
    predecessor_id    TEXT,
    predecessor_label TEXT,
    successor_id      TEXT,
    successor_label   TEXT,
    PRIMARY KEY (person_id, period_number)
);

-- person <-> government/House office (tisztség) <-> term: one row per office a
-- person held, with the upstream appointment/dismissal dates (`date_end` NULL =
-- still in office). Two sources feed it, distinguished by `source` so each can be
-- reloaded on its own (REP-2):
--   'registry' — the all-time office-holder listing (tisztségviselők), the ONLY
--                source for a non-MP minister/state secretary, who is in no roster;
--   'roster'   — the per-MP office list that comes with the MP/advocate registry.
-- They report the same upstream rows, so reads dedupe on (title, date_start).
-- `category` is the registry's own office grouping ('pm', 'minister',
-- 'state-secretary', 'parliamentary', 'senior', 'other') — the scraper gets it from
-- WHICH per-category listing returned the row, since the row itself carries only a
-- free-text title. Only registry rows have one, which is why the office listing
-- (REP-11) reads that source alone.
CREATE TABLE person_office (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id     TEXT NOT NULL REFERENCES person(person_id),
    title         TEXT NOT NULL,
    category      TEXT,
    date_start    TEXT,
    date_end      TEXT,
    source        TEXT NOT NULL DEFAULT 'registry'
);
CREATE INDEX idx_person_office_person ON person_office(person_id);
CREATE INDEX idx_person_office_listing ON person_office(source, category, date_start);

-- ---------------------------------------------------------------------------
-- Proceedings module
-- ---------------------------------------------------------------------------

CREATE TABLE session (
    id            TEXT PRIMARY KEY,      -- "43001"
    period_number INTEGER REFERENCES electoral_period(number),
    sitting       INTEGER,               -- cycle-wide sitting number
    date          TEXT,
    date_start    TEXT,
    date_end      TEXT,
    -- 'published' = a held sitting with speeches; 'scheduled' = an announced
    -- upcoming sitting parlament.hu lists before any recording/transcript exists
    -- (shown as "coming", has no speeches yet).
    status        TEXT DEFAULT 'published',
    source        TEXT,
    source_page   TEXT,
    -- parlament.hu's own id for the day (UUID from 2026, an integer before); the
    -- API builds the day's deep link from it (parlament_links)
    day_id        TEXT,
    scraped_at    TEXT,
    timing_method TEXT,
    -- per-day media (one whole-day stream per sitting):
    video_uri     TEXT,
    video_playseq TEXT,                  -- VOD "activation" endpoint (see viewer)
    video_duration REAL,
    video_license TEXT,
    video_creator TEXT
);

CREATE TABLE agenda_item (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    TEXT NOT NULL REFERENCES session(id),
    ord           INTEGER,
    title         TEXT,
    official_title TEXT,
    type          TEXT,                  -- normalized taxonomy (e.g. "voting")
    native_type   TEXT
);
CREATE INDEX idx_agenda_session ON agenda_item(session_id);

-- Note on keys: the upstream felszólalás id (`origin_id`, e.g. "43-3-12") is NOT
-- unique within a day — one continuous speech can be attached to several agenda
-- items, repeating the id. `speech_index` is the true per-day sequence, so the
-- stable, globally-unique key is `uid = "<session>-<speechIndex>"` (e.g.
-- "43003-12"). Deep links (VIE-5) use `uid`; `origin_id` drives the "view on
-- parlament.hu" source link.
CREATE TABLE speech (
    uid            TEXT PRIMARY KEY,     -- "43003-12" (session + speech_index)
    origin_id      TEXT,                 -- upstream felszólalás id "43-3-12"
    speech_uuid    TEXT,                 -- Felicitas felszólalás UUID (joins bill events to a speech)
    session_id     TEXT NOT NULL REFERENCES session(id),
    agenda_item_id INTEGER REFERENCES agenda_item(id),
    period_number  INTEGER,
    speech_index   INTEGER,
    person_id      TEXT REFERENCES person(person_id),
    speaker_label  TEXT,
    speaker_status TEXT,
    -- the speaker's government office (tisztség) as reported per speech, e.g.
    -- "igazságügyi miniszter" / "Pénzügyminisztérium államtitkára". Present only
    -- for office-holders; surfaced on a speaker's profile so a non-MP (a minister
    -- or state secretary who is not a representative) is identifiable by their office.
    speaker_office TEXT,
    -- upstream per-speech type (felszólalás típusa, e.g. "ülésvezetés"); drives
    -- the `procedural` flag below.
    felszolalas_tipus TEXT,
    -- 1 = chairing / session-management speech, kept and shown in the viewer but
    -- excluded from all representative/faction statistics (STAT-1).
    procedural     INTEGER DEFAULT 0,
    faction_id     INTEGER REFERENCES faction(id),
    -- timing (day-absolute seconds into the whole-day stream — TIM-2):
    time_start     REAL,
    time_end       REAL,
    video_start    REAL,                 -- per-speech offset (provenance only in v1)
    video_end      REAL,
    duration       REAL,                 -- time_end - time_start (for stats)
    -- provenance (SCR-5 / TRUST-1):
    confidence     REAL,
    align_method   TEXT,
    has_text       INTEGER DEFAULT 0,
    source_uri     TEXT,
    source_page    TEXT
);
CREATE INDEX idx_speech_session ON speech(session_id);
CREATE INDEX idx_speech_person ON speech(person_id);
CREATE INDEX idx_speech_agenda ON speech(agenda_item_id);
CREATE INDEX idx_speech_faction ON speech(faction_id);
CREATE INDEX idx_speech_origin ON speech(origin_id);
CREATE INDEX idx_speech_uuid ON speech(speech_uuid);

CREATE TABLE sentence (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    speech_id   TEXT NOT NULL REFERENCES speech(uid),
    ord         INTEGER,
    text        TEXT NOT NULL,
    time_start  REAL,
    time_end    REAL,
    -- 0-based index of the source paragraph this sentence belongs to, so a
    -- speech can be re-grouped into its original paragraphs for reading
    -- (NULL on pre-migration rows → render as one block).
    paragraph   INTEGER
);
CREATE INDEX idx_sentence_speech ON sentence(speech_id);

-- FTS5 over sentence text (DB-2). External-content index mirrors `sentence`.
-- unicode61 + remove_diacritics=2 gives accent-folding and case-insensitive,
-- Unicode-aware tokenization suitable for Hungarian (SEA-2).
CREATE VIRTUAL TABLE sentence_fts USING fts5(
    text,
    content = 'sentence',
    content_rowid = 'id',
    tokenize = "unicode61 remove_diacritics 2"
);

-- Keep the FTS index in sync with the base table.
CREATE TRIGGER sentence_ai AFTER INSERT ON sentence BEGIN
    INSERT INTO sentence_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER sentence_ad AFTER DELETE ON sentence BEGIN
    INSERT INTO sentence_fts(sentence_fts, rowid, text) VALUES('delete', old.id, old.text);
END;
CREATE TRIGGER sentence_au AFTER UPDATE ON sentence BEGIN
    INSERT INTO sentence_fts(sentence_fts, rowid, text) VALUES('delete', old.id, old.text);
    INSERT INTO sentence_fts(rowid, text) VALUES (new.id, new.text);
END;

-- ---------------------------------------------------------------------------
-- Bills module (irományok) — a self-contained vertical slice (EXT-1). It owns
-- these two tables and references the shared person/faction/electoral_period
-- core entities for sponsorship rather than duplicating them (EXT-2).
-- ---------------------------------------------------------------------------

CREATE TABLE bill (
    id             TEXT PRIMARY KEY,     -- Felicitas iromanyId (UUID)
    bill_number    TEXT,                 -- "T/229"
    number_sort    INTEGER,              -- numeric sort key within a cycle
    period_number  INTEGER REFERENCES electoral_period(number),
    title          TEXT,
    type           TEXT,                 -- "törvényjavaslat"
    main_type      TEXT,                 -- Felicitas fotipus, e.g. "T"
    status         TEXT,                 -- "tárgysorozatban"
    submitted_date TEXT,
    -- last update (BILL-17): the latest dated entry on the iromány's record.
    -- Derived by the loader (refresh_bill_updated_dates); no source states it.
    updated_date   TEXT,
    text_url       TEXT,                 -- bill text PDF on parlament.hu (LEGAL-1)
    text_caption   TEXT,
    -- a text published in several files (budget bills): [{title,url,caption}],
    -- the bill itself (= text_url) first. NULL for the usual single file.
    texts_json     TEXT,
    source_url     TEXT,                 -- most specific resolvable original
    no_text        INTEGER DEFAULT 0,
    -- legislative-stage diagram for the bill timeline: ordered
    -- [{key,label,done}] (done = stage happened — past vs future event).
    stages_json    TEXT,
    -- extra header fields from the per-bill detail sheet (adatlap):
    subtype           TEXT,              -- tipus, e.g. "törvényjavaslat nemzetközi szerződésről"
    character         TEXT,              -- jelleg ("új" / "módosító")
    negotiation_mode  TEXT,              -- targyalasiMod ("kivételes tárgyalásban")
    status_type       TEXT,              -- allapottipus ("lezárt" / "folyamatban")
    current_event     TEXT,              -- aktualisIromanyEsemeny
    promulgation_number TEXT,            -- kihirdetesSzama
    mk_number         INTEGER,           -- Magyar Közlöny szám
    promulgation_date TEXT,              -- kihirdetesDatuma
    remark            TEXT,              -- megjegyzes
    last_modifier     TEXT,              -- utolsoModositoIromanySzam
    -- Magyar Közlöny (gazette) links for a promulgated bill, resolved from
    -- magyarkozlony.hu: the issue-listing page and the direct PDF-viewer URL.
    kozlony_url       TEXT,              -- issue listing page (fallback)
    kozlony_doc_url   TEXT               -- direct gazette PDF viewer (preferred)
);
CREATE INDEX idx_bill_period ON bill(period_number);
CREATE INDEX idx_bill_number_sort ON bill(number_sort);
-- An order paper names its irományok by number and nothing else, so this is
-- the lookup that turns "T/438" into a bill (NR-3).
CREATE INDEX idx_bill_number ON bill(bill_number);

CREATE TABLE bill_sponsor (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id    TEXT NOT NULL REFERENCES bill(id),
    person_id  TEXT REFERENCES person(person_id),  -- NULL for govt/committee
    faction_id INTEGER REFERENCES faction(id),
    label      TEXT,                                -- "Dr. X (TISZA)" / "kormány (…)"
    ord        INTEGER
);
CREATE INDEX idx_bill_sponsor_bill ON bill_sponsor(bill_id);
CREATE INDEX idx_bill_sponsor_person ON bill_sponsor(person_id);

-- Per-bill detail sub-tables (the adatlap sections). Each is a flat child of
-- bill, replaced wholesale when a bill's cycle is re-ingested (ING-4). Events
-- that reference an MP resolve person_id through the shared person entity
-- (EXT-2); unknown persons keep only their label.

CREATE TABLE bill_event (             -- "Iromány események" (legislative history)
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id      TEXT NOT NULL REFERENCES bill(id),
    ord          INTEGER,
    event_date   TEXT,
    name         TEXT,                 -- esemenyfajtaNev
    person_id    TEXT REFERENCES person(person_id),
    related_label TEXT,                -- related person / committee name
    committee_id TEXT,
    speech_number TEXT,                -- felszolalasSzam (speech attached to the event)
    speech_id    TEXT,                 -- felszolalasId (joins to speech.speech_uuid for an in-site link)
    vote_id      TEXT,                 -- joins to bill_vote.vote_id
    remark       TEXT
);
CREATE INDEX idx_bill_event_bill ON bill_event(bill_id);

CREATE TABLE bill_committee_event (   -- "Bizottsági események"
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id      TEXT NOT NULL REFERENCES bill(id),
    ord          INTEGER,
    event_date   TEXT,
    name         TEXT,
    committee    TEXT,
    committee_id TEXT,
    person_id    TEXT REFERENCES person(person_id),
    person_label TEXT,
    amendment    TEXT,                 -- módosító jav.
    overreaching_amendment TEXT,       -- túlterjeszkedő mód. jav.
    report       TEXT                  -- jelentés
);
CREATE INDEX idx_bill_committee_event_bill ON bill_committee_event(bill_id);

CREATE TABLE bill_vote (              -- "Szavazások"
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id   TEXT NOT NULL REFERENCES bill(id),
    ord       INTEGER,
    vote_id   TEXT,                    -- upstream szavazasId
    vote_date TEXT,
    subject   TEXT,                    -- oka
    yes       INTEGER,
    no        INTEGER,
    abstain   INTEGER,
    result    TEXT
);
CREATE INDEX idx_bill_vote_bill ON bill_vote(bill_id);

CREATE TABLE bill_deadline (         -- "Határidők"
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id   TEXT NOT NULL REFERENCES bill(id),
    ord       INTEGER,
    name      TEXT,
    deadline  TEXT,
    reference TEXT,                    -- jogszabályi hivatkozás
    remark    TEXT
);
CREATE INDEX idx_bill_deadline_bill ON bill_deadline(bill_id);

CREATE TABLE bill_committee (        -- "Tárgyaló bizottság" (negotiating committees)
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id      TEXT NOT NULL REFERENCES bill(id),
    ord          INTEGER,
    committee    TEXT,
    committee_id TEXT,
    role         TEXT,                 -- tárgyalási szerepkör
    reference    TEXT,                 -- jogszabályi hivatkozás
    parts        TEXT                  -- tárgyalandó részek
);
CREATE INDEX idx_bill_committee_bill ON bill_committee(bill_id);

CREATE TABLE bill_document (          -- "Indokolások" + "Háttéranyagok"
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id   TEXT NOT NULL REFERENCES bill(id),
    ord       INTEGER,
    kind      TEXT,                    -- 'justification' | 'background'
    title     TEXT,
    url       TEXT,
    doc_date  TEXT,
    published TEXT                     -- közzététel (Magyar Közlöny szám)
);
CREATE INDEX idx_bill_document_bill ON bill_document(bill_id);

CREATE TABLE bill_motion_summary (   -- "Nem önálló irományok" összesítő (counts)
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id   TEXT NOT NULL REFERENCES bill(id),
    ord       INTEGER,
    type      TEXT,
    valid     INTEGER,
    withdrawn INTEGER,
    total     INTEGER
);
CREATE INDEX idx_bill_motion_summary_bill ON bill_motion_summary(bill_id);

CREATE TABLE bill_motion (           -- "Nem önálló irományok" — the individual
                                     -- dependent motions (each its own iromány)
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id      TEXT NOT NULL REFERENCES bill(id),
    ord          INTEGER,
    iromany_id   TEXT,               -- the motion's own iromanyId (modositoId)
    bill_number  TEXT,               -- iromanyszam, e.g. "53/3"
    number_sort  INTEGER,
    main_type    TEXT,               -- fotipus, e.g. "egyéb"
    type         TEXT,               -- tipus, e.g. "Módosító javaslat"
    submitted_date TEXT,
    text_url     TEXT,               -- downloadable PDF/text (LEGAL-1)
    text_caption TEXT,
    no_text      INTEGER DEFAULT 0,
    has_vote     INTEGER DEFAULT 0,
    note         TEXT
);
CREATE INDEX idx_bill_motion_bill ON bill_motion(bill_id);
-- A vote on a motion names it only by number ("779/4"), so the votes module
-- finds the motion — and the bill it belongs to — by that number.
CREATE INDEX idx_bill_motion_number ON bill_motion(bill_number);

CREATE TABLE bill_motion_sponsor (   -- submitters of a non-self-standing motion
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    motion_id  INTEGER NOT NULL REFERENCES bill_motion(id),
    person_id  TEXT REFERENCES person(person_id),   -- NULL for committee/Speaker
    faction_id INTEGER REFERENCES faction(id),
    label      TEXT,
    ord        INTEGER
);
CREATE INDEX idx_bill_motion_sponsor_motion ON bill_motion_sponsor(motion_id);

-- ---------------------------------------------------------------------------
-- What a bill changes (BILL-14..16), from processed/law-changes-<cycle>.json
-- (the scraper's `law-changes` stage): the law diff against njt.hu, the bill's
-- own evolution into its egységes javaslat, and each amendment as a diff.
--
-- Keyed by bill id WITHOUT a foreign key to `bill`: a bills reload deletes and
-- re-inserts that cycle's rows, and these come from a file of their own that
-- reloads on its own schedule — a foreign key would make every bills refresh
-- cascade into them. Every table carries `period_number` so a reload replaces
-- one cycle. Texts are stored whole on both sides; the word diff is computed
-- when served (app/textdiff.py), so a better diff never needs a reload.
-- ---------------------------------------------------------------------------

CREATE TABLE law_change_bill (
    bill_id        TEXT PRIMARY KEY,
    period_number  INTEGER,
    source_number  TEXT,               -- document the instructions were read from ("438/11")
    source_url     TEXT,
    source_kind    TEXT,               -- 'consolidated' (egységes javaslat) | 'bill'
    scan           INTEGER DEFAULT 0,  -- the bill text is a scanned paper filing
    act_label      TEXT,               -- "2026. évi LV. törvény" once promulgated
    act_doc        TEXT,               -- its njt id
    act_url        TEXT,
    final          INTEGER DEFAULT 0,  -- read off njt for good (an adopted bill)
    computed_at    TEXT,
    stats_json     TEXT,
    evolution_from     TEXT,           -- bill vs egységes javaslat: the two numbers…
    evolution_from_url TEXT,
    evolution_to       TEXT,
    evolution_to_url   TEXT,
    evolution_unchanged INTEGER        -- …and how many provisions did not change
);
CREATE INDEX idx_law_change_bill_period ON law_change_bill(period_number);

CREATE TABLE law_change_law (           -- one amended law of a bill
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id        TEXT NOT NULL,
    period_number  INTEGER,
    ord            INTEGER,
    doc_id         TEXT NOT NULL,       -- njt id, e.g. "2019-80-00-00"
    title          TEXT,                -- "2019. évi LXXX. törvény a szakképzésről"
    abbr           TEXT,                -- the bill's abbreviation for it ("Szkt.")
    url            TEXT,
    method         TEXT,                -- 'njt' (official time states) | 'computed'
    base_version   INTEGER, base_from TEXT, base_to TEXT,        -- the state compared from
    target_version INTEGER, target_from TEXT, target_to TEXT,    -- njt: the state compared to
    includes_json  TEXT                 -- computed: the passed bills not in njt yet that were
                                        -- applied to that state first ([{billId, number, act}])
);
CREATE INDEX idx_law_change_law_bill ON law_change_law(bill_id);
-- "Which bills change this law?" — the way in from a law rather than a bill.
CREATE INDEX idx_law_change_law_doc ON law_change_law(doc_id);

CREATE TABLE law_change (               -- one changed provision of that law
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    law_id        INTEGER NOT NULL REFERENCES law_change_law(id),
    bill_id       TEXT NOT NULL,
    period_number INTEGER,
    ord           INTEGER,
    jh            TEXT,                 -- njt unit id ("SZ26@BE4")
    ref           TEXT,                 -- "26. § (4) bekezdés"
    ops           TEXT,                 -- what was done, comma-joined (replace, insert, …)
    provisions    TEXT,                 -- JSON: the bill/act provisions that did it
    before_text   TEXT,
    after_text    TEXT,
    url           TEXT,                 -- the unit on njt.hu
    after_units   TEXT,                 -- JSON [[jh, cls, label, text], …]: the unit and
                                        -- everything under it as it would read
    anchor        TEXT,                 -- a unit new to the law: the unit of the base
                                        -- text it follows ("" = before the first)
    before_units  TEXT                  -- JSON, like after_units: the unit as a passed bill
                                        -- (includes_json) left it, when not as njt has it
);
CREATE INDEX idx_law_change_law ON law_change(law_id);
CREATE INDEX idx_law_change_bill_id ON law_change(bill_id);

CREATE TABLE law_text (                 -- an njt time state a diff was read against,
    period_number INTEGER NOT NULL,     -- whole: the full-law view (BILL-14)
    doc_id        TEXT NOT NULL,
    version       INTEGER NOT NULL,
    title         TEXT,
    units         BLOB,                 -- zlib JSON [[jh, cls, label, text], …]
    PRIMARY KEY (period_number, doc_id, version)
);

CREATE TABLE law_change_unresolved (    -- instructions that could not be applied
    bill_id       TEXT NOT NULL,
    period_number INTEGER,
    ord           INTEGER NOT NULL,
    provision     TEXT,                 -- the bill's own provision ("5. § c)")
    doc_id        TEXT,
    reason        TEXT,
    text          TEXT,                 -- the bill's wording
    PRIMARY KEY (bill_id, ord)
);

CREATE TABLE bill_evolution (           -- provisions that differ between the bill
    bill_id       TEXT NOT NULL,        -- and its egységes javaslat (BILL-15)
    period_number INTEGER,
    ord           INTEGER NOT NULL,
    provision     TEXT,                 -- "3. §", or "cím" for title + preamble
    provision_from TEXT,                -- its number in the bill as submitted, when renumbered
    before_text   TEXT,
    after_text    TEXT,
    PRIMARY KEY (bill_id, ord)
);

CREATE TABLE amendment_doc (            -- one módosító javaslat of a bill (BILL-16)
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id       TEXT NOT NULL,
    period_number INTEGER,
    ord           INTEGER,
    motion_number TEXT,                 -- "438/2", as bill_motion.bill_number
    type          TEXT,
    url           TEXT,
    scan          INTEGER DEFAULT 0,    -- a paper filing: no markup to read
    marked        INTEGER DEFAULT 0,    -- carried insert/delete marking
    error         TEXT
);
CREATE INDEX idx_amendment_doc_bill ON amendment_doc(bill_id);

CREATE TABLE amendment_point (          -- one módosítópont, as diff segments
    amendment_id  INTEGER NOT NULL REFERENCES amendment_doc(id),
    ord           INTEGER NOT NULL,
    point         TEXT,                 -- "1"
    target        TEXT,                 -- "2. § (2) bekezdés - Szkt. 26. § (4a) bekezdés"
    kind          TEXT,                 -- "módosítás" / "kiegészítés" / "elhagyás"
    segments_json TEXT,                 -- [[op, text], …], op eq|ins|del
    page          INTEGER,              -- the PDF's page it starts on, from 1
    PRIMARY KEY (amendment_id, ord)
);

-- ---------------------------------------------------------------------------
-- Votes module (szavazások) — a self-contained vertical slice (EXT-1). It owns
-- these tables and references the shared person/faction/bill core entities for
-- the roll call, faction breakdown and the bill(s) decided, rather than
-- duplicating them (EXT-2). A vote's `id` is the upstream szavazasId — the same
-- key a bill's vote tally (`bill_vote.vote_id`) already references, so the two
-- modules link both ways without any new join key.
-- ---------------------------------------------------------------------------

CREATE TABLE vote (
    id             TEXT PRIMARY KEY,     -- Felicitas szavazasId (UUID)
    period_number  INTEGER REFERENCES electoral_period(number),
    vote_datetime  TEXT,                 -- idopont (ISO)
    voting_mode    TEXT,                 -- szavazasiMod ("Listás a jelenlevők 2/3-ával")
    subject        TEXT,                 -- szavazasOka ("sürgősségi javaslat elfogadva")
    result         TEXT,                 -- eredmeny ("Elfogadva")
    yes            INTEGER,              -- igen
    no             INTEGER,              -- nem
    abstain        INTEGER,              -- tartózkodás
    total_votes    INTEGER,              -- osszesSzavazat (from the detail sheet)
    has_per_mp     INTEGER DEFAULT 0,    -- hasKepviselo: a per-MP roll call exists
    remark         TEXT                  -- megjegyzes
);
CREATE INDEX idx_vote_period ON vote(period_number);
CREATE INDEX idx_vote_datetime ON vote(vote_datetime);

-- The subject(s) a vote decided — one row per iromány (a vote can decide a bill
-- plus its motions). `iromany_id` is the upstream iromanyId; it is resolved to a
-- held bill at query time (LEFT JOIN bill ON bill.id = iromany_id) rather than by
-- a hard FK, so the two modules stay decoupled (EXT-1: re-ingesting bills must
-- not break votes). A motion (módosító javaslat, egységes javaslat, …) comes with
-- no iromanyId, only its number ("779/4"), and is resolved the same late way to
-- the bill_motion row of that number in the vote's cycle. For iromány types we
-- don't hold (resolutions) neither join matches and the number/title are kept
-- as a label (SCR-5).
CREATE TABLE vote_subject (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    vote_id     TEXT NOT NULL REFERENCES vote(id),
    ord         INTEGER,
    iromany_id  TEXT,                    -- upstream iromanyId (joins to bill.id when held)
    bill_number TEXT,                    -- "T/174"
    title       TEXT
);
CREATE INDEX idx_vote_subject_vote ON vote_subject(vote_id);
CREATE INDEX idx_vote_subject_iromany ON vote_subject(iromany_id);

-- The per-MP roll call: every representative's individual vote. person_id joins
-- to the shared person entity (EXT-2); a kepviseloId not in the roster keeps its
-- name label only (no FK). value is the raw Hungarian vote type; value_code
-- normalizes it (yes/no/abstain/absent/novote) for counting and colouring.
CREATE TABLE vote_record (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    vote_id      TEXT NOT NULL REFERENCES vote(id),
    person_id    TEXT REFERENCES person(person_id),
    name         TEXT,                   -- nev (as recorded on the vote)
    faction_name TEXT,                   -- frakcioNev (as recorded on the vote)
    value        TEXT,                   -- szavazatTipus ("Igen", "Nem", …)
    value_code   TEXT                    -- yes|no|abstain|absent|novote
);
CREATE INDEX idx_vote_record_vote ON vote_record(vote_id);
CREATE INDEX idx_vote_record_person ON vote_record(person_id);

-- Per-faction breakdown of a vote (igen/nem/tartózkodás per faction, plus
-- against-faction defections). faction_id resolves to the shared faction entity
-- (EXT-2) where the Felicitas frakcioId is known.
CREATE TABLE vote_faction_stat (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    vote_id       TEXT NOT NULL REFERENCES vote(id),
    ord           INTEGER,
    faction_id    INTEGER REFERENCES faction(id),
    faction_name  TEXT,
    total         INTEGER,
    yes           INTEGER,
    no            INTEGER,
    abstain       INTEGER,
    absent        INTEGER,
    not_voting    INTEGER,
    against_faction TEXT                 -- frakcioElleniSzavazat (defections, e.g. "0 fő")
);
CREATE INDEX idx_vote_faction_stat_vote ON vote_faction_stat(vote_id);

-- ---------------------------------------------------------------------------
-- Committees module (bizottságok, §6F) — a self-contained vertical slice
-- (EXT-1) over parlament.hu's own committee registry. It owns these tables and
-- links out to the shared core entities rather than copying them (EXT-2): a
-- seat's holder is a `person`, the faction it was held for a `faction`, and an
-- iromány a committee dealt with or tabled is resolved to a held `bill` at
-- query time (like `vote_subject`, by the shared upstream id and NOT by a hard
-- FK, so re-ingesting bills can never break committees).
--
-- Ids are the upstream Felicitas committee/meeting ids. They are TEXT because
-- upstream changed representation mid-registry: cycles up to 42 use numeric
-- keys ("2742531"), cycle 43 UUIDs. Both are opaque to us.
-- ---------------------------------------------------------------------------

-- One row per committee **body** — a main committee or a subcommittee, which
-- differ only by `parent_id`. Flattening the two levels into one table is what
-- lets a meeting, a seat or a document reference "the body it belongs to"
-- without caring which kind it is; a subcommittee is then just a committee that
-- has a parent, and the list page groups on that.
CREATE TABLE committee (
    id             TEXT PRIMARY KEY,     -- Felicitas bizottságId (of the body itself)
    period_number  INTEGER REFERENCES electoral_period(number),
    name           TEXT NOT NULL,
    parent_id      TEXT REFERENCES committee(id),  -- NULL on a main committee
    kind           TEXT,                 -- állandó | eseti | vizsgáló | nemzetiségi |
                                         -- törvényalkotási; NULL for a subcommittee
    standing_code  TEXT,                 -- stable 3-letter code (AGB, GAB, …), main only
    code           TEXT,                 -- per-cycle code that builds the homepage URL
    email          TEXT,                 -- as published (obfuscated "x[kukac]parlament.hu")
    site_url       TEXT,                 -- the body's own page on parlament.hu, when it has one
    date_start     TEXT,                 -- the body's own creation date
    date_end       TEXT,
    ord            INTEGER,              -- upstream display order within its level
    -- Upstream's own meeting aggregates, kept beside the meeting rows rather
    -- than recomputed from them: it counts sittings we do not list individually
    -- and applies the House's quorum rules, so the two are shown side by side.
    meetings       INTEGER,
    total_minutes  INTEGER,
    quorate        INTEGER,
    inquorate      INTEGER
);
CREATE INDEX idx_committee_period ON committee(period_number);
CREATE INDEX idx_committee_parent ON committee(parent_id);

-- Who sits on a committee **now** (at the registry's snapshot date, which
-- `committee.period_number`'s registry records in build_meta). One row per seat.
-- `person_id` joins to the shared person entity (EXT-2); a member the roster
-- does not hold keeps their name label only, as elsewhere (SCR-5).
CREATE TABLE committee_member (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    committee_id TEXT NOT NULL REFERENCES committee(id),
    person_id    TEXT REFERENCES person(person_id),
    name         TEXT,
    role         TEXT,                   -- chair | deputy-chair | member | other
    role_label   TEXT,                   -- the upstream Hungarian title
    faction_id   INTEGER REFERENCES faction(id),
    faction_name TEXT,
    governing    INTEGER,                -- held the seat for a governing party
    ord          INTEGER
);
CREATE INDEX idx_committee_member_committee ON committee_member(committee_id);
CREATE INDEX idx_committee_member_person ON committee_member(person_id);

-- Every **dated** committee term: a membership span or an office span, with the
-- reason it ended and whom the holder replaced. This is the historical record
-- the snapshot above cannot be — it holds the people who already left — and the
-- two are unioned to answer "was this person ever on this committee".
CREATE TABLE committee_term (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    committee_id TEXT NOT NULL REFERENCES committee(id),
    person_id    TEXT REFERENCES person(person_id),
    name         TEXT,
    kind         TEXT,                   -- membership | office
    role         TEXT,                   -- chair | deputy-chair | member | other
    role_label   TEXT,
    faction_name TEXT,
    date_start   TEXT,
    date_end     TEXT,
    reason       TEXT,                   -- why it ended ("államtitkári kinevezés")
    replacing    TEXT                    -- whom the holder took over from
);
CREATE INDEX idx_committee_term_committee ON committee_term(committee_id);
CREATE INDEX idx_committee_term_person ON committee_term(person_id);

-- One row per meeting held. A meeting with no published minutes keeps its row:
-- that a committee met and left no record is itself the finding, and the list
-- says so rather than hiding it.
CREATE TABLE committee_meeting (
    id            TEXT PRIMARY KEY,      -- Felicitas ülésId
    committee_id  TEXT NOT NULL REFERENCES committee(id),
    period_number INTEGER REFERENCES electoral_period(number),
    number        INTEGER,               -- running number within the term
    number_in_year TEXT,                 -- "4/2026"
    held_at       TEXT,                  -- ISO datetime
    kind          TEXT,                  -- nyilvános | zárt | …
    quorum        TEXT,                  -- "Határozatképes" / "Határozatképtelen"
    duration_s    INTEGER,
    minutes_url   TEXT                   -- the jegyzőkönyv PDF, linked not mirrored
);
CREATE INDEX idx_committee_meeting_committee ON committee_meeting(committee_id);
CREATE INDEX idx_committee_meeting_period ON committee_meeting(period_number);
CREATE INDEX idx_committee_meeting_date ON committee_meeting(held_at);

-- The irományok a committee **dealt with** (`role` = 'discussed', with the
-- committee's stage on it and the date it was referred there) and those it
-- **tabled** itself (`role` = 'own' for its own motions, 'motion' for the
-- reports and unified proposals it filed on other people's bills). One table
-- because both are "this committee and this document", and the list page shows
-- them as two tabs of one section.
-- `bill_id` is the upstream iromány id, resolved to a held `bill` at query time.
CREATE TABLE committee_document (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    committee_id  TEXT NOT NULL REFERENCES committee(id),
    period_number INTEGER REFERENCES electoral_period(number),
    role          TEXT,                  -- discussed | own | motion
    bill_id       TEXT,                  -- upstream iromanyId (joins to bill.id when held)
    bill_number   TEXT,                  -- "T/570"
    title         TEXT,
    doc_type      TEXT,                  -- "Összegző jelentés", "Egységes javaslat", …
    status        TEXT,                  -- the committee's stage on it
    referred_at   TEXT,
    text_url      TEXT,                  -- the document PDF on parlament.hu
    sponsors      TEXT                   -- JSON [{personID, name}] as recorded
);
CREATE INDEX idx_committee_document_committee ON committee_document(committee_id);
CREATE INDEX idx_committee_document_bill ON committee_document(bill_id);
CREATE INDEX idx_committee_document_period ON committee_document(period_number);

-- The meetings that are SCHEDULED but have not happened — the committee-side
-- counterpart of the plenary's order paper (NR-1). State, not history: the
-- source only ever states the current schedule, so each load replaces the
-- cycle's rows wholesale and nothing here is kept once the meeting is held
-- (it reappears as a `committee_meeting`, with its minutes).
CREATE TABLE committee_upcoming (
    id            TEXT PRIMARY KEY,      -- Felicitas meghívó/ülés id
    committee_id  TEXT REFERENCES committee(id),
    period_number INTEGER REFERENCES electoral_period(number),
    committee_name TEXT,                 -- as scheduled (a body we may not hold)
    starts_on     TEXT,                  -- ISO date
    starts_at     TEXT,                  -- "10:30", as published
    venue         TEXT,
    cancelled     INTEGER DEFAULT 0      -- upstream marks a dropped sitting
);
CREATE INDEX idx_committee_upcoming_date ON committee_upcoming(starts_on);
CREATE INDEX idx_committee_upcoming_period ON committee_upcoming(period_number);

-- --- The minutes themselves (BIZ-15) ---------------------------------------
-- `committee_meeting.minutes_url` links the jegyzőkönyv PDF; these tables hold
-- what is *inside* it. Committee debate exists nowhere else — the plenary has a
-- transcript API behind it, committee work has only these documents — so this
-- is the one part of the corpus that is parsed out of PDFs rather than read
-- from a feed, and every row carries the sitting it came from so a re-ingest
-- replaces a meeting's minutes wholesale (ING-4).
--
-- A meeting whose minutes could not be read keeps a row here carrying `error`,
-- for the same reason a meeting that published none keeps its row in
-- `committee_meeting` (BIZ-9): "we could not read this" and "there is nothing
-- to read" are different findings and the page says which.
CREATE TABLE committee_minutes (
    meeting_id      TEXT PRIMARY KEY REFERENCES committee_meeting(id),
    committee_id    TEXT REFERENCES committee(id),
    period_number   INTEGER REFERENCES electoral_period(number),
    url             TEXT,                -- the source PDF, linked never mirrored
    registry_number TEXT,                -- "Ikt. sz.: TAB-43/34-2/2026."
    meeting_label   TEXT,                -- the year's numbering, "TAB-16/2026"
    term_label      TEXT,                -- the term's, "TAB-16/2026-2030"
    committee_label TEXT,                -- the committee as the cover names it
    venue           TEXT,
    held_on         TEXT,                -- the date the COVER states (local)
    weekday         TEXT,
    opened_at       TEXT,                -- "14:07"
    closed_at       TEXT,
    closed_session  INTEGER,             -- a wholly or partly closed sitting
    speeches        INTEGER,
    speakers        INTEGER,
    chars           INTEGER,
    error           TEXT                 -- why it could not be read, if it could not
);
CREATE INDEX idx_committee_minutes_committee ON committee_minutes(committee_id);
CREATE INDEX idx_committee_minutes_period ON committee_minutes(period_number);

-- The sitting's proposed agenda, as the document prints it. `bill_id` is the
-- upstream iromány id resolved from the printed number at load time, so a point
-- about a bill this deployment holds links to it and the rest stay labels
-- (SCR-5) — the same late binding `committee_document` uses (BIZ-11).
CREATE TABLE committee_minutes_item (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id  TEXT NOT NULL REFERENCES committee_minutes(meeting_id),
    ord         INTEGER,
    ordinal     INTEGER,                 -- the number the document gives it
    title       TEXT,
    bill_number TEXT,                    -- "T/405"
    bill_id     TEXT,                    -- joins to bill.id when held
    notes       TEXT                     -- JSON [str] — submitters, procedural basis
);
CREATE INDEX idx_committee_minutes_item_meeting ON committee_minutes_item(meeting_id);

-- Who was in the room, in the categories the document itself uses. A committee
-- attendance record exists nowhere else in the corpus: `committee_member` says
-- who holds a seat, this says who turned up — and who sent a proxy to whom,
-- which is how a committee of twenty votes with eleven people in it.
CREATE TABLE committee_minutes_person (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id     TEXT NOT NULL REFERENCES committee_minutes(meeting_id),
    role           TEXT,                 -- chair | present | proxy | staff | guest
    person_id      TEXT REFERENCES person(person_id),
    name           TEXT,
    faction_name   TEXT,
    title          TEXT,                 -- the office a guest holds
    org            TEXT,                 -- and the body they hold it in
    proxy_person_id TEXT REFERENCES person(person_id),
    proxy_name     TEXT,                 -- who holds the absent member's vote
    ord            INTEGER
);
CREATE INDEX idx_committee_minutes_person_meeting
    ON committee_minutes_person(meeting_id);
CREATE INDEX idx_committee_minutes_person_person
    ON committee_minutes_person(person_id);

-- The headings the debate runs under, in document order. They are the table of
-- contents' entries found again in the body, so a speech can say which agenda
-- point it was made under without the document ever stating it.
CREATE TABLE committee_minutes_section (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id TEXT NOT NULL REFERENCES committee_minutes(meeting_id),
    ord        INTEGER,
    title      TEXT,
    level      INTEGER,                  -- 0 an agenda point, 1 a stage within one
    page       INTEGER,
    preamble   TEXT,                     -- text under the heading before anyone spoke
    speeches   INTEGER
);
CREATE INDEX idx_committee_minutes_section_meeting
    ON committee_minutes_section(meeting_id);

-- One row per contribution. Deliberately NOT the plenary `speech` table: these
-- have no upstream uid, no media offsets, no sentence segmentation and no
-- agenda-item FK, and putting them in `speech` would silently change the
-- denominator of every statistic the site already publishes (STAT-1). A
-- committee speech is a different object with a different provenance, and it
-- lives in a table of its own so nothing that counts plenary speeches has to
-- learn about it.
CREATE TABLE committee_speech (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id    TEXT NOT NULL REFERENCES committee_minutes(meeting_id),
    committee_id  TEXT REFERENCES committee(id),
    period_number INTEGER REFERENCES electoral_period(number),
    ord           INTEGER,               -- position in the sitting
    section_ord   INTEGER,               -- the heading it falls under
    person_id     TEXT REFERENCES person(person_id),
    name          TEXT,
    faction_name  TEXT,
    role          TEXT,                  -- the office the document gives them
    org           TEXT,
    chair         INTEGER,               -- spoken from the chair
    continued     INTEGER,               -- the same speaker carrying on past a heading
    text          TEXT
);
CREATE INDEX idx_committee_speech_meeting ON committee_speech(meeting_id);
CREATE INDEX idx_committee_speech_person ON committee_speech(person_id);
CREATE INDEX idx_committee_speech_committee ON committee_speech(committee_id);

-- FTS5 over committee speech text (SEA-14), the committee counterpart of
-- `sentence_fts`: the same tokenizer, so a query folds and prefix-matches
-- exactly as it does on the plenary. Indexed per SPEECH, not per sentence —
-- the minutes carry no sentence segmentation, and a hit opens the speech's
-- anchor in the jegyzőkönyv (`#sp-<ord>`), which is the finest address a
-- committee record has.
CREATE VIRTUAL TABLE committee_speech_fts USING fts5(
    text,
    content = 'committee_speech',
    content_rowid = 'id',
    tokenize = "unicode61 remove_diacritics 2"
);
CREATE TRIGGER committee_speech_ai AFTER INSERT ON committee_speech BEGIN
    INSERT INTO committee_speech_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER committee_speech_ad AFTER DELETE ON committee_speech BEGIN
    INSERT INTO committee_speech_fts(committee_speech_fts, rowid, text)
        VALUES('delete', old.id, old.text);
END;
CREATE TRIGGER committee_speech_au AFTER UPDATE ON committee_speech BEGIN
    INSERT INTO committee_speech_fts(committee_speech_fts, rowid, text)
        VALUES('delete', old.id, old.text);
    INSERT INTO committee_speech_fts(rowid, text) VALUES (new.id, new.text);
END;

-- --- Recordings (BIZ-16) ---------------------------------------------------
-- The House streams committee meetings to its own YouTube channel. There is no
-- id shared with the committee registry and nothing in a video's metadata names
-- the meeting, so the **title** is the whole of the join: it carries the date
-- and the body, and the loader matches on those. A video that matches a body
-- but no meeting keeps its row with `meeting_id` NULL — the recording exists
-- whether or not the registry has caught up, and an eseti bizottság is streamed
-- before its meetings are published.
CREATE TABLE committee_video (
    video_id        TEXT PRIMARY KEY,    -- the YouTube id
    committee_id    TEXT REFERENCES committee(id),
    meeting_id      TEXT REFERENCES committee_meeting(id),
    period_number   INTEGER REFERENCES electoral_period(number),
    kind            TEXT,                -- committee | plenary | other
    title           TEXT,                -- as the channel titles it
    committee_label TEXT,                -- the body the title names
    url             TEXT,
    thumbnail       TEXT,
    held_on         TEXT,                -- the date IN THE TITLE (the sitting's)
    published_at    TEXT,                -- when the video went up
    duration_s      INTEGER,
    views           INTEGER,
    continued       INTEGER,             -- the second stream of one long sitting
    description     TEXT
);
CREATE INDEX idx_committee_video_committee ON committee_video(committee_id);
CREATE INDEX idx_committee_video_meeting ON committee_video(meeting_id);
CREATE INDEX idx_committee_video_date ON committee_video(held_on);

-- --- Reports on bills (BIZ-36) ----------------------------------------------
-- What a committee decided on each amendment point of a bill, read out of the
-- PDF it files (the scraper's `committee-reports` stage): the detailed debate's
-- report ('debate') and the summary report on the committees' own amendments
-- ('summary'). The House publishes these decisions nowhere else.
--
-- Keyed by the ids of `bill` and `committee` WITHOUT foreign keys, for the
-- reason the law-change tables are: both parents are deleted and re-inserted on
-- their own schedules, and these rows come from a file of their own. Every
-- table carries what a reload deletes it by.
CREATE TABLE committee_report (
    id             TEXT PRIMARY KEY,     -- the report's own iromanyId
    bill_id        TEXT NOT NULL,        -- the bill it is about (bill.id)
    period_number  INTEGER,
    bill_number    TEXT,                 -- "T/950"
    number         TEXT,                 -- "950/272", as bill_motion.bill_number
    number_sort    INTEGER,
    kind           TEXT,                 -- debate | summary
    committee_id   TEXT,                 -- committee.id
    committee_name TEXT,
    submitted_date TEXT,
    url            TEXT,
    role           TEXT,                 -- "Kijelölt bizottság", "Vitához kapcsolódó bizottság"…
    role_ref       TEXT,                 -- the house rule it acted under
    filed_by       TEXT,
    filed_by_role  TEXT,                 -- elnök | alelnök
    closed_on      TEXT,                 -- the day it closed the debate
    -- What it says it did; NULL where it says nothing about it.
    own_proposal   INTEGER,              -- put forward changes of its own
    proposal_note  TEXT,                 -- whose idea they were, in the report's words
    own_motion     INTEGER,              -- filed the amendment carrying what it supported
    overreaching   INTEGER,              -- a túlterjeszkedő módosító javaslat among them
    no_amendments  INTEGER,              -- there was no MP's amendment to judge
    no_position    INTEGER,              -- there was, and it took no position
    opinion        TEXT,                 -- its opinion of the bill, paragraphs
    minority       INTEGER,              -- a minority opinion is attached…
    minority_page  INTEGER,              -- …from this page of the PDF
    scan           INTEGER DEFAULT 0,    -- a paper filing: OCR text, no markup
    unread         INTEGER DEFAULT 0,    -- decisions it has that no point was read for
    error          TEXT                  -- why it could not be read, if it could not
);
CREATE INDEX idx_committee_report_bill ON committee_report(bill_id);
CREATE INDEX idx_committee_report_committee ON committee_report(committee_id);
CREATE INDEX idx_committee_report_period ON committee_report(period_number);

-- The sitting day(s) a report was made on, local dates. The registry links a
-- report to no sitting; body and day are the join.
CREATE TABLE committee_report_day (
    report_id      TEXT NOT NULL,
    period_number  INTEGER,
    committee_id   TEXT,
    day            TEXT NOT NULL,
    PRIMARY KEY (report_id, day)
);
CREATE INDEX idx_committee_report_day_sitting ON committee_report_day(committee_id, day);

CREATE TABLE committee_report_point (    -- one amendment point judged
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id      TEXT NOT NULL,
    period_number  INTEGER,
    ord            INTEGER NOT NULL,
    point          TEXT,                 -- its number in the background material ("91")
    target         TEXT,                 -- "2. § (1) bekezdés - Atv. 46. § (4) bekezdés"
    kind           TEXT,                 -- módosítás | kiegészítés | elhagyás
    -- supported | modified (upheld with changes) | rejected | inadmissible (against
    -- the House rules, so not judged on its substance) | other
    committee_position  TEXT,
    -- agrees | disagrees | absent | other; NULL where the report has no such row
    presenter_position  TEXT,            -- the bill's submitter
    government_position TEXT,            -- the Government's representative
    other_json     TEXT,                 -- {who: words} of the 'other' ones
    segments_json  TEXT,                 -- [[op, text], …], op eq|ins|del; NULL for a scan
    notes_json     TEXT,                 -- the notes printed under it
    related_json   TEXT,                 -- the points it hangs together with
    page           INTEGER               -- the PDF's page it starts on, from 1
);
CREATE INDEX idx_committee_report_point_report ON committee_report_point(report_id, ord);

CREATE TABLE committee_report_point_ref (  -- the motion point(s) it is
    point_id       INTEGER NOT NULL,
    period_number  INTEGER,
    ord            INTEGER,
    motion_number  TEXT NOT NULL,        -- "950/162", as bill_motion.bill_number
    motion_point   TEXT                  -- "1"
);
CREATE INDEX idx_committee_report_point_ref_point ON committee_report_point_ref(point_id);

CREATE TABLE committee_report_point_sponsor (
    point_id       INTEGER NOT NULL,
    period_number  INTEGER,
    ord            INTEGER,
    name           TEXT,
    person_id      TEXT,                 -- person.person_id, where we hold them
    committee_id   TEXT,                 -- a committee's own amendment
    is_committee   INTEGER DEFAULT 0,
    faction        TEXT                  -- as printed: the faction of the day
);
CREATE INDEX idx_committee_report_point_sponsor_point
    ON committee_report_point_sponsor(point_id);
CREATE INDEX idx_committee_report_point_sponsor_person
    ON committee_report_point_sponsor(person_id);
-- --- End of reports on bills ------------------------------------------------

-- ---------------------------------------------------------------------------
-- NER/NEL stage (§10): named entities recognized in transcript sentences, and the
-- subset of them linked out. `entity` is one row per mention (its char span in the
-- sentence, for inline linking), tagged `kind` with the NER label — every label the
-- model emits is stored, so the corpus keeps a complete entity layer, but only
-- PER/ORG are ever resolved and rendered. `entity_link` resolves each distinct
-- normalized PER/ORG name to an ordered set of destinations, once (loader-derived).
-- ---------------------------------------------------------------------------
CREATE TABLE entity (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sentence_id INTEGER NOT NULL REFERENCES sentence(id),
    entity_key  TEXT NOT NULL,     -- normalized (lemma-joined) name; joins entity_link
    surface     TEXT NOT NULL,     -- exact text as it appears in the sentence
    char_start  INTEGER,
    char_end    INTEGER,
    -- NER label: 'PER' (person) | 'ORG' (institution) | 'LOC' (place) | 'MISC'.
    -- Only PER/ORG join entity_link; LOC/MISC are stored for analysis and never
    -- shown — read paths filter on app.nlp.LINKABLE_LABELS.
    kind        TEXT NOT NULL DEFAULT 'PER'
);
CREATE INDEX idx_entity_sentence ON entity(sentence_id);
CREATE INDEX idx_entity_key ON entity(entity_key);

-- One resolved link-set per distinct name (normalized key). Written by the
-- K-Monitor resolver (app/kmonitor.py) after gathering Wikidata candidates
-- (app/wikidata.py). `links_json` is an ORDERED list of destinations —
-- `[{type, url|person_id, label, description, wikidata_id}]` with
-- `type ∈ {profile, kmonitor, wikipedia}` — K-Monitor first (the primary target),
-- Wikipedia only as a fallback when no K-Monitor tag matched, and the internal MP
-- profile first of all when the name is a known representative. `ambiguous` marks a
-- name that resolved to more than one candidate in its chosen source (the UI shows
-- the alternatives as separate badges, ordered by probability). A key with no
-- destination at all is simply not written (so it isn't re-linked).
CREATE TABLE entity_link (
    entity_key      TEXT PRIMARY KEY,
    kind            TEXT,          -- 'PER' | 'ORG'
    ambiguous       INTEGER DEFAULT 0,
    links_json      TEXT,          -- ordered JSON list of destinations (see above)
    resolved_at     TEXT
);

-- ---------------------------------------------------------------------------
-- Derived / statistics tables (§4.2) — rebuilt by the loader each ingest (REP-7)
-- ---------------------------------------------------------------------------

CREATE TABLE person_stats (
    person_id       TEXT NOT NULL REFERENCES person(person_id),
    period_number   INTEGER,             -- NULL row = all periods combined
    speech_count    INTEGER DEFAULT 0,
    speaking_seconds REAL DEFAULT 0,
    sentence_count  INTEGER DEFAULT 0,
    PRIMARY KEY (person_id, period_number)
);

CREATE TABLE faction_stats (
    faction_id      INTEGER NOT NULL REFERENCES faction(id),
    period_number   INTEGER,
    speech_count    INTEGER DEFAULT 0,
    speaking_seconds REAL DEFAULT 0,
    mp_count        INTEGER DEFAULT 0,
    PRIMARY KEY (faction_id, period_number)
);

-- Speeches per sitting, per person (REP-3 trend chart over time).
CREATE TABLE person_session_stats (
    person_id     TEXT NOT NULL REFERENCES person(person_id),
    session_id    TEXT NOT NULL REFERENCES session(id),
    date          TEXT,
    speech_count  INTEGER DEFAULT 0,
    speaking_seconds REAL DEFAULT 0,
    PRIMARY KEY (person_id, session_id)
);

-- Free-form key/value provenance + build metadata for operators (SCR-3).
CREATE TABLE build_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- The span of `sentence.id` each electoral cycle occupies — a *search accelerator*,
-- never a source of truth (SEA-1).
--
-- The loader writes a cycle's sittings together, so each cycle's sentences land in
-- one contiguous, ascending block of ids. That makes a cycle filter expressible as
-- a **rowid range on `sentence_fts`**, which FTS5 pushes down into the doclist scan.
-- Without it, `sp.period_number = 43` can only be checked by fetching the
-- `sentence` and `speech` rows behind every single match — millions of B-tree
-- probes to discard >99% of them, since one cycle is a small slice of the corpus.
-- Measured on the 10-cycle corpus, the range takes a cycle-scoped search of a
-- common term from ~380 ms to ~47 ms, and a very common one from ~4.3 s to ~240 ms.
--
-- Because the range is only ever ANDed *alongside* the exact `period_number`
-- predicate (never in place of it), it cannot change a result — at worst it stops
-- helping. That matters: contiguity is an artifact of load order, not an invariant.
-- An `--update` that appends a sitting to an older cycle would interleave ids, and
-- the range simply widens into a looser (still correct) bound on the next rebuild.
--
-- Only cycles that actually have sentences get a row, and the reader applies the
-- range only when *every* cycle it was asked for is present — a cycle missing here
-- has an unknown span, so nothing can be bounded and the query falls back to the
-- predicate alone. A DB built before this table existed does the same.
CREATE TABLE period_sentence_range (
    period_number INTEGER PRIMARY KEY REFERENCES electoral_period(number),
    first_id      INTEGER NOT NULL,   -- MIN(sentence.id) in this cycle
    last_id       INTEGER NOT NULL    -- MAX(sentence.id) in this cycle
);

-- Per-file load bookkeeping for the *incremental* update path (`--update`).
-- Records the (mtime, size) of every processed JSON the DB was last built/updated
-- from, keyed by basename, so an update reloads only the sittings/registries whose
-- source file actually changed since — instead of a full rebuild (SCR-2). A full
-- `build_database` reseeds every row; a DB built before this table existed simply
-- triggers one more full rebuild to seed the baseline.
CREATE TABLE load_state (
    name  TEXT PRIMARY KEY,   -- processed-file basename, e.g. "43007-session.json"
    mtime REAL NOT NULL,
    size  INTEGER NOT NULL
);

-- Per-sitting topical term frequencies for the word cloud (WCLOUD-2), precomputed
-- at load time so the expensive lemmatization / entity extraction never runs at
-- request time. A `word` is a HuSpaCy lemma (inflected forms collapsed) or a
-- multi-word named entity; `kind` is 'entity' for recognized named entities,
-- 'unknown' for a lower-case form the Hunspell dictionary could not confirm as a
-- lemma (counted in the cloud, kept out of the new-words list), 'participle' for a
-- lemmatizer's past participle that is also a finite verb (likewise), else 'term'. The
-- words are normalized through the dictionary when written (WCLOUD-7,
-- app/morph.py), so lemmas and regex tokens share one vocabulary. The endpoint
-- reads these rows as the per-day term frequency, and the corpus-side
-- `word_doc_freq`/`word_doc_total` below are derived from this table.
CREATE TABLE session_word_count (
    session_id TEXT NOT NULL REFERENCES session(id),
    word       TEXT NOT NULL,
    count      INTEGER NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'term',
    PRIMARY KEY (session_id, word)
) WITHOUT ROWID;

-- Which extractor produced each sitting's `session_word_count` rows, and which
-- normalization they went through (WCLOUD-7). `model` is the HuSpaCy model name
-- or 'regex'; it decides whether the words are lemmas (repairable) or surface
-- tokens, and its per-model tally is reported in /meta as
-- `build.wordcloud_models` — so an archive silently falling back to the regex
-- tokenizer shows up there instead of only in the clouds.
CREATE TABLE session_word_model (
    session_id TEXT PRIMARY KEY,
    model      TEXT NOT NULL,
    norm       TEXT NOT NULL
) WITHOUT ROWID;

-- Per-cycle word document-frequency for the sitting-day word cloud (WCLOUD-2):
-- how many sitting days in a period contain a given (lemmatized, stop-word-
-- filtered) word. Lets the word cloud rank by TF·IDF — words frequent on one day
-- but rare across the cycle — rather than raw frequency, so each day's cloud
-- surfaces what is *distinctive* about that day. Derived from session_word_count
-- and rebuilt with the other aggregates (REP-7).
CREATE TABLE word_doc_freq (
    period_number INTEGER NOT NULL,
    word          TEXT NOT NULL,
    doc_count     INTEGER NOT NULL,   -- # of sitting days in the period with the word
    PRIMARY KEY (period_number, word)
) WITHOUT ROWID;

-- N for the IDF: number of sitting days per period that contributed any words.
CREATE TABLE word_doc_total (
    period_number INTEGER PRIMARY KEY,
    n_docs        INTEGER NOT NULL
);

-- The first sitting day, chronologically and across ALL electoral cycles, on
-- which each lemmatized word / named entity was ever spoken in the chamber
-- (NEW-1). Derived purely from session_word_count + session dates: one row per
-- distinct word, pointing at the earliest session (by date, then id for a
-- same-day tie) that contains it. Lets each sitting-day page surface the words
-- that *debuted* there — never said before in parliament, previous cycles
-- included. No FK to session (like word_doc_freq): it is rebuilt wholesale, so
-- it never blocks an idempotent per-session re-ingest.
CREATE TABLE word_first_seen (
    word       TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    date       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'term'
) WITHOUT ROWID;
CREATE INDEX idx_word_first_seen_session ON word_first_seen(session_id);

-- Per-speech readability + lexical diversity (READ-1..7), precomputed at load
-- time (app/readability.py, saphes) so nothing is measured at request time.
-- One row per *measurable* speech: procedural/chairing speeches (STAT-1) are
-- excluded, as is anything under the minimum-length floor, so a missing row means
-- "not measurable", never "zero".
--
-- The readability half (LIX/RIX and its A/B/C counts) needs no model — it is
-- computed from the transcript's own sentences, with the speaker attribution and
-- the stenographer's stage directions stripped. The diversity half (TTR/MATTR)
-- needs LEMMAS, so it is filled only when a HuSpaCy lemmatizer was reachable;
-- `lemma_model` records which one (NULL = readability only). `mattr` is NULL for
-- a speech shorter than the sliding window, because plain TTR is not comparable
-- across lengths and must not masquerade as MATTR.
CREATE TABLE speech_metrics (
    speech_id    TEXT PRIMARY KEY REFERENCES speech(uid),
    session_id   TEXT NOT NULL REFERENCES session(id),
    -- readability (surface forms — word length is the signal)
    lix          REAL,      -- A/B + 100*C/A
    rix          REAL,      -- C/B
    words        INTEGER,   -- A
    sentences    INTEGER,   -- B
    long_words   INTEGER,   -- C (longer than the calibrated threshold)
    avg_sentence REAL,      -- A/B, words per sentence
    long_share   REAL,      -- C/A, the share of long words
    -- lexical diversity (lemmas — surface variation is morphology, not vocabulary)
    ttr          REAL,
    mattr        REAL,      -- NULL when the speech is shorter than the window
    types        INTEGER,
    tokens       INTEGER,
    lemma_model  TEXT       -- HuSpaCy model behind ttr/mattr; NULL = none reachable
);
CREATE INDEX idx_speech_metrics_session ON speech_metrics(session_id);

-- Corpus-relative cut points for the metrics above (READ-6). Björnsson's LIX
-- difficulty labels are calibrated for Swedish prose at long-word threshold 6 and
-- are meaningless at the Hungarian threshold, so a speech is banded against the
-- distribution of every measured speech instead: "nehéz" means harder to read
-- than 80% of what is said in this House. Storing the cut points (rather than a
-- per-speech percentile) keeps an incremental update cheap — nothing has to be
-- re-ranked to answer a request, and the API derives the band on read.
CREATE TABLE metric_distribution (
    metric TEXT NOT NULL,      -- 'lix' | 'mattr'
    q      INTEGER NOT NULL,   -- percentile (10, 20, … 90)
    value  REAL NOT NULL,      -- the score at that percentile
    n      INTEGER,            -- speeches behind the distribution
    PRIMARY KEY (metric, q)
) WITHOUT ROWID;

-- CAP policy topics, one row per classified paragraph (TOPIC-1..7). Written by
-- `loader.rebuild_speech_topics` from the ParlaCAP classifier (app/parlacap.py).
--
-- Stored RAW, at paragraph granularity, with no threshold applied: the confidence
-- cut that decides which paragraphs count is a presentation policy applied on read
-- (`parlacap.aggregate`, PARLAMONITOR_PARLACAP_THRESHOLD), so the operator can
-- retune it with a restart instead of a reclassification. Speech-level topics are
-- likewise derived on read rather than stored, for the same reason — there is no
-- `speech_topic` table on purpose.
--
-- Only non-procedural speeches are classified (STAT-1): the model reads a chairing
-- announcement as being about whatever bill it names, so those rows are excluded
-- structurally rather than filtered by confidence.
CREATE TABLE speech_topic (
    speech_id    TEXT NOT NULL REFERENCES speech(uid),
    -- 0-based ordinal of the classified BLOCK within the speech, not the source
    -- paragraph: `sentence.paragraph` means something different in each electoral
    -- cycle (real paragraphs in 42-43, NULL in 41, source line breaks in 39-40),
    -- so blocks are assembled to a word budget that prefers paragraph boundaries
    -- where they are real. See `parlacap.build_blocks`.
    block        INTEGER NOT NULL,
    paragraph    INTEGER,           -- source sentence.paragraph the block starts at
    session_id   TEXT NOT NULL REFERENCES session(id),
    label        TEXT NOT NULL,     -- CAP major topic name, or 'Other'
    score        REAL NOT NULL,     -- top-1 softmax probability
    -- The block's second-best label. Not read by the UI (the speech panel shows the
    -- competing topics from the aggregate instead), kept because it is the cheap
    -- half of a calibration audit: how often the right answer was ranked second.
    runner_up    TEXT,
    runner_score REAL,
    words        INTEGER NOT NULL,  -- aggregation weight: a speech is about what
                                    -- it spends its words on, not its blocks
    PRIMARY KEY (speech_id, block)
) WITHOUT ROWID;

CREATE INDEX idx_speech_topic_session ON speech_topic(session_id);
-- Serves the label-first queries the future filters/aggregations will want
-- (§10: per-person topic profiles, topic search facets).
CREATE INDEX idx_speech_topic_label ON speech_topic(label);

-- The same, for irományok (TOPIC-8). Written by `loader.rebuild_bill_topics` from
-- the text of the document the iromány links to (`text_url`), mirrored and
-- extracted by the scraper's optional `documents` stage (DOC-1).
--
-- Everything about the contract matches `speech_topic` above, deliberately: raw
-- per-block predictions, no threshold baked in, the document-level topic derived
-- on read by the same `parlacap.aggregate`. What differs is only where the blocks
-- came from — an iromány has no sentence table, so its paragraphs are recovered
-- from the extracted PDF layout (`parlacap.build_text_blocks`).
--
-- `block` is an ordinal within the document, not a page or a source paragraph.
-- The table is absent on a DB built before this pass, and empty on one whose
-- build had neither the shipped cache nor a document store — both are ordinary
-- states that hide the badge rather than break the page.
CREATE TABLE bill_topic (
    bill_id      TEXT NOT NULL REFERENCES bill(id),
    block        INTEGER NOT NULL,
    paragraph    INTEGER,           -- recovered paragraph the block starts at
    period_number INTEGER,          -- the iromány's cycle, for scoped rebuilds
    label        TEXT NOT NULL,     -- CAP major topic name, or 'Other'
    score        REAL NOT NULL,     -- top-1 softmax probability
    runner_up    TEXT,
    runner_score REAL,
    words        INTEGER NOT NULL,  -- aggregation weight
    PRIMARY KEY (bill_id, block)
) WITHOUT ROWID;

CREATE INDEX idx_bill_topic_period ON bill_topic(period_number);
CREATE INDEX idx_bill_topic_label ON bill_topic(label);

-- ---------------------------------------------------------------------------
-- Portfolios (tárcák) — the government side of the corpus (§6C)
-- ---------------------------------------------------------------------------
-- Derived tables, rebuilt wholesale by the loader from rows the other modules
-- already wrote (EXT-2): no new scraping and no source of their own. The tárca a
-- label names comes from `app/portfolios.py`, the one place that says which of
-- the corpus's four label spaces means which tárca (MIN-3).

CREATE TABLE portfolio (
    slug TEXT PRIMARY KEY,     -- stable id, used in URLs
    name TEXT NOT NULL,        -- canonical Hungarian name
    kind TEXT NOT NULL,        -- ministry | pm | no-portfolio | other | body
    ord  INTEGER               -- display order (by corpus weight) within a kind
);

-- Every corpus label that resolved to a tárca, materialised so the mapping is
-- auditable in the database itself and not only in the code (TRUST-1).
CREATE TABLE portfolio_alias (
    label          TEXT PRIMARY KEY,   -- the label as the corpus writes it
    portfolio_slug TEXT NOT NULL REFERENCES portfolio(slug)
);

-- An iromány's link to a tárca. `role` says in which direction:
--   'answered'  — the tárca answered this kérdés/interpelláció (bill_event)
--   'submitted' — the government laid it before the House through this tárca
-- (MIN-4's 'addressed' role is not populated yet — see MIN-10a.)
CREATE TABLE portfolio_bill (
    portfolio_slug TEXT NOT NULL REFERENCES portfolio(slug),
    bill_id        TEXT NOT NULL REFERENCES bill(id),
    role           TEXT NOT NULL,
    label          TEXT,               -- the label this link was resolved from
    event_date     TEXT,               -- when the tárca acted: answered / submitted
    -- The cycle this link *happened in*, derived from `event_date` — NOT the cycle
    -- the parent iromány is filed under. parlament.hu re-lists an iromány that is
    -- still in progress under the new cycle, so a bill the government submitted in
    -- 2024 comes back as a cycle-43 row; counted by the parent's cycle, a ministry
    -- abolished in 2026 reappears in the 2026 listing on the strength of a document
    -- it filed two years earlier. Falls back to the parent's cycle when the link
    -- carries no date of its own.
    period_number  INTEGER,
    PRIMARY KEY (portfolio_slug, bill_id, role)
) WITHOUT ROWID;
CREATE INDEX idx_portfolio_bill_bill ON portfolio_bill(bill_id);
CREATE INDEX idx_portfolio_bill_period
    ON portfolio_bill(portfolio_slug, role, period_number);

-- A plenary speech given in one of the tárca's offices (speech.speaker_office).
CREATE TABLE portfolio_speech (
    portfolio_slug TEXT NOT NULL REFERENCES portfolio(slug),
    speech_uid     TEXT NOT NULL REFERENCES speech(uid),
    PRIMARY KEY (portfolio_slug, speech_uid)
) WITHOUT ROWID;
CREATE INDEX idx_portfolio_speech_speech ON portfolio_speech(speech_uid);

-- Who held the tárca's offices and when — the office-holder registry's terms
-- (REP-2a) filed under the tárca they belong to.
CREATE TABLE portfolio_office (
    portfolio_slug TEXT NOT NULL REFERENCES portfolio(slug),
    person_id      TEXT NOT NULL REFERENCES person(person_id),
    title          TEXT NOT NULL,
    category       TEXT,
    date_start     TEXT,
    date_end       TEXT
);
CREATE INDEX idx_portfolio_office_slug ON portfolio_office(portfolio_slug);
CREATE INDEX idx_portfolio_office_person ON portfolio_office(person_id);

-- ---------------------------------------------------------------------------
-- Settlement mentions — the Települések module (§6D)
--
-- The gazetteer itself is a **snapshot of the official register** (Nemzeti
-- Választási Iroda, the same source as the constituency lookup — TEL-5), stored
-- rather than fetched per request so the map, the blind-spot counts and the search
-- are all one indexed read (TEL-11). It is a cache like the rest of the DB (DB-3):
-- the loader rebuilds it from the source whenever it can reach it, and keeps the
-- rows it already has when it cannot.
-- ---------------------------------------------------------------------------

CREATE TABLE settlement (
    id          TEXT PRIMARY KEY,   -- "<maz>/<taz>" — the register's own key
    name        TEXT NOT NULL,      -- register spelling, e.g. "Kaposvár"
    name_en     TEXT,
    name_fold   TEXT NOT NULL,      -- accent/case-folded, for the search box (FOLD-1)
    county      TEXT,
    lat         REAL,               -- the register's published centre point; NULL
    lon         REAL,               -- when its county's geometry was unreachable
    electorate  INTEGER,            -- registered voters, the register's own figure
    -- Why this name needs corroboration before a match counts, or NULL when it is
    -- unambiguous (TEL-3). Stored so the policy is auditable in the database and
    -- the methodology note can show it, not only in the code (cf. portfolio_alias).
    ambiguity   TEXT,               -- 'cue' | 'suffix' | NULL
    ambiguity_reason TEXT
);
CREATE INDEX idx_settlement_fold ON settlement(name_fold);
CREATE INDEX idx_settlement_county ON settlement(county);

-- Which single-member constituency (or, for the 23 split settlements, which
-- several) a settlement belongs to. `label` is in the form parlament.hu's MP
-- records use ("Baranya 4. OEVK"), which is what joins to person_mandate /
-- person.constituency — the same join REP-10 makes (EXT-2).
CREATE TABLE settlement_constituency (
    settlement_id TEXT NOT NULL REFERENCES settlement(id),
    label         TEXT NOT NULL,
    number        INTEGER,
    PRIMARY KEY (settlement_id, label)
) WITHOUT ROWID;
CREATE INDEX idx_settlement_constituency_label ON settlement_constituency(label);

-- The 106 single-member constituencies as **territory** — the second binning of the
-- settlement map (§6D TEL-16). `label` is the join key everywhere (the same form
-- parlament.hu's MP records use, so `settlement_constituency`, `person_mandate` and
-- `person.constituency` all meet here), and `boundary` is the office's own polygon
-- generalised for a national view, stored as a GeoJSON ring so the endpoint serves it
-- without touching geometry. NULL boundary = the names are known but the geometry was
-- unreachable, which the endpoint reports as "no constituency binning" rather than as
-- a country with holes in it.
CREATE TABLE constituency (
    id            TEXT PRIMARY KEY,   -- "<maz>/<evk>" — the register's own key
    label         TEXT NOT NULL,      -- "Baranya 4. OEVK"
    number        INTEGER,
    county        TEXT,
    official_name TEXT,               -- the office's name for it, e.g. "Pécs"
    seat          TEXT,
    electorate    INTEGER,            -- registered voters; near-equal by design
    lat           REAL,               -- the office's published centre point
    lon           REAL,
    boundary      TEXT                -- JSON [[lon,lat],…], closed, or NULL
);
CREATE INDEX idx_constituency_label ON constituency(label);

-- Which H3 cell each settlement's centre falls in, one row per offered resolution
-- (§6D TEL-15). Derived from the coordinates, which change only when the register
-- version does, so it is built with the register and never on a request. Absent
-- entirely when the h3 library is not installed, which is what makes the segmented
-- map report itself unavailable rather than fail.
CREATE TABLE settlement_h3 (
    settlement_id TEXT NOT NULL REFERENCES settlement(id),
    resolution    INTEGER NOT NULL,
    cell          TEXT NOT NULL,
    PRIMARY KEY (settlement_id, resolution)
) WITHOUT ROWID;
CREATE INDEX idx_settlement_h3_cell ON settlement_h3(resolution, cell);

-- One row per mention, at **sentence** granularity, so every count on the module's
-- pages opens onto the sentence that produced it — and from there the speech, the
-- speaker and the video moment (TEL-4). `form` distinguishes the inflected proper
-- noun ("Kaposváron") from the demonym ("kaposvári"), which is worth keeping: the
-- two carry slightly different confidence and the methodology note reports the mix.
CREATE TABLE settlement_mention (
    settlement_id TEXT NOT NULL REFERENCES settlement(id),
    sentence_id   INTEGER NOT NULL REFERENCES sentence(id),
    speech_uid    TEXT NOT NULL REFERENCES speech(uid),
    session_id    TEXT NOT NULL REFERENCES session(id),
    period_number INTEGER,
    person_id     TEXT REFERENCES person(person_id),
    surface       TEXT NOT NULL,
    char_start    INTEGER,
    char_end      INTEGER,
    form          TEXT NOT NULL DEFAULT 'name'   -- 'name' | 'demonym'
);
CREATE INDEX idx_settlement_mention_settlement
    ON settlement_mention(settlement_id, period_number);
CREATE INDEX idx_settlement_mention_sentence ON settlement_mention(sentence_id);
CREATE INDEX idx_settlement_mention_session ON settlement_mention(session_id);
CREATE INDEX idx_settlement_mention_person
    ON settlement_mention(person_id, period_number);

-- Precomputed per settlement per cycle (TEL-11). A NULL period row is the
-- all-cycles total, matching person_stats/faction_stats' convention. A settlement
-- with no mentions has **no row**: absence means "never named in scope", which is
-- exactly the blind spot, and the queries left-join so it reads as zero.
CREATE TABLE settlement_stats (
    settlement_id TEXT NOT NULL REFERENCES settlement(id),
    period_number INTEGER,
    mention_count INTEGER DEFAULT 0,
    speech_count  INTEGER DEFAULT 0,
    speaker_count INTEGER DEFAULT 0,
    session_count INTEGER DEFAULT 0,
    first_date    TEXT,
    last_date     TEXT,
    PRIMARY KEY (settlement_id, period_number)
);

-- Who named which settlement, per cycle — the settlement page's speaker ranking
-- and the raw material for TEL-9's two measures.
CREATE TABLE settlement_speaker_stats (
    settlement_id TEXT NOT NULL REFERENCES settlement(id),
    person_id     TEXT NOT NULL REFERENCES person(person_id),
    period_number INTEGER,
    mention_count INTEGER DEFAULT 0,
    PRIMARY KEY (settlement_id, person_id, period_number)
);
CREATE INDEX idx_settlement_speaker_person
    ON settlement_speaker_stats(person_id, period_number);

-- TEL-9: does a representative talk about their own constituency? Two measures,
-- deliberately separate — `own_mentions / mention_count` is **focus** (what share
-- of the places they name are theirs) and `own_named / own_total` is **coverage**
-- (what share of their own settlements they have ever named). A list MP has no
-- constituency and therefore **no row at all**: the measure is omitted, never
-- zeroed (TEL-9), and a missing row is what the API reports as "not applicable".
CREATE TABLE person_settlement_stats (
    person_id     TEXT NOT NULL REFERENCES person(person_id),
    period_number INTEGER NOT NULL,
    constituency  TEXT NOT NULL,     -- the seat the measure is computed against
    mention_count INTEGER DEFAULT 0, -- all settlement mentions by this MP in scope
    own_mentions  INTEGER DEFAULT 0, -- ...of which fall inside their constituency
    own_named     INTEGER DEFAULT 0, -- distinct settlements of theirs ever named
    own_total     INTEGER DEFAULT 0, -- settlements in their constituency
    PRIMARY KEY (person_id, period_number)
);
CREATE INDEX idx_person_settlement_period ON person_settlement_stats(period_number);

-- ---------------------------------------------------------------------------
-- Interjections module (§6E)
-- ---------------------------------------------------------------------------

-- One row per attributed interjection lifted out of a speech's parentheses
-- (INT-2): who shouted, over whose speech, and the words themselves. The
-- interruption exists nowhere else in the record — the heckler has no speech of
-- their own for it — so this table is the only place those words are addressable.
--
-- Everything extracted is stored, including what could not be pinned to a person
-- and what landed inside a chairing speech, so the module's coverage is a number
-- it can report rather than a claim (TRUST-1):
--   * `speaker_id` NULL — the name resolved to nobody, or to several members of
--     the same House (§6E/INT-3 refuses to guess between them);
--   * `target_id`  NULL — the interrupted speech has no identified speaker;
--   * `procedural` 1    — the interrupted speech is the chair running the sitting,
--     so the pair is excluded from the graph and every count, as chairing speeches
--     are from all representative statistics (STAT-1). Left in storage because the
--     rule is exclusion from statistics, never from the record.
CREATE TABLE interjection (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    speech_uid     TEXT NOT NULL REFERENCES speech(uid),   -- the interrupted speech
    session_id     TEXT NOT NULL REFERENCES session(id),
    period_number  INTEGER,
    -- the sentence the carrying parenthetical opens in, so every count on the
    -- module's pages opens onto the transcript and the video moment (INT-7)
    sentence_id    INTEGER REFERENCES sentence(id),
    ord            INTEGER NOT NULL,     -- position within the interrupted speech
    speaker_name   TEXT NOT NULL,        -- the name as the transcript spells it
    speaker_id     TEXT REFERENCES person(person_id),
    target_id      TEXT REFERENCES person(person_id),
    text           TEXT NOT NULL,        -- what was shouted, attribution stripped
    procedural     INTEGER NOT NULL DEFAULT 0
);
-- The graph aggregate: scope by cycle, drop the chairing speeches, group by pair.
CREATE INDEX idx_interjection_graph
    ON interjection(period_number, procedural, speaker_id, target_id);
-- One clicked arrow's interjections, and one person's whole row of them.
CREATE INDEX idx_interjection_pair
    ON interjection(speaker_id, target_id, period_number);
CREATE INDEX idx_interjection_target ON interjection(target_id, period_number);
CREATE INDEX idx_interjection_session ON interjection(session_id);
CREATE INDEX idx_interjection_speech ON interjection(speech_uid);

-- --------------------------------------------------------------------------
-- The Aktuális page: the sitting that is COMING (NR-3)
--
-- Everything else in this file is a record of what the House has done. These
-- four tables are the one exception: they hold what it has *announced* — the
-- order paper (napirend) for the next sitting, parsed out of the PDF the
-- Aktuális page links, plus that page's other documents and the House
-- Committee's next meeting.
--
-- They are deliberately NOT folded into `session` / `agenda_item`. Those record
-- what was actually said and are joined to speeches; an order paper is a plan,
-- and plans change — items get dropped, reordered, and re-timed between the
-- napirend and the sitting. Keeping the plan in its own tables means the record
-- never inherits a claim the House only intended (NR-4).
--
-- There is no history here. The page states only the House's current position,
-- so the loader replaces the whole set on every load rather than accumulating
-- order papers nobody will read again.
CREATE TABLE agenda_doc (
    slug          TEXT PRIMARY KEY,     -- "nr_20260914_elfogadott", from the URL
    kind          TEXT NOT NULL,        -- agenda | sitting_plan | deadlines | …
    url           TEXT NOT NULL,
    label         TEXT,                 -- the page's own link text ("Napirend")
    grp           TEXT,                 -- the heading it sits under on the page
    ord           INTEGER NOT NULL DEFAULT 0,   -- page order
    doc_date      TEXT,                 -- the sitting the slug names
    -- The rest is filled only for kind='agenda', from the parsed PDF.
    title         TEXT,                 -- the document's own cover title
    first_date    TEXT,                 -- first / last sitting day it covers
    last_date     TEXT,
    extraordinary INTEGER NOT NULL DEFAULT 0,   -- "RENDKÍVÜLI ÜLÉS"
    term_year     INTEGER,
    term_season   TEXT,                 -- spring | autumn
    status_label  TEXT,                 -- "Elfogadott" / "Elfogadott változat"
    status_at     TEXT,                 -- the "…órai állapot szerint" stamp
    item_count    INTEGER NOT NULL DEFAULT 0,
    fetched_at    TEXT,
    parse_error   TEXT                  -- why it holds no agenda, when it doesn't
);
CREATE INDEX idx_agenda_doc_kind ON agenda_doc(kind, ord);

CREATE TABLE agenda_doc_day (
    doc_slug       TEXT NOT NULL REFERENCES agenda_doc(slug) ON DELETE CASCADE,
    ord            INTEGER NOT NULL,    -- position within the sitting
    date           TEXT,                -- ISO; the PDF prints no year, we resolve it
    weekday        TEXT,                -- as the PDF spells it ("HÉTFŐ")
    starts_at      TEXT,                -- "13:00"
    decisions_from TEXT,                -- comma-separated "14:45,11:30" (can be several)
    ends_note      TEXT,                -- free text: "kb. 22:00 óra, illetve …"
    break_note     TEXT,
    PRIMARY KEY (doc_slug, ord)
);

CREATE TABLE agenda_doc_item (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_slug    TEXT NOT NULL REFERENCES agenda_doc(slug) ON DELETE CASCADE,
    day_ord     INTEGER NOT NULL,
    date        TEXT,
    -- The listing's own two numbers, which are NOT the same: `ordinal` is the
    -- item's place in that day, `ref` the B./n back-reference that identifies it
    -- across the whole sitting. One bill debated and voted on the same day is two
    -- ordinals with one ref. `ordinal` is NULL for the procedural decisions the
    -- House takes before adopting the agenda, which are listed without a number.
    ordinal     INTEGER,
    ref         TEXT,
    bill_code   TEXT,                   -- "T/438", as printed
    bill_id     TEXT REFERENCES bill(id),   -- resolved against the bill registry
    section     TEXT,                   -- the listing heading it sits under
    title       TEXT,
    submitter   TEXT,
    stage       TEXT,                   -- "Általános vita a lezárásig"
    time_window TEXT,                   -- "Kb. 15:30- kb. 16:30 óráig"
    flags       TEXT,                   -- comma-separated: cardinal,urgent,two_thirds…
    notes       TEXT,                   -- the item's "Megjegyzés:" block, newline-joined
    detail      TEXT                    -- part B's procedural fields, as JSON
);
CREATE INDEX idx_agenda_doc_item_doc ON agenda_doc_item(doc_slug, day_ord, ordinal);
CREATE INDEX idx_agenda_doc_item_bill ON agenda_doc_item(bill_id);

-- The page-level facts that are not documents: currently the House Committee's
-- next meeting. A key/value table because there is one of each and the page may
-- gain another tomorrow; the value is JSON.
CREATE TABLE agenda_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Asset declarations filed in the House's electronic declaration system
-- (EVNYR, vagyonnyilatkozat-pub.parlament.hu; REP-18). One row per declaration
-- in the system's daily snapshot, which is the complete list of public
-- declarations, so the loader replaces the whole set on every load and a
-- declaration withdrawn upstream leaves the site with it.
--
-- The snapshot names the declarant but carries no person id. `person_id` is
-- whoever's parlament.hu adatlap lists the declaration, or failing that a name
-- match, made only when exactly one person fits (see
-- loader._link_asset_declarations). NULL means unmatched, and the row is still
-- kept and listed.
CREATE TABLE asset_declaration (
    declaration_id   TEXT PRIMARY KEY,     -- the system's UUID
    person_id        TEXT REFERENCES person(person_id),
    name             TEXT NOT NULL,        -- as filed ("DR. HOFFMAN ISTVÁN")
    organisation     TEXT,                 -- "Országgyűlés Hivatala"
    office           TEXT,                 -- the post it is filed for
    declaration_type TEXT,                 -- Nyitó / Éves / Záró …
    finalized_at     TEXT,                 -- local time, as published
    modified_at      TEXT,
    schema_version   TEXT,
    url              TEXT NOT NULL,        -- the declaration's public page
    pdf_url          TEXT,                 -- NULL until its page has been read
    content_json     TEXT,                 -- {path: [entries] | text}, upstream's paths
    snapshot_at      TEXT,                 -- the snapshot it was read from
    assets_as_of     TEXT                  -- the day the declared assets are stated as of
);
CREATE INDEX idx_asset_declaration_person ON asset_declaration(person_id);
