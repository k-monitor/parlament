<script setup>
// Representative profile (REP-2/REP-3/REP-5). Shows bio + faction history, the
// precomputed statistics (with explicit scope + methodology), an accessible
// trend chart, and a reverse-chronological speech list linking into the viewer.
import { ref, reactive, computed, watch, onMounted, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../../api.js'
import { store, loadMeta, cycleLabel, cyclesLabel } from '../../store.js'
import { formatDate, formatDateLocal, formatLongDate, formatMonth, formatSpeakingTime, formatDuration, agendaLabel, isWithdrawn } from '../../format.js'
import StateBlock from '../../components/StateBlock.vue'
import FactionBadge from '../../components/FactionBadge.vue'
import PieChart from '../../components/PieChart.vue'
import TopicMixChart from '../../components/TopicMixChart.vue'
import ActivityBoard from '../../components/ActivityBoard.vue'
import HelpTip from '../../components/HelpTip.vue'
import ShareButton from '../../components/ShareButton.vue'
import EmbedButton from '../../components/EmbedButton.vue'
import { compareRoute } from '../../lib/compareUrl.js'
import { signsOf } from '../../lib/zodiac.js'
import { REMUNERATION_SCOPE, ASSET_DECLARATION_DETAILS_ENABLED } from '../../features.js'
import AssetDeclarationContent from './AssetDeclarationContent.vue'
import DeclaredIncome from './DeclaredIncome.vue'
import { usePageTitle } from '../../lib/pageTitle.js'

const props = defineProps({ id: String })
const { t, te, locale } = useI18n()

// First day of the earliest cycle in scope, so the activity board always starts
// there (null under "all cycles" → the board starts at the MP's first active day).
const cycleStart = computed(() => {
  if (!store.cycles.length) return null
  const starts = (store.meta?.periods || [])
    .filter((x) => store.cycles.includes(x.number) && x.date_start)
    .map((x) => String(x.date_start).slice(0, 10))
  return starts.length ? starts.sort()[0] : null
})

const profile = ref(null)
// Tab title: the name and faction, as the server's card has it (og.py).
usePageTitle(() => {
  const p = profile.value
  if (!p) return ''
  const faction = p.current_faction?.label
  const role = t(`pageTitle.role.${p.is_mp ? 'mp' : p.is_advocate ? 'advocate' : 'speaker'}`)
  return `${faction ? `${p.label} (${faction})` : p.label} – ${role}`
})
const stats = ref(null)
const activity = ref(null)
// Speeches are grouped by sitting day: `speechDays` holds the day rows (count
// per day, reverse-chronological), and each day's speeches are fetched on demand
// when the user expands it — see `dayCache`/`toggleDay`.
const speechDays = ref(null)
const dayCache = reactive({})   // session_id -> { loading, error, list }
const openDays = reactive({})   // session_id -> bool (expanded?)
// Submitted irományok are split into three sections by main type: questions
// (kérdés/azonnali kérdés/interpelláció — K/A/I), bills (törvényjavaslat +
// határozati javaslat — T/H), and everything else (rare per-MP types like
// politikai nyilatkozat/vita, személyi döntés). Each is fetched separately so
// its count badge is exact (not capped by a shared page limit).
const questions = ref(null)
const lawBills = ref(null)
const otherDocs = ref(null)
// Votes are grouped by sitting day too (same lazy-load pattern as speeches):
// `voteDays` holds the day rows (count per day), each day's votes fetched on
// demand via `voteDayCache`/`toggleVoteDay`. Days are keyed by date (YYYY-MM-DD).
const voteDays = ref(null)
const voteDayCache = reactive({})   // date -> { loading, error, list }
const openVoteDays = reactive({})   // date -> bool
const loading = ref(false)
const error = ref(false)

// The bills/votes sections are only meaningful when their module is live (EXT-6);
// a disabled module simply means no section, not an error.
const showBills = computed(() => store.moduleEnabled('bills'))
const showVotes = computed(() => store.moduleEnabled('votes'))
// Települések (§6D). Its own module, so the panel goes when it is switched off
// (EXT-6) and its failure never touches the rest of the profile.
const showSettlements = computed(() => store.moduleEnabled('settlements'))
const settlements = ref(null)
// Bizottságok (§6F / BIZ-7). Its own module too, and what it adds over the
// biography list already on this page is the link: a seat here opens the
// committee, carries the role and the faction the seat was held for, and dates
// the terms that ended. Where the module has nothing for this person in scope —
// switched off, or a cycle whose committees were never scraped — the biography
// list stays exactly as it was, so the section never regresses to empty.
const showCommittees = computed(() => store.moduleEnabled('committees'))
const committees = ref(null)
// Only prefer the module's list when it covers the whole scope being asked
// about. The scraper runs per cycle, so a deployment can hold 40–43 while the
// corpus goes back to 34 — and this list, being cycle-scoped, would then
// silently drop every seat before that, which the career-wide biography list
// from the MP's own adatlap does carry. Partial coverage therefore falls back
// to the complete-but-unlinked list rather than showing a convincing subset.
const committeeSeats = computed(() => {
  const c = committees.value
  return c && c.covers_scope ? c.items : []
})

// What they said in committee (BIZ-35): the sittings they spoke at, newest
// first, each opening to their own speeches there — lazily, as the plenary
// days below do. Read out of the minutes PDFs, so it is a list of its own and
// never part of the plenary figures (BIZ-17), and measured in words, the
// minutes carrying no timings (BIZ-25).
const committeeSittings = ref(null)
const committeeSpeechCache = reactive({})   // meetingId -> { loading, error, list }
const openCommitteeSittings = reactive({})  // meetingId -> bool
const hasCommitteeSpeeches = computed(() => !!committeeSittings.value?.total)
const maxSittingWords = computed(() => Math.max(
  0, ...(committeeSittings.value?.sittings || []).map((s) => s.words || 0)))
// The minutes are read per cycle, so a scope reaching past them would show a
// list that merely looks complete — say which cycles it covers instead.
const committeeCoverage = computed(() => {
  const c = committeeSittings.value
  return c && !c.coversScope && c.coverage.length ? cyclesLabel(c.coverage) : null
})

// The member's own policy-topic mix (TOPIC-10). Not a module of its own: the
// proceedings module carries it, but the classification pass needs a GPU, so a
// deployment can serve every speech on this page with no topic on any of them —
// which is a capability flag, not a module switch (the Témák analysis is gated
// on the same one). A profile then simply has no such panel.
const showTopics = computed(() => store.featureEnabled('speech_topics'))
const topics = ref(null)

// Long lists (bills, votes, speeches) are collapsed to a preview so the profile
// stays scannable; a per-section toggle reveals the rest of what's loaded.
const COLLAPSE_LIMIT = 8
const expanded = reactive({ questions: false, lawbills: false, other: false, votes: false, days: false, committee: false, declarations: false, salary: false, topics: false })
function shown(list, key) {
  return expanded[key] ? list : list.slice(0, COLLAPSE_LIMIT)
}

// Asset declarations (REP-13) come with the profile, already newest first: the
// adatlap's PDFs and, since 2026, the ones filed in the House's electronic system
// (REP-18, `source: 'evnyr'`), which carry their contents too.
const declarations = computed(() => profile.value?.asset_declarations || [])
const isEvnyr = (d) => d.source === 'evnyr'
// The adatlap links an EVNYR declaration's page, not a file; such an entry is
// shown only until the system's daily snapshot brings the declaration itself.
const isPdf = (d) => /\.pdf$/i.test(d.url)
// "Nyitó" / "Éves" / "Záró" -> a message key; an unknown type is shown as filed.
function declarationTitle(d) {
  if (!d.type) return t('profile.declarationTitleUntyped')
  const key = d.type.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
  const type = te(`profile.declarationTypes.${key}`) ? t(`profile.declarationTypes.${key}`) : d.type
  return t('profile.declarationTitle', { type })
}
const showDeclarationContent = (d) => ASSET_DECLARATION_DETAILS_ENABLED
  && d.content && Object.keys(d.content).length > 0

// Remuneration (REP-17). The amount is parlament.hu's published monthly figure;
// `basis` is only the arithmetic that explains it against the Ogytv. Null for
// anyone with no published month, so the panel simply does not exist for them —
// and null wherever REMUNERATION_SCOPE keeps it off, which is the one place the
// editorial curtain hangs: the fee half of the card keys off this. Under
// 'declarants' that is everyone without an EVNYR filing (REP-18).
const hasEvnyr = computed(() => declarations.value.some(isEvnyr))
const salary = computed(() => {
  const r = profile.value?.remuneration || null
  if (REMUNERATION_SCOPE === 'all') return r
  return REMUNERATION_SCOPE === 'declarants' && hasEvnyr.value ? r : null
})
// The income listed in their newest EVNYR declaration (REP-19), read into
// numbers by the API. It is the declaration's contents, so it follows their
// switch; it shows on the card with the fee or, for a non-MP official, alone.
const declaredIncome = computed(() =>
  (ASSET_DECLARATION_DETAILS_ENABLED ? profile.value?.declared_income || null : null))
// Months other than the newest — the fee changes, and this is the only place a
// reader can see that it did.
const salaryHistory = computed(() => (salary.value?.history || []).slice(1))
const fmtMonth = (iso) => formatMonth(iso, locale.value)
// Amounts and the multiplier both follow the reading locale: "1 309 493" and
// "2,65" in Hungarian, "1,309,493" and "2.65" in English (I18N-1).
const numLocale = computed(() => (locale.value === 'hu' ? 'hu-HU' : 'en-GB'))
const fmtNum = (n) => (n ?? 0).toLocaleString(numLocale.value)
const fmtHuf = fmtNum
const fmtMultiplier = (n) => Number(n).toLocaleString(numLocale.value)

// The submitted-irományok sections, in display order, dropping any the MP has
// none of in the current scope (so a section never shows an empty "(0)").
const docSections = computed(() => [
  { key: 'questions', titleKey: 'profile.questions', data: questions.value },
  { key: 'lawbills', titleKey: 'profile.bills', data: lawBills.value },
  { key: 'other', titleKey: 'profile.otherDocuments', data: otherDocs.value },
].filter((s) => s.data && s.data.total))

// Expand/collapse a sitting day; on first expand, lazily fetch that day's items
// (cached so re-opening doesn't refetch). `open`/`cache` are the per-section
// reactive maps; `fetcher(key)` returns the day's list. Shared by the speeches
// (keyed by session_id) and votes (keyed by date) lists.
async function toggleDayWith(open, cache, key, fetcher) {
  open[key] = !open[key]
  if (!open[key]) return
  if (cache[key] && (cache[key].list || cache[key].loading)) return
  cache[key] = { loading: true, error: false, list: null }
  try {
    cache[key] = { loading: false, error: false, list: await fetcher(key) }
  } catch {
    cache[key] = { loading: false, error: true, list: null }
  }
}
function toggleDay(day) {
  toggleDayWith(openDays, dayCache, day.session_id, (sid) =>
    api.repSpeeches(props.id, { session_id: sid, period: store.cycles, limit: 200 })
      .then((r) => r.speeches))
}
function toggleVoteDay(day) {
  toggleDayWith(openVoteDays, voteDayCache, day.date, (date) =>
    api.repVotes(props.id, { date, period: store.cycles, limit: 200 })
      .then((r) => r.votes))
}
function toggleCommitteeSitting(sitting) {
  toggleDayWith(openCommitteeSittings, committeeSpeechCache, sitting.meetingId, (id) =>
    api.repCommitteeSpeeches(props.id, id).then((r) => r.speeches))
}

// Which of the section's person lists this profile came from, as that tab's route
// name. Four kinds of person share this one route: an MP, a nationality advocate
// (REP-9), one of the other speakers (REP-12), and — for the ~570 people the
// office-holder registry adds who never spoke here (REP-11) — an office holder,
// whose profile is an office history and nothing else. Drives both the "back to
// the list" link and the app shell's sub-tab highlight.
function profileTabFor(p) {
  if (p.is_advocate) return 'advocates'
  if (p.is_mp) return 'representatives'
  return p.has_speeches === false ? 'officials' : 'speakers'
}
const backTab = computed(() =>
  (profile.value ? profileTabFor(profile.value) : 'representatives'))

// "2022-05-02 – 2022-11-30" for a committee membership; an open-ended term (no
// upstream end date) reads as "… – jelenleg". Empty when neither date is known.
function termRange(c) {
  const start = formatDateLocal(c && c.start)
  const end = formatDateLocal(c && c.end)
  if (!start && !end) return ''
  return `${start || '?'} – ${end || t('profile.present')}`
}

// A committee seat's span. A seat still held shows only when it began (or
// nothing at all, for the many the registry never dated); one that ended shows
// both ends, which is the whole point of keeping the term rows.
function seatRange(c) {
  const start = formatDateLocal(c.dateStart)
  const end = formatDateLocal(c.dateEnd)
  if (start && end) return `${start} – ${end}`
  if (c.current) return start ? `${start} – ${t('profile.present')}` : ''
  if (end) return `? – ${end}`
  return start
}

// A faction spell's span. The dates are the point (REP-14) — the cycle label is
// only the fallback for a history with no usable ones (an old registry).
function factionRange(h) {
  return termRange(h) || h.cycle || ''
}

// When the shown office (tisztség) applies — "2022-05-24 – 2026-05-12" plus the
// cycle(s) it falls in. The title on its own reads as the person's *current* post
// even when it is one they held cycles ago (a state secretary promoted since, or a
// former minister who is now a back-bench MP), so it is never shown undated (REP-2).
// `dates_from = 'term'` means upstream reported the appointment/dismissal dates;
// otherwise they come from the speeches carrying the title, which only bound the
// office from below — hence the "legalább" ("at least") wording there. Either way a
// null end means the office is still held, and is never filled in with a date.
const officeTerm = computed(() => {
  const term = profile.value && profile.value.office_term
  if (!term) return null
  const start = formatDateLocal(term.start)
  const end = formatDateLocal(term.end)
  if (!start && !end) return null
  const exact = term.dates_from === 'term'
  // An office still held has no end date: "2026-05-09 – jelenleg" for a reported
  // term, "legalább 2026-05-26 óta" when only the speeches date it (there even the
  // start is a lower bound — the appointment predates the first speech with it).
  let label
  if (!end) {
    label = exact ? `${start} – ${t('profile.present')}`
                  : t('profile.officeTermSince', { date: start })
  } else {
    const range = `${start || '?'} – ${end}`
    label = exact ? range : t('profile.officeTermApprox', { range })
  }
  // The cycle labels only describe the speech span, which an upstream term can
  // outrun — so they annotate the approximate case, never the exact one.
  const cycles = exact ? '' : (term.cycles || []).map(cycleLabel).join(', ')
  return {
    label,
    note: t(exact ? 'profile.officeTermNote' : 'profile.officeTermSpeechesNote')
      + (cycles ? ` · ${cycles}` : ''),
  }
})

// The mandate this profile is about, in the cycle in scope (REP-14): when it ran
// and — when it ended before the term did — upstream's own reason. Undated, a former
// MP's profile is indistinguishable from a sitting one, which is exactly the case a
// reader needs to see; the reason is source text, so it is shown verbatim.
const mandateTerm = computed(() => {
  const m = profile.value && profile.value.mandate
  if (!m) return null
  const label = termRange(m)
  if (!label) return null
  return {
    label,
    terminated: !!m.terminated,
    reason: m.terminated ? m.end_reason : null,
    note: t(m.terminated ? 'profile.mandateEndedNote' : 'profile.mandateTermNote'),
  }
})

// Who handed the seat over, and who took it on. Linked only when that person is in
// this corpus at all — a successor seated after the last roster scrape is named
// rather than linked, which beats a link that 404s.
const handovers = computed(() => {
  const m = profile.value && profile.value.mandate
  if (!m) return []
  return [
    { key: 'profile.predecessor', who: m.predecessor },
    { key: 'profile.successor', who: m.successor },
  ].filter((h) => h.who && h.who.label)
})

// Where the compare link goes (REP-15): the comparison page with this person in
// the first column and an empty slot for the next, which the page's own picker
// fills. It carries nobody else — there is no selection kept between pages, so a
// comparison never opens with someone the reader doesn't remember choosing.
const compareTo = computed(() => compareRoute([props.id]))

// The two astrological signs (REP-16), when Wikidata gave a birth date to derive
// them from. Null when it did not — for a profile that means the line is simply
// absent: it is trivia, and there is no column here for a "nincs adat" cell to line
// up with (the comparison is where that has to be said).
const zodiac = computed(() => signsOf(profile.value))
// …and whether the reader has asked to see them. Collapsed by default, and reset
// per person in `load()`: a revealed sign must not carry over into the next profile.
const zodiacRevealed = ref(false)

const PLACEHOLDER =
  'data:image/svg+xml;utf8,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" width="110" height="110"><rect width="110" height="110" fill="#e7e5df"/><circle cx="55" cy="44" r="22" fill="#bdb9af"/><rect x="18" y="74" width="74" height="40" rx="20" fill="#bdb9af"/></svg>')
function onImgErr(e) { e.target.src = PLACEHOLDER }

// Busiest sitting day in scope, so each day row's mini bar reads as a share of
// it. Taken over every day (not just the shown ones) so the scale doesn't shift
// under the reader when the list is expanded.
const maxDayCount = computed(() => {
  if (!speechDays.value) return 0
  return Math.max(0, ...speechDays.value.days.map((d) => d.count || 0))
})

// Vote-value chip colour by normalized code, matching the Votes module palette.
const VOTE_CLASS = { yes: 'yes', no: 'no', abstain: 'abstain', novote: 'novote', absent: 'absent' }

// Roll-call participation pie: the backend's `vote_breakdown` mapped to
// labelled, coloured segments (ordered fully-participated → fully-absent).
// "Szavazott" counts every cast vote (igen/nem/tartózkodás) and is green;
// "nem szavazott"/"igazoltan távol" reuse the Votes-module chip palette, and
// "nem volt jelen" is the darkest, so the pie reads as a participation
// gradient. Empty when the Votes module is off or the MP has no roll-call votes.
const VOTE_BREAKDOWN_SEGMENTS = [
  { key: 'voted', color: '#2e7d32' },
  { key: 'novote', color: '#c79a2e' },
  { key: 'absent', color: '#7c8288' },
  { key: 'not_present', color: '#3f434a' },
]
const VB_LABEL = {
  voted: 'profile.vbVoted', novote: 'profile.vbNovote',
  absent: 'profile.vbAbsent', not_present: 'profile.vbNotPresent',
}
const voteBreakdownSegments = computed(() => {
  const b = stats.value?.totals?.vote_breakdown
  if (!b) return []
  // Each segment links to the Votes list scoped to this MP + that participation
  // category (voted/novote/absent/not_present) — a shareable, filtered roll call.
  return VOTE_BREAKDOWN_SEGMENTS.map((s) => ({
    ...s, label: t(VB_LABEL[s.key]), value: b[s.key] || 0,
    to: showVotes.value
      ? { name: 'votes', query: { person: props.id, value: s.key } }
      : undefined,
  }))
})

// Roll-call votes from before the MP took their seat (or after they left) —
// shown as a separate, greyed legend row and deliberately kept OUT of the pie's
// 100% base (the backend already excludes `not_mp` from `vote_breakdown.total`).
const voteBreakdownExtra = computed(() => {
  const n = stats.value?.totals?.vote_breakdown?.not_mp || 0
  return n ? [{ key: 'not_mp', label: t('profile.vbNotMp'), value: n, color: '#c3c7cc' }] : []
})

// ---------------------------------------------------------------------------
// The topic mix (TOPIC-10)
// ---------------------------------------------------------------------------

// A member with several terms behind them touches most of the 21 labels, and the
// tail of that list is single speeches. The figure shows the top of it and opens
// to the whole — never truncated silently, because "these are the topics they
// speak about" and "these are their eight commonest" are different claims.
const topicRows = computed(() => topics.value?.topics || [])
const shownTopics = computed(() => ({
  topics: expanded.topics ? topicRows.value : topicRows.value.slice(0, COLLAPSE_LIMIT),
}))

// The House's own mix in the same scope, as the chart's baseline: `house_share`
// rides on every row, so the reference costs the page no second request and
// cannot drift from the Témák analysis that plots the same numbers as bars.
const topicReference = computed(() => Object.fromEntries(
  topicRows.value.map((t_) => [t_.label, t_.house_share])))

// What the figure is drawn from (TRUST-1): how many of their speeches carry a
// topic at all. Chairing turns were never put to the model, a speech with no
// transcript could not be, and roughly a third of what was classified stays
// under the confidence bar — so this is never "all of them", and a reader who is
// not told reads the shares as a census of everything the member ever said.
const topicCoverage = computed(() => {
  const c = topics.value?.coverage
  if (!c || !c.speeches) return null
  return { labelled: c.labelled, total: c.speeches, share: c.labelled / c.speeches }
})
const topicThreshold = computed(() => Math.round((topics.value?.threshold ?? 0.9) * 100))
const topicPct = (v) => `${Math.round((v || 0) * 100).toLocaleString(numLocale.value)}%`

// "Felszólalások száma" / "Összes beszédidő" jump to the speeches list already
// on this (shareable) profile — there is no standalone per-MP speech page.
const speechesSection = ref(null)
function scrollToSpeeches() {
  expanded.days = true
  speechesSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

// Monotonic load id: profile switches (props.id / cycle watchers) can overlap
// in flight; only the latest request may write state, or a slow earlier load
// would display MP A's data under MP B's URL.
let loadSeq = 0

async function load() {
  const seq = ++loadSeq
  loading.value = true; error.value = false
  // Reset the shell's tab hint too: the previous profile's mandate must not keep
  // the wrong sub-tab lit while the next person loads.
  store.profileTab = null
  profile.value = stats.value = activity.value = speechDays.value = voteDays.value = null
  questions.value = lawBills.value = otherDocs.value = topics.value = null
  committeeSittings.value = null
  for (const m of [dayCache, openDays, voteDayCache, openVoteDays,
                   committeeSpeechCache, openCommitteeSittings])
    for (const k of Object.keys(m)) delete m[k]
  expanded.questions = expanded.lawbills = expanded.other = expanded.votes
    = expanded.days = expanded.committee = expanded.declarations = expanded.salary
    = expanded.topics = false
  zodiacRevealed.value = false
  try {
    // Everything on the profile is scoped to the global cycle scope
    // (store.cycles; empty = all cycles), so the page never mixes in an
    // out-of-scope cycle's data (§4A).
    const period = store.cycles
    // A feature-module failure must not break the profile, so each resolves to
    // null on error (and is skipped entirely when its module is disabled).
    // Submitted irományok are fetched in three buckets by main type so each
    // section's count is exact: questions (K/A/I), bills (T/H), everything else.
    const docReq = (filter) => showBills.value
      ? api.bills({ sponsor: props.id, limit: 100, period, ...filter }).catch(() => null)
      : Promise.resolve(null)
    const questionsReq = docReq({ main_type_in: 'K,A,I' })
    const lawBillsReq = docReq({ main_type_in: 'T,H' })
    const otherReq = docReq({ main_type_not_in: 'K,A,I,T,H' })
    const votesReq = showVotes.value
      ? api.repVoteDays(props.id, period).catch(() => null)
      : Promise.resolve(null)
    // The activity board is part of the representatives module (always on); a
    // failure must not break the profile, so it resolves to null on error.
    const activityReq = api.repActivity(props.id, period).catch(() => null)
    const settlementsReq = showSettlements.value
      ? api.repSettlements(props.id, period).catch(() => null)
      : Promise.resolve(null)
    const committeesReq = showCommittees.value
      ? api.repCommittees(props.id, period).catch(() => null)
      : Promise.resolve(null)
    const committeeSpeechesReq = showCommittees.value
      ? api.repCommitteeSittings(props.id, period).catch(() => null)
      : Promise.resolve(null)
    // A deployment that classified nothing answers this 503 (TOPIC-7); like every
    // other panel here it costs the profile a card, never the page.
    const topicsReq = showTopics.value
      ? api.repTopics(props.id, period).catch(() => null)
      : Promise.resolve(null)
    const [p, s, act, days, qd, lb, od, v, tel, top, biz, bizSp] = await Promise.all([
      api.representative(props.id, period),
      api.repStatistics(props.id, period),
      activityReq,
      api.repSpeechDays(props.id, period),
      questionsReq,
      lawBillsReq,
      otherReq,
      votesReq,
      settlementsReq,
      topicsReq,
      committeesReq,
      committeeSpeechesReq,
    ])
    if (seq !== loadSeq) return  // superseded by a newer navigation
    profile.value = p; stats.value = s; activity.value = act
    speechDays.value = days; voteDays.value = v
    questions.value = qd; lawBills.value = lb; otherDocs.value = od
    settlements.value = tel; topics.value = top; committees.value = biz
    committeeSittings.value = bizSp
    // Tell the app shell which person tab this profile belongs under: only the
    // profile response knows which of the four kinds of person this is (one route
    // serves them all), and the sub-tab highlight follows it.
    store.profileTab = profileTabFor(p)
  } catch {
    if (seq === loadSeq) error.value = true
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}
// Gate the first fetch on the manifest so store.cycles is resolved to the latest
// cycle before we query (otherwise the profile would briefly be scoped to "all").
onMounted(async () => { await loadMeta().catch(() => {}); load() })
// Leaving the profile clears the shell's tab hint, so a list page is never
// highlighted on account of a person who is no longer open.
onUnmounted(() => { store.profileTab = null })
watch(() => props.id, load)
// Re-fetch when the user switches the global cycle.
watch(() => store.cycles.join(','), load)
</script>

<template>
  <StateBlock :loading="loading" :error="error" @retry="load">
    <div v-if="profile" class="profile">
      <!-- Back to the list this person belongs to: an advocate came from the
           Nemzetiségi szószólók chip of the Felszólalók page, a non-MP minister
           from its Egyéb felszólalók chip and an office holder who never spoke
           from Tisztségviselők — not the MP list (see `profileTabFor`). -->
      <div class="ptop">
        <router-link :to="{ name: backTab }" class="small">
          ‹ {{ backTab === 'representatives' ? $t('reps.title') : $t('nav.' + backTab) }}
        </router-link>
        <!-- "Compared to whom?" — the question this page always raises next
             (REP-15). Deliberately a quiet link on the navigation row rather than a
             button beside the name: it is a way *out* of this page, like the back
             link it sits opposite, and it must not compete with the person whose
             page this is. -->
        <router-link class="small cmplink" :to="compareTo"
                     :title="$t('compare.compareWith')">
          ⇄ {{ $t('compare.compareAction') }}
        </router-link>
      </div>

      <header class="phead card pad">
        <div class="pmain">
          <div class="pname">
            <h1>{{ profile.label_full || profile.label }}</h1>
            <ShareButton :title="profile.label" />
          </div>
          <div class="pident">
            <img class="avatar lg" :src="profile.photo_uri || PLACEHOLDER" @error="onImgErr"
                 :alt="profile.photo_uri ? profile.label : ''" />
            <div class="pinfo">
              <!-- Government office (tisztség), e.g. "igazságügyi miniszter". Shown
                   for office-holders; it is the primary identity of a non-MP speaker
                   (a minister/state secretary with no faction or constituency). -->
              <div v-if="profile.office" class="office">
                <span class="office-label">{{ $t('profile.office') }}</span>
                <span class="office-val">{{ profile.office }}</span>
                <!-- Always dated: which term the office refers to (see `officeTerm`). -->
                <span v-if="officeTerm" class="office-when" :title="officeTerm.note">{{ officeTerm.label }}</span>
              </div>
              <!-- Nationality advocate (nemzetiségi szószóló): holds no mandate,
                   so there is no faction or constituency to show — the nationality
                   they speak for is the identifying affiliation (REP-9). -->
              <div v-if="profile.is_advocate" class="office">
                <span class="office-label">{{ $t('profile.mandate') }}</span>
                <span class="office-val">{{ $t('reps.advocateFor', { nationality: profile.nationality || '' }) }}</span>
              </div>
              <div class="row" style="gap:.8rem;">
                <FactionBadge :faction="profile.current_faction" link />
                <span v-if="profile.constituency" class="muted">📍 {{ profile.constituency }}</span>
              </div>
              <!-- The mandate held in the cycle in scope, always dated (REP-14). A
                   mandate that ended before the term did says so, with parlament.hu's
                   own reason — that is the whole difference between a former and a
                   sitting MP, and it is invisible without this line. -->
              <div v-if="mandateTerm" class="office mandate" :class="{ ended: mandateTerm.terminated }">
                <span class="office-label">{{ $t('profile.mandate') }}</span>
                <span class="office-val">{{ mandateTerm.label }}</span>
                <span v-if="mandateTerm.reason" class="office-when" :title="mandateTerm.note">{{ mandateTerm.reason }}</span>
              </div>
              <!-- Who held the seat before, and who after: a mandate that ends
                   mid-term is filled from the same list within weeks. -->
              <div v-if="handovers.length" class="row small links handover" style="gap:1rem;">
                <span v-for="h in handovers" :key="h.key">
                  <span class="muted">{{ $t(h.key) }}:</span>
                  <router-link v-if="h.who.has_profile"
                               :to="{ name: 'profile', params: { id: h.who.person_id } }">{{ h.who.label }}</router-link>
                  <span v-else>{{ h.who.label }}</span>
                </span>
              </div>
              <div class="row small links" style="gap:1rem;margin-top:.5rem;">
                <a v-if="profile.website" :href="profile.website" target="_blank" rel="noopener">🌐 {{ $t('profile.website') }}</a>
                <a v-if="profile.email" :href="'mailto:' + profile.email">✉ {{ profile.email }}</a>
              </div>
              <div class="row small links" style="gap:1rem;margin-top:.35rem;" v-if="profile.parlament_url || profile.wikipedia_url || profile.kmonitor_url || profile.cv_url">
                <a v-if="profile.parlament_url" :href="profile.parlament_url" target="_blank" rel="noopener">↗ {{ $t('profile.parlament') }}</a>
                <a v-if="profile.wikipedia_url" :href="profile.wikipedia_url" target="_blank" rel="noopener"><span class="link-badge link-badge--w" aria-hidden="true">W</span> {{ $t('profile.wikipedia') }}</a>
                <a v-if="profile.kmonitor_url" :href="profile.kmonitor_url" target="_blank" rel="noopener"><span class="link-badge" aria-hidden="true"><img src="/kmonitor-badge.png" alt="" /></span> {{ $t('profile.kmonitor') }}</a>
                <!-- The CV the MP had the House publish (REP-13) — a parlament.hu
                     PDF, so it sits with the other outbound identity links. -->
                <a v-if="profile.cv_url" :href="profile.cv_url" target="_blank" rel="noopener">{{ $t('profile.cv') }} (PDF)</a>
              </div>
            </div>
          </div>
        </div>

        <!-- The header's right-hand column: the zodiac spoiler in the card's top
             corner, the activity board under it. Both are optional, so the column
             only exists when there is something to put in it. -->
        <div class="pside" v-if="zodiac || (activity && activity.totals.active_days)">
          <!-- Csillagjegyek (REP-16), behind a spoiler. Openly trivia, so it is the
               lightest thing on the card and it is tucked into the corner: on a site
               whose credibility rests on every figure being checkable, a sign set in
               the same register as a voting record would corrode exactly that. Hence
               the reveal — nothing astrological is on the page as it opens, and a
               reader only ever sees it by asking. The trigger is ⛎ (Ophiuchus), the
               one zodiac glyph that is never one of the twelve printed here, so the
               button itself cannot give the sign away. The tip, once open, says
               outright that it means nothing. Glyphs are decoration — the label
               carries it, and each sign names which kind it is for assistive tech
               (A11Y-1). -->
          <div v-if="zodiac" class="row small zodiac" style="gap:.6rem;">
            <button type="button" class="zodiac-peek" aria-controls="zodiac-signs"
                    :aria-expanded="zodiacRevealed ? 'true' : 'false'"
                    :title="zodiacRevealed ? $t('profile.zodiacHide') : $t('profile.zodiacReveal')"
                    @click="zodiacRevealed = !zodiacRevealed">
              <span aria-hidden="true">⛎</span>
              <span class="visually-hidden">{{ zodiacRevealed ? $t('profile.zodiacHide') : $t('profile.zodiacReveal') }}</span>
            </button>
            <!-- v-show, not v-if: the button names the region it controls, so the
                 region has to exist for that reference to resolve. Hidden this way it
                 is out of the accessibility tree too, so nobody — sighted or not —
                 meets the signs before pressing the glyph. The button stays first in
                 the source (it is what is read, and what is reachable, while the signs
                 are hidden); the row is reversed in CSS so the labels open *leftwards*
                 and the glyph itself never moves out from under the pointer. -->
            <span v-show="zodiacRevealed" id="zodiac-signs" class="row small" style="gap:.6rem;">
              <span v-if="zodiac.sun"
                    :aria-label="$t('profile.zodiac') + ': ' + zodiac.sun.label">
                <span aria-hidden="true">{{ zodiac.sun.glyph }}</span> {{ zodiac.sun.label }}
              </span>
              <span v-if="zodiac.animal"
                    :aria-label="$t('profile.chineseZodiac') + ': ' + zodiac.animal.label">
                <span aria-hidden="true">{{ zodiac.animal.glyph }}</span> {{ zodiac.animal.label }}
              </span>
              <HelpTip :label="$t('profile.zodiac')">
                <p>{{ $t('profile.zodiacNote') }}</p>
              </HelpTip>
            </span>
          </div>

          <!-- GitHub-style activity board (REP-8) lives in the header, to the right
               of the bio; shown only when the MP has any activity in scope. -->
          <div class="pactivity" v-if="activity && activity.totals.active_days">
            <ActivityBoard :days="activity.days" :documents-available="activity.documents_available" :from="cycleStart" />
          </div>
        </div>
      </header>

      <div class="pgrid">
        <!-- left: stats + bio -->
        <div class="pcol">
          <section class="card pad">
            <div class="sechead">
              <h2>{{ $t('profile.statistics') }}</h2>
              <HelpTip :label="$t('profile.methodology') + ' · ' + $t('profile.scope')">
                <p>{{ stats.scope.description }} ({{ stats.scope.sessions_covered }} {{ $t('profile.sessionsCovered') }})</p>
                <p>{{ stats.methodology }}</p>
              </HelpTip>
            </div>
            <div class="bignums">
              <div>
                <button type="button" class="num biglink asbtn" @click="scrollToSpeeches">{{ stats.totals.speech_count }}</button>
                <span class="lbl">{{ $t('profile.totalSpeeches') }}</span>
              </div>
              <div>
                <button type="button" class="num biglink asbtn" @click="scrollToSpeeches">{{ formatSpeakingTime(stats.totals.speaking_seconds) }}</button>
                <span class="lbl">{{ $t('profile.totalSpeakingTime') }}</span>
              </div>
              <!-- The count spans every iromány type, so it links to the
                   irományok list (which serves all types when scoped to one
                   submitter) — not to the Törvényjavaslatok page, which is
                   main_type=T only and would read "0 találat" for an MP whose
                   motions are határozati javaslatok, kérdések, etc. -->
              <!-- `bills_submitted` is null (not 0) for anyone upstream reports no
                   own-motion statistics for — every non-MP speaker, and the office
                   holders who never sat in the House at all — so the tile is left
                   out rather than shown with a blank number. A real 0 still shows. -->
              <div v-if="stats.totals.bills_available && stats.totals.bills_submitted !== null">
                <router-link :to="{ name: 'documents', query: { sponsor: id } }" class="num biglink">{{ stats.totals.bills_submitted }}</router-link>
                <span class="lbl">{{ $t('profile.billsSubmitted') }}</span>
              </div>
              <!-- Attendance (REP-3): roll calls with no vote cast — "nem
                   szavazott" + "igazoltan távol" + "nem volt jelen" together, so
                   the headline matches the pie's non-voting slices — nominal + %.
                   Links to this MP's missed roll calls (shareable, filtered). -->
              <div v-if="stats.totals.votes_available && stats.totals.votes_total">
                <router-link v-if="showVotes" :to="{ name: 'votes', query: { person: id, value: 'missed' } }" class="num biglink">{{ stats.totals.votes_missed }}<span class="pct" v-if="stats.totals.votes_missed_pct !== null"> · {{ stats.totals.votes_missed_pct }}%</span></router-link>
                <span v-else class="num">{{ stats.totals.votes_missed }}<span class="pct" v-if="stats.totals.votes_missed_pct !== null"> · {{ stats.totals.votes_missed_pct }}%</span></span>
                <span class="lbl">{{ $t('profile.votesAbsent') }}</span>
              </div>
            </div>
            <!-- REP-3: bills metric hidden, not faked, until the Bills module ships -->
            <p v-if="!stats.totals.bills_available" class="small muted bills-note">ⓘ {{ $t('profile.billsUnavailable') }}</p>

            <!-- Roll-call participation pie (szavazott / tartózkodott / nem
                 szavazott / igazoltan távol / nem volt jelen). Shown only when
                 the Votes module is live and the MP has roll-call votes in scope. -->
            <div v-if="stats.totals.vote_breakdown && stats.totals.vote_breakdown.total"
                 style="margin-top:1.2rem;">
              <PieChart
                :segments="voteBreakdownSegments"
                :extra="voteBreakdownExtra"
                :extra-note="voteBreakdownExtra.length ? $t('profile.vbNotMpNote') : ''"
                :caption="$t('profile.voteBreakdown')"
                :total-label="$t('profile.vbUnit')"
              />
              <div class="fig-foot">
                <EmbedButton
                  kind="vote-participation" :params="{ id: props.id }"
                  :title="(profile && profile.label ? profile.label + ' — ' : '') + $t('profile.voteBreakdown')"
                  :height="330" :max-width="520"
                />
              </div>
            </div>

          </section>

          <!-- Miről beszél? (TOPIC-10). The member's own speeches divided between
               the CAP policy topics, each bar read against a tick showing what the
               whole House gave that topic in the same scope — without which the
               figure reads as a personality when it is mostly the agenda. Rows
               are not controls here: there is no per-member topic list to open
               them into (§10), so the way on is the Témák analysis below. -->
          <section class="card pad" v-if="showTopics && topicRows.length">
            <div class="sechead">
              <h2>{{ $t('profile.topics') }}</h2>
              <HelpTip :label="$t('profile.topics')">
                <p>{{ $t('profile.topicsHelp', { threshold: topicThreshold }) }}</p>
                <p>{{ $t('profile.topicsReferenceNote') }}</p>
                <p>{{ $t('profile.topicsCaveat') }}</p>
              </HelpTip>
            </div>
            <!-- Before the figure, not under it: every share below is a share of
                 the labelled part only (TRUST-1). -->
            <p v-if="topicCoverage" class="small muted topiccov">
              {{ $t('profile.topicsCoverage', { pct: topicPct(topicCoverage.share),
                                                n: topicCoverage.labelled,
                                                total: topicCoverage.total }) }}
            </p>
            <TopicMixChart
              :speech="shownTopics"
              :reference="topicReference"
              :reference-label="$t('profile.topicsHouse')"
              :series-label="$t('profile.topicsOwn')"
              :interactive="false"
              :caption="$t('profile.topicsCaption')"
            />
            <button v-if="topicRows.length > COLLAPSE_LIMIT" type="button"
                    class="btn small showmore" :aria-expanded="expanded.topics"
                    @click="expanded.topics = !expanded.topics">
              {{ expanded.topics ? $t('profile.showLess')
                                 : $t('profile.topicsShowAll', { n: topicRows.length }) }}
            </button>
            <div class="fig-foot">
              <!-- Out to the same labels read as an agenda: who else speaks about
                   them, and how the House's own mix moved. -->
              <router-link class="small topiclink" :to="{ name: 'topics' }">
                {{ $t('profile.topicsAnalysis') }} &rarr;
              </router-link>
              <EmbedButton
                kind="rep-topics" :params="{ id: props.id }"
                :title="(profile && profile.label ? profile.label + ' — ' : '') + $t('profile.topics')"
                :height="185 + topicRows.length * 32" :max-width="620"
              />
            </div>
          </section>

          <section class="card pad" v-if="profile.faction_history && profile.faction_history.length">
            <h2>{{ $t('profile.factionHistory') }}</h2>
            <!-- Real dates, not the cycle label (REP-14): an MP who left their
                 faction mid-term and later rejoined it has three spells all falling
                 in one cycle, and labelling each with the cycle's year span renders
                 the same line three times over. Consecutive spells in one faction
                 arrive already merged into a single run; the cycles it covers stay
                 available as the row's tooltip. -->
            <ul class="timeline">
              <li v-for="(h, i) in profile.faction_history" :key="i">
                <FactionBadge :faction="h.faction" link />
                <span class="muted small" :title="(h.cycles || []).join(' · ')">{{ factionRange(h) }}</span>
              </li>
            </ul>
          </section>

          <!-- Every office (tisztség) the person ever held, newest first, each with
               its real term from the office-holder registry (REP-2). Historical ones
               included — the header shows only the most recent one, and for a former
               minister who is now a back-bench MP that is the whole story otherwise. -->
          <section class="card pad" v-if="profile.offices && profile.offices.length">
            <h2>{{ $t('profile.officeHistory') }}</h2>
            <ul class="plain">
              <li v-for="(o, i) in profile.offices" :key="i" class="small">
                {{ o.title }}
                <span class="muted term" v-if="termRange(o)">{{ termRange(o) }}</span>
              </li>
            </ul>
          </section>

          <section
            class="card pad"
            v-if="committeeSeats.length || (profile.committees && profile.committees.length)"
          >
            <h2>{{ $t('profile.committees') }}</h2>
            <!-- The committees module's own answer: each seat links to the
                 committee, and a seat already given up says when and why. -->
            <ul v-if="committeeSeats.length" class="plain">
              <li v-for="(c, i) in committeeSeats" :key="c.committeeId + '-' + i"
                  class="small">
                <RouterLink :to="{ name: 'committee', params: { id: c.committeeId } }">
                  {{ c.name }}
                </RouterLink>
                <span class="muted" v-if="c.roleLabel || c.role">
                  — {{ c.roleLabel || $t('committees.roles.' + c.role) }}
                </span>
                <span class="muted term" v-if="seatRange(c)">{{ seatRange(c) }}</span>
                <span class="muted" v-if="c.reason"> · {{ c.reason }}</span>
              </li>
            </ul>
            <!-- Fallback: the plain biography list from the MP's own adatlap,
                 which covers every cycle including those the committee scraper
                 has not run for. -->
            <ul v-else class="plain">
              <li v-for="(c, i) in profile.committees.slice(0, 12)" :key="i" class="small">
                {{ c.committee || c }} <span class="muted" v-if="c.role">— {{ c.role }}</span>
                <span class="muted term" v-if="termRange(c)">{{ termRange(c) }}</span>
              </li>
            </ul>
          </section>

          <section class="card pad" v-if="profile.education && profile.education.length">
            <h2>{{ $t('profile.education') }}</h2>
            <ul class="plain">
              <li v-for="(e, i) in profile.education" :key="i" class="small">
                {{ e.degree }} <span class="muted" v-if="e.institution">— {{ e.institution }}</span>
              </li>
            </ul>
          </section>

          <!-- Income: the parliamentary fee (REP-17) and, under it, the other
               income the person lists in their EVNYR declaration (REP-19).
               The fee is the House's own published monthly figure — we do not
               compute it, because computing it gets a fifth of cases wrong (a
               part-month, a §107 deduction, an office the registry does not
               hold). What the card adds is the reading of it: divided by the
               §104(1) base it gives the statutory rate and the section that
               sets it, which is exact arithmetic on official data. Where the
               amount is not a clean multiple we say so instead of forcing it
               onto the nearest rule. The declared amounts are listed, never
               added to it or to each other. -->
          <section class="card pad salary" v-if="salary || declaredIncome">
            <div class="sechead">
              <h2>{{ declaredIncome ? $t('profile.income') : $t('profile.salary') }}</h2>
              <HelpTip :label="declaredIncome ? $t('profile.income') : $t('profile.salary')">
                <p v-if="salary">{{ $t('profile.salaryNote') }}</p>
                <p v-if="declaredIncome">{{ $t('income.note') }}</p>
              </HelpTip>
            </div>
            <template v-if="salary">
              <h3 v-if="declaredIncome" class="feehead">{{ $t('profile.salaryFee') }}</h3>
              <p class="amount">
                <strong>{{ fmtHuf(salary.amount_huf) }}</strong>
                <span class="muted small unit">{{ $t('profile.salaryPerMonth') }}</span>
              </p>
              <p class="small muted month">{{ $t('profile.salaryMonth', { month: fmtMonth(salary.month) }) }}</p>

              <!-- The calculation behind the figure. -->
              <div class="basis" v-if="salary.basis">
                <template v-if="salary.basis.exact">
                  <p class="small">
                    {{ $t('profile.salaryBasis', {
                         section: salary.basis.base_section,
                         amount: fmtHuf(salary.basis.base_huf),
                         multiplier: fmtMultiplier(salary.basis.multiplier) }) }}
                  </p>
                  <!-- Name the office only where our own record agrees with what was
                       paid; otherwise list every section that sets this rate, since
                       the amount alone cannot say which of them applies. -->
                  <p class="small muted" v-if="salary.basis.role">
                    {{ $t('profile.salaryBasisRole', {
                         role: $t(`profile.salaryRole.${salary.basis.role}`),
                         section: salary.basis.sections[0] }) }}
                  </p>
                  <p class="small muted" v-else-if="salary.basis.sections.length">
                    {{ $t('profile.salaryBasisSections', { sections: salary.basis.sections.join(', ') }) }}
                  </p>
                </template>
                <p class="small" v-else>
                  {{ $t('profile.salaryBasisInexact', { multiplier: fmtMultiplier(salary.basis.multiplier) }) }}
                </p>
                <p class="small muted formula">
                  {{ $t('profile.salaryBaseFormula', {
                       formula: salary.basis.base_formula,
                       date: formatLongDate(salary.basis.base_valid_from, locale) }) }}
                </p>
              </div>

              <template v-if="salaryHistory.length">
                <h3 class="small histhead">{{ $t('profile.salaryHistory') }}</h3>
                <ul class="plain hist">
                  <li v-for="h in shown(salaryHistory, 'salary')" :key="h.month" class="small">
                    <span>{{ fmtMonth(h.month) }}</span>
                    <span class="histnum">{{ fmtHuf(h.amount_huf) }}</span>
                  </li>
                </ul>
                <button v-if="salaryHistory.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
                  :aria-expanded="expanded.salary" @click="expanded.salary = !expanded.salary">
                  {{ expanded.salary ? $t('profile.showLess') : $t('profile.showMore') }}
                </button>
              </template>

              <ul class="plain caveats">
                <li class="small muted">{{ $t('profile.salarySource') }}</li>
                <li v-for="c in salary.caveats" :key="c" class="small muted">
                  {{ $t(`profile.salaryCaveat${c === 'excludes_expenses' ? 'Expenses'
                        : c === 'government_office' ? 'Government' : 'PartialMonth'}`) }}
                </li>
              </ul>
            </template>
            <DeclaredIncome v-if="declaredIncome" :income="declaredIncome" :with-fee="!!salary"
              :class="{ divided: !!salary }" />
          </section>

          <!-- Asset declarations (vagyonnyilatkozatok, REP-13), newest first, each
               linking to its PDF on parlament.hu. Biography, not statistics: the
               whole series is shown whatever cycle is selected. A declaration that
               was due but never published stays in the list as a dated, unlinked
               row — dropping it would hide the very fact worth seeing. -->
          <section class="card pad" v-if="declarations.length">
            <div class="sechead">
              <h2>{{ $t('profile.assetDeclarations') }} <span class="muted small">({{ declarations.length }})</span></h2>
              <HelpTip :label="$t('profile.assetDeclarations')">
                <p>{{ $t('profile.assetDeclarationsNote') }}</p>
              </HelpTip>
            </div>
            <ul class="plain">
              <li v-for="(d, i) in shown(declarations, 'declarations')" :key="d.id || i" class="small">
                <!-- Filed in the EVNYR system (REP-18): the title opens the
                     declaration's own page on parlament.hu, the PDF sits beside
                     it once the scraper has read its link, and the contents
                     fold out underneath. -->
                <template v-if="isEvnyr(d)">
                  <a :href="d.url" target="_blank" rel="noopener">{{ declarationTitle(d) }}</a>
                  <template v-if="d.pdfUrl"> · <a :href="d.pdfUrl" target="_blank" rel="noopener">PDF</a></template>
                  <span class="muted term" v-if="d.finalizedAt">{{ $t('profile.declarationFinalized', { date: formatDate(d.finalizedAt) }) }}</span>
                  <span class="muted decl-office" v-if="d.office">{{ d.office }}</span>
                  <details v-if="showDeclarationContent(d)" class="decl-details">
                    <summary>{{ $t('profile.declarationContents') }}</summary>
                    <AssetDeclarationContent :content="d.content" />
                    <p class="muted decl-source">{{ $t('profile.declarationSource', { date: formatDate(d.snapshotAt) }) }}</p>
                  </details>
                </template>
                <a v-else-if="d.url" :href="d.url" target="_blank" rel="noopener">
                  {{ d.title || $t('profile.assetDeclarations') }}<template v-if="isPdf(d)"> (PDF)</template>
                </a>
                <span v-else>
                  {{ d.title || $t('profile.assetDeclarations') }}
                  <span class="muted">— {{ $t('profile.assetDeclarationMissing') }}</span>
                </span>
                <span class="muted term" v-if="d.assetDate || d.deadline">
                  <template v-if="d.assetDate">{{ $t('profile.assetDeclarationDate', { date: formatDateLocal(d.assetDate) }) }}</template>
                  <template v-if="!d.url && d.deadline"><template v-if="d.assetDate"> · </template>{{ $t('profile.assetDeclarationDeadline', { date: formatDateLocal(d.deadline) }) }}</template>
                </span>
              </li>
            </ul>
            <button v-if="declarations.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
              :aria-expanded="expanded.declarations" @click="expanded.declarations = !expanded.declarations">
              {{ expanded.declarations ? $t('profile.showLess') : $t('profile.showMore') }}
            </button>
          </section>
        </div>

        <!-- right: bills + speeches -->
        <div class="pcol">
          <!-- Submitted irományok, split by main type: questions (K/A/I), bills
               (T/H), and everything else — each its own section (BILL-9). -->
          <section class="card pad" v-for="sec in docSections" :key="sec.key">
            <h2>{{ $t(sec.titleKey) }} <span class="muted small">({{ sec.data.total }})</span></h2>
            <ul class="billmini">
              <li v-for="b in shown(sec.data.bills, sec.key)" :key="b.id">
                <router-link :to="{ name: 'bill', params: { id: b.id } }" class="billitem">
                  <span class="billitem-head">
                    <span class="bnum">{{ b.bill_number }}</span>
                    <span class="badge" v-if="b.status">{{ b.status }}</span>
                  </span>
                  <span :class="['btitle', { withdrawn: isWithdrawn(b.status) }]">{{ b.title }}</span>
                </router-link>
              </li>
            </ul>
            <button v-if="sec.data.bills.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
              :aria-expanded="expanded[sec.key]" @click="expanded[sec.key] = !expanded[sec.key]">
              {{ expanded[sec.key] ? $t('profile.showLess') : $t('profile.showMore') }}
            </button>
            <!-- The buckets are fetched with limit 100, but the header shows the
                 true total — say so instead of silently truncating. -->
            <p v-if="expanded[sec.key] && sec.data.total > sec.data.bills.length" class="muted small">
              {{ $t('profile.showingFirst', { n: sec.data.bills.length }) }}
            </p>
          </section>

          <!-- Votes grouped by sitting day; each day is a spoiler that lazily
               loads its roll-call votes on first expand (EXT-2). -->
          <section class="card pad" v-if="showVotes && voteDays && voteDays.total">
            <div class="sechead">
              <h2>{{ $t('profile.votes') }} <span class="muted small">({{ voteDays.total }})</span></h2>
              <HelpTip :label="$t('profile.votes')">
                <p>{{ $t('profile.votesNote') }}</p>
              </HelpTip>
            </div>
            <ul class="daylist">
              <li v-for="d in shown(voteDays.days, 'votes')" :key="d.date" class="dayitem">
                <button type="button" class="dayhead" :aria-expanded="!!openVoteDays[d.date]" @click="toggleVoteDay(d)">
                  <span class="caret" aria-hidden="true">{{ openVoteDays[d.date] ? '▾' : '▸' }}</span>
                  <strong>{{ formatDate(d.date) }}</strong>
                  <span class="muted small daycount">{{ d.count }} {{ $t('profile.votesDayCount') }}</span>
                </button>
                <div v-if="openVoteDays[d.date]" class="daybody">
                  <p v-if="voteDayCache[d.date] && voteDayCache[d.date].loading" class="muted small">…</p>
                  <p v-else-if="voteDayCache[d.date] && voteDayCache[d.date].error" class="muted small">
                    {{ $t('profile.votesLoadError') }}
                  </p>
                  <ul v-else-if="voteDayCache[d.date]" class="votemini">
                    <li v-for="v in voteDayCache[d.date].list" :key="v.id">
                      <router-link :to="{ name: 'vote', params: { id: v.id } }" class="voteitem">
                        <span class="vchip" :class="VOTE_CLASS[v.value_code] || 'other'">{{ $t('votes.' + v.value_code) }}</span>
                        <span class="vmeta">
                          <span class="vsub">{{ v.subject }}</span>
                          <span class="muted small" v-if="v.subjects.length">
                            <template v-for="(s, i) in v.subjects" :key="i">{{ i ? ' · ' : '' }}{{ s.bill_number }}</template>
                          </span>
                        </span>
                      </router-link>
                    </li>
                  </ul>
                </div>
              </li>
            </ul>
            <button v-if="voteDays.days.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
              :aria-expanded="expanded.votes" @click="expanded.votes = !expanded.votes">
              {{ expanded.votes ? $t('profile.showLess') : $t('profile.showMore') }}
            </button>
          </section>

          <!-- Which places this member talks about, and whether they are their own
               (§6D TEL-9). Two measures kept apart, and omitted rather than zeroed
               for a list MP: absence of a constituency is not a score of nought. -->
          <section class="card pad" v-if="showSettlements && settlements
                                          && (settlements.settlements.length || settlements.own)">
            <div class="sechead">
              <h2>{{ $t('settlements.profileTitle') }}</h2>
              <HelpTip :label="$t('settlements.profileTitle')">
                <p>{{ $t('settlements.repsMethodology') }}</p>
                <p>{{ $t('settlements.repsCaveat') }}</p>
              </HelpTip>
            </div>
            <div v-if="settlements.own" class="telown">
              <div class="telstat">
                <strong>{{ settlements.own.focus == null
                             ? '—' : Math.round(settlements.own.focus * 100) + '%' }}</strong>
                <span class="muted small">{{ $t('settlements.profileFocus') }}</span>
              </div>
              <div class="telstat">
                <strong>{{ settlements.own.coverage == null
                             ? '—' : Math.round(settlements.own.coverage * 100) + '%' }}</strong>
                <span class="muted small">
                  {{ $t('settlements.profileCoverage') }}
                  ({{ settlements.own.own_named }}/{{ settlements.own.own_total }})
                </span>
              </div>
              <p class="muted small telseat">{{ settlements.own.constituency }}</p>
            </div>
            <p v-else class="muted small">{{ $t('settlements.profileNoOwn') }}</p>

            <p v-if="!settlements.settlements.length" class="muted small">
              {{ $t('settlements.profileEmpty') }}
            </p>
            <template v-else>
              <h3 class="telhead">{{ $t('settlements.profileTop') }}</h3>
              <ul class="tellist">
                <li v-for="tl in settlements.settlements" :key="tl.id">
                  <router-link :to="{ name: 'settlement',
                                      params: { maz: tl.id.split('/')[0],
                                                taz: tl.id.split('/')[1] } }">
                    {{ tl.name }}
                  </router-link>
                  <span v-if="tl.own" class="ownchip">{{ $t('settlements.profileOwnTag') }}</span>
                  <span class="muted small telnum">{{ tl.mentions }}</span>
                </li>
              </ul>
            </template>
          </section>

          <!-- Speeches grouped by sitting day; each day is a spoiler that lazily
               loads its speeches on first expand (REP-2). -->
          <section class="card pad" ref="speechesSection">
            <div class="sechead">
              <!-- "Plenáris" once the committee list sits beside it: a bare
                   "Felszólalások" would then read as all of them. -->
              <h2>{{ $t(hasCommitteeSpeeches ? 'profile.plenarySpeeches' : 'profile.speeches') }} <span class="muted small" v-if="speechDays">({{ speechDays.total }})</span></h2>
              <!-- Out to the search page, pre-filtered to this member (SEA-3):
                   the list below is browsable by day, but "what did they say
                   about X" is a question only the full-text search answers.
                   Dropped when there is nothing to search — an empty filtered
                   result page is not an answer worth sending the reader to. -->
              <router-link v-if="speechDays && speechDays.total" class="small seclink"
                           :to="{ name: 'search', query: { person_id: id } }">
                {{ $t('profile.searchSpeeches') }} &rarr;
              </router-link>
            </div>
            <p v-if="speechDays && speechDays.total === 0" class="muted">{{ $t('profile.noSpeeches') }}</p>
            <ul v-else-if="speechDays" class="daylist speechdays">
              <li v-for="d in shown(speechDays.days, 'days')" :key="d.session_id" class="dayitem">
                <button type="button" class="dayhead" :aria-expanded="!!openDays[d.session_id]" @click="toggleDay(d)">
                  <span class="caret" aria-hidden="true">{{ openDays[d.session_id] ? '▾' : '▸' }}</span>
                  <strong>{{ formatDate(d.date) }}</strong>
                  <span class="muted small daycount">{{ d.count }} {{ $t('profile.speechesDayCount') }}</span>
                  <!-- Mini bar: this day's speech count as a share of the MP's
                       busiest day, so the list itself carries the shape the
                       separate per-day chart used to show. Decorative — the
                       count beside it is the accessible reading. With a single
                       day there is nothing to compare against, so it's left out
                       rather than drawn as a full-width slab. -->
                  <span class="daybar" v-if="maxDayCount && speechDays.days.length > 1" aria-hidden="true">
                    <span class="daybar-fill" :style="{ width: Math.round((d.count / maxDayCount) * 100) + '%' }"></span>
                  </span>
                  <span class="muted small daytime" v-if="d.seconds">⏱ {{ formatSpeakingTime(d.seconds) }}</span>
                </button>
                <div v-if="openDays[d.session_id]" class="daybody">
                  <p v-if="dayCache[d.session_id] && dayCache[d.session_id].loading" class="muted small">…</p>
                  <p v-else-if="dayCache[d.session_id] && dayCache[d.session_id].error" class="muted small">
                    {{ $t('profile.speechesLoadError') }}
                  </p>
                  <ul v-else-if="dayCache[d.session_id]" class="speechlist">
                    <li v-for="s in dayCache[d.session_id].list" :key="s.uid">
                      <router-link :to="{ name: 'viewer', params: { uid: s.uid } }" class="speechitem">
                        <div class="row small" style="gap:.6rem;">
                          <span class="badge" v-if="s.agenda_type">{{ agendaLabel(s.agenda_type) }}</span>
                          <span class="muted" v-if="s.duration">⏱ {{ formatDuration(s.duration) }}</span>
                        </div>
                        <p class="excerpt">{{ s.excerpt || (s.has_text ? '' : $t('viewer.videoOnly')) }}</p>
                      </router-link>
                    </li>
                  </ul>
                </div>
              </li>
            </ul>
            <button v-if="speechDays && speechDays.days.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
              :aria-expanded="expanded.days" @click="expanded.days = !expanded.days">
              {{ expanded.days ? $t('profile.showLess') : $t('profile.showMore') }}
            </button>
          </section>

          <!-- Committee speeches (BIZ-35), one spoiler per sitting, lazily
               loaded like the plenary days above. Each speech opens at its own
               anchor in the sitting's minutes (BIZ-29). -->
          <section class="card pad" v-if="showCommittees && hasCommitteeSpeeches">
            <div class="sechead wraps">
              <h2>{{ $t('profile.committeeSpeeches') }} <span class="muted small">({{ fmtNum(committeeSittings.total) }})</span></h2>
              <HelpTip :label="$t('profile.committeeSpeeches')">
                <p>{{ $t('profile.committeeSpeechesNote') }}</p>
                <p v-if="committeeSittings.chairTotal">{{ $t('profile.committeeSpeechesChairNote') }}</p>
              </HelpTip>
              <router-link class="small seclink"
                           :to="{ name: 'search', query: { in: 'committee', person_id: id } }">
                {{ $t('profile.searchCommitteeSpeeches') }} &rarr;
              </router-link>
            </div>
            <p class="small muted cmtsummary">
              {{ $t('profile.committeeSummary', { sittings: fmtNum(committeeSittings.sittings.length),
                                                  words: fmtNum(committeeSittings.words) }) }}<template
                v-if="committeeSittings.chairTotal"> · {{ $t('profile.committeeChairTotal', { n: fmtNum(committeeSittings.chairTotal) }) }}</template>
            </p>
            <p v-if="committeeCoverage" class="small muted cmtsummary">ⓘ {{ $t('profile.committeeCoverage', { cycles: committeeCoverage }) }}</p>
            <ul class="daylist speechdays">
              <li v-for="s in shown(committeeSittings.sittings, 'committee')" :key="s.meetingId" class="dayitem">
                <button type="button" class="dayhead sittinghead" :aria-expanded="!!openCommitteeSittings[s.meetingId]"
                        @click="toggleCommitteeSitting(s)">
                  <span class="caret" aria-hidden="true">{{ openCommitteeSittings[s.meetingId] ? '▾' : '▸' }}</span>
                  <strong>{{ s.heldOn ? formatDate(s.heldOn) : formatDateLocal(s.heldAt) }}</strong>
                  <span class="muted small daycount">{{ s.count }} {{ $t('profile.speechesDayCount') }}</span>
                  <!-- Sized by words, the figure printed beside it (BIZ-25). -->
                  <span class="daybar" v-if="maxSittingWords && committeeSittings.sittings.length > 1" aria-hidden="true">
                    <span class="daybar-fill" :style="{ width: Math.round((s.words / maxSittingWords) * 100) + '%' }"></span>
                  </span>
                  <span class="muted small daytime">{{ $t('committees.words', { count: fmtNum(s.words) }) }}</span>
                  <span class="small sittingname">
                    {{ s.committeeName }}<span v-if="s.chairCount" class="muted"> · {{ $t('profile.committeeChairing') }}</span>
                  </span>
                </button>
                <div v-if="openCommitteeSittings[s.meetingId]" class="daybody">
                  <p v-if="committeeSpeechCache[s.meetingId] && committeeSpeechCache[s.meetingId].loading" class="muted small">…</p>
                  <p v-else-if="committeeSpeechCache[s.meetingId] && committeeSpeechCache[s.meetingId].error" class="muted small">
                    {{ $t('profile.speechesLoadError') }}
                  </p>
                  <template v-else-if="committeeSpeechCache[s.meetingId]">
                    <ul class="speechlist">
                      <li v-for="sp in committeeSpeechCache[s.meetingId].list" :key="sp.ord">
                        <router-link :to="{ name: 'committee-minutes', params: { meetingId: s.meetingId }, hash: '#sp-' + sp.ord }"
                                     class="speechitem">
                          <div class="row small" style="gap:.6rem;">
                            <span class="badge" v-if="sp.chair">{{ $t('profile.committeeChairing') }}</span>
                            <span class="badge" v-if="sp.continued" :title="$t('committees.speechContinuedNote')">{{ $t('committees.speechContinued') }}</span>
                            <span class="muted">{{ $t('committees.words', { count: fmtNum(sp.words) }) }}</span>
                          </div>
                          <!-- The agenda heading it was made under: the minutes'
                               counterpart of a plenary speech's agenda badge. -->
                          <p v-if="sp.section" class="small muted cmtsection">{{ sp.section }}</p>
                          <p class="excerpt">{{ sp.excerpt }}</p>
                        </router-link>
                      </li>
                    </ul>
                    <router-link class="small sittinglink"
                                 :to="{ name: 'committee-minutes', params: { meetingId: s.meetingId } }">
                      {{ $t('profile.committeeOpenMinutes') }} &rarr;
                    </router-link>
                  </template>
                </div>
              </li>
            </ul>
            <button v-if="committeeSittings.sittings.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
              :aria-expanded="expanded.committee" @click="expanded.committee = !expanded.committee">
              {{ expanded.committee ? $t('profile.showLess') : $t('profile.showMore') }}
            </button>
          </section>
        </div>
      </div>
    </div>
  </StateBlock>
</template>

<style scoped>
/* Trivia, and dressed as trivia (REP-16): the faintest ink on the card and a size
   down from everything else on it, parked in the top-right corner where it is out
   of the reading path of the identity block entirely. Right-aligned, because the
   revealed labels have to grow inwards — the glyph is the thing the reader aims
   at, so it stays put. */
.zodiac {
  flex-direction: row-reverse; align-self: flex-end;
  color: var(--ink-faint); font-size: .8rem;
}
/* The spoiler trigger. The glyph is the entire affordance, so it needs a hit area
   a thumb can find and a hover state that admits it is a control — but not one
   drop more ink than trivia has earned, which is why it stays a bare glyph rather
   than becoming a button-shaped button. */
.zodiac-peek {
  background: none; border: 0; border-radius: 4px; padding: .1rem .25rem;
  margin: -.1rem 0; cursor: pointer; line-height: 1; font-size: 1rem;
  color: var(--ink-faint); opacity: .7;
}
.zodiac-peek:hover, .zodiac-peek:focus-visible,
.zodiac-peek[aria-expanded="true"] { opacity: 1; color: var(--accent); }

/* The navigation row above the card: back on the left, "compare" opposite it on
   the right (REP-15). Both are quiet small links — this row is for leaving the
   page, so nothing on it should read as a call to action. */
.ptop { display: flex; align-items: baseline; justify-content: space-between; gap: 1rem; }
.cmplink { color: var(--ink-faint); white-space: nowrap; text-decoration: none; }
.cmplink:hover, .cmplink:focus-visible { color: var(--accent); text-decoration: underline; }

.phead { display: flex; gap: 1.2rem; align-items: flex-start; margin: .8rem 0 1rem; flex-wrap: wrap; }
.phead h1 { margin: 0; }
/* name on top (with the share button beside it), then the portrait and bio
   side by side below it */
.pname { display: flex; align-items: center; gap: 1rem; flex-wrap: wrap; margin-bottom: .6rem; }
/* Grows to fill whatever the activity board leaves, and — the point of the
   explicit flex-basis — is measured at that basis rather than at its max-content
   width when `.phead` decides where to break. Left at `auto`, the long office
   title made the bio's max-content plus the 200-day board overflow the card, so
   the board wrapped onto a row of its own instead of shrinking the bio beside
   it. Below ~26rem of bio there is no room for both and wrapping is right. */
.pmain { flex: 1 1 26rem; min-width: 0; }
.pident { display: flex; gap: 1.2rem; align-items: flex-start; }
/* Government office (tisztség) line: a muted label above the office name, so a
   non-MP speaker (minister/state secretary) reads as clearly identified. */
.office { margin-bottom: .55rem; }
.office-label { display: block; font-size: .72rem; font-weight: 600; letter-spacing: .02em;
  text-transform: uppercase; color: var(--ink-faint); }
.office-val { font-size: 1.02rem; font-weight: 700; color: var(--ink); }
/* …and, on its own line under the office name, when it was held — the office is
   never shown undated (REP-2). Muted and small: it qualifies the title, not
   competing with it. */
.office-when { display: block; font-size: .8rem; color: var(--ink-soft); }
/* The mandate sits under the faction badge, so it leads with a little air; its
   term is a plain fact rather than the headline the office is. */
.office.mandate { margin-top: .55rem; }
.office.mandate .office-val { font-size: .95rem; font-weight: 600; }
.handover { margin-top: -.25rem; }
/* Brand marks in the header links row (Wikipedia serif "W", K-Monitor logo) —
   small "logo chips" matching the inline transcript entity badges. */
.link-badge { display: inline-flex; align-items: center; justify-content: center;
  width: 1.05em; height: 1.05em; vertical-align: -0.18em; margin-right: .05em;
  border-radius: 3px; overflow: hidden; border: 1px solid var(--line);
  background: var(--surface); }
.link-badge img { width: 100%; height: 100%; object-fit: contain; display: block; }
.link-badge--w { font-family: Georgia, "Times New Roman", serif; font-weight: 700;
  font-size: .82em; line-height: 1; color: var(--ink); }
.links a:hover .link-badge { border-color: var(--accent); }
/* The header's right-hand column: zodiac corner on top, activity board below.
   `min-width: 0` on both so the board — which scrolls horizontally when it is
   wider than the space left — can actually shrink instead of forcing the header
   to wrap. No auto margin: `.pmain` grows into the free space, so the column is
   already flush with the card's right edge beside it, and when the header does
   wrap (narrow viewports) it lines up with the bio instead of floating right. */
.pside { display: flex; flex-direction: column; gap: .5rem; min-width: 0; max-width: 100%; }
.pactivity { max-width: 100%; min-width: 0; }
.topiccov { margin: 0 0 .6rem; }
/* The link out sits at the left end of the figure's footer row, opposite the
   embed control (`.fig-foot` pushes its last child to the right). */
.topiclink { margin-right: auto; }
.pgrid { display: grid; grid-template-columns: 1fr 1fr; gap: 1.2rem; align-items: start; }
/* An EVNYR declaration (REP-18): the post it was filed for on a line of its own
   under the title, and the contents folding out below, quiet until opened. */
.decl-office { display: block; font-size: .78rem; }
.decl-details { margin: .3rem 0 .6rem; }
.decl-details > summary { cursor: pointer; color: var(--accent); font-size: .8rem; }
.decl-source { font-size: .72rem; margin: .4rem 0 0; }
.pcol { display: flex; flex-direction: column; gap: 1.2rem; }
.bignums { display: flex; gap: 2rem; flex-wrap: wrap; }
.bignums .num { font-size: 1.8rem; font-weight: 800; color: var(--accent); display: block; }
.bignums .lbl { font-size: .82rem; color: var(--ink-faint); }
.bignums .biglink { text-decoration: none; }
.bignums .pct { font-size: 1rem; font-weight: 700; color: var(--ink-soft); }
.bignums .biglink:hover { text-decoration: underline; }
/* a stat number that acts as a link but scrolls in-page (a <button>): strip the
   native chrome so it reads identically to the router-link stats around it */
.bignums .asbtn { background: none; border: 0; padding: 0; cursor: pointer; font: inherit; text-align: left; }
.bignums .asbtn.num { font-size: 1.8rem; font-weight: 800; color: var(--accent); display: block; }
.bills-note { margin-top: .8rem; }
/* heading + help-icon row; the icon carries the section's description (REP-5) */
.sechead { display: flex; align-items: center; gap: .35rem; margin-bottom: .6rem; }
.sechead h2 { margin: 0; }
/* The section's exit link sits at the far end of the header row, away from the
   title it belongs to but out of the reading path of the list under it. */
.seclink { margin-left: auto; white-space: nowrap; }
/* A longer title + link pair than a phone column holds: the link drops to a
   line of its own (still right-aligned) instead of widening the page. */
.sechead.wraps { flex-wrap: wrap; }
.timeline, .plain { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: .4rem; }
.timeline li { display: flex; gap: .6rem; align-items: center; }
/* Committee term dates on their own line, so the committee name stays scannable. */
.plain .term { display: block; font-variant-numeric: tabular-nums; }
.billmini { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: .4rem; }
.billitem { display: flex; flex-direction: column; gap: .3rem; padding: .5rem .7rem; border-radius: 8px; color: var(--ink); border: 1px solid var(--line); }
.billitem:hover { background: var(--accent-soft); text-decoration: none; }
.billitem-head { display: flex; gap: .5rem; align-items: center; flex-wrap: wrap; }
.billitem .bnum { font-weight: 800; color: var(--accent); }
.billitem .btitle { color: var(--ink); }
.votemini { list-style: none; padding: 0; margin: .5rem 0 0; display: flex; flex-direction: column; gap: .4rem; }
/* the vote chip sits in a bottom-right gutter (absolute) so its varying width
   (Igen / Tartózkodás …) never shifts the subject text's left edge */
.voteitem { position: relative; display: block; padding: .5rem 5.5rem .5rem .7rem; border-radius: 8px; color: var(--ink); border: 1px solid var(--line); }
.voteitem:hover { background: var(--accent-soft); text-decoration: none; }
.vmeta { display: flex; flex-direction: column; gap: .15rem; min-width: 0; }
.vsub { font-weight: 600; }
.vchip { position: absolute; right: .7rem; bottom: .5rem; font-size: .72rem; font-weight: 700; line-height: 1.6; padding: 0 .5rem; border-radius: 999px; color: #fff; white-space: nowrap; }
.vchip.yes { background: #2e7d32; } .vchip.no { background: #c62828; }
.vchip.abstain { background: #8a8780; } .vchip.novote { background: #c79a2e; }
.vchip.absent { background: #7c8288; } .vchip.other { background: #777; }
/* sitting-day spoilers: a clickable header row, body revealed on expand */
.daylist { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: .5rem; }
.dayitem { border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
.dayhead {
  display: flex; align-items: center; gap: .6rem; width: 100%; text-align: left;
  padding: .6rem .7rem; background: transparent; border: 0; cursor: pointer; color: var(--ink);
}
.dayhead:hover { background: var(--accent-soft); }
.dayhead .caret { color: var(--ink-faint); font-size: .8rem; }
.dayhead .daycount { margin-right: auto; }
/* speech days carry a proportional mini bar, so the count no longer has to push
   the rest of the row apart — the bar takes the free space next to it, and the
   speaking time keeps its right edge whether or not a bar is drawn */
.speechdays .dayhead .daycount { margin-right: 0; white-space: nowrap; }
.speechdays .dayhead .daytime { margin-left: auto; white-space: nowrap; }
.daybar {
  flex: 1 1 40px; max-width: 170px; min-width: 32px;
  height: 8px; border-radius: 999px; background: #eceae4; overflow: hidden;
}
.daybar-fill { display: block; height: 100%; border-radius: 999px; background: var(--accent); min-width: 3px; }
/* A committee sitting's row (BIZ-35) also names the body; it takes a line of its
   own under the date, indented past the caret, since names run long
   ("…Bizottság Alkotmányvédelmi Albizottsága"). */
.sittinghead { flex-wrap: wrap; row-gap: .15rem; }
.sittinghead .sittingname { flex: 1 0 100%; padding-left: 1.2rem; color: var(--ink-soft); }
.cmtsummary { margin: -.2rem 0 .6rem; }
/* Clamped rather than `nowrap`: an unbreakable line sets the min-content width
   of the `1fr` grid column it sits in, and pushes the page wider than a phone. */
.cmtsection { margin: .3rem 0 0; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 1; -webkit-box-orient: vertical; }
.sittinglink { display: inline-block; margin-top: .5rem; }
.daybody { padding: 0 .7rem .6rem; }
.daybody .speechlist { margin-top: .2rem; }
.daybody .speechitem { border-color: var(--line); }
.speechlist { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: .5rem; }
.speechitem { display: block; padding: .6rem .7rem; border-radius: 8px; color: var(--ink); border: 1px solid var(--line); }
.speechitem:hover { background: var(--accent-soft); text-decoration: none; }
.excerpt { margin: .3rem 0 0; color: var(--ink-soft); font-size: .9rem; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
/* quiet, full-width "show more / less" toggle for a collapsed long list */
.showmore {
  display: block; width: 100%; margin-top: .7rem; padding: .5rem;
  background: transparent; color: var(--ink-soft);
  border: 1px solid var(--line); border-radius: 8px; font-weight: 600;
}
.showmore:hover { background: var(--accent-soft); color: var(--accent); border-color: var(--accent-soft); }
@media (max-width: 820px) { .pgrid { grid-template-columns: 1fr; } }
/* §6D settlement panel */
.telown { display: flex; flex-wrap: wrap; gap: .3rem 1.6rem; align-items: baseline; }
.telstat { display: flex; flex-direction: column; gap: .05rem; }
.telstat strong { font-size: 1.3rem; font-variant-numeric: tabular-nums; }
.telseat { flex: 1 1 100%; margin: .1rem 0 0; }
.telhead { font-size: .9rem; margin: .8rem 0 .3rem; color: var(--ink-soft); }
.tellist { list-style: none; padding: 0; margin: 0; display: grid; gap: .1rem; }
.tellist li { display: flex; align-items: center; gap: .4rem; }
.tellist .telnum { margin-left: auto; font-variant-numeric: tabular-nums; }
/* The "own seat" marker is a word, never colour alone (A11Y-1). */
.ownchip {
  font-size: .68rem; padding: .05rem .3rem; border-radius: 999px;
  background: var(--accent-soft); color: var(--accent); white-space: nowrap;
}
/* REP-17 remuneration. The published amount leads; everything that qualifies it —
   the arithmetic, the source, the exclusions — sits in the same card, because a
   figure about a named person must not be readable without them. */
.salary .amount { margin: .2rem 0 0; display: flex; flex-wrap: wrap; gap: .1rem .4rem; align-items: baseline; }
.salary .amount strong { font-size: 1.45rem; font-variant-numeric: tabular-nums; }
.salary .unit { white-space: nowrap; }
.salary .month { margin: .15rem 0 0; }
.salary .basis { margin: .6rem 0 0; }
.salary .basis p { margin: 0 0 .25rem; }
.salary .basis .formula { margin: .45rem 0 0; }
.salary .histhead { margin: .75rem 0 .25rem; color: var(--ink-soft); font-size: .9rem; }
.salary .hist { display: grid; gap: .1rem; }
.salary .hist li { display: flex; align-items: baseline; gap: .5rem; }
.salary .hist .histnum { margin-left: auto; font-variant-numeric: tabular-nums; }
.salary .caveats { margin: .6rem 0 0; display: grid; gap: .35rem; border-top: 1px solid var(--line); padding-top: .5rem; }
/* With the declared income under it (REP-19), the fee gets a heading of its own
   and the two halves a rule between them: one card, two sources. */
.salary .feehead { margin: .1rem 0 0; font-size: .95rem; }
.salary .divided { margin-top: .9rem; padding-top: .7rem; border-top: 1px solid var(--line); }
</style>
