<script setup>
// One list of the archive (SEO-11): everything of one kind in one electoral cycle,
// or, where that is too long to read, its months and then one month of it.
//
// The cycle is in the address, not in the global scope. A page that listed a
// different cycle for every reader could not be linked to, let alone indexed.
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api.js'
import { setCycles, store } from '../store.js'
import { formatMonth } from '../format.js'
import { usePageTitle } from '../lib/pageTitle.js'
import StateBlock from '../components/StateBlock.vue'

const props = defineProps({ kind: String, cycle: String, month: String })
const { t, locale } = useI18n()

const data = ref(null)
const loading = ref(true)
const error = ref(false)
const missing = ref(false)

let loadSeq = 0
async function load() {
  const seq = ++loadSeq
  loading.value = true; error.value = false; missing.value = false
  try {
    const res = await api.archivePage(props.kind, props.cycle, props.month)
    if (seq === loadSeq) data.value = res
  } catch (e) {
    if (seq !== loadSeq) return
    error.value = true
    missing.value = e.status === 404
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}
watch(() => [props.kind, props.cycle, props.month], load, { immediate: true })

const text = (part, kind = data.value.kind) => t(`archive.kinds.${kind}.${part}`)

// og.py's own heading (archive.py `heading`): the same words in the same order.
const heading = computed(() => {
  if (!data.value) return ''
  const month = data.value.month ? ` – ${formatMonth(data.value.month, locale.value)}` : ''
  return `${text('title')}${month} (${data.value.years})`
})
usePageTitle(() => (missing.value ? t('pageTitle.routes.notfound') : heading.value))

// One formatter for the whole list: building one per row takes longer than
// drawing two thousand of them.
const day = computed(() => {
  const f = new Intl.DateTimeFormat(locale.value === 'en' ? 'en-US' : 'hu-HU', {
    year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC',
  })
  return (iso) => (iso ? f.format(new Date(`${iso}T00:00:00Z`)) : '')
})

const CATEGORIES = ['members', 'advocates', 'speakers']
function groupTitle(key) {
  if (key === null) return t('archive.undated')
  return CATEGORIES.includes(key) ? t(`archive.groups.${key}`) : key
}

const monthPath = (m) => `/archive/${data.value.kind}/${data.value.cycle}/${m}`

// A profile shows its figures for the cycle in scope. Opened from another cycle's
// list it would be a page of zeros, so the reader's choice of list is taken as the
// choice of cycle it is. Not put in the link: `?cycle=` addresses are twins of the
// page a search engine should see.
function onOpen() {
  if (data.value.kind !== 'representatives') return
  if (store.cycles.length && !store.cycles.includes(data.value.cycle)) {
    setCycles([data.value.cycle])
  }
}
</script>

<template>
  <nav class="small" :aria-label="$t('archive.title')">
    <router-link :to="{ name: 'archive' }">{{ $t('archive.title') }}</router-link>
    <template v-if="data && data.month && !error">
      <span aria-hidden="true"> › </span>
      <router-link :to="`/archive/${data.kind}/${data.cycle}`">{{ text('name') }} ({{ data.years }})</router-link>
    </template>
  </nav>

  <StateBlock
    :loading="loading" :error="error" :retryable="!missing"
    :error-text="missing ? $t('archive.notFound') : undefined" @retry="load"
  >
    <h1>{{ heading }}</h1>
    <p class="muted">
      {{ text('lead') }} {{ $t('archive.total', { n: data.total.toLocaleString('hu-HU') }) }}
    </p>

    <section v-for="g in data.groups" :key="String(g.key)">
      <h2 v-if="!data.month">{{ groupTitle(g.key) }}</h2>
      <ul v-if="g.months" class="rows cols">
        <li v-for="m in g.months" :key="m.month">
          <router-link :to="m.path">{{ formatMonth(m.month, locale) }}</router-link>
          <span class="muted small"> ({{ m.count.toLocaleString('hu-HU') }})</span>
        </li>
      </ul>
      <ul v-if="g.rows" class="rows" :class="{ cols: !g.rows[0].date || !g.rows[0].label }">
        <li v-for="r in g.rows" :key="r.path">
          <router-link :to="r.path" @click="onOpen">{{ r.label || day(r.date) }}</router-link>
          <span v-if="(r.label && r.date) || r.note" class="muted small">
            – {{ [r.label && day(r.date), r.note].filter(Boolean).join(', ') }}</span>
        </li>
      </ul>
    </section>

    <p v-if="data.previous || data.next" class="links">
      <router-link v-if="data.previous" :to="monthPath(data.previous)">‹ {{ formatMonth(data.previous, locale) }}</router-link>
      <router-link v-if="data.next" :to="monthPath(data.next)">{{ formatMonth(data.next, locale) }} ›</router-link>
    </p>

    <h2>{{ $t('archive.byCycle', { name: text('name') }) }}</h2>
    <p class="links">
      <router-link
        v-for="c in data.cycles" :key="c.cycle" :to="c.path"
        :aria-current="c.cycle === data.cycle ? 'true' : undefined"
      >{{ c.years }}</router-link>
    </p>
    <h2>{{ $t('archive.otherLists', { years: data.years }) }}</h2>
    <p class="links">
      <template v-for="k in data.kinds" :key="k.kind">
        <router-link v-if="k.kind !== data.kind" :to="k.path">{{ text('name', k.kind) }}</router-link>
      </template>
    </p>
  </StateBlock>
</template>

<style scoped>
h2 { font-size: 1.1rem; margin: 1.5rem 0 .5rem; }
.rows { margin: 0; padding-left: 1.2rem; }
.rows li { padding: .15rem 0; overflow-wrap: anywhere; }
/* A link beside plain text has to be told from it by more than its colour. */
.rows a { text-decoration: underline; text-decoration-color: rgba(176, 38, 24, .35); text-underline-offset: .15em; }
.rows a:hover { text-decoration-color: currentColor; }
/* Short entries (a name, a date, a month) run in columns; titles need the width. */
.rows.cols { columns: 16rem; column-gap: 2rem; }
.rows.cols li { break-inside: avoid; }
.links { display: flex; flex-wrap: wrap; gap: .3rem 1rem; margin: .5rem 0; }
.links [aria-current] { font-weight: 700; color: var(--ink); }
</style>
