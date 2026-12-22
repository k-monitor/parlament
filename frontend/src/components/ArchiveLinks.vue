<script setup>
// Under a browse page's list: the same thing listed in full, cycle by cycle
// (SEO-11). Which lists belong here is the index's own answer (`browse`), so the
// server's rendering of this page (og.py `_archive_links`) shows the same ones.
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { loadArchiveIndex } from '../lib/archive.js'

const route = useRoute()
const kinds = ref([])
const here = computed(() => kinds.value.filter((k) => k.browse === route.path))
// An extra under a page that works without it: a failure shows nothing.
onMounted(async () => { kinds.value = await loadArchiveIndex().catch(() => []) })
</script>

<template>
  <section v-for="k in here" :key="k.kind" class="archivelinks">
    <h2>{{ $t('archive.byCycle', { name: $t(`archive.kinds.${k.kind}.name`) }) }}</h2>
    <p class="links">
      <router-link v-for="c in k.cycles" :key="c.cycle" :to="c.path">{{ c.years }}</router-link>
    </p>
  </section>
</template>

<style scoped>
.archivelinks { margin-top: 2rem; }
.archivelinks h2 { font-size: 1.05rem; margin: 0 0 .4rem; }
.links { display: flex; flex-wrap: wrap; gap: .3rem 1rem; margin: 0; }
</style>
