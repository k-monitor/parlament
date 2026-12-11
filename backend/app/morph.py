"""Hungarian morphology for the word-count layer (WCLOUD-7), via Hunspell.

Why this exists. The word cloud, the per-cycle document frequencies and the
"said for the first time" list (NEW-1) all read ``session_word_count``, and that
table held two different kinds of unit at once: HuSpaCy lemmas for the sittings
a model processed, and raw lower-cased regex tokens for every sitting it did not
(the whole archive, on a host with no local model and Modal scoped to the newest
cycle). Measured on the live site in December 2026:

* the archive clouds showed inflected forms (*csatlakozását*, *nagykunságnak*);
* the new-words list was about one third genuine: 27 % of it was lemmatizer
  artefacts (*kezelőj*, *struktúráj*, *mozgalm*, *tüez*), 11 % inflected forms
  the lemmatizer never reduced (*tanyáinkon*), and over 40 % of the rest had been
  said before — inflected, which a bare lemma never matches against raw tokens
  (*frontkatonáknak* in 1990 vs. a "new" *frontkatona* in 2026).

A Hunspell dictionary (``hunspell-hu``, the one LibreOffice ships) fixes all
three without a model: it stems inflected forms (*tanyáinkon* → *tanya*), knows
the part of speech (so the archive loses its verbs, as the lemmatized cycle
does), restores proper-noun capitals (*oroszországot* → *Oroszország*) and, by
rejecting what is not a word, exposes the lemmatizer's truncations — several of
which follow fixed patterns and can be repaired (*emlőra* → *emlőrák*,
*bizalm* → *bizalom*, *migránso* → *migráns*). It runs on the CPU at roughly
1,500 distinct words a second per core, and the answers are cached, so the
corpus' ~1.1 M distinct tokens are analysed once and an update only ever asks
about the handful of words it has not seen.

What it does NOT do: replace the lemmatizer. Multi-word entities, and the
context that tells a verb from a noun, still come from HuSpaCy where it ran. This
is a normalization *on top of* whatever the extractor produced, applied when the
rows are written (``loader.rebuild_session_word_counts``), so the on-disk word
cloud cache keeps the extractor's raw output and no model is ever re-run for it.

Everything degrades: with no library or no dictionary only the dictionary-free
part runs (junk tokens, stop words), and ``PARLAMONITOR_WORD_NORM=0`` switches
the layer off entirely.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import logging
import multiprocessing
import os
import re
import sqlite3
from pathlib import Path

from .config import settings
from .wordfreq import MIN_LENGTH, STOPWORDS, tokenize

logger = logging.getLogger("parlamonitor.morph")

# Bump ANALYSIS_VERSION when `analyse`/`repair` change: the morph cache is keyed on
# it (a bump re-analyses every distinct word, minutes on the full corpus). Bump
# LOGIC_VERSION when only the mapping in `Normalizer.normalize` changes: the
# `word_norm` stamp carries it, so the next `--update` re-normalizes every stored
# sitting once (loader.renormalize_word_counts) from the cached verdicts.
ANALYSIS_VERSION = 1
LOGIC_VERSION = 1

# Where distributions put the hu_HU pair (`hunspell -d` style prefixes).
_DICT_SEARCH = ("/usr/share/hunspell/hu_HU", "/usr/share/myspell/hu_HU",
                "/usr/share/myspell/dicts/hu_HU", "/usr/local/share/hunspell/hu_HU")
_LIB_NAMES = ("hunspell-1.7", "hunspell")
_LIB_FILES = ("libhunspell-1.7.so.0", "libhunspell-1.7.so", "libhunspell.so")

# Hunspell's word-length ceiling is ~100 bytes; nothing that long is a word here.
_MAX_LEN = 60

# ---------------------------------------------------------------------------
# Dictionary-free filters
# ---------------------------------------------------------------------------

# A valid Roman numeral, optionally with the Hungarian ordinal dot ("LXXXII.").
# Strict on purpose: "civil" is spelt entirely in numeral letters but is not one.
_ROMAN_RE = re.compile(
    r"^(?=[mdclxvi])m{0,4}(c[md]|d?c{0,3})(x[cl]|l?x{0,3})(i[xv]|v?i{0,3})\.?$",
    re.IGNORECASE)
# A suspended compound ("csőd- és felszámolási eljárás" → "csőd-"), in the
# ASCII and typographic hyphens the transcripts use.
_HYPHENS = "-‑–—"


def is_junk(word: str) -> bool:
    """A term that is no word at all, whatever the dictionary says: anything with
    a digit or a slash (bill numbers "H/799.", court files "8.Bpk.158/2026/9.",
    year adjectives "2027-es"), a hyphen-suspended compound half ("csőd-"), or a
    Roman numeral, bare or suffixed ("lxxxii.", "iii-as"). Applied to terms only —
    a named entity such as "Covid-19" or "Paks II." is the extractor's call and is
    kept."""
    if not word:
        return True
    if any(ch.isdigit() for ch in word) or "/" in word:
        return True
    if word[-1] in _HYPHENS:
        return True
    head = re.split(f"[{_HYPHENS}]", word, maxsplit=1)[0]
    return bool(_ROMAN_RE.match(head))


def _is_stop(word: str) -> bool:
    """The cloud's own length / stop-word rule, re-applied after normalization:
    a token can stem *into* a filler that was never itself on the list
    ("képviselőtársaimat" → "képviselőtárs", "miniszterré" → "miniszter")."""
    return len(word.replace(" ", "")) < MIN_LENGTH or word.lower() in STOPWORDS


# ---------------------------------------------------------------------------
# libhunspell via ctypes
# ---------------------------------------------------------------------------

_PP = ctypes.POINTER(ctypes.POINTER(ctypes.c_char_p))


def _load_lib(explicit: str = ""):
    """libhunspell, or None. No Python binding is needed: the C API's handful of
    calls are bound here directly, so the only dependency is the system library
    that the dictionary package pulls in anyway."""
    candidates = [explicit] if explicit else []
    candidates += [ctypes.util.find_library(n) for n in _LIB_NAMES]
    candidates += list(_LIB_FILES)
    for cand in candidates:
        if not cand:
            continue
        try:
            lib = ctypes.CDLL(cand)
        except OSError:
            continue
        lib.Hunspell_create.restype = ctypes.c_void_p
        lib.Hunspell_create.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        lib.Hunspell_destroy.argtypes = [ctypes.c_void_p]
        for fn in ("Hunspell_analyze", "Hunspell_stem"):
            getattr(lib, fn).argtypes = [ctypes.c_void_p, _PP, ctypes.c_char_p]
            getattr(lib, fn).restype = ctypes.c_int
        lib.Hunspell_stem2.argtypes = [ctypes.c_void_p, _PP,
                                       ctypes.POINTER(ctypes.c_char_p), ctypes.c_int]
        lib.Hunspell_stem2.restype = ctypes.c_int
        lib.Hunspell_free_list.argtypes = [ctypes.c_void_p, _PP, ctypes.c_int]
        return lib
    return None


def dict_prefix() -> str | None:
    """The configured or discovered hu_HU dictionary (path without extension), or
    None. ``PARLAMONITOR_HUNSPELL_DICT=none`` disables the lookup."""
    conf = settings.hunspell_dict
    if conf.lower() == "none":
        return None
    for prefix in ([conf] if conf else list(_DICT_SEARCH)):
        p = prefix[:-4] if prefix.endswith((".aff", ".dic")) else prefix
        if Path(p + ".aff").is_file() and Path(p + ".dic").is_file():
            return p
    return None


class Hunspell:
    """One libhunspell handle. Not thread-safe; one per process."""

    def __init__(self, prefix: str, lib_path: str = ""):
        self._lib = _load_lib(lib_path)
        if self._lib is None:
            raise OSError("libhunspell not found")
        self._h = self._lib.Hunspell_create((prefix + ".aff").encode(),
                                            (prefix + ".dic").encode())
        if not self._h:
            raise OSError(f"could not load Hunspell dictionary {prefix}")

    def _list(self, fn, word: str) -> list[str]:
        out = ctypes.POINTER(ctypes.c_char_p)()
        n = fn(self._h, ctypes.byref(out), word.encode("utf-8"))
        try:
            return [out[i].decode("utf-8", "replace") for i in range(n)]
        finally:
            self._lib.Hunspell_free_list(self._h, ctypes.byref(out), n)

    def analyze(self, word: str) -> list[str]:
        return self._list(self._lib.Hunspell_analyze, word)

    def stem(self, word: str) -> list[str]:
        return self._list(self._lib.Hunspell_stem, word)

    def stem_of(self, analysis: str) -> list[str]:
        """The stem(s) one analysis yields (Hunspell_stem2 on a list of one), so a
        stem can be tied to the reading — noun or verb — it came from."""
        arr = (ctypes.c_char_p * 1)(analysis.encode("utf-8"))
        out = ctypes.POINTER(ctypes.c_char_p)()
        n = self._lib.Hunspell_stem2(self._h, ctypes.byref(out), arr, 1)
        try:
            return [out[i].decode("utf-8", "replace") for i in range(n)]
        finally:
            self._lib.Hunspell_free_list(self._h, ctypes.byref(out), n)


_available: bool | None = None


def available() -> bool:
    """Whether the dictionary-backed normalization can run here (checked once)."""
    global _available
    if _available is None:
        _available = False
        if settings.word_norm:
            prefix = dict_prefix()
            if prefix is None:
                logger.info("No Hungarian Hunspell dictionary found (install "
                            "hunspell-hu or set PARLAMONITOR_HUNSPELL_DICT); "
                            "word counts get the dictionary-free normalization only")
            else:
                try:
                    Hunspell(prefix, settings.hunspell_lib)
                    _available = True
                except OSError as exc:
                    logger.warning("Hunspell unavailable (%s); word counts get the "
                                   "dictionary-free normalization only", exc)
    return _available


def norm_tag() -> str:
    """What a stored sitting's words were normalized with. Kept in build_meta as
    ``word_norm``; a mismatch re-normalizes the DB on the next update — including
    the day a dictionary first appears on a host that ran without one."""
    if not settings.word_norm:
        return "off"
    return f"v{LOGIC_VERSION}:{'hunspell' if available() else 'basic'}"


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

# Hunspell `po:` → our coarse category.
_PO = {"noun": "noun", "noun_prs": "prop", "adj": "adj", "vrb": "vrb",
       "adv": "adv", "num": "num"}
# Derivational/inflectional tag suffixes that change the word's category
# ("ds:Ás_PROCESS/RESULT_noun", "is:i_PLACE/TIME_adj", "is:ni_INFINITIVE_inf").
_CAT_SUFFIX = {"noun": "noun", "adj": "adj", "vrb": "vrb", "adv": "adv", "inf": "vrb"}
_CONTENT = ("prop", "noun", "adj")          # preference order when choosing a stem


def _reading(analysis: str) -> tuple[str, str, bool]:
    """``(category, root_po, inflected)`` of one Hunspell analysis.

    A compound's analysis lists each part ("pa:felszámoló … pa:biztosok st:biztos
    po:noun is:PLUR"); the word's category is its head's, so only the fields after
    the last ``pa:`` count. The category starts as the root's ``po:`` and follows
    every category-changing derivation in order. ``inflected`` is whether a case /
    number / possessive ending is present — a form the dictionary could analyse
    but, through a derivation chain, not stem."""
    fields = analysis.split()
    last_pa = -1
    for i, f in enumerate(fields):
        if f.startswith("pa:"):
            last_pa = i
    head = fields[last_pa + 1:] if last_pa >= 0 else fields
    cat = root = ""
    inflected = False
    for f in head:
        tag, _, val = f.partition(":")
        if tag == "po" and not root:
            root = val
            cat = _PO.get(val, "other")
        elif tag in ("ds", "is"):
            suffix = val.rsplit("_", 1)[-1]
            if suffix in _CAT_SUFFIX:
                cat = _CAT_SUFFIX[suffix]
            elif tag == "is" and val not in ("NOM",):
                inflected = True
    return cat or "other", root, inflected


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def analyse(h: Hunspell, word: str) -> str:
    """One word → an encoded verdict (the morph cache's value).

    ``k<lemma>``  a content word (noun/adjective/proper noun) and its stem;
    ``p<lemma>``  the same, but every content reading is a verb's participle that
                  is also a finite verb form ("elfogadott", "akart") — without the
                  context a lemmatizer has it is more likely the verb;
    ``i``         known, but only as an inflected form Hunspell cannot stem;
    ``d``         known, but never a content word (verb, adverb, pronoun, number);
    ``u``         not in the dictionary.

    A lower-case word the dictionary does not know is retried capitalized: the
    regex tokenizer lower-cases names, and "oroszországot" is only a word as
    "Oroszországot". A capitalized word is never stemmed to a lower-case form —
    the surname "Kövér" must not become the adjective "kövér"."""
    if not word or len(word) > _MAX_LEN or " " in word:
        return "u"
    base = word
    analyses = h.analyze(word)
    if not analyses and word.islower():
        cap = word[:1].upper() + word[1:]
        analyses = h.analyze(cap)
        if analyses:
            base = cap
    if not analyses:
        return "u"
    content: list[tuple[str, str, list[str], bool]] = []
    finite_verb = False
    for a in analyses:
        cat, root, inflected = _reading(a)
        if cat == "vrb":
            finite_verb = True
        if cat in _CONTENT:
            content.append((cat, root, h.stem_of(a), inflected))
    if not content:
        return "d"
    stems = [(cat, s) for cat, _r, ss, _i in content for s in ss]
    if base[:1].isupper():
        stems = [(cat, s) for cat, s in stems if s[:1].isupper()]
    forms = {s for _c, s in stems}
    participle = finite_verb and all(root == "vrb" for _c, root, _s, _i in content)
    mark = "p" if participle else "k"
    if not stems:
        # A content reading Hunspell can analyse but not stem (a derivation chain
        # such as "parkolási"). Uninflected, it is its own lemma; inflected
        # ("parkolásinak") there is nothing better to offer than the form itself.
        if base[:1].isupper() or not any(infl for *_x, infl in content):
            return mark + base
        return "i"
    if base in forms:
        return mark + base
    rank = {c: i for i, c in enumerate(_CONTENT)}
    best = min(stems, key=lambda cs: (rank[cs[0]], -_common_prefix(cs[1], base),
                                      len(cs[1]), cs[1]))
    return mark + best[1]


_VOWELS = set("aáeéiíoóöőuúüű")


def _repair_candidates(w: str) -> set[str]:
    """Spellings a truncated HuSpaCy lemma may have come from.

    The edit-tree lemmatizer fails on rare words in a few repeatable ways, each
    undone by one rule here: a possessive left half-stripped ("kezelőj",
    "struktúráj"), a lengthened stem vowel left long ("tanórá", "bölcsődé"), a
    plural's linking vowel left on ("migránso", "hősö"), a stem-final "k" read as
    the plural ("emlőra" ← emlőrák, "bíra" ← bíró, "erde" ← erdő), an epenthetic
    vowel dropped ("bizalm", "történelm"), or one inserted ("postagalamob"), and a
    long vowel spelt as vowel+e ("tüez", "ivóviez")."""
    c: set[str] = set()
    if len(w) < 3:
        return c
    last, prev = w[-1], w[-2]
    short = {"á": "a", "é": "e"}
    if last == "j":
        c.add(w[:-1])
        if prev in short:
            c.add(w[:-2] + short[prev])
    if last in short:
        c.add(w[:-1] + short[last])
    if last in "oöe" and len(w) >= 4:
        c.add(w[:-1])
    if last == "a":
        c.update((w[:-1] + "ák", w[:-1] + "ó"))
    if last == "e":
        c.update((w[:-1] + "ék", w[:-1] + "ő"))
    if last not in _VOWELS and prev not in _VOWELS:
        c.update(w[:-1] + v + last for v in "oeöa")
    if (len(w) > 4 and last not in _VOWELS and prev in _VOWELS
            and w[-3] not in _VOWELS):
        c.add(w[:-2] + last)
    for a, b in (("ie", "í"), ("üe", "ű"), ("öe", "ő"), ("ue", "ú"),
                 ("oe", "ó"), ("ae", "á")):
        i = w.rfind(a, max(0, len(w) - 5))
        if i >= 0:
            c.add(w[:i] + b + w[i + 2:])
    c.discard(w)
    return {x for x in c if len(x) >= 3}


def repair(h: Hunspell, word: str, verdict=None) -> str:
    """The one dictionary word ``word`` (a lemma the dictionary rejects) was most
    likely meant to be, or "" when no rule — or more than one — yields a word that
    is its own stem. Only ever applied to lemmatizer output: a regex token is an
    actual surface string, and "fixing" one would invent words."""
    verdict = verdict or (lambda x: analyse(h, x))
    found = set()
    for cand in _repair_candidates(word):
        v = verdict(cand)
        if v[:1] in ("k", "p") and v[1:] == cand:
            found.add(cand)
    return found.pop() if len(found) == 1 else ""


# ---------------------------------------------------------------------------
# Cache + parallel analysis
# ---------------------------------------------------------------------------

def _dict_signature(prefix: str) -> str:
    h = hashlib.sha1()
    for ext in (".aff", ".dic"):
        h.update(Path(prefix + ext).read_bytes())
    return h.hexdigest()[:16]


_worker_h: Hunspell | None = None


def _worker_init(prefix: str, lib: str) -> None:
    global _worker_h
    _worker_h = Hunspell(prefix, lib)


def _worker_analyse(chunk: list[str]) -> list[tuple[str, str]]:
    return [(w, analyse(_worker_h, w)) for w in chunk]


class MorphStore:
    """Verdicts for words, kept in ``morph-cache.sqlite`` next to the DB.

    The cache is keyed on the dictionary's content and :data:`ANALYSIS_VERSION`, so a
    new dictionary package or a rule change starts it afresh. Without a cache dir
    it lives in memory for the process."""

    _PARALLEL_FROM = 4000           # below this a pool costs more than it saves

    def __init__(self, cache_dir: str | Path | None = None):
        self.prefix = dict_prefix()
        if self.prefix is None:
            raise OSError("no Hunspell dictionary")
        self.h = Hunspell(self.prefix, settings.hunspell_lib)
        self._mem: dict[str, str] = {}
        self._mem_repair: dict[str, str] = {}
        self.db = None
        if cache_dir is not None:
            path = Path(cache_dir) / "morph-cache.sqlite"
            try:
                self.db = sqlite3.connect(str(path))
                self._open()
            except sqlite3.Error as exc:
                logger.warning("morph cache %s unusable (%s); not caching", path, exc)
                self.db = None

    def _open(self) -> None:
        tag = f"v{ANALYSIS_VERSION}:{_dict_signature(self.prefix)}"
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS morph (word TEXT PRIMARY KEY, v TEXT NOT NULL)
                WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS repair (word TEXT PRIMARY KEY, v TEXT NOT NULL)
                WITHOUT ROWID;
        """)
        row = self.db.execute("SELECT value FROM meta WHERE key = 'tag'").fetchone()
        if not row or row[0] != tag:
            self.db.execute("DELETE FROM morph")
            self.db.execute("DELETE FROM repair")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('tag', ?)", (tag,))
            self.db.commit()

    def close(self) -> None:
        if self.db is not None:
            self.db.commit()
            self.db.close()
            self.db = None

    def _lookup(self, table: str, mem: dict, words: list[str]) -> dict[str, str]:
        out = {w: mem[w] for w in words if w in mem}
        missing = [w for w in words if w not in out]
        if self.db is not None and missing:
            for i in range(0, len(missing), 900):
                chunk = missing[i:i + 900]
                ph = ",".join("?" * len(chunk))
                for w, v in self.db.execute(
                        f"SELECT word, v FROM {table} WHERE word IN ({ph})", chunk):
                    out[w] = v
        return out

    def _store(self, table: str, mem: dict, pairs) -> None:
        pairs = list(pairs)
        if self.db is not None:
            self.db.executemany(f"INSERT OR REPLACE INTO {table} VALUES (?, ?)", pairs)
            self.db.commit()
        else:
            mem.update(pairs)

    def verdicts(self, words, *, workers: int | None = None) -> dict[str, str]:
        """``word → verdict`` for every word, analysing (in parallel when there are
        many) and caching the ones not seen before."""
        words = list(dict.fromkeys(w for w in words if w))
        out = self._lookup("morph", self._mem, words)
        missing = [w for w in words if w not in out]
        if not missing:
            return out
        n = workers if workers is not None else (
            settings.morph_workers or min(4, os.cpu_count() or 1))
        if n > 1 and len(missing) >= self._PARALLEL_FROM:
            logger.info("morph: analysing %d new word(s) on %d processes",
                        len(missing), n)
            chunks = [missing[i:i + 2000] for i in range(0, len(missing), 2000)]
            # fork where there is one: spawn/forkserver re-import the caller's
            # __main__ in every worker, and a script without a __main__ guard
            # would re-run itself there. The loader process is single-threaded
            # and the workers touch nothing but their own Hunspell handle.
            ctx = multiprocessing.get_context(
                "fork" if "fork" in multiprocessing.get_all_start_methods() else "spawn")
            with ctx.Pool(n, initializer=_worker_init,
                          initargs=(self.prefix, settings.hunspell_lib)) as pool:
                for done, pairs in enumerate(
                        pool.imap_unordered(_worker_analyse, chunks), 1):
                    self._store("morph", self._mem, pairs)
                    out.update(pairs)
                    if done % 50 == 0:
                        logger.info("morph: %d/%d chunks", done, len(chunks))
        else:
            pairs = [(w, analyse(self.h, w)) for w in missing]
            self._store("morph", self._mem, pairs)
            out.update(pairs)
        return out

    def repairs(self, words) -> dict[str, str]:
        """``word → repaired spelling or ""`` (cached like the verdicts)."""
        words = list(dict.fromkeys(words))
        out = self._lookup("repair", self._mem_repair, words)
        missing = [w for w in words if w not in out]
        if missing:
            pairs = []
            for w in missing:
                cands = list(_repair_candidates(w))
                v = self.verdicts(cands, workers=1)
                pairs.append((w, repair(self.h, w, verdict=v.__getitem__)))
            self._store("repair", self._mem_repair, pairs)
            out.update(pairs)
        return out


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

# `participle`: a lemmatizer kept a past participle that is also a finite verb
# (`váltott`, `elrabolt`). It counts in the cloud like a term, but NEW-1 skips it:
# the regex archive drops the same forms as verbs, so it would always look new.
_KIND_RANK = {"entity": 3, "term": 2, "participle": 1, "unknown": 0}


class Normalizer:
    """Maps one sitting's ``{word: (count, kind)}`` onto the shared vocabulary.

    The output kinds are ``entity`` (unchanged), ``term`` (a dictionary word, or a
    name) and ``unknown`` — a lower-case form the dictionary could not confirm as
    a lemma. ``unknown`` rows still count in the cloud; the new-words list
    (NEW-1) leaves them out, because a form nobody can confirm is far more often
    a lemmatizer slip or an un-analysable inflection than a word nobody had said.
    A lemmatized sitting can still vouch for one: a lemma the dictionary does not
    know that *was itself said that day* as a whole word ("greedflation",
    "ruszkibérenc") is a real word form, so it stays a ``term``."""

    def __init__(self, cache_dir: str | Path | None = None):
        self.store: MorphStore | None = None
        if settings.word_norm and available():
            try:
                self.store = MorphStore(cache_dir)
            except OSError as exc:
                logger.warning("morph store unavailable (%s)", exc)

    @property
    def enabled(self) -> bool:
        return settings.word_norm

    def close(self) -> None:
        if self.store is not None:
            self.store.close()

    def prefill(self, words) -> None:
        """Analyse a large vocabulary up front (in parallel), so the per-sitting
        lookups that follow are all cache hits."""
        if self.store is not None:
            self.store.verdicts(w for w in words if not is_junk(w))

    def normalize(self, rows, *, lemmatized: bool, texts=None) -> dict[str, list]:
        """``rows``: ``{word: [count, kind]}`` or an iterable of
        ``(word, count, kind)``. ``lemmatized``: whether the words are HuSpaCy
        lemmas (repairable) or regex surface tokens. ``texts``: a callable
        returning the sitting's sentence texts, called only when a lemma needs the
        "was it said as a whole word" check."""
        items = (rows.items() if isinstance(rows, dict) else
                 ((w, (c, k)) for w, c, k in rows))
        items = [(w, int(c), k) for w, (c, k) in items]
        if not settings.word_norm:
            return {w: [c, k] for w, c, k in items}
        terms = [w for w, _c, k in items if k != "entity" and not is_junk(w)]
        verdict = self.store.verdicts(terms) if self.store else {}
        repaired: dict[str, str] = {}
        if self.store is not None and lemmatized:
            broken = [w for w in terms if verdict.get(w) == "u" and w.islower()]
            if broken:
                repaired = self.store.repairs(broken)
        attested: set[str] | None = None

        def said(word: str) -> bool:
            nonlocal attested
            if attested is None:
                attested = set()
                for t in (texts() if texts else ()):
                    attested.update(tokenize(t or ""))
            return word.lower() in attested

        out: dict[str, list] = {}

        def add(word: str, count: int, kind: str) -> None:
            cur = out.get(word)
            if cur is None:
                out[word] = [count, kind]
            else:
                cur[0] += count
                if _KIND_RANK[kind] > _KIND_RANK[cur[1]]:
                    cur[1] = kind

        for w, c, k in items:
            if k == "entity":
                add(w, c, "entity")
                continue
            if is_junk(w):
                continue
            if self.store is None:          # dictionary-free: junk + stop words
                if not _is_stop(w):
                    add(w, c, "term")
                continue
            v = verdict.get(w, "u")
            tag, lemma = v[:1], v[1:]
            if tag == "k":
                target, kind = lemma, "term"
            elif tag == "p" and lemmatized:
                target, kind = lemma, "participle"
            elif tag in ("p", "d"):
                # Not a content word. Names are kept whatever their homograph
                # is; a lemmatizer's content lemma keeps the benefit of the doubt
                # only as far as the participle case above.
                if not w[:1].isupper():
                    continue
                target, kind = w, "term"
            elif repaired.get(w):
                target, kind = repaired[w], "term"
            elif w[:1].isupper():
                target, kind = w, "term"
            elif lemmatized and tag == "u" and said(w):
                target, kind = w, "term"
            else:
                target, kind = w, "unknown"
            if _is_stop(target):
                continue
            add(target, c, kind)
        return out
