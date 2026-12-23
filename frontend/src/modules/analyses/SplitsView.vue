<script setup>
// Megosztott kormányoldal (§4E / SPL): where the governing side was not one. Three
// lists from three records, in the order of what each can show: committees turning
// down what the bill's own side backed, committee votes whose totals prove that
// governing votes differed, and roll calls that divided a governing group.
//
// The page never names a member and never says why: the first two records do not
// hold who voted how, and none of the three holds a reason. That is said on the
// page, not only in its help.
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { api } from '../../api.js'
import { formatDate, formatDateTime } from '../../format.js'
import { motionLocation } from '../../lib/motionLink.js'
import { currentCycleLabel, cyclesLabel, loadMeta, store } from '../../store.js'
import FactionBadge from '../../components/FactionBadge.vue'
import HelpTip from '../../components/HelpTip.vue'
import ReportPoint from '../../components/ReportPoint.vue'
import StateBlock from '../../components/StateBlock.vue'
import SplitTally from './SplitTally.vue'

const { t } = useI18n()
const route = useRoute()

const SHOWN = 10
const committee = ref(null)
const plenary = ref(null)
const loading = ref(false)
const error = ref(false)
const all = reactive({ reports: false, committee: false, plenary: false })

const scopeLabel = computed(() => {
  const c = currentCycleLabel()
  return c ? t('cycle.scope', { cycle: c }) : t('cycle.scopeAll')
})

// The votes of one sitting on one agenda point are one case: three nominees voted
// on in a row are not three quarrels.
const sittings = computed(() => {
  const out = new Map()
  for (const v of committee.value?.votes || []) {
    const key = `${v.meetingId}|${v.item || ''}`
    if (!out.has(key)) out.set(key, { ...v, key, votes: [] })
    out.get(key).votes.push(v)
  }
  return [...out.values()]
})
const known = computed(() => !!committee.value?.periods.length)

const sections = computed(() => {
  const list = [
    { key: 'reports', items: committee.value?.reports || [] },
    { key: 'committee', items: sittings.value },
  ]
  if (plenary.value) list.push({ key: 'plenary', items: plenary.value.votes })
  return list.map((s) => ({
    ...s, shown: all[s.key] ? s.items : s.items.slice(0, SHOWN) }))
})
// The reports are read cycle by cycle, and a cycle's not all at once: an empty list
// may only mean "not read (yet)".
const reportsRead = computed(() => committee.value?.reportPeriods || [])
const partlyRead = computed(() =>
  !!reportsRead.value.length && reportsRead.value.length < committee.value.periods.length)
const unfinished = computed(() =>
  !!reportsRead.value.length && committee.value.reportsRead < committee.value.reportsFiled)
function emptyText(key) {
  if (key !== 'reports') return t('splits.none')
  if (!reportsRead.value.length) return t('splits.reports.unread')
  return t(unfinished.value ? 'splits.reports.noneSoFar' : 'splits.none')
}

const sectionParams = computed(() => ({
  heads: committee.value?.heads,
  share: Math.round(100 * (plenary.value?.share || 0)), plenaryHeads: plenary.value?.heads,
}))
const pct = (x) => Math.round(100 * x)

function proof(v) {
  return t(v.others ? 'splits.proof' : 'splits.proofAll',
    { n: v.dissent, governing: v.governing, others: v.others })
}

// Monotonic load id: rapid cycle switches can leave fetches racing; only the
// latest may write state.
let loadSeq = 0
async function load() {
  const seq = ++loadSeq
  loading.value = true; error.value = false
  try {
    const period = store.cycles
    const [c, p] = await Promise.all([
      api.committeeSplits({ period }),
      store.moduleEnabled('votes') ? api.voteSplits({ period }) : null,
    ])
    if (seq !== loadSeq) return
    committee.value = c; plenary.value = p
    for (const k of Object.keys(all)) all[k] = false
  } catch {
    if (seq === loadSeq) error.value = true
  } finally {
    if (seq === loadSeq) loading.value = false
  }
  if (seq === loadSeq) nextTick(reveal)
}
// A flag leads to its own list (`#plenary`); the router leaves a hash's scrolling
// to the page, whose lists are only there once loaded.
function reveal() {
  const key = (route.hash || '').slice(1)
  if (key in all) document.getElementById(key)?.scrollIntoView({ block: 'start' })
}
onMounted(() => { loadMeta().catch(() => {}).finally(load) })
watch(() => store.cycles.join(','), load)
watch(() => route.hash, reveal)
</script>

<template>
  <div class="sechead">
    <h1>{{ $t('splits.title') }}</h1>
    <HelpTip :label="$t('splits.title')">
      <p>{{ $t('splits.help1') }}</p>
      <p>{{ $t('splits.help2') }}</p>
    </HelpTip>
  </div>
  <p class="muted lead">{{ $t('splits.lead') }}</p>

  <StateBlock :loading="loading" :error="error" :empty="!!committee && !known"
              :empty-text="$t('splits.noSide')" @retry="load">
    <template v-if="committee">
      <p class="small muted">{{ scopeLabel }}</p>
      <p class="caveat small">{{ $t('splits.caveat') }}</p>

      <section v-for="s in sections" :id="s.key" :key="s.key" class="kind">
        <h2>
          {{ $t(`splits.${s.key}.title`) }}
          <span v-if="s.key !== 'reports' || reportsRead.length" class="muted n">({{ s.items.length }})</span>
        </h2>
        <p class="small soft desc">{{ $t(`splits.${s.key}.desc`, sectionParams) }}</p>
        <p v-if="s.key === 'reports' && partlyRead" class="small muted desc">
          {{ $t('splits.reports.covered', { cycles: cyclesLabel(reportsRead) }) }}
        </p>
        <p v-if="s.key === 'reports' && unfinished" class="small muted desc">
          {{ $t('splits.reports.partial', { read: committee.reportsRead, filed: committee.reportsFiled }) }}
        </p>
        <p v-if="!s.items.length" class="card pad muted small">{{ emptyText(s.key) }}</p>

        <ul v-else class="cases">
          <template v-if="s.key === 'reports'">
            <li v-for="r in s.shown" :key="r.id" class="card pad case">
              <h3>
                <RouterLink v-if="r.held" :to="{ name: 'document', params: { id: r.billId } }">
                  {{ r.billNumber }} {{ r.billTitle }}
                </RouterLink>
                <template v-else>{{ r.billNumber }}</template>
              </h3>
              <p class="small muted meta">
                <RouterLink :to="{ name: 'committee', params: { id: r.committeeId } }">{{ r.committeeName }}</RouterLink>
                <template v-for="d in r.sittings" :key="d.day">
                  <span aria-hidden="true"> · </span>
                  <RouterLink v-if="d.meetingId" :to="{ name: 'committee-minutes', params: { meetingId: d.meetingId } }">{{ formatDate(d.day) }}</RouterLink>
                  <span v-else>{{ formatDate(d.day) }}</span>
                </template>
                <template v-if="r.url">
                  <span aria-hidden="true"> · </span>
                  <a :href="r.url" target="_blank" rel="noopener">↗ {{ $t('committeeReports.pdf') }}</a>
                </template>
              </p>
              <ol class="points">
                <ReportPoint v-for="p in r.items" :key="p.ord" :point="p" :scan="r.scan" open unflagged />
              </ol>
            </li>
          </template>

          <template v-else-if="s.key === 'committee'">
            <li v-for="c in s.shown" :key="c.key" class="card pad case">
              <h3>
                <RouterLink v-if="c.billId" :to="{ name: 'document', params: { id: c.billId } }">
                  {{ c.billNumber }} {{ c.billTitle }}
                </RouterLink>
                <template v-else>{{ c.item || $t('splits.untitled') }}</template>
              </h3>
              <p class="small muted meta">
                <RouterLink :to="{ name: 'committee', params: { id: c.committeeId } }">{{ c.committeeName }}</RouterLink>
                <span aria-hidden="true"> · </span>
                <RouterLink :to="{ name: 'committee-minutes', params: { meetingId: c.meetingId }, hash: '#sp-' + c.ord }">
                  {{ formatDate(c.heldOn) }}, {{ $t('splits.inMinutes') }}
                </RouterLink>
              </p>
              <div v-for="(v, i) in c.votes" :key="i" class="vote">
                <blockquote class="small">{{ v.text }}</blockquote>
                <SplitTally :yes="v.yes" :no="v.no" :abstain="v.abstain" />
                <p class="small proof">{{ proof(v) }}</p>
              </div>
            </li>
          </template>

          <template v-else>
            <li v-for="v in s.shown" :key="v.id" class="card pad case">
              <h3>
                <RouterLink :to="{ name: 'vote', params: { id: v.id } }">
                  {{ v.remark || v.subjects[0]?.title || v.subject }}
                </RouterLink>
              </h3>
              <p class="small muted meta">
                {{ formatDateTime(v.vote_datetime) }}<span aria-hidden="true"> · </span>{{ v.subject }}
                <template v-for="(x, i) in v.subjects" :key="i">
                  <span aria-hidden="true"> · </span>
                  <RouterLink v-if="x.bill_id" :to="{ name: 'bill', params: { id: x.bill_id } }">{{ x.bill_number }}</RouterLink>
                  <RouterLink v-else-if="x.motion" :to="motionLocation(x.motion.bill_id, x.bill_number)">{{ x.bill_number }}</RouterLink>
                  <span v-else>{{ x.bill_number }}</span>
                </template>
              </p>
              <div v-for="g in v.governing_split" :key="g.name" class="vote">
                <p class="small who">
                  <FactionBadge :faction="{ label: g.name, color: g.color }" />
                  {{ $t('splits.offLine', { n: g.against, pct: pct(g.share) }) }}
                </p>
                <SplitTally :yes="g.yes" :no="g.no" :abstain="g.abstain" />
              </div>
            </li>
          </template>
        </ul>
        <button v-if="s.items.length > SHOWN" type="button" class="btn secondary small more"
                :aria-expanded="all[s.key]" @click="all[s.key] = !all[s.key]">
          {{ all[s.key] ? $t('bills.showLess') : $t('splits.showAll', { n: s.items.length }) }}
        </button>
      </section>
    </template>
  </StateBlock>
</template>

<style scoped>
.sechead { display: flex; align-items: center; gap: .35rem; }
.sechead h1 { margin: 0; }
.lead, .desc, .caveat { max-width: 75ch; }
.caveat { padding: .6rem .8rem; border-left: 3px solid var(--section-line, var(--line)); background: var(--surface); }
.kind { margin-top: 1.8rem; scroll-margin-top: 5rem; }
.kind h2 { margin: 0 0 .25rem; }
.n { font-weight: 400; font-variant-numeric: tabular-nums; }
.desc { margin: 0 0 .8rem; }
.cases { list-style: none; margin: 0; padding: 0; display: grid; gap: .8rem; grid-template-columns: minmax(0, 1fr); }
.case h3 { margin: 0; font-size: 1.02rem; overflow-wrap: anywhere; }
.meta { margin: .2rem 0 0; overflow-wrap: anywhere; }
.points { list-style: none; margin: .8rem 0 0; padding: 0; display: grid; gap: .5rem; grid-template-columns: minmax(0, 1fr); }
.vote { margin-top: .8rem; }
.vote + .vote { padding-top: .8rem; border-top: 1px solid var(--line); }
blockquote { margin: 0 0 .5rem; padding-left: .7rem; border-left: 3px solid var(--line); color: var(--ink-soft); overflow-wrap: anywhere; }
.proof { margin: .4rem 0 0; }
.who { display: flex; flex-wrap: wrap; align-items: center; gap: .2rem .5rem; margin: 0 0 .4rem; }
.more { margin-top: .8rem; }
</style>
