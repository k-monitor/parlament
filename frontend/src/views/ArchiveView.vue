<script setup>
// Archívum (SEO-11): the index of the complete lists, one per kind of thing and
// electoral cycle. It covers every cycle at once, so the global scope has no say here.
import { onMounted, ref } from 'vue'
import { loadArchiveIndex } from '../lib/archive.js'
import StateBlock from '../components/StateBlock.vue'

const kinds = ref([])
const loading = ref(true)
const error = ref(false)

async function load() {
  loading.value = true; error.value = false
  try {
    kinds.value = await loadArchiveIndex()
  } catch {
    error.value = true
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>

<template>
  <h1>{{ $t('archive.title') }}</h1>
  <p class="muted">{{ $t('archive.lead') }}</p>

  <StateBlock :loading="loading" :error="error" @retry="load">
    <div class="grid kinds">
      <section v-for="k in kinds" :key="k.kind" class="card pad">
        <h2>{{ $t(`archive.kinds.${k.kind}.name`) }}</h2>
        <ul>
          <li v-for="c in k.cycles" :key="c.cycle">
            <router-link :to="c.path">{{ c.years }}</router-link>
            <span class="muted small">({{ c.count.toLocaleString('hu-HU') }})</span>
          </li>
        </ul>
      </section>
    </div>
  </StateBlock>
</template>

<style scoped>
.kinds { grid-template-columns: repeat(auto-fill, minmax(15rem, 1fr)); margin-top: 1rem; }
.kinds h2 { font-size: 1.1rem; margin-bottom: .5rem; }
.kinds ul { list-style: none; margin: 0; padding: 0; }
.kinds li { display: flex; justify-content: space-between; align-items: baseline; padding: .2rem 0; }
</style>
