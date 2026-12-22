<script setup>
// Single bill detail (Bills module). Shows the bill's metadata, sponsors (each
// MP linked to their profile, EXT-2), the legislative-stage timeline, and the
// full detail sheet from parlament.hu: event history, votes, committee events,
// negotiating committees, deadlines, justification/background documents and the
// non-self-standing motion summary. Links to the official text (LEGAL-1).
import { ref, reactive, computed, watch, onMounted, nextTick } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { api } from '../../api.js'
import { store, loadMeta } from '../../store.js'
import { formatDate, formatDateLocal, formatDateTime, isWithdrawn } from '../../format.js'
import StateBlock from '../../components/StateBlock.vue'
import FactionBadge from '../../components/FactionBadge.vue'
import SpeakerLink from '../../components/SpeakerLink.vue'
import HlsPlayer from '../../components/HlsPlayer.vue'
import ShareButton from '../../components/ShareButton.vue'
import TopicBadge from '../../components/TopicBadge.vue'
import SplitFlag from '../../components/SplitFlag.vue'
import { splitHint } from '../../lib/splits.js'
import HelpTip from '../../components/HelpTip.vue'
import LawChanges from './LawChanges.vue'
import BillEvolution from './BillEvolution.vue'
import AmendmentPoints from './AmendmentPoints.vue'
import CommitteeReport from '../../components/CommitteeReport.vue'
import { usePageTitle } from '../../lib/pageTitle.js'
import { motionAnchor, motionLocation } from '../../lib/motionLink.js'

const props = defineProps({ id: String })
const route = useRoute()

const bill = ref(null)
const { t } = useI18n()
// Tab title: the number (the canonical citation) and the subject, falling back
// to type + number — as the server's card has it (og.py `_share_iromany`).
usePageTitle(() => {
  const b = bill.value
  if (!b) return ''
  const number = b.bill_number
  const subject = (b.title || '').trim()
  const type = (b.type || '').trim()
  if (subject) return number ? `${number} – ${subject}` : subject
  if (number) return type ? `${type.charAt(0).toUpperCase()}${type.slice(1)} ${number}` : number
  return t('pageTitle.document')
})
const loading = ref(false)
const error = ref(false)
// The bill's text: usually one file, but a budget comes in several (the bill, the
// annexes of its reasoning, the chapter volumes), each listed under its title.
const texts = computed(() => {
  const b = bill.value
  if (b?.texts?.length) return b.texts
  return b?.text_url ? [{ url: b.text_url, title: null, caption: b.text_caption }] : []
})
// The embedded PDF is heavy, so it isn't loaded until the user asks: the <iframe>
// is only rendered (and its src only fetched) after clicking "show document".
// Holds the URLs of the files currently shown.
const docsOpen = ref(new Set())
function toggleDoc(url) {
  if (!docsOpen.value.delete(url)) docsOpen.value.add(url)
}
// Per-motion PDF reveal (keyed by motion index), same on-demand pattern as the
// main bill: a motion's <iframe> only exists once its toggle is clicked.
const motionOpen = reactive({})
function toggleMotion(i) { motionOpen[i] = !motionOpen[i] }
// A módosító javaslat's points as a diff of the bill (BILL-16), per motion,
// fetched when opened — a separate toggle from the PDF beside it.
const amendOpen = reactive({})
function toggleAmend(i) { amendOpen[i] = !amendOpen[i] }

// What the bill changes (BILL-14/15). The bill carries only the counts
// (`law_changes`); the diffs come from their own request once the bill is in,
// so the rest of the page never waits for them.
//
// Still under development, so the server decides whether it is shown at all
// (PARLAMONITOR_LAW_CHANGES_UI) and this asks /meta *strictly* — not the
// optimistic `featureEnabled`, which reads "on" until /meta lands and would let
// a hidden feature flash onto the page of a reader who arrived on a bill.
const changes = ref(null)
const showChanges = computed(() => store.meta?.features?.law_changes === true)
const hasLawChanges = computed(() => {
  const c = changes.value
  return !!(c && c.available && (c.laws?.length || c.unresolved?.length))
})

// The committees' reports on the bill, and what they decided on each of its
// motions (BIZ-36). The committees module's data, so a request of its own that
// the rest of the page neither waits for nor depends on.
const reports = ref(null)
const reportsExpanded = ref(false)
const reportToOpen = ref(null)
// Whether the governing side divided over the bill (SPL): in committee, by a request
// of its own like the reports, or on one of its roll calls.
const splits = ref(null)
const splitMark = computed(() => {
  const s = splits.value
  if (s?.reports.length) return { section: 'reports', hint: t('splits.hint.billReports') }
  if (s?.votes.length) return { section: 'committee', hint: t('splits.hint.billCommittee') }
  if (bill.value?.votes?.some((v) => v.governing_split?.length)) {
    return { section: 'plenary', hint: t('splits.hint.billPlenary') }
  }
  return null
})
const outcomes = (m) => reports.value?.motions[m.bill_number] || []
// One decision on every point reads as that decision; a split one as its counts.
function outcomeParts(o) {
  const codes = ['supported', 'modified', 'rejected', 'inadmissible'].filter((v) => o[v])
  return codes.map((v) => ({ v, label: o[v] === o.points ? t(`committeeReports.outcome.${v}`)
    : `${o[v]} ${t(`committeeReports.counts.${v}`)}` }))
}
const reportAnchor = (r) => `jelentes-${(r.number || r.id).replace(/[^\w]+/g, '-')}`
function openReport(o) {
  const i = reports.value.items.findIndex((r) => r.id === o.reportId)
  if (i < 0) return
  if (i >= COLLAPSE_LIMIT) reportsExpanded.value = true
  reportToOpen.value = o.reportId
  nextTick(() => document.getElementById(reportAnchor(reports.value.items[i]))
    ?.scrollIntoView({ block: 'start' }))
}

// Long lists (a debate's speeches, the non-self-standing motions) are collapsed
// to a preview so the page stays scannable; a toggle reveals the rest.
const COLLAPSE_LIMIT = 8
const debateOpen = reactive({})            // per-debate "show all speeches"
function toggleDebate(i) { debateOpen[i] = !debateOpen[i] }
const motionsExpanded = ref(false)
function shown(list, expanded) {
  return expanded ? list : list.slice(0, COLLAPSE_LIMIT)
}

// Header key/value pairs, only those the bill actually carries.
const meta = computed(() => {
  const b = bill.value
  if (!b) return []
  const rows = [
    ['subtype', b.subtype],
    ['character', b.character],
    ['negotiationMode', b.negotiation_mode],
    ['currentEvent', b.current_event],
    ['promulgationNumber', b.promulgation_number],
    ['mkNumber', b.mk_number],
    ['promulgationDate', b.promulgation_date ? formatDateLocal(b.promulgation_date) : null],
    ['lastModifier', b.last_modifier],
    ['remark', b.remark],
  ]
  return rows.filter(([, v]) => v != null && v !== '')
})

// The government submits *through a tárca*, which the API names on the sponsor
// row (§6C). Linking it turns "kormány (pénzügyminiszter)" from a dead label into
// the way into that ministry's page — but only while the module that serves that
// page is mounted (EXT-6), exactly as the Kérdések diagram gates its own.
const showPortfolios = computed(() => store.moduleEnabled('portfolios'))

// A committee submits in its own name, with no person behind the label (BIZ-28).
// Same gate, same reason: the name becomes the way into the committee's page only
// while the committees module is mounted.
const showCommittees = computed(() => store.moduleEnabled('committees'))

// A promulgated bill links to its Magyar Közlöny issue: prefer the direct
// gazette PDF, fall back to the issue-listing page.
const kozlonyHref = computed(() => bill.value?.kozlony_doc_url || bill.value?.kozlony_url || null)

function voteParts(v) {
  const yes = v.yes || 0, no = v.no || 0, abstain = v.abstain || 0
  const total = yes + no + abstain || 1
  return {
    total: yes + no + abstain,
    yes: (100 * yes) / total,
    no: (100 * no) / total,
    abstain: (100 * abstain) / total,
  }
}

// Attendance and cross-voting per vote, exactly as the Votes list shows them on
// its cards (same API figures, same formatting) — null on a vote the Votes module
// hasn't ingested, on one with no per-faction breakdown (list/show-of-hands), and
// for cross-voting also on a presence check, so the chips simply don't appear.
function attendancePct(v) {
  return v.attendance == null ? '' : Math.round(v.attendance * 100) + '%'
}
function crossPct(v) {
  if (v.defector_share == null) return ''
  return (100 * v.defector_share).toLocaleString('hu-HU',
    { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + '%'
}
// How many defecting factions a tally names before collapsing the rest into "+N".
const CROSS_FACTIONS_SHOWN = 4
function crossFactions(v) {
  return (v.defector_factions || []).slice(0, CROSS_FACTIONS_SHOWN)
}
function crossFactionsMore(v) {
  return Math.max(0, (v.defector_factions || []).length - CROSS_FACTIONS_SHOWN)
}

// A document is shown by both the bills page (törvényjavaslat) and the other
// irományok page; the back link returns to whichever list it belongs to.
const isBill = computed(() => bill.value?.main_type === 'T')
const backLink = computed(() => (isBill.value
  ? { to: { name: 'bills' }, label: 'bills.title' }
  : { to: { name: 'documents' }, label: 'documents.title' }))

// Monotonic load id: only the latest in-flight fetch may write state (rapid
// navigation between documents can resolve out of order).
let loadSeq = 0

async function load() {
  const seq = ++loadSeq
  loading.value = true; error.value = false; bill.value = null; docsOpen.value.clear()
  changes.value = null
  splits.value = null
  reports.value = null; reportsExpanded.value = false; reportToOpen.value = null
  Object.keys(motionOpen).forEach((k) => delete motionOpen[k])
  Object.keys(amendOpen).forEach((k) => delete amendOpen[k])
  Object.keys(debateOpen).forEach((k) => delete debateOpen[k])
  motionsExpanded.value = false
  try {
    const res = await api.bill(props.id)
    if (seq === loadSeq) bill.value = res
  } catch {
    if (seq === loadSeq) error.value = true
  } finally {
    if (seq === loadSeq) loading.value = false
  }
  if (seq === loadSeq) nextTick(() => revealMotion(false))
  if (seq === loadSeq && bill.value?.motions?.length && showCommittees.value) {
    api.committeeReports({ bill_id: props.id, limit: 200 })
      .then((res) => { if (seq === loadSeq) reports.value = res })
      .catch(() => { /* the section stays away; the page is complete without it */ })
  }
  if (seq === loadSeq && showCommittees.value
      && (bill.value?.motions?.length || bill.value?.committee_events?.length)) {
    api.committeeSplits({ bill_id: props.id })
      .then((res) => { if (seq === loadSeq) splits.value = res })
      .catch(() => { /* no mark, nothing else */ })
  }
  if (seq === loadSeq && bill.value?.law_changes) await loadMeta().catch(() => {})
  if (seq === loadSeq && bill.value?.law_changes && showChanges.value) {
    try {
      const res = await api.billChanges(props.id)
      if (seq === loadSeq) changes.value = res
    } catch { /* the sections simply stay away; the page is complete without them */ }
  }
}
onMounted(load)
watch(() => props.id, load)

// --- a motion's own address ------------------------------------------------
// A vote on a motion links to it as `#iromany-779-4` — from the vote cards, and
// from this page's own tally. The router leaves a hash target's scrolling to the
// page (router.js scrollBehavior), so the page brings the motion into view
// itself: past the collapsed preview if need be, its document already open (the
// reader came to see what was voted on), and marked while the address names it.
const targetMotion = computed(() => {
  const h = (route.hash || '').slice(1)
  return h && (bill.value?.motions || []).find((m) => motionAnchor(m.bill_number) === h)
})
const motionTo = (number) => motionLocation(props.id, number, route.query)
function revealMotion(smooth) {
  const m = targetMotion.value
  if (!m) return
  const i = bill.value.motions.indexOf(m)
  if (i >= COLLAPSE_LIMIT) motionsExpanded.value = true
  if (m.text_url) motionOpen[i] = true
  nextTick(() => {
    const el = document.getElementById(motionAnchor(m.bill_number))
    if (!el) return
    const motion = smooth && !window.matchMedia('(prefers-reduced-motion: reduce)').matches
    el.scrollIntoView({ behavior: motion ? 'smooth' : 'auto', block: 'start' })
  })
}
watch(() => route.hash, () => revealMotion(true))
</script>

<template>
  <StateBlock :loading="loading" :error="error" @retry="load">
    <article v-if="bill" class="bill">
      <router-link :to="backLink.to" class="small back">‹ {{ $t(backLink.label) }}</router-link>

      <header class="card pad bhead">
        <div class="row" style="gap:.5rem; align-items:center; flex-wrap:wrap;">
          <span class="bnum">{{ bill.bill_number }}</span>
          <span class="badge status" v-if="bill.status">{{ bill.status }}</span>
          <span class="muted small" v-if="bill.type">{{ bill.type }}</span>
          <!-- No `compact`: one chip with a header to itself, so the topic name
               stays legible at every width (cf. the list, which is dense). -->
          <TopicBadge :topic="bill.topic" kind="bill" />
          <SplitFlag v-if="splitMark" v-bind="splitMark" :period="bill.period_number" />
          <ShareButton :title="bill.title" align="right" style="margin-left:auto" />
        </div>
        <h1 :class="{ withdrawn: isWithdrawn(bill.status) }">{{ bill.title }}</h1>
        <p class="muted small" v-if="bill.submitted_date">
          {{ $t('bills.submittedDate') }}: {{ formatDateLocal(bill.submitted_date) }}
        </p>
        <!-- Derived, not stated by the source, so it says what it counts (BILL-17). -->
        <p class="muted small" v-if="bill.updated_date">
          {{ $t('bills.updatedDate') }}: {{ formatDateLocal(bill.updated_date) }}
          <HelpTip :label="$t('bills.updatedDate')"><p>{{ $t('bills.updatedDateHint') }}</p></HelpTip>
        </p>
        <dl v-if="meta.length || kozlonyHref" class="meta">
          <template v-for="[k, v] in meta" :key="k">
            <dt>{{ $t('bills.meta.' + k) }}</dt>
            <dd>{{ v }}</dd>
          </template>
          <template v-if="kozlonyHref">
            <dt>{{ $t('bills.meta.kozlony') }}</dt>
            <dd><a :href="kozlonyHref" target="_blank" rel="noopener">{{ $t('bills.kozlonyLink') }}</a></dd>
          </template>
        </dl>
      </header>

      <!-- Oral video answer: for a question-type iromány (kérdés / interpelláció /
           azonnali kérdés) answered in plenary, embed the answer speech's clip. -->
      <section v-if="bill.video_answer" class="card pad answer">
        <h2>{{ $t('bills.videoAnswer') }}</h2>
        <HlsPlayer :src="bill.video_answer.video_uri" :playseq="bill.video_answer.video_playseq"
                   :label="bill.video_answer.speaker.label" />
        <div class="answer-meta">
          <SpeakerLink :speaker="bill.video_answer.speaker" />
          <FactionBadge v-if="bill.video_answer.faction" :faction="bill.video_answer.faction" />
          <span v-if="bill.video_answer.responder_label" class="muted small">{{ bill.video_answer.responder_label }}</span>
        </div>
        <p class="small">
          <router-link :to="{ name: 'viewer', params: { uid: bill.video_answer.speech_uid } }">
            ↗ {{ $t('bills.openInViewer') }}
          </router-link>
        </p>
      </section>

      <section v-if="bill.stages && bill.stages.length" class="card pad">
        <h2>{{ $t('bills.timeline') }}</h2>
        <p class="muted small timeline-legend">{{ $t('bills.timelineNote') }}</p>
        <ol class="timeline" :aria-label="$t('bills.timeline')">
          <li
            v-for="(s, i) in bill.stages" :key="i"
            class="tstep" :class="{ done: s.done, current: s.current, future: !s.done }"
            :aria-current="s.current ? 'step' : undefined"
          >
            <span class="tmarker" aria-hidden="true">{{ s.current ? '●' : (s.done ? '✓' : '') }}</span>
            <span class="tlabel">{{ s.label }}</span>
            <span class="visually-hidden">
              — {{ s.current ? $t('bills.stageCurrent') : (s.done ? $t('bills.stageDone') : $t('bills.stagePending')) }}
            </span>
          </li>
        </ol>
      </section>

      <!-- What the bill changes in the law, and how it changed itself on the way
           (BILL-14/15) — the reason most readers open a bill at all. -->
      <LawChanges v-if="showChanges && hasLawChanges" :bill-id="bill.id" :changes="changes" />
      <BillEvolution v-if="showChanges && changes?.evolution" :bill-id="bill.id" :evolution="changes.evolution" />

      <section class="card pad">
        <h2>{{ $t('bills.submitters') }}</h2>
        <ul class="plain">
          <li v-for="(s, i) in bill.sponsors" :key="i" class="sponsor">
            <router-link v-if="s.person_id" :to="{ name: 'profile', params: { id: s.person_id } }">{{ s.name }}</router-link>
            <!-- A committee submitter is the committee: the name itself is the
                 link, as an MP's is, not a chip beside it. -->
            <router-link
              v-else-if="s.committee && showCommittees"
              :to="{ name: 'committee', params: { id: s.committee.id } }"
            >{{ s.name }}</router-link>
            <span v-else>{{ s.name }}</span>
            <FactionBadge v-if="s.faction" :faction="s.faction" />
            <!-- The raw label stays exactly as the source wrote it (TRUST-1); the
                 tárca it names is added beside it as the link. -->
            <router-link
              v-if="s.portfolio && showPortfolios" class="echip link tarca"
              :to="{ name: 'portfolio', params: { slug: s.portfolio.slug } }"
              :title="$t('bills.submitterPortfolio')"
            >{{ s.portfolio.name }}</router-link>
          </li>
        </ul>
      </section>

      <!-- Votes -->
      <section v-if="bill.votes && bill.votes.length" class="card pad">
        <h2>{{ $t('bills.votes') }}</h2>
        <ul class="plain votes">
          <li v-for="(v, i) in bill.votes" :key="i" class="vote">
            <div class="vote-head">
              <router-link v-if="v.vote_ref" :to="{ name: 'vote', params: { id: v.vote_ref } }" class="vsubject link">{{ v.subject }}</router-link>
              <span v-else class="vsubject">{{ v.subject }}</span>
              <span class="badge" :class="{ ok: v.result === 'Elfogadva' }">{{ v.result }}</span>
              <SplitFlag v-if="v.governing_split?.length" section="plenary" :period="bill.period_number"
                         :hint="splitHint(t, v.governing_split)" />
              <router-link v-if="v.vote_ref" :to="{ name: 'vote', params: { id: v.vote_ref } }" class="echip link rollcall">{{ $t('bills.viewRollCall') }}</router-link>
            </div>
            <p class="muted small vdate" v-if="v.vote_date || v.motions?.length">
              {{ formatDateTime(v.vote_date) }}
              <!-- The motion the vote decided (an amendment, the consolidated
                   text): the tally only names its kind, so the motion's own
                   entry below — with its text — is one click away. -->
              <template v-for="(m, j) in v.motions || []" :key="m.bill_number">
                <template v-if="v.vote_date || j"> · </template>
                <router-link :to="motionTo(m.bill_number)" class="vmotion">
                  <strong>{{ m.bill_number }}</strong> {{ m.type }}
                </router-link>
              </template>
            </p>
            <div class="vbar" role="img"
                 :aria-label="`${$t('bills.yes')} ${v.yes ?? 0}, ${$t('bills.no')} ${v.no ?? 0}, ${$t('bills.abstain')} ${v.abstain ?? 0}`">
              <span class="seg yes" :style="{ width: voteParts(v).yes + '%' }"></span>
              <span class="seg no" :style="{ width: voteParts(v).no + '%' }"></span>
              <span class="seg abstain" :style="{ width: voteParts(v).abstain + '%' }"></span>
            </div>
            <div class="vcounts small">
              <span class="c yes"><b>{{ v.yes ?? 0 }}</b> {{ $t('bills.yes') }}</span>
              <span class="c no"><b>{{ v.no ?? 0 }}</b> {{ $t('bills.no') }}</span>
              <span class="c abstain"><b>{{ v.abstain ?? 0 }}</b> {{ $t('bills.abstain') }}</span>
              <span v-if="v.attendance != null" class="c att"
                    :title="$t('bills.attendanceTitle', { present: v.present, seats: v.seats })">
                {{ $t('bills.attendance') }} <b>{{ attendancePct(v) }}</b>
              </span>
              <span v-if="v.defectors" class="c cross"
                    :title="$t('bills.crossVotingTitle', { n: v.defectors, pct: crossPct(v) })">
                <b>{{ v.defectors }}</b> {{ $t('bills.crossVoting') }} ({{ crossPct(v) }})
              </span>
            </div>
            <!-- Which factions actually split — the cross-voting number broken
                 down, as on the vote cards in the Votes list. -->
            <div v-if="v.defectors" class="vcross small muted">
              <span v-for="fx in crossFactions(v)" :key="fx.name" class="xf">
                <span class="dot" :style="{ background: fx.color || '#bbb' }" aria-hidden="true"></span>
                {{ fx.name }} <b>{{ fx.defectors }}</b>
              </span>
              <span v-if="crossFactionsMore(v)" class="xf">+{{ crossFactionsMore(v) }}</span>
            </div>
          </li>
        </ul>
      </section>

      <!-- Event history -->
      <section v-if="bill.events && bill.events.length" class="card pad">
        <h2>{{ $t('bills.events') }}</h2>
        <ol class="etimeline">
          <li v-for="(e, i) in bill.events" :key="i" class="ev" :class="{ vote: e.vote_id }">
            <span class="evdot" aria-hidden="true"></span>
            <time class="evdate">{{ formatDateTime(e.event_date) }}</time>
            <div class="evbody">
              <span class="ename">{{ e.name }}</span>
              <span v-if="e.related_label" class="erel muted small">
                <router-link v-if="e.person_id" :to="{ name: 'profile', params: { id: e.person_id } }">{{ e.person_name || e.related_label }}</router-link>
                <span v-else>{{ e.related_label }}</span>
              </span>
              <router-link v-if="e.speech_number && e.speech_uid" class="echip mic link"
                :to="{ name: 'viewer', params: { uid: e.speech_uid } }"
                :title="$t('bills.viewSpeech')">🎙 {{ e.speech_number }}</router-link>
              <span v-else-if="e.speech_number" class="echip mic" :title="$t('bills.speechNumber')">🎙 {{ e.speech_number }}</span>
              <span v-if="e.vote_id" class="echip vote">{{ $t('bills.voteTag') }}</span>
            </div>
          </li>
        </ol>
      </section>

      <!-- Debate speeches: the plenary speeches between a debate's opening and
           closing events, each linking into the proceedings viewer (EXT-2). -->
      <section v-if="bill.debates && bill.debates.length" class="card pad">
        <h2>{{ $t('bills.debates') }}</h2>
        <p class="muted small">{{ $t('bills.debatesNote') }}</p>
        <div v-for="(d, di) in bill.debates" :key="di" class="debate">
          <h3 class="dbtitle">
            {{ d.label }}
            <span class="muted small">· {{ d.speeches.length }} {{ $t('bills.debateSpeechCount') }}</span>
          </h3>
          <ol class="dbspeeches">
            <li v-for="(sp, si) in shown(d.speeches, debateOpen[di])" :key="si">
              <router-link class="dbspeech" :to="{ name: 'viewer', params: { uid: sp.uid } }"
                :title="$t('bills.viewSpeech')">
                <span class="dbplay" aria-hidden="true">▶</span>
                <div class="dbinfo">
                  <span class="dbspeaker">{{ sp.speaker.label }}</span>
                  <FactionBadge v-if="sp.faction" :faction="sp.faction" />
                  <span v-if="!sp.has_text" class="echip">{{ $t('bills.noTranscript') }}</span>
                </div>
                <span class="dbview small">{{ $t('bills.viewSpeech') }}<span class="dbarrow" aria-hidden="true">→</span></span>
              </router-link>
            </li>
          </ol>
          <button v-if="d.speeches.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
            :aria-expanded="!!debateOpen[di]" @click="toggleDebate(di)">
            {{ debateOpen[di] ? $t('bills.showLess')
                              : $t('bills.showAllSpeeches', { n: d.speeches.length }) }}
          </button>
        </div>
      </section>

      <!-- What the committees decided on the bill's amendments (BIZ-36) -->
      <section v-if="reports && reports.items.length" class="card pad">
        <h2>
          {{ $t('committeeReports.title') }}
          <HelpTip :label="$t('committeeReports.title')"><p>{{ $t('committeeReports.hint') }}</p></HelpTip>
        </h2>
        <ul class="plain reports">
          <li v-for="r in shown(reports.items, reportsExpanded)" :key="r.id" :id="reportAnchor(r)">
            <CommitteeReport :report="r" :open="reportToOpen === r.id" />
          </li>
        </ul>
        <button v-if="reports.items.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
          :aria-expanded="reportsExpanded" @click="reportsExpanded = !reportsExpanded">
          {{ reportsExpanded ? $t('bills.showLess')
                             : $t('committeeReports.showAllReports', { n: reports.items.length }) }}
        </button>
      </section>

      <!-- Committee events -->
      <section v-if="bill.committee_events && bill.committee_events.length" class="card pad">
        <h2>{{ $t('bills.committeeEvents') }}</h2>
        <div class="tablewrap">
          <table class="dtable">
            <thead><tr>
              <th>{{ $t('bills.date') }}</th><th>{{ $t('bills.committee') }}</th>
              <th>{{ $t('bills.event') }}</th><th>{{ $t('bills.amendment') }}</th>
              <th>{{ $t('bills.report') }}</th>
            </tr></thead>
            <tbody>
              <tr v-for="(c, i) in bill.committee_events" :key="i">
                <td class="nowrap muted small">{{ formatDate(c.event_date) }}</td>
                <td>{{ c.committee }}</td>
                <td>
                  {{ c.name }}
                  <span v-if="c.person_label" class="muted small">
                    —
                    <router-link v-if="c.person_id" :to="{ name: 'profile', params: { id: c.person_id } }">{{ c.person_name || c.person_label }}</router-link>
                    <span v-else>{{ c.person_label }}</span>
                  </span>
                </td>
                <td>{{ c.amendment || '—' }}</td>
                <td>{{ c.report || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- Compact reference sections: side-by-side on wide screens -->
      <div class="cols">
        <section v-if="bill.committees && bill.committees.length" class="card pad">
          <h2>{{ $t('bills.committees') }}</h2>
          <ul class="plain">
            <li v-for="(c, i) in bill.committees" :key="i">
              <strong>{{ c.committee }}</strong>
              <span v-if="c.role" class="muted small"> — {{ c.role }}</span>
              <span v-if="c.reference" class="muted small"> ({{ c.reference }})</span>
            </li>
          </ul>
        </section>

        <section v-if="bill.deadlines && bill.deadlines.length" class="card pad">
          <h2>{{ $t('bills.deadlines') }}</h2>
          <div class="tablewrap">
            <table class="dtable">
              <thead><tr>
                <th>{{ $t('bills.name') }}</th><th>{{ $t('bills.deadline') }}</th>
                <th>{{ $t('bills.reference') }}</th>
              </tr></thead>
              <tbody>
                <tr v-for="(d, i) in bill.deadlines" :key="i">
                  <td>{{ d.name }}</td>
                  <td class="nowrap">{{ formatDateTime(d.deadline) }}</td>
                  <td class="muted small">{{ d.reference }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section v-if="bill.motion_summary && bill.motion_summary.length" class="card pad">
          <h2>{{ $t('bills.motionSummary') }}</h2>
          <div class="tablewrap">
            <table class="dtable">
              <thead><tr>
                <th>{{ $t('bills.type') }}</th><th class="num">{{ $t('bills.valid') }}</th>
                <th class="num">{{ $t('bills.withdrawn') }}</th><th class="num">{{ $t('bills.total') }}</th>
              </tr></thead>
              <tbody>
                <tr v-for="(m, i) in bill.motion_summary" :key="i">
                  <td>{{ m.type }}</td>
                  <td class="num">{{ m.valid ?? 0 }}</td>
                  <td class="num">{{ m.withdrawn ?? 0 }}</td>
                  <td class="num">{{ m.total ?? 0 }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <!-- Non-self-standing motions: the individual dependent irományok, each
           linked to the bill with its own number, type, submitters and PDF. -->
      <section v-if="bill.motions && bill.motions.length" class="card pad">
        <h2>{{ $t('bills.motions') }}</h2>
        <ul class="plain motions">
          <li v-for="(m, i) in shown(bill.motions, motionsExpanded)" :key="i" class="motion"
              :id="motionAnchor(m.bill_number)" :class="{ targeted: targetMotion === m }">
            <div class="motion-head">
              <span class="mnum">{{ m.bill_number }}</span>
              <span class="mtype">{{ m.type }}</span>
              <span v-if="m.submitted_date" class="muted small nowrap">· {{ formatDate(m.submitted_date) }}</span>
            </div>
            <div v-if="m.sponsors && m.sponsors.length" class="motion-sub small muted">
              <span v-for="(s, j) in m.sponsors" :key="j" class="msponsor">
                <router-link v-if="s.person_id" :to="{ name: 'profile', params: { id: s.person_id } }">{{ s.name }}</router-link>
                <span v-else>{{ s.name }}</span>
                <FactionBadge v-if="s.faction" :faction="s.faction" />
              </span>
            </div>
            <!-- What the committees said to it, one click from the report. -->
            <p v-if="outcomes(m).length" class="outcomes small">
              <button v-for="o in outcomes(m)" :key="o.reportId" type="button"
                      class="outcome" :title="$t('committeeReports.openReport', { number: o.number })"
                      @click="openReport(o)">
                <span>{{ o.committeeName }}:</span>
                <span v-for="x in outcomeParts(o)" :key="x.v" class="verdict" :class="x.v">{{ x.label }}</span>
              </button>
            </p>
            <div v-if="m.text_url" class="docbar">
              <button v-if="m.amendment?.points && showChanges" type="button" class="btn small"
                      :aria-expanded="!!amendOpen[i]" @click="toggleAmend(i)">
                {{ amendOpen[i] ? $t('amendment.hide') : $t('amendment.show', { n: m.amendment.points }) }}
              </button>
              <button type="button" class="btn small"
                      :class="{ secondary: m.amendment?.points && showChanges }"
                      :aria-expanded="!!motionOpen[i]" @click="toggleMotion(i)">
                {{ motionOpen[i] ? $t('bills.hideDocument') : $t('bills.showDocument') }}
              </button>
              <a :href="m.text_url" target="_blank" rel="noopener" class="small">↗ {{ $t('bills.openInNewTab') }}</a>
            </div>
            <p v-else class="muted small">{{ $t('bills.noText') }}</p>
            <AmendmentPoints v-if="amendOpen[i]" :bill-id="bill.id" :number="m.bill_number" />
            <!-- iframe (and thus the PDF fetch) only exists once revealed -->
            <div v-if="motionOpen[i] && m.text_url" class="docframe">
              <iframe :src="m.text_url" :title="m.text_caption || m.bill_number" loading="lazy"></iframe>
            </div>
          </li>
        </ul>
        <button v-if="bill.motions.length > COLLAPSE_LIMIT" type="button" class="btn small showmore"
          :aria-expanded="motionsExpanded" @click="motionsExpanded = !motionsExpanded">
          {{ motionsExpanded ? $t('bills.showLess')
                             : $t('bills.showAllMotions', { n: bill.motions.length }) }}
        </button>
      </section>

      <!-- Documents: justifications + background materials -->
      <section v-if="bill.documents && bill.documents.length" class="card pad">
        <h2>{{ $t('bills.documents') }}</h2>
        <ul class="plain docs">
          <li v-for="(d, i) in bill.documents" :key="i" class="doc">
            <span class="echip" :class="d.kind">{{ $t('bills.docKind.' + d.kind) }}</span>
            <a v-if="d.url" :href="d.url" target="_blank" rel="noopener">{{ d.title }}</a>
            <span v-else>{{ d.title }}</span>
            <span v-if="d.published" class="muted small"> · {{ d.published }}</span>
            <span v-else-if="d.doc_date" class="muted small"> · {{ formatDate(d.doc_date) }}</span>
          </li>
        </ul>
      </section>

      <section class="card pad">
        <h2>{{ $t('bills.source') }}</h2>
        <template v-if="texts.length">
          <div v-for="(d, i) in texts" :key="d.url" class="textpart">
            <h3 v-if="d.title" :id="`text-${i}`">{{ d.title }}</h3>
            <div class="docbar">
              <button type="button" class="btn" :class="{ secondary: i > 0 }"
                      :aria-expanded="docsOpen.has(d.url)" :aria-describedby="d.title ? `text-${i}` : null"
                      @click="toggleDoc(d.url)">
                {{ docsOpen.has(d.url) ? $t('bills.hideDocument') : $t('bills.showDocument') }}
              </button>
              <a :href="d.url" target="_blank" rel="noopener" class="small"
                 :aria-describedby="d.title ? `text-${i}` : null">↗ {{ $t('bills.openInNewTab') }}</a>
            </div>
            <!-- iframe (and thus the PDF fetch) only exists once revealed -->
            <div v-if="docsOpen.has(d.url)" class="docframe">
              <iframe :src="d.url" :title="d.title || d.caption || bill.bill_number" loading="lazy"></iframe>
            </div>
          </div>
        </template>
        <p v-else class="muted small">{{ $t('bills.noText') }}</p>
        <p class="small">
          <a :href="bill.source_url" target="_blank" rel="noopener">{{ $t('bills.viewOnParlament') }}</a>
        </p>
      </section>
    </article>
  </StateBlock>
</template>

<style scoped>
.bill { display: flex; flex-direction: column; gap: 1rem; }
.back { display: inline-block; }
.bhead { margin-top: .6rem; }
.bhead h1 { margin: .5rem 0 .3rem; font-size: 1.3rem; }
.bnum { font-weight: 800; color: var(--accent); font-size: 1.15rem; letter-spacing: .01em; }
.badge.status { background: var(--accent-soft); color: var(--accent); }
.meta {
  display: grid; grid-template-columns: max-content 1fr; gap: .35rem .9rem;
  margin: .9rem 0 0; padding-top: .9rem; border-top: 1px solid var(--line); font-size: .9rem;
}
.meta dt { color: var(--ink-faint); font-weight: 600; }
.meta dd { margin: 0; }

/* Each detail section's title gets a small accent tick for scannability. */
.bill section > h2 {
  display: flex; align-items: center; gap: .55rem;
  margin: 0 0 .8rem; font-size: 1.15rem;
}
.bill section > h2::before {
  content: ''; flex: none; width: .28rem; height: 1.05rem;
  background: var(--accent); border-radius: 2px;
}

/* Oral video answer */
.answer-meta { display: flex; gap: .8rem; align-items: center; flex-wrap: wrap; margin: .8rem 0 .3rem; }

.plain { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: .5rem; }
.sponsor { display: flex; gap: .6rem; align-items: center; flex-wrap: wrap; }

/* Reference sections stack full-width like the rest of the page. (A side-by-side
   grid was tried but these cards vary wildly in height — a one-line committee
   next to a six-row deadline table — so any fixed columns left ragged gaps.) */
.cols { display: flex; flex-direction: column; gap: 1rem; }
/* Keep wide tables from stretching to sparse full width on large screens. */
.cols .dtable, .cols .plain { max-width: 760px; }

/* Vertical past→future legislative-stage timeline. Each step's connector (the
   line above its dot) is solid when reached, dashed when still upcoming. */
.timeline-legend { margin: 0 0 1rem; }
.timeline { list-style: none; margin: 0; padding: 0; }
.tstep {
  position: relative; display: flex; align-items: center; gap: .8rem;
  padding: .55rem 0 .55rem 2.2rem; min-height: 1.4rem;
}
.tmarker {
  position: absolute; left: 0; width: 1.7rem; height: 1.7rem; border-radius: 50%;
  display: flex; align-items: center; justify-content: center;
  font-size: .85rem; font-weight: 800; z-index: 1; background: var(--surface);
  border: 2px solid var(--line); color: var(--ink-faint);
}
/* connector line running up from each dot to the previous one */
.tstep::before {
  content: ''; position: absolute; left: calc(0.85rem - 1px); top: -0.55rem;
  width: 2px; height: 0.55rem; background: var(--line);
}
.tstep:first-child::before { display: none; }
.tstep.done .tmarker { background: var(--accent); border-color: var(--accent); color: var(--accent-ink, #fff); }
.tstep.done::before { background: var(--accent); }
.tstep.current .tmarker { box-shadow: 0 0 0 3px var(--accent-soft); }
.tstep.future .tmarker { background: var(--surface); }
/* the segment leading into a not-yet-reached step is dashed/muted */
.tstep.future::before {
  background: none;
  border-left: 2px dashed var(--line); width: 0; left: calc(0.85rem - 1px);
}
.tlabel { font-size: .95rem; }
.tstep.future .tlabel { color: var(--ink-faint); }
.tstep.current .tlabel { font-weight: 700; }

/* Votes */
.votes { gap: 0; }
.vote { padding: .9rem 0; border-top: 1px solid var(--line); }
.vote:first-child { padding-top: 0; border-top: 0; }
.vote-head { display: flex; gap: .6rem; align-items: center; flex-wrap: wrap; }
.vsubject { font-weight: 600; }
.vsubject.link { color: var(--accent); }
.echip.rollcall { background: var(--accent-soft); color: var(--accent); }
.vdate { margin: .15rem 0 .45rem; }
.vdate .vmotion strong { font-variant-numeric: tabular-nums; }
.badge.ok { background: #eef6ee; color: #2e7d32; }
.vbar { display: flex; height: .8rem; border-radius: 999px; overflow: hidden; margin: 0 0 .45rem; background: var(--line); box-shadow: inset 0 0 0 1px rgba(0,0,0,.04); }
.vbar .seg { transition: width .3s ease; }
.vbar .seg.yes { background: #2e7d32; }
.vbar .seg.no { background: #c62828; }
.vbar .seg.abstain { background: #b9b6ad; }
.vcounts { display: flex; gap: 1.2rem; flex-wrap: wrap; }
.vcounts .c b { font-variant-numeric: tabular-nums; }
.vcounts .c.yes { color: #2e7d32; }
.vcounts .c.no { color: #c62828; }
.vcounts .c.abstain { color: var(--ink-faint); }
/* attendance and cross-voting sit apart from the yes/no/abstain triplet — they
   are derived measures, not tallies. Cross-voting always follows attendance (a
   vote only has one if it has the other), so it rides that item's
   margin-left:auto to the right edge. */
.vcounts .c.att { color: var(--ink-faint); margin-left: auto; cursor: help; }
.vcounts .c.cross { color: var(--ink-faint); cursor: help; }
/* the factions behind the cross-voting number, right-aligned under it */
.vcross { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .15rem .8rem; margin-top: .2rem; }
.vcross .xf { display: inline-flex; align-items: center; gap: .3rem; white-space: nowrap; }
.vcross .dot { width: .5rem; height: .5rem; border-radius: 50%; flex: none; display: inline-block; }

/* Event history — a vertical rail with a dot per event (red dot = a vote). */
.etimeline { list-style: none; margin: 0; padding: 0; }
.ev {
  position: relative; display: grid; grid-template-columns: 8.5rem 1fr;
  gap: .15rem .9rem; align-items: start; padding: .45rem 0 .45rem 1.5rem;
}
.ev::before {
  content: ''; position: absolute; left: calc(.35rem - 1px); top: 0; bottom: 0;
  width: 2px; background: var(--line);
}
.ev:first-child::before { top: .9rem; }
.ev:last-child::before { bottom: auto; height: .9rem; }
.evdot {
  position: absolute; left: 0; top: .8rem; width: .7rem; height: .7rem; border-radius: 50%;
  background: var(--surface); border: 2px solid var(--line); z-index: 1;
}
.ev.vote .evdot { background: var(--accent); border-color: var(--accent); }
.evdate { color: var(--ink-faint); font-size: .82rem; padding-top: .12rem; white-space: nowrap; font-variant-numeric: tabular-nums; }
.evbody { display: flex; flex-wrap: wrap; gap: .35rem .55rem; align-items: baseline; }
.ename { font-weight: 500; }

/* Debate speeches — a compact, scannable list of the run of speeches that make
   up a plenary debate; each row links into the proceedings viewer. */
.debate + .debate { margin-top: 1.2rem; }
.dbtitle { margin: .4rem 0 .6rem; font-size: 1rem; font-weight: 700; text-transform: capitalize; }
.dbtitle .muted { text-transform: none; font-weight: 400; }
.dbspeeches { list-style: none; margin: 0; padding: 0; }
.dbspeeches > li { border-top: 1px solid var(--line); }
.dbspeeches > li:first-child { border-top: 0; }
/* The whole row is one link to the speech — clicking anywhere opens the video,
   so there's no competing target (the speaker name used to link to a profile,
   which read as misleading when the row's action is "view speech"). */
.dbspeech {
  display: flex; gap: .6rem; align-items: center; flex-wrap: wrap;
  padding: .5rem .6rem; margin: 0 -.6rem; border-radius: 8px;
  text-decoration: none; color: inherit; cursor: pointer;
}
.dbspeech:hover { background: var(--accent-soft); }
.dbplay {
  flex: none; width: 1.5rem; height: 1.5rem; border-radius: 50%;
  display: flex; align-items: center; justify-content: center;
  background: var(--accent-soft); color: var(--accent); font-size: .65rem;
}
.dbspeech:hover .dbplay { background: var(--accent); color: #fff; }
.dbinfo { display: flex; gap: .5rem; align-items: center; flex-wrap: wrap; flex: 1 1 auto; }
.dbspeaker { font-weight: 600; }
.dbview {
  margin-left: auto; white-space: nowrap; color: var(--accent);
  display: inline-flex; align-items: center; gap: .3rem;
}
.dbarrow { transition: transform .12s ease; }
.dbspeech:hover .dbarrow { transform: translateX(2px); }

/* "show all / show less" toggle under a collapsed long list. Deliberately a
   quiet, full-width secondary control so it never reads as one of the red
   "show document" action buttons it sits near. */
.showmore {
  display: block; width: 100%; margin-top: .9rem; padding: .5rem;
  background: transparent; color: var(--ink-soft);
  border: 1px solid var(--line); border-radius: 8px; font-weight: 600;
}
.showmore:hover { background: var(--accent-soft); color: var(--accent); border-color: var(--accent-soft); }

/* small inline chips (event speech/vote tags + document kind) */
.echip {
  display: inline-block; font-size: .72rem; font-weight: 600; line-height: 1.5;
  padding: 0 .45rem; border-radius: 999px; white-space: nowrap;
  background: var(--line); color: var(--ink-soft);
}
.echip.mic { background: var(--accent-soft); color: var(--accent); }
.echip.tarca { background: var(--accent-soft); color: var(--accent); }
.echip.link { text-decoration: none; cursor: pointer; }
.echip.link:hover { background: var(--accent); color: #fff; }
.echip.vote { background: #eef6ee; color: #2e7d32; }
.echip.justification { background: var(--accent-soft); color: var(--accent); }
.echip.background { background: #f0eee8; color: var(--ink-soft); }

/* Committee reports */
.reports { gap: 0; }
.reports > li { padding: .9rem 0; border-top: 1px solid var(--line); min-width: 0; scroll-margin-top: 5rem; }
.reports > li:first-child { padding-top: 0; border-top: 0; }
.outcomes { display: flex; flex-wrap: wrap; gap: .25rem .9rem; margin: .35rem 0; }
.outcome {
  display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: .1rem .4rem;
  border: 0; background: none; padding: 0; font: inherit; color: var(--ink-soft);
  text-align: left; cursor: pointer;
}
.outcome:hover > span:first-child { text-decoration: underline; }

/* Tables */
.tablewrap { overflow-x: auto; }
.dtable { width: 100%; border-collapse: collapse; font-size: .9rem; }
.dtable th, .dtable td { text-align: left; padding: .45rem .6rem; border-bottom: 1px solid var(--line); vertical-align: top; }
.dtable tr:last-child td { border-bottom: 0; }
.dtable th { color: var(--ink-faint); font-weight: 600; }
.dtable th.num, .dtable td.num { text-align: right; font-variant-numeric: tabular-nums; }
.nowrap { white-space: nowrap; }
.docs .doc { display: flex; gap: .5rem; align-items: baseline; flex-wrap: wrap; }
.docs a { word-break: break-word; }

/* Non-self-standing motions */
.motions { display: flex; flex-direction: column; gap: .9rem; }
.motion { padding-bottom: .9rem; border-bottom: 1px solid var(--line); scroll-margin-top: 5rem; }
.motion:last-child { padding-bottom: 0; border-bottom: 0; }
/* the motion a vote link pointed at (#iromany-…), marked while the address names it */
.motion.targeted { margin: 0 -.6rem; padding: .6rem .6rem .9rem; border-radius: 8px;
  background: var(--accent-soft); box-shadow: 0 0 0 2px var(--accent); }
.motion-head { display: flex; gap: .5rem; align-items: baseline; flex-wrap: wrap; }
.motion-head .mnum { font-weight: 800; color: var(--accent); font-variant-numeric: tabular-nums; }
.motion-head .mtype { font-weight: 600; }
.motion-sub { display: flex; flex-wrap: wrap; gap: .15rem .6rem; align-items: center; margin: .3rem 0 .55rem; }
.msponsor { display: inline-flex; align-items: center; gap: .45rem; }
.msponsor:not(:last-child)::after { content: ','; color: var(--ink-faint); margin-left: -.45rem; }

/* The files of a text published in parts */
.textpart + .textpart { margin-top: .9rem; padding-top: .9rem; border-top: 1px solid var(--line); }
.textpart h3 { margin: 0 0 .5rem; font-size: .95rem; font-weight: 600; }

.docbar { display: flex; gap: 1rem; align-items: center; flex-wrap: wrap; }
.docframe { margin-top: .9rem; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
.docframe iframe { display: block; width: 100%; height: 80vh; border: 0; }

@media (max-width: 560px) {
  .ev { grid-template-columns: 1fr; gap: 0; }
  .evdate { padding-top: 0; }
}
</style>
