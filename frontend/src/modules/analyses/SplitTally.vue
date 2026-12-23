<script setup>
// Three totals and their proportions: a vote as the splits analysis (SPL) shows
// it, whether the whole committee's or one group's in the plenary.
import { computed } from 'vue'

const props = defineProps({
  yes: { type: Number, default: 0 },
  no: { type: Number, default: 0 },
  abstain: { type: Number, default: 0 },
})
const VALUES = ['yes', 'no', 'abstain']
const total = computed(() => props.yes + props.no + props.abstain || 1)
</script>

<template>
  <div class="tally">
    <div class="bar" aria-hidden="true">
      <span v-for="v in VALUES.filter((x) => props[x])" :key="v" :class="v"
            :style="{ width: (100 * props[v]) / total + '%' }"></span>
    </div>
    <p class="nums small">
      <span v-for="v in VALUES" :key="v" :class="v"><b>{{ props[v] }}</b> {{ $t('votes.' + v) }}</span>
    </p>
  </div>
</template>

<style scoped>
.bar { display: flex; height: .6rem; border-radius: 999px; overflow: hidden; background: var(--line); }
.bar .yes { background: #2e7d32; } .bar .no { background: #c62828; } .bar .abstain { background: #b9b6ad; }
.nums { display: flex; flex-wrap: wrap; gap: .1rem 1.1rem; margin: .3rem 0 0; font-variant-numeric: tabular-nums; }
.nums .yes { color: #2e7d32; } .nums .no { color: #c62828; } .nums .abstain { color: var(--ink-soft); }
</style>
