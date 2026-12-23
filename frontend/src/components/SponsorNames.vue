<script setup>
// Who tabled an amendment point (BIZ-36): the first few names, each a link where
// we hold a page for it, the rest on click, and the factions behind them all.
// Stands inside a flex line, as its items.
import { computed, ref } from 'vue'
import FactionBadge from './FactionBadge.vue'

const props = defineProps({ sponsors: { type: Array, required: true } })

const SHOWN = 3
const everyone = ref(false)
const names = computed(() => (everyone.value ? props.sponsors : props.sponsors.slice(0, SHOWN)))
// A list of fifty MPs still says which factions are behind it.
const factions = computed(() => {
  const seen = new Map()
  for (const s of props.sponsors) if (s.faction) seen.set(s.faction.label, s.faction)
  return [...seen.values()]
})
</script>

<template>
  <!-- The comma sits inside each name's own box: the line's gap would otherwise
       land in front of it. -->
  <span v-for="(s, i) in names" :key="i">
    <RouterLink v-if="s.personId" :to="{ name: 'profile', params: { id: s.personId } }">{{ s.name }}</RouterLink>
    <RouterLink v-else-if="s.committeeId" :to="{ name: 'committee', params: { id: s.committeeId } }">{{ s.name }}</RouterLink>
    <template v-else>{{ s.name }}</template><template v-if="i < names.length - 1">,</template>
  </span>
  <button v-if="sponsors.length > SHOWN" type="button" class="linkbtn"
          :aria-expanded="everyone" @click="everyone = !everyone">
    {{ everyone ? $t('committeeReports.fewerNames')
      : $t('committeeReports.moreNames', { n: sponsors.length - SHOWN }) }}
  </button>
  <FactionBadge v-for="f in factions" :key="f.label" :faction="f" />
</template>

<style scoped>
.linkbtn { border: 0; background: none; padding: 0; font: inherit; color: var(--accent); cursor: pointer; text-decoration: underline; }
</style>
