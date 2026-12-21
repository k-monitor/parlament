"""Word-count normalization through a Hunspell dictionary (WCLOUD-7, app/morph.py).

Three layers, tested apart so most of this runs on any host:

* the dictionary-free pieces (junk tokens, how an analysis string is read, which
  repairs are proposed) — always;
* the normalization rules and their loader/API wiring, against a fake analyser
  whose verdicts are spelled out here — always;
* the verdicts a real hu_HU dictionary gives — only where one is installed
  (``hunspell-hu``, or ``PARLAMONITOR_TEST_HUNSPELL_DICT``).
"""

from __future__ import annotations

import json
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import loader, morph
from app.config import settings

try:
    from tests.conftest import _registry, _session_record
except ImportError:  # when pytest imports conftest as a top-level module
    from conftest import _registry, _session_record


# ---------------------------------------------------------------------------
# Dictionary-free pieces
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("word", [
    "H/799.", "8.Bpk.158/2026/9.", "2027-es", "C-630/23", "csőd-", "bőr‑",
    "lxxxii.", "LXXXII", "xviii", "iii-as"])
def test_junk_terms(word):
    assert morph.is_junk(word)


@pytest.mark.parametrize("word", [
    "civil", "mill", "dixi", "klímavédelem", "felszámoló", "Magyarország",
    "lőrinc-frakció", "kéttanáros"])
def test_words_are_not_junk(word):
    # "civil"/"mill"/"dixi" are spelt in numeral letters but are not numerals.
    assert not morph.is_junk(word)


@pytest.mark.parametrize("analysis, expected", [
    # inflected noun
    (" st:csatlakozás po:noun ts:NOM is:POSS_SG_3 is:ACC", ("noun", "noun", True)),
    # compound: the head (last part) decides
    ("pa:felszámoló ip:PREF sp:fel  st:számol po:vrb ts:PRES_INDIC_INDEF_SG_3 "
     "ds:Ó_PRESPART_adj ts:NOM pa:biztosok  st:biztos po:noun ts:NOM is:PLUR is:NOM",
     ("noun", "noun", True)),
    # verb → noun → -i adjective, uninflected
    (" st:parkol po:vrb ts:PRES_INDIC_INDEF_SG_3 ds:Ás_PROCESS/RESULT_noun "
     "is:i_PLACE/TIME_adj ts:NOM", ("adj", "vrb", False)),
    # finite verb
    (" st:hazudik po:vrb ts:PRES_INDIC_INDEF_SG_3 is:PRES_INDIC_DEF_PL_1",
     ("vrb", "vrb", True)),
    # infinitive and adverb are not content words
    (" st:kommentál po:vrb ts:PRES_INDIC_INDEF_SG_3 is:ni_INFINITIVE_inf",
     ("vrb", "vrb", False)),
    (" st:gyors po:adj ts:NOM is:An_MODE_adv", ("adv", "adj", False)),
    # proper noun
    (" st:Budapest po:noun_prs ts:NOM hy:4 is:SUE", ("prop", "noun_prs", True)),
    # pronoun
    (" st:szerinte po:noun_pron is:POSTP(szerint) is:SG_1", ("other", "noun_pron", True)),
])
def test_reading_an_analysis(analysis, expected):
    assert morph._reading(analysis) == expected


@pytest.mark.parametrize("broken, meant", [
    ("kezelőj", "kezelő"), ("struktúráj", "struktúra"), ("tanórá", "tanóra"),
    ("bölcsődé", "bölcsőde"), ("migránso", "migráns"), ("hősö", "hős"),
    ("emlőra", "emlőrák"), ("bíra", "bíró"), ("erde", "erdő"),
    ("bizalm", "bizalom"), ("történelm", "történelem"),
    ("postagalamob", "postagalamb"), ("tüez", "tűz"), ("ivóviez", "ivóvíz")])
def test_repair_candidates_cover_the_observed_truncations(broken, meant):
    assert meant in morph._repair_candidates(broken)


def test_repair_needs_exactly_one_dictionary_word():
    known = {"kezelő": "kkezelő", "bíró": "kbíró", "bírák": "kbíró",
             "migráns": "kmigráns", "migránsa": "kmigráns"}
    verdict = lambda w: known.get(w, "u")       # noqa: E731
    assert morph.repair(None, "kezelőj", verdict) == "kezelő"
    # "bírák" is a word, but not its own stem: only "bíró" counts.
    assert morph.repair(None, "bíra", verdict) == "bíró"
    assert morph.repair(None, "xyzq", verdict) == ""
    ambiguous = {"bizalom": "kbizalom", "bizalem": "kbizalem"}
    assert morph.repair(None, "bizalm", lambda w: ambiguous.get(w, "u")) == ""


# ---------------------------------------------------------------------------
# Normalization rules, against a fake analyser
# ---------------------------------------------------------------------------

class FakeStore:
    """Verdicts as a real dictionary would give them, for the words used here.
    Anything not listed is a known word that is its own lemma."""

    VERDICTS = {
        "törvényt": "ktörvény", "törvények": "ktörvény", "törvény": "ktörvény",
        "szavazzanak": "d", "gyorsan": "d", "elfogadták": "d",
        "oroszországot": "kOroszország",
        "kamarai": "kkamara",
        "dokumentált": "pdokumentált",
        "képviselőtársaimat": "kképviselőtárs",
        "tanyáinkon": "ktanya",
        "kezelőj": "u", "greedflation": "u", "gréczy": "u", "vasivízben": "u",
        "Kövér": "kKövér", "Nagy": "d",
    }
    REPAIRS = {"kezelőj": "kezelő"}
    created = 0

    def __init__(self, cache_dir=None):
        FakeStore.created += 1

    def verdicts(self, words, workers=None):
        return {w: self.VERDICTS.get(w, "k" + w) for w in words}

    def repairs(self, words):
        return {w: self.REPAIRS.get(w, "") for w in words}

    def close(self):
        pass


@pytest.fixture
def fake_morph(monkeypatch):
    monkeypatch.setattr(settings, "word_norm", True)
    monkeypatch.setattr(morph, "available", lambda: True)
    monkeypatch.setattr(morph, "MorphStore", FakeStore)
    return FakeStore


def _norm(rows, **kw):
    return morph.Normalizer().normalize(rows, **kw)


def test_regex_tokens_collapse_onto_lemmas(fake_morph):
    out = _norm({"törvényt": [3, "term"], "törvények": [2, "term"],
                 "törvény": [1, "term"]}, lemmatized=False)
    assert out == {"törvény": [6, "term"]}


def test_regex_tokens_lose_verbs_and_participles(fake_morph):
    out = _norm({"szavazzanak": [5, "term"], "gyorsan": [2, "term"],
                 "dokumentált": [4, "term"]}, lemmatized=False)
    assert out == {}


def test_a_lemmatizers_participle_is_kept(fake_morph):
    # HuSpaCy saw the context and called it an adjective; the doubt is the regex
    # tokenizer's alone.
    # It stays in the cloud under its own kind, which the new-words list skips:
    # the regex archive dropped the same form as a verb, so it would always debut.
    out = _norm({"dokumentált": [4, "term"]}, lemmatized=True)
    assert out == {"dokumentált": [4, "participle"]}
    # re-normalizing a stored participle row is a fixed point
    assert _norm(out, lemmatized=True) == out


def test_names_get_their_capital_back_and_are_never_dropped(fake_morph):
    out = _norm({"oroszországot": [2, "term"], "Nagy": [3, "term"],
                 "Kövér": [1, "term"]}, lemmatized=False)
    assert out == {"Oroszország": [2, "term"], "Nagy": [3, "term"],
                   "Kövér": [1, "term"]}


def test_stems_that_land_on_a_stop_word_are_dropped(fake_morph):
    out = _norm({"képviselőtársaimat": [9, "term"]}, lemmatized=False)
    assert out == {}


def test_junk_goes_entities_stay(fake_morph):
    out = _norm({"H/799.": [2, "term"], "csőd-": [3, "term"],
                 "Covid-19": [4, "entity"], "Paks II.": [1, "entity"]},
                lemmatized=True)
    assert out == {"Covid-19": [4, "entity"], "Paks II.": [1, "entity"]}


def test_a_term_landing_on_an_entity_key_merges_into_the_entity(fake_morph):
    out = _norm([("Oroszország", 5, "entity"), ("oroszországot", 2, "term")],
                lemmatized=True)
    assert out == {"Oroszország": [7, "entity"]}


def test_lemmatizer_truncations_are_repaired_but_tokens_are_not(fake_morph):
    assert _norm({"kezelőj": [2, "term"]}, lemmatized=True) == {"kezelő": [2, "term"]}
    # A regex token is a real surface form: never "repaired", only flagged.
    assert _norm({"kezelőj": [2, "term"]}, lemmatized=False) == \
        {"kezelőj": [2, "unknown"]}


def test_an_unknown_lemma_said_as_a_whole_word_is_a_term(fake_morph):
    texts = lambda: ["A greedflation jelensége."]           # noqa: E731
    out = _norm({"greedflation": [1, "term"], "vasivízben": [1, "term"]},
                lemmatized=True, texts=texts)
    # "vasivízben" was never said as such that day (here: not at all) → unknown.
    assert out == {"greedflation": [1, "term"], "vasivízben": [1, "unknown"]}
    # Regex tokens are always "said"; that proves nothing, so they stay unknown.
    assert _norm({"gréczy": [1, "term"]}, lemmatized=False,
                 texts=lambda: ["gréczy"]) == {"gréczy": [1, "unknown"]}


def test_normalization_is_idempotent(fake_morph):
    rows = {"törvényt": [3, "term"], "kamarai": [2, "term"], "kezelőj": [1, "term"],
            "Oroszország": [2, "entity"], "oroszországot": [1, "term"],
            "tanyáinkon": [1, "term"], "greedflation": [1, "term"]}
    once = _norm(rows, lemmatized=True, texts=lambda: [])
    twice = _norm(once, lemmatized=True, texts=lambda: [])
    assert once == twice


def test_switched_off_leaves_rows_alone(fake_morph, monkeypatch):
    monkeypatch.setattr(settings, "word_norm", False)
    rows = {"törvényt": [3, "term"], "H/799.": [1, "term"]}
    assert _norm(rows, lemmatized=False) == rows
    assert morph.norm_tag() == "off"


def test_without_a_dictionary_only_the_free_part_runs(monkeypatch):
    monkeypatch.setattr(settings, "word_norm", True)
    monkeypatch.setattr(morph, "available", lambda: False)
    out = _norm({"törvényt": [3, "term"], "H/799.": [1, "term"],
                 "képviselő": [5, "term"]}, lemmatized=False)
    assert out == {"törvényt": [3, "term"]}
    assert morph.norm_tag() == f"v{morph.LOGIC_VERSION}:basic"


# ---------------------------------------------------------------------------
# Loader + API wiring
# ---------------------------------------------------------------------------

def _record(session, sitting, date, sentences):
    rec = _session_record(session=session, sitting=sitting, date=date)
    rec["data"][0]["textContents"][0]["textBody"][0]["sentences"] = [
        {"text": t, "timeStart": 0.0, "timeEnd": 1.0} for t in sentences]
    rec["data"] = rec["data"][:1]
    return rec


@pytest.fixture
def corpus(tmp_path):
    data = tmp_path / "data"
    (data / "processed").mkdir(parents=True)
    (data / "processed" / "representatives-43.json").write_text(
        json.dumps(_registry(), ensure_ascii=False))
    # Day 1 says the word inflected only; day 2 says it in the nominative. To
    # the regex tokenizer these are two words — the second would be "new".
    (data / "processed" / "43001-session.json").write_text(json.dumps(_record(
        "43001", 1, "2026-05-09",
        ["A törvényt elfogadták.", "Szavazzanak a törvényt!"]), ensure_ascii=False))
    (data / "processed" / "43002-session.json").write_text(json.dumps(_record(
        "43002", 2, "2026-05-10",
        ["Ez a törvény jó.", "A törvények rosszak, H/799. szám."]),
        ensure_ascii=False))
    return data


def _rows(db, sid):
    c = sqlite3.connect(db)
    try:
        return {w: (n, k) for w, n, k in c.execute(
            "SELECT word, count, kind FROM session_word_count WHERE session_id = ?",
            (sid,))}
    finally:
        c.close()


def _meta(db):
    c = sqlite3.connect(db)
    try:
        return dict(c.execute("SELECT key, value FROM build_meta"))
    finally:
        c.close()


def test_build_normalizes_and_records_the_extractor(fake_morph, corpus, tmp_path):
    out = tmp_path / "n.db"
    loader.build_database(corpus, out)
    assert _rows(out, "43001")["törvény"] == (2, "term")
    assert "szavazzanak" not in _rows(out, "43001")
    assert _rows(out, "43002")["törvény"] == (2, "term")
    assert not any("799" in w for w in _rows(out, "43002"))
    meta = _meta(out)
    assert meta["word_norm"] == f"v{morph.LOGIC_VERSION}:hunspell"
    assert json.loads(meta["wordcloud_models"]) == {"regex": 2}
    c = sqlite3.connect(out)
    first = dict(c.execute("SELECT word, session_id FROM word_first_seen"))
    c.close()
    # Said (inflected) on day 1, so not new on day 2.
    assert first["törvény"] == "43001"


def test_update_renormalizes_an_old_db_once(fake_morph, corpus, tmp_path, monkeypatch):
    out = tmp_path / "n.db"
    monkeypatch.setattr(settings, "word_norm", False)       # an old build: raw
    loader.build_database(corpus, out)
    assert "törvényt" in _rows(out, "43001")
    assert _meta(out)["word_norm"] == "off"

    monkeypatch.setattr(settings, "word_norm", True)        # deploy WCLOUD-7
    assert loader.update_database(corpus, out) is True      # no file changed
    assert _rows(out, "43001") == {"törvény": (2, "term")}
    assert _meta(out)["word_norm"] == f"v{morph.LOGIC_VERSION}:hunspell"
    c = sqlite3.connect(out)
    first = dict(c.execute("SELECT word, session_id FROM word_first_seen"))
    df = dict(c.execute("SELECT word, doc_count FROM word_doc_freq"))
    c.close()
    assert first["törvény"] == "43001" and df["törvény"] == 2
    assert "törvényt" not in first
    # Stamped: the next idle tick is a no-op again.
    assert loader.update_database(corpus, out) is False


def test_regex_never_overwrites_a_lemmatized_cache_entry(corpus, tmp_path):
    out = tmp_path / "n.db"
    cache = {"sessions": {"43001": {
        "fp": "stale", "model": "hu_core_news_trf",
        "method": "huspacy:hu_core_news_trf:v2",
        "words": {"törvény": [2, "term"], "Kovács Béla": [1, "entity"]}}}}
    (tmp_path / "wordcloud-cache.json").write_text(json.dumps(cache))
    loader.build_database(corpus, out)
    saved = json.loads((tmp_path / "wordcloud-cache.json").read_text())
    # The HuSpaCy entry (no stats → cannot be judged close enough) is kept as
    # it was; the regex result lives beside it.
    assert saved["sessions"]["43001"]["model"] == "hu_core_news_trf"
    assert saved["fallback"]["43001"]["model"] == "regex"
    assert saved["sessions"]["43002"]["model"] == "regex"
    # And the regex fallback is reused on the next pass, not recomputed.
    loader.build_database(corpus, out)
    again = json.loads((tmp_path / "wordcloud-cache.json").read_text())
    assert again["fallback"]["43001"] == saved["fallback"]["43001"]


def test_a_lemmatized_cloud_for_nearly_the_same_text_is_kept(corpus, tmp_path):
    out = tmp_path / "n.db"
    texts = ["A törvényt elfogadták.", "Szavazzanak a törvényt!"]
    n, chars = loader._text_stats(texts)
    cache = {"sessions": {"43001": {
        "fp": "stale", "model": "hu_core_news_trf",
        "method": "huspacy:hu_core_news_trf:v2", "n": n, "chars": chars + 1,
        "words": {"törvény": [2, "term"], "Kovács Béla": [1, "entity"]}}}}
    (tmp_path / "wordcloud-cache.json").write_text(json.dumps(cache))
    loader.build_database(corpus, out)
    assert _rows(out, "43001") == {"törvény": (2, "term"),
                                   "Kovács Béla": (1, "entity")}
    c = sqlite3.connect(out)
    assert c.execute("SELECT model FROM session_word_model WHERE session_id = '43001'"
                     ).fetchone()[0] == "hu_core_news_trf"
    c.close()


@pytest.fixture
def api(tmp_path, monkeypatch, corpus):
    out = tmp_path / "api.db"
    loader.build_database(corpus, out)
    from app import db as db_module
    monkeypatch.setattr(settings, "db_path", str(out))
    monkeypatch.setattr(db_module.settings, "db_path", str(out))
    from app.main import app
    return out, TestClient(app)


def _set_rows(db, sid, rows):
    c = sqlite3.connect(db)
    c.execute("DELETE FROM session_word_count WHERE session_id = ?", (sid,))
    c.executemany("INSERT INTO session_word_count VALUES (?, ?, ?, ?)",
                  [(sid, w, n, k) for w, (n, k) in rows.items()])
    c.commit()
    loader.rebuild_word_doc_freq(c)
    loader.rebuild_word_first_seen(c)
    c.close()


def test_new_words_leave_out_unconfirmed_forms(api):
    db, client = api
    _set_rows(db, "43002", {"gyógyszerkölcsönhatás": (3, "term"),
                            "kezelőj": (2, "unknown"), "2027-es": (2, "term"),
                            "elsikkasztott": (4, "participle"),
                            "Új Párt": (1, "entity")})
    words = client.get("/api/v1/proceedings/sessions/43002/new-words").json()["words"]
    assert [w["text"] for w in words] == ["gyógyszerkölcsönhatás"]


def test_cloud_folds_a_days_duplicates(api):
    db, client = api
    _set_rows(db, "43002", {
        "kamara": (5, "term"), "kamarai": (4, "term"),
        "Sulyok Tamás": (6, "entity"), "Sulyok": (2, "entity"),
        "Nemzeti Pedagógus Kar": (3, "entity"), "Pedagógus Kar": (2, "entity"),
        "Bizottság": (2, "entity"), "Mentelmi Bizottság": (2, "entity"),
        "Költségvetési Bizottság": (2, "entity"),
        "H/799.": (9, "term"), "kezelőj": (2, "unknown"),
        "elsikkasztott": (2, "participle")})
    words = {w["text"]: w for w in client.get(
        "/api/v1/proceedings/sessions/43002/wordcloud").json()["words"]}
    assert words["kamara"]["count"] == 9 and "kamarai" not in words
    assert words["Sulyok Tamás"]["count"] == 8 and "Sulyok" not in words
    assert words["Nemzeti Pedagógus Kar"]["count"] == 5
    # Fits two fuller names → left alone.
    assert words["Bizottság"]["count"] == 2
    assert "H/799." not in words
    # Unconfirmed forms and participles still count in the cloud, as plain terms.
    assert words["kezelőj"]["kind"] == "term"
    assert words["elsikkasztott"]["kind"] == "term"


def test_partial_name_shows_under_the_spelling_said_more_often(api):
    db, client = api
    _set_rows(db, "43002", {"Tarr Zoltán József": (1, "entity"),
                            "Tarr Zoltán": (5, "entity")})
    words = {w["text"]: w for w in client.get(
        "/api/v1/proceedings/sessions/43002/wordcloud").json()["words"]}
    assert words == {"Tarr Zoltán": words["Tarr Zoltán"]}
    assert words["Tarr Zoltán"]["count"] == 6 and words["Tarr Zoltán"]["kind"] == "entity"


# ---------------------------------------------------------------------------
# A real dictionary, where one is installed
# ---------------------------------------------------------------------------

def _find_dict():
    env = os.environ.get("PARLAMONITOR_TEST_HUNSPELL_DICT")
    for p in ([env] if env else []) + list(morph._DICT_SEARCH):
        if p and os.path.isfile(p + ".aff") and os.path.isfile(p + ".dic"):
            return p
    return None


@pytest.fixture
def hunspell(monkeypatch):
    prefix = _find_dict()
    if prefix is None or morph._load_lib(settings.hunspell_lib) is None:
        pytest.skip("no hu_HU Hunspell dictionary / libhunspell on this host")
    monkeypatch.setattr(settings, "hunspell_dict", prefix)
    monkeypatch.setattr(settings, "word_norm", True)
    monkeypatch.setattr(morph, "_available", None)
    return morph.Hunspell(prefix)


@pytest.mark.parametrize("word, verdict", [
    ("csatlakozását", "kcsatlakozás"), ("felszámolóbiztosok", "kfelszámolóbiztos"),
    ("kamarai", "kkamara"), ("tanyáinkon", "ktanya"), ("erdeink", "kerdő"),
    ("oroszországot", "kOroszország"), ("Budapesten", "kBudapest"),
    ("miniszterré", "kminiszter"), ("frontkatonáknak", "kfrontkatona"),
    ("szavazzanak", "d"), ("gyorsan", "d"), ("kommentálni", "d"),
    ("Kövér", "kKövér"), ("kezelőj", "u")])
def test_real_dictionary_verdicts(hunspell, word, verdict):
    assert morph.analyse(hunspell, word) == verdict


@pytest.mark.parametrize("broken, meant", [
    ("kezelőj", "kezelő"), ("emlőra", "emlőrák"), ("bizalm", "bizalom"),
    ("migránso", "migráns"), ("erde", "erdő"), ("bíra", "bíró"),
    ("struktúráj", "struktúra"), ("tüez", "tűz")])
def test_real_dictionary_repairs(hunspell, broken, meant):
    assert morph.repair(hunspell, broken) == meant


def test_real_store_caches_verdicts(hunspell, tmp_path):
    store = morph.MorphStore(tmp_path)
    assert store.verdicts(["törvényt", "kezelőj"]) == {
        "törvényt": "ktörvény", "kezelőj": "u"}
    store.close()
    again = morph.MorphStore(tmp_path)
    assert again._lookup("morph", {}, ["törvényt"]) == {"törvényt": "ktörvény"}
    again.close()
