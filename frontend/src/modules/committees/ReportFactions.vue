<script setup>
// How the amendment points of each faction's MPs fared in this committee
// (BIZ-36), over every report it filed.
import { computed } from 'vue'
import FactionBadge from '../../components/FactionBadge.vue'
import HelpTip from '../../components/HelpTip.vue'

const props = defineProps({ factions: { type: Array, required: true } })
const VERDICTS = ['supported', 'modified', 'rejected', 'inadmissible']

// The rarer outcomes get a column only where they occurred: one of zeroes says
// nothing.
const RARE = ['modified', 'inadmissible']
const columns = computed(() => VERDICTS.filter((v) => !RARE.includes(v)
  || props.factions.some((f) => f[v])))
</script>

<template>
  <section class="card pad fared">
    <h2>
      {{ $t('committeeReports.factionsTitle') }}
      <HelpTip :label="$t('committeeReports.factionsTitle')"><p>{{ $t('committeeReports.factionsHint') }}</p></HelpTip>
    </h2>
    <div class="tablewrap">
      <table>
        <thead>
          <tr>
            <th scope="col">{{ $t('committeeReports.faction') }}</th>
            <th scope="col" class="num">{{ $t('committeeReports.pointsShort') }}</th>
            <th v-for="v in columns" :key="v" scope="col" class="num">{{ $t('committeeReports.verdict.' + v) }}</th>
            <th scope="col" class="barcol" aria-hidden="true"></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="f in factions" :key="f.faction.label">
            <th scope="row"><FactionBadge :faction="f.faction" /></th>
            <td class="num">{{ f.points }}</td>
            <td v-for="v in columns" :key="v" class="num">{{ f[v] }}</td>
            <td class="barcol" aria-hidden="true">
              <span class="bar">
                <span v-for="v in columns.filter((c) => f[c])" :key="v" :class="v"
                      :style="{ width: (100 * f[v]) / f.points + '%' }"></span>
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <!-- Four headings of this length do not fit a phone, so there each faction
         is a row of the same labelled counts its reports carry. -->
    <ul class="rows">
      <li v-for="f in factions" :key="f.faction.label">
        <FactionBadge :faction="f.faction" />
        <span class="small muted">{{ $t('committeeReports.pointCount', { n: f.points }) }}</span>
        <span class="chips">
          <span v-for="v in columns.filter((c) => f[c])" :key="v" class="verdict" :class="v">
            <b>{{ f[v] }}</b> {{ $t('committeeReports.counts.' + v) }}
          </span>
        </span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.fared { margin-bottom: .8rem; }
h2 { font-size: 1rem; margin: 0 0 .5rem; }
.tablewrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: .88rem; }
th, td { text-align: left; padding: .35rem .5rem; border-bottom: 1px solid var(--line); font-weight: 400; }
thead th { color: var(--ink-faint); font-weight: 600; font-size: .8rem; vertical-align: bottom; }
tbody tr:last-child > * { border-bottom: 0; }
.num { text-align: right; font-variant-numeric: tabular-nums; }
.barcol { width: 32%; }
.bar { display: flex; gap: 1px; height: .7rem; border-radius: 999px; overflow: hidden; background: var(--line); }
.bar .supported { background: #2e7d32; }
.bar .modified { background: #c98a1b; }
.bar .rejected { background: #c62828; }
.bar .inadmissible { background: #6b6558; }
.rows { display: none; list-style: none; margin: 0; padding: 0; }
.rows li { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .5rem; padding: .5rem 0; border-top: 1px solid var(--line); }
.rows li:last-child { padding-bottom: 0; }
.chips { display: flex; flex-wrap: wrap; gap: .3rem; flex-basis: 100%; }
@media (max-width: 560px) {
  .tablewrap { display: none; }
  .rows { display: block; }
}
</style>
