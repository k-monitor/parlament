<script setup>
// One committee report on a bill (BIZ-36): who reported and on which sitting,
// how many amendment points it backed and turned down, and — opened — every
// point with who tabled it, what it would change and what the committee, the
// bill's submitter and the Government said to it.
//
// The same card stands on the bill, on the committee and on the sitting; `on`
// says which, so the page's own subject is not repeated on each card.
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api.js'
import { formatDate } from '../format.js'
import HelpTip from './HelpTip.vue'
import ReportPoint from './ReportPoint.vue'
import SplitFlag from './SplitFlag.vue'

const props = defineProps({
  report: { type: Object, required: true },
  on: { type: String, default: 'bill' },          // bill | committee | sitting
  open: { type: Boolean, default: false },
})
const { t } = useI18n()

const VERDICTS = ['supported', 'modified', 'rejected', 'inadmissible']
const SHOWN = 10
const OPINION_SHOWN = 2

const opened = ref(false)
const data = ref(null)
const loading = ref(false)
const failed = ref(false)
const only = ref('')
const all = ref(false)
const wholeOpinion = ref(false)

const tally = computed(() => VERDICTS.filter((v) => props.report[v])
  .map((v) => ({ v, n: props.report[v] })))
// Anything to open: the points, or what the committee wrote and did.
const expandable = computed(() => {
  const r = props.report
  return !r.error && !!(r.points || r.hasOpinion || facts.value.length || r.unread)
})

// What the report says the committee did beside judging the points. The report's
// own sentence stands where it says whose idea the changes were.
const facts = computed(() => {
  const r = props.report
  const out = []
  if (r.noAmendments) out.push(t('committeeReports.facts.noAmendments'))
  if (r.noPosition) out.push(t('committeeReports.facts.noPosition'))
  if (r.proposalNote) out.push(r.proposalNote)
  else if (r.ownProposal != null) {
    out.push(t(`committeeReports.facts.${r.ownProposal ? 'ownProposal' : 'noOwnProposal'}`))
  }
  if (r.ownMotion != null) {
    const kind = r.kind === 'summary' ? 'Summary' : 'Debate'
    out.push(t(`committeeReports.facts.${r.ownMotion ? 'filed' : 'notFiled'}${kind}`))
  }
  if (r.overreaching) out.push(t('committeeReports.facts.overreaching'))
  return out
})

const points = computed(() => (data.value?.items || [])
  .filter((p) => !only.value || p.committee === only.value))
const shown = computed(() => (all.value ? points.value : points.value.slice(0, SHOWN)))
const opinion = computed(() => {
  const paras = data.value?.opinion || []
  return wholeOpinion.value ? paras : paras.slice(0, OPINION_SHOWN)
})

async function load() {
  if (data.value || loading.value) return
  loading.value = true; failed.value = false
  try {
    data.value = await api.committeeReport(props.report.id)
  } catch {
    failed.value = true
  } finally {
    loading.value = false
  }
}
function toggle() {
  opened.value = !opened.value
  if (opened.value) load()
}
watch(() => props.open, (v) => { if (v && !opened.value && expandable.value) toggle() },
  { immediate: true })

function filter(v) { only.value = only.value === v ? '' : v; all.value = false }
</script>

<template>
  <div class="report">
    <div class="rhead">
      <div class="rtitle">
        <template v-if="on !== 'bill'">
          <RouterLink v-if="report.held" class="rmain"
                      :to="{ name: 'document', params: { id: report.billId } }">
            <strong>{{ report.billNumber }}</strong> {{ report.billTitle }}
          </RouterLink>
          <span v-else class="rmain"><strong>{{ report.billNumber }}</strong></span>
        </template>
        <RouterLink v-else class="rmain" :to="{ name: 'committee', params: { id: report.committeeId } }">
          <strong>{{ report.committeeName }}</strong>
        </RouterLink>
      </div>
      <p class="rmeta small muted">
        <span>{{ $t('committeeReports.kinds.' + report.kind) }} {{ report.number }}</span>
        <template v-if="on !== 'sitting'">
          <template v-for="s in report.sittings" :key="s.day">
            <span aria-hidden="true"> · </span>
            <RouterLink v-if="s.meetingId"
                        :to="{ name: 'committee-minutes', params: { meetingId: s.meetingId } }"
                        :title="$t('committeeReports.openSitting')">{{ formatDate(s.day) }}</RouterLink>
            <span v-else>{{ formatDate(s.day) }}</span>
          </template>
        </template>
        <template v-if="report.role">
          <span aria-hidden="true"> · </span>
          <span>{{ report.role }}<template v-if="report.roleRef"> ({{ $t('committeeReports.rule', { ref: report.roleRef }) }})</template></span>
        </template>
      </p>
      <p v-if="report.error" class="small muted rnote">{{ $t('committeeReports.unreadable') }}</p>
      <p v-else-if="report.points" class="rtally">
        <span v-for="x in tally" :key="x.v" class="verdict" :class="x.v">
          <b>{{ x.n }}</b> {{ $t('committeeReports.counts.' + x.v) }}
        </span>
        <span v-if="report.undecided" class="verdict unknown">
          <b>{{ report.undecided }}</b> {{ $t('committeeReports.counts.unknown') }}
        </span>
        <SplitFlag v-if="report.split" section="reports" :period="report.period"
                   :hint="$t('splits.hint.report', { n: report.split })" />
      </p>
      <p v-else-if="report.unread" class="small muted rnote">
        {{ $t('committeeReports.unread', { n: report.unread }) }}
      </p>
      <p v-else class="small muted rnote">
        {{ $t(report.noPosition ? 'committeeReports.facts.noPosition' : 'committeeReports.noPoints') }}
      </p>
      <div class="ractions small">
        <button v-if="expandable" type="button" class="btn secondary small"
                :aria-expanded="opened" @click="toggle">
          {{ opened ? $t('committeeReports.hide')
            : report.points ? $t('committeeReports.showPoints', { n: report.points })
              : $t('committeeReports.show') }}
        </button>
        <a v-if="report.url" :href="report.url" target="_blank" rel="noopener">
          ↗ {{ $t('committeeReports.pdf') }}
        </a>
        <template v-if="report.minority">
          <a v-if="report.minorityUrl" :href="report.minorityUrl" target="_blank" rel="noopener">
            ↗ {{ $t('committeeReports.minority') }}
          </a>
          <span v-else class="muted">{{ $t('committeeReports.minorityAttached') }}</span>
        </template>
      </div>
    </div>

    <div v-if="opened" class="rbody">
      <p v-if="report.scan" class="small notice">{{ $t('committeeReports.scan') }}</p>
      <ul v-if="facts.length" class="facts small">
        <li v-for="(f, i) in facts" :key="i">{{ f }}</li>
      </ul>
      <p v-if="loading" class="muted small">{{ $t('app.loading') }}</p>
      <p v-else-if="failed" class="muted small">
        {{ $t('committeeReports.loadFailed') }}
        <button type="button" class="linkbtn" @click="load">{{ $t('app.retry') }}</button>
      </p>
      <template v-else-if="data">
        <section v-if="opinion.length" class="opinion">
          <h4>{{ $t('committeeReports.opinion') }}</h4>
          <p v-for="(p, i) in opinion" :key="i">{{ p }}</p>
          <button v-if="data.opinion.length > OPINION_SHOWN" type="button" class="linkbtn small"
                  :aria-expanded="wholeOpinion" @click="wholeOpinion = !wholeOpinion">
            {{ $t(wholeOpinion ? 'committeeReports.opinionLess' : 'committeeReports.opinionMore') }}
          </button>
        </section>
        <template v-if="data.items.length">
          <div class="pbar">
            <h4>
              {{ $t('committeeReports.points') }}
              <HelpTip :label="$t('committeeReports.points')"><p>{{ $t('committeeReports.pointsHint') }}</p></HelpTip>
            </h4>
            <div v-if="tally.length > 1" class="pfilter" role="group" :aria-label="$t('committeeReports.filter')">
              <button v-for="x in tally" :key="x.v" type="button" class="filterpill"
                      :class="{ active: only === x.v }" :aria-pressed="only === x.v" @click="filter(x.v)">
                {{ $t('committeeReports.verdict.' + x.v) }} ({{ x.n }})
              </button>
            </div>
          </div>
          <ol class="points">
            <ReportPoint v-for="p in shown" :key="p.ord" :point="p" :scan="report.scan"
                         :period="report.period" />
          </ol>
          <button v-if="points.length > SHOWN" type="button" class="btn secondary small more"
                  :aria-expanded="all" @click="all = !all">
            {{ all ? $t('bills.showLess') : $t('committeeReports.showAll', { n: points.length }) }}
          </button>
        </template>
        <p v-if="report.unread" class="small muted">{{ $t('committeeReports.unread', { n: report.unread }) }}</p>
      </template>
    </div>
  </div>
</template>

<style scoped>
.report { min-width: 0; }
.rtitle { overflow-wrap: anywhere; }
.rmain strong { font-weight: 700; }
.rmeta { margin: .15rem 0 0; overflow-wrap: anywhere; }
.rnote { margin: .4rem 0 0; }
.rtally { display: flex; flex-wrap: wrap; gap: .35rem; margin: .45rem 0 0; }
.ractions { display: flex; flex-wrap: wrap; align-items: center; gap: .4rem .9rem; margin-top: .55rem; }
.rbody {
  margin-top: .8rem; padding: .8rem; border: 1px solid var(--line);
  border-radius: 8px; background: var(--bg); min-width: 0;
}
.rbody > :first-child { margin-top: 0; }
.facts { margin: 0 0 .8rem; padding-left: 1.1rem; display: grid; gap: .2rem; }
.opinion { margin-bottom: 1rem; }
.opinion p { margin: 0 0 .5rem; overflow-wrap: anywhere; }
h4 { margin: 0 0 .4rem; font-size: .95rem; }
.pbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .4rem .8rem; margin-bottom: .5rem; }
.pbar h4 { margin: 0; }
.pfilter { display: flex; flex-wrap: wrap; gap: .35rem; }
.points { list-style: none; margin: 0; padding: 0; display: grid; gap: .5rem; grid-template-columns: minmax(0, 1fr); }
.more { margin-top: .7rem; }
.notice { padding: .5rem .7rem; border-radius: 8px; background: #fdf3e3; color: #6d4700; }
.linkbtn { border: 0; background: none; padding: 0; font: inherit; color: var(--accent); cursor: pointer; text-decoration: underline; }
</style>
