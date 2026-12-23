<script setup>
// The mark on a record the governing side was not one on (SPL-1): a committee's
// decision against the bill's own side, a committee vote or a roll call that
// divided it. The same chip wherever such a record stands, leading to the analysis
// that lists them all and says how each is found; `hint` says what makes this
// record one. Without the committees module, whose page the analysis is, it is a
// plain mark; with the feature switched off there is none.
import { computed } from 'vue'
import { store } from '../store.js'
import { splitsShown } from '../lib/splits.js'

const props = defineProps({
  hint: { type: String, default: '' },
  // Which list of the analysis the record is in: reports | committee | plenary.
  section: { type: String, default: '' },
  // The record's cycle: the link has to open the list that holds it.
  period: { type: Number, default: null },
  // Set on the analysis itself, where a link would lead nowhere.
  plain: { type: Boolean, default: false },
})

const to = computed(() => {
  if (props.plain || !store.moduleEnabled('committees')) return null
  const away = props.period != null && store.cycles.length
    && !store.cycles.includes(props.period)
  return { name: 'splits', hash: props.section ? '#' + props.section : '',
           query: away ? { cycle: String(props.period) } : {} }
})
</script>

<template>
  <component :is="to ? 'router-link' : 'span'" v-if="splitsShown()" :to="to || undefined"
             class="splitflag" :title="hint || undefined">
    <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" fill="none"
         stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
      <path d="M8 14.5V9M8 9 3.2 4.2M8 9l4.8-4.8M3 7V4h3M13 7V4h-3" />
    </svg>
    {{ $t('splits.flag') }}<span v-if="hint" class="visually-hidden">: {{ hint }}</span>
  </component>
</template>

<style scoped>
.splitflag {
  display: inline-flex; align-items: center; gap: .3rem; padding: 0 .55rem;
  border: 1px solid #c9a7d8; border-radius: 999px; background: #f6eefa; color: #5b2a73;
  font-size: .75rem; font-weight: 600; line-height: 1.6; text-decoration: none;
}
.splitflag svg { flex: none; }
a.splitflag:hover { border-color: #5b2a73; text-decoration: none; }
</style>
