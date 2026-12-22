<script setup>
// One amendment point as a committee judged it (BIZ-36): the decision first,
// then what it is about and whose it is; the text it would change, with its
// insertions and deletions, opens on click.
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import DiffText from './DiffText.vue'
import FactionBadge from './FactionBadge.vue'
import SplitFlag from './SplitFlag.vue'

const props = defineProps({
  point: { type: Object, required: true },
  scan: { type: Boolean, default: false },
  open: { type: Boolean, default: false },
  // On the analysis that lists these points the flag would mark every one.
  unflagged: { type: Boolean, default: false },
  period: { type: Number, default: null },
})
const { t } = useI18n()

const NAMES_SHOWN = 3
const VERDICTS = ['supported', 'modified', 'rejected', 'inadmissible']

const opened = ref(props.open)
const everyone = ref(false)

const verdict = computed(() => (VERDICTS.includes(props.point.committee)
  ? props.point.committee : 'unknown'))
const names = computed(() => (everyone.value ? props.point.sponsors
  : props.point.sponsors.slice(0, NAMES_SHOWN)))
// A list of fifty MPs still says which factions are behind it.
const factions = computed(() => {
  const seen = new Map()
  for (const s of props.point.sponsors) if (s.faction) seen.set(s.faction.label, s.faction)
  return [...seen.values()]
})
// The other two who take a position. A document without the row says nothing of
// them, so neither does this.
const others = computed(() => ['presenter', 'government']
  .filter((who) => props.point[who])
  .map((who) => ({
    who,
    code: props.point[who],
    text: props.point[who] === 'other' ? props.point.words[who]
      : t(`committeeReports.position.${props.point[who]}`),
  })))
const body = computed(() => !!(props.point.segments?.length || props.point.notes.length
  || props.point.related.length))
</script>

<template>
  <li class="point">
    <div class="ptop">
      <span class="verdict" :class="verdict">{{ $t('committeeReports.verdict.' + verdict) }}</span>
      <span class="ptarget">
        {{ point.target || $t('committeeReports.noTarget') }}
        <span v-if="point.kind" class="small muted"> · {{ point.kind }}</span>
      </span>
      <SplitFlag v-if="point.split && !unflagged" section="reports" :period="period"
                 :hint="$t(point.government === 'agrees' ? 'splits.hint.government' : 'splits.hint.presenter')" />
    </div>
    <p class="psub small">
      <!-- The comma sits inside each name's own box: this row is a flex line,
           whose gap would otherwise land in front of it. -->
      <span v-for="(s, i) in names" :key="i">
        <RouterLink v-if="s.personId" :to="{ name: 'profile', params: { id: s.personId } }">{{ s.name }}</RouterLink>
        <RouterLink v-else-if="s.committeeId" :to="{ name: 'committee', params: { id: s.committeeId } }">{{ s.name }}</RouterLink>
        <template v-else>{{ s.name }}</template><template v-if="i < names.length - 1">,</template>
      </span>
      <button v-if="point.sponsors.length > NAMES_SHOWN" type="button" class="linkbtn"
              :aria-expanded="everyone" @click="everyone = !everyone">
        {{ everyone ? $t('committeeReports.fewerNames')
          : $t('committeeReports.moreNames', { n: point.sponsors.length - NAMES_SHOWN }) }}
      </button>
      <FactionBadge v-for="f in factions" :key="f.label" :faction="f" />
    </p>
    <p v-if="others.length" class="pothers small muted">
      <span v-for="o in others" :key="o.who">
        {{ $t('committeeReports.who.' + o.who) }}: <b :class="o.code">{{ o.text }}</b>
      </span>
    </p>
    <div class="pfoot small">
      <button v-if="body" type="button" class="linkbtn" :aria-expanded="opened" @click="opened = !opened">
        {{ $t(opened ? 'committeeReports.hideText' : 'committeeReports.showText') }}
      </button>
      <span class="muted prefs">
        {{ $t('committeeReports.pointNo', { n: point.point }) }}
        <template v-for="r in point.refs" :key="r.motion + r.point"> · {{ r.motion }}/{{ r.point }}</template>
      </span>
    </div>
    <div v-if="opened" class="ptext">
      <p v-if="scan" class="small muted">{{ $t('committeeReports.scanText') }}</p>
      <template v-else-if="point.segments?.length">
        <p class="muted small legend">
          <ins>{{ $t('diff.legendIns') }}</ins> <del>{{ $t('diff.legendDel') }}</del>
        </p>
        <DiffText :segments="point.segments" :context="220" />
      </template>
      <p v-for="(n, i) in point.notes" :key="i" class="small note">{{ n }}</p>
      <p v-if="point.related.length" class="small muted">
        {{ $t('committeeReports.related', { list: point.related.join(', ') }) }}
      </p>
    </div>
  </li>
</template>

<style scoped>
.point { min-width: 0; padding: .6rem .7rem; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
.ptop { display: flex; flex-wrap: wrap; align-items: baseline; gap: .3rem .6rem; }
.ptarget { font-weight: 600; min-width: 0; overflow-wrap: anywhere; }
.ptarget .small { font-weight: 400; }
.psub { display: flex; flex-wrap: wrap; align-items: center; gap: .15rem .35rem; margin: .3rem 0 0; }
.pothers { display: flex; flex-wrap: wrap; gap: .1rem 1rem; margin: .25rem 0 0; }
.pothers b { font-weight: 600; color: var(--ink-soft); }
.pfoot { display: flex; flex-wrap: wrap; justify-content: space-between; gap: .2rem 1rem; margin-top: .3rem; }
.prefs { overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.ptext { margin-top: .5rem; padding-top: .5rem; border-top: 1px solid var(--line); min-width: 0; }
.legend { margin: 0 0 .5rem; }
.legend ins { background: #dcefdc; color: #1d4d20; text-decoration: none; padding: 0 .25em; border-radius: 3px; }
.legend del { background: #f9dcd8; color: #7a1c10; padding: 0 .25em; border-radius: 3px; }
.note { white-space: pre-line; margin: .6rem 0 0; }
.ptext > p:last-child { margin-bottom: 0; }
.linkbtn { border: 0; background: none; padding: 0; font: inherit; color: var(--accent); cursor: pointer; text-decoration: underline; }
</style>
