<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { store, loadMeta } from './store.js'
import { setLocale } from './i18n.js'
import { formatLongDate } from './format.js'
import { useI18n } from 'vue-i18n'
import CycleSelect from './components/CycleSelect.vue'
import { ANALYSES, ANALYSIS_BY_ROUTE, ANALYSIS_ROUTES, analysisAvailable, analysisEnabled }
  from './modules/analyses/registry.js'

const { locale } = useI18n()
const route = useRoute()
onMounted(() => { loadMeta().catch(() => {}) })

// Embeddable figures (see EmbedView) render inside a third-party <iframe> with no
// site chrome: the whole header / sub-nav / footer are suppressed so
// only the chart shows. Detected from the matched route's meta.embed flag.
const isEmbed = computed(() => route.meta.embed === true)

// Nav is built from the live module manifest (EXT-4): a disabled module's link
// never appears. The brand links home; "about" is a small info icon.
const showProceedings = computed(() => store.moduleEnabled('proceedings'))
const showReps = computed(() => store.moduleEnabled('representatives'))
const showBills = computed(() => store.moduleEnabled('bills'))
const showVotes = computed(() => store.moduleEnabled('votes'))
// Elemzések (§4E) is a section, not a module: it is on the bar as long as at
// least one of the analyses it gathers has its module mounted. Deliberately not
// narrowed to what is *openable right now* — a within-cycle analysis is
// unavailable under the "all cycles" scope, and a whole top-bar entry coming and
// going as the reader changes the cycle would be far more startling than the one
// card on the section's own page saying why it can't be opened.
const showAnalyses = computed(() => ANALYSES.some(analysisEnabled))

// Two-level navigation: the top bar holds one entry per section; a section that
// has sibling pages (Képviselők+Frakciók, Törvényjavaslatok+Kérdések+Minden iromány)
// reveals a contextual sub-tab bar when the user is anywhere inside it. `detail`
// routes (a profile / a single bill or document) keep their parent tab active.
const NAV_SECTIONS = {
  // Ülésnapok: the House's two chambers of work, as two lists of the same kind
  // of thing — the plenary sitting days and the committee sittings (BIZ-24).
  // They are one page (SessionsView) told apart by `?tab=`, so the second tab
  // carries that query and the first is the page's plain address (see
  // `onTabRoute`). One committee sitting's page is a detail of the second: that
  // list is where its back-link returns.
  sessions: {
    match: ['sessions', 'session', 'committee-minutes'],
    tabs: [
      { name: 'sessions', key: 'sessionsPlenary', detail: ['session'] },
      { name: 'sessions', key: 'sessionsCommittees', query: { tab: 'committees' },
        detail: ['committee-minutes'] },
    ],
  },
  reps: {
    match: ['representatives', 'lookup', 'advocates', 'speakers', 'allSpeakers',
            'officials', 'portfolios', 'portfolio', 'committees', 'committee',
            'factions', 'profile', 'compare'],
    // `profile` is a detail page of every person tab — which one is decided at
    // runtime by the kind of person the profile is (see `tabActive`).
    tabs: [
      // Felszólalók (REP-1/REP-9/REP-12): one page for everyone who takes the
      // floor. `advocates` / `speakers` / `allSpeakers` are its category chips,
      // not tabs of their own — they keep their URLs, so the tab has to claim
      // them the way it claims a detail page. `lookup` ("Ki a képviselőm?",
      // REP-10) is claimed the same way: it is that page's second search mode —
      // the same question keyed by place rather than by name — reached from the
      // switch in its search card rather than from a tab of its own, which put
      // the two ways of finding an MP in two different places.
      // `group` splits the bar with rules (see `visibleTabs`): the first two tabs
      // list *people*, the next two the *bodies* they act in — equal-looking tabs
      // in a row hid that.
      // `compare` (REP-15) is claimed the same way as `lookup` and the chips: it is
      // reached from a profile or the list's compare tray, not from a tab of its
      // own — a tool for the page you are on rather than a fifth place to browse.
      { name: 'representatives', key: 'representatives', group: 'people',
        detail: ['advocates', 'speakers', 'allSpeakers', 'lookup', 'profile',
                 'compare'] },
      { name: 'officials', key: 'officials', group: 'people', detail: ['profile'] },
      // Tárcák (§6C): the institution behind those offices. Its own module, so
      // the tab goes when the module is switched off (EXT-6) while the rest of
      // the section stays.
      { name: 'portfolios', key: 'portfolios', group: 'bodies', detail: ['portfolio'] },
      // Bizottságok (§6F): the other body the same people sit in. Its own
      // module too, so the tab goes when it is switched off (EXT-6).
      { name: 'committees', key: 'committees', group: 'bodies', detail: ['committee'] },
      { name: 'factions', key: 'factions', group: 'bodies' },
    ],
  },
  bills: {
    match: ['bills', 'questionList', 'documents', 'bill', 'document'],
    tabs: [
      { name: 'bills', key: 'bills', detail: ['bill'] },
      // Kérdések (BILL-13). It shares its `nav.questions` label — and its
      // subject — with the Kérdések *Sankey* under Elemzések: one is the list of
      // questions, the other the analysis of where they travelled, and each page
      // links to the other rather than pretending to be the only one. The label
      // is shared deliberately; only the route names differ.
      //
      // It claims no `detail` route: an opened question is a `/documents/:id`,
      // the canonical detail address of every non-törvényjavaslat (og.py), so it
      // stays the all-irományok tab's detail page whichever list it was opened
      // from. Which tab a detail page belongs to is then a pure function of its
      // URL — the reader can predict it — at the cost of the bar shifting one tab
      // when a question is opened from here.
      { name: 'questionList', key: 'questions' },
      { name: 'documents', key: 'documents', detail: ['document'] },
    ],
  },
  votes: {
    // One tab, so no sub-bar of its own (see the `v-if` below) — the roll-call
    // list is the whole section now that Frakcióelemzés reads under Elemzések.
    match: ['votes', 'vote'],
    tabs: [
      { name: 'votes', key: 'votes', detail: ['vote'] },
    ],
  },
  // Elemzések (§4E): the derived views onto the corpus, gathered out of the
  // sections whose data they read. Built from the registry — the section's one
  // description — so a new analysis needs no navigation code. Its first tab is
  // the index the top-bar entry points at, the way every other section's first
  // tab is that section's own landing page.
  analyses: {
    match: ANALYSIS_ROUTES,
    tabs: [
      { name: 'analyses', key: 'analysesIndex' },
      ...ANALYSES.map((a) => ({ name: a.route, key: a.route, detail: a.detail })),
    ],
  },
}
const currentSection = computed(() =>
  Object.values(NAV_SECTIONS).find((s) => s.match.includes(route.name)) || null)
function sectionActive(id) { return NAV_SECTIONS[id].match.includes(route.name) }

// A tab is dropped when the page behind it isn't there to be opened. In the
// Elemzések bar that is the registry's own answer (module mounted, and — for a
// within-cycle analysis like Frakcióelemzés — exactly one cycle in scope, not
// "all cycles" or several, which router.js bounces the route to match). Either way a
// section can be left with a single tab, in which case the sub-tab bar is
// redundant with the top nav and hidden entirely (see the `v-if` below). (The
// constituency lookup switches off the same way — its external source can be
// unconfigured — but it is a mode of the Felszólalók page now, so its own search
// card hides the switch, not this bar.)
const sectionTabs = computed(() =>
  (currentSection.value ? currentSection.value.tabs : []).filter((t) => {
    if (currentSection.value === NAV_SECTIONS.analyses) {
      // The index is always there; the analyses answer for themselves.
      return t.name === 'analyses' || analysisAvailable(ANALYSIS_BY_ROUTE[t.name])
    }
    // Both sitting lists are the proceedings module's page; the committee one is
    // the committees module's data too, and goes with it (EXT-6) — leaving one
    // tab, so no bar, exactly as the page was before it had a second list.
    if (currentSection.value === NAV_SECTIONS.sessions) {
      return store.moduleEnabled('proceedings')
        && (t.key !== 'sessionsCommittees' || store.moduleEnabled('committees'))
    }
    if (t.name === 'portfolios') return store.moduleEnabled('portfolios')
    if (t.name === 'committees') return store.moduleEnabled('committees')
    // The rest of this bar belongs to the representatives module, and one of its
    // tabs (Tárcák) is a module that can outlive it — so a deployment with
    // representatives switched off must not be left with tabs that 404 (EXT-6).
    if (currentSection.value === NAV_SECTIONS.reps) {
      return store.moduleEnabled('representatives')
    }
    return true
  }))
// The rule between two `group`s is carried by the first tab of the later group,
// and only once both sides survived the filter above — a group left empty (the
// Tárcák module off) must not leave a rule hanging at the edge of the bar.
const visibleTabs = computed(() => sectionTabs.value.map((t, i, all) => ({
  ...t, sep: i > 0 && t.group !== all[i - 1].group,
})))
// The person lists that are chips of the Felszólalók page rather than tabs of
// their own: a profile opened from one of them highlights that page's tab.
const CHIP_OF_REPS = { advocates: 'representatives', speakers: 'representatives' }

// Two tabs can share one route and be told apart by its query (Ülésnapok's
// `?tab=`). A tab that carries a query is active when the address spells it
// out; the plain one is the route's own address and takes whatever no sibling
// claims — a stale `?tab=` included, which the page shows as its default list.
function claimsQuery(tab) {
  return Object.entries(tab.query || {}).every(([k, v]) => route.query[k] === v)
}
function onTabRoute(tab) {
  if (tab.query) return claimsQuery(tab)
  return !sectionTabs.value.some((t) => t.name === tab.name && t.query && claimsQuery(t))
}

function tabActive(tab) {
  // A person profile is a detail page of two different tabs: an MP's, a
  // nationality advocate's (REP-9) and a non-MP minister's (REP-12) all belong
  // under Felszólalók, while an office holder who never spoke here belongs under
  // Tisztségviselők (REP-11). They share one route, so the open profile itself
  // reports which list it came from (store.profileTab); until it has loaded,
  // treat it as an MP.
  if (route.name === 'profile') {
    const from = store.profileTab || 'representatives'
    return tab.name === (CHIP_OF_REPS[from] || from)
  }
  if (route.name === tab.name) return onTabRoute(tab)
  return (tab.detail || []).includes(route.name)
}

// Elemzések (§4E) is a part of the site rather than another browse section, and
// it says so: inside it the plain sub-tab bar is replaced by a masthead carrying
// the section's name, what it is, and its tabs — and the page ground behind it
// shifts a shade warmer (a body class, the same way the viewer marks its pane).
// The landing page then leaves its title to the masthead instead of repeating it,
// which is also why the masthead's name is that page's `h1` and a plain line
// everywhere else: each page keeps exactly one first-level heading.
const inAnalyses = computed(() => currentSection.value === NAV_SECTIONS.analyses)
const atAnalysesIndex = computed(() => route.name === 'analyses')
watch(inAnalyses, (on) => {
  document.body.classList.toggle('section-analyses', on)
}, { immediate: true })

function toggleLang() { setLocale(locale.value === 'hu' ? 'en' : 'hu') }

// Feedback is collected through a hosted Partimap survey rather than e-mail, so
// responses arrive structured and don't depend on the visitor having a mail client.
const FEEDBACK_URL = 'https://www.partimap.eu/hu/p/Parlamonitor-visszajelzes/'

// "Utolsó adatfrissítés" — the loader stamps build_meta.data_updated_at on every
// (re)build/incremental update; older DBs lack it, so the footer line is hidden
// until a fresh load populates it. Re-formats when the language toggles.
const dataUpdatedAt = computed(() => {
  const iso = store.meta && store.meta.build && store.meta.build.data_updated_at
  return iso ? formatLongDate(iso, locale.value) : ''
})

// Mobile: the main nav collapses behind a hamburger toggle. Any navigation
// closes the panel so it never lingers over the new page.
const menuOpen = ref(false)
watch(() => route.fullPath, () => { menuOpen.value = false })

// The top row has to hold the brand, the section links and the controls side by
// side, and how wide they come out is not ours to fix: the reader's system font
// (whatever "Segoe UI" resolves to), the language and the cycle chooser's label
// ("Összes" or "2010–2014") all move it, so no fixed allowance of slack holds
// everywhere — and a link wrapping onto a second row under the others reads as
// broken. So the bar measures itself: when the links would wrap, it first drops
// the wordmark (the logo stays, and still goes home), and when that is not
// enough either, folds them behind the hamburger as on a phone. The trial states
// are set on the element and read back in the same frame, so none is painted.
const PHONE = '(max-width: 760px)'
const barRef = ref(null)
const navRef = ref(null)
function navWraps(nav) {
  const links = nav.children
  if (links.length < 2) return false
  const first = links[0]
  return links[links.length - 1].offsetTop >= first.offsetTop + first.offsetHeight / 2
}
function fitHeader() {
  const bar = barRef.value
  const nav = navRef.value
  if (!bar || !nav) return
  let fit = 'collapsed'
  if (!window.matchMedia(PHONE).matches) {
    for (const f of ['full', 'compact']) {
      bar.dataset.fit = f
      if (!navWraps(nav)) { fit = f; break }
    }
  }
  bar.dataset.fit = fit
  if (fit !== 'collapsed') menuOpen.value = false
}
// The window moves the bar's width, the controls' own width moves with the cycle
// label, and the links come with the manifest and change with the language. The
// controls are observed rather than the bar, whose height the fit itself changes
// — an observer re-fired by its own callback is a ResizeObserver loop error.
let fitObserver = null
watch(barRef, (bar) => {
  fitObserver?.disconnect()
  fitObserver = null
  if (!bar) return
  fitHeader()
  if (typeof ResizeObserver !== 'undefined') {
    fitObserver = new ResizeObserver(fitHeader)
    fitObserver.observe(bar.querySelector('.header-controls'))
  }
}, { flush: 'post' })
watch([locale, () => store.meta], fitHeader, { flush: 'post' })
onMounted(() => window.addEventListener('resize', fitHeader))
onBeforeUnmount(() => {
  window.removeEventListener('resize', fitHeader)
  fitObserver?.disconnect()
})
</script>

<template>
  <a v-if="!isEmbed" class="skip-link" href="#main">{{ $t('app.skipToContent') }}</a>
  <!-- The main nav (with the cycle chooser in it) sticks to the top, so
       scrolling never leaves the page without its active-cycle context. -->
  <div v-if="!isEmbed" class="site-top">
  <header class="site-header">
    <div ref="barRef" class="container header-bar">
      <router-link :to="{ name: 'home' }" class="brand" aria-label="Parlamonitor">
        <img class="brand-mark" src="/parlamonitor.png" alt="" aria-hidden="true" />
        <span class="brand-text">Parlamonitor</span>
      </router-link>
      <button
        class="navtoggle" :class="{ open: menuOpen }" @click="menuOpen = !menuOpen"
        :aria-label="$t('nav.menu')" :aria-expanded="menuOpen ? 'true' : 'false'"
      >
        <span class="navtoggle-bars" aria-hidden="true"><span></span><span></span><span></span></span>
      </button>
      <nav ref="navRef" class="mainnav" :class="{ open: menuOpen }" :aria-label="$t('nav.menu')">
        <router-link v-if="showProceedings" :to="{ name: 'search' }">{{ $t('nav.search') }}</router-link>
        <router-link v-if="showProceedings" :to="{ name: 'sessions' }"
                     :class="{ 'router-link-active': sectionActive('sessions') }">{{ $t('nav.sessions') }}</router-link>
        <router-link v-if="showReps" :to="{ name: 'representatives' }"
                     :class="{ 'router-link-active': sectionActive('reps') }">{{ $t('nav.representatives') }}</router-link>
        <router-link v-if="showBills" :to="{ name: 'bills' }"
                     :class="{ 'router-link-active': sectionActive('bills') }">{{ $t('nav.bills') }}</router-link>
        <router-link v-if="showVotes" :to="{ name: 'votes' }"
                     :class="{ 'router-link-active': sectionActive('votes') }">{{ $t('nav.votes') }}</router-link>
        <!-- Elemzések is not a sixth browse section, so it does not sit in the row
             as if it were one: the entry is a chip — set off by its own air and
             outline against the bar, and filled with the section band's own sand
             while the reader is inside it, so the top bar and the masthead below
             read as one piece. The separation is carried by the chip itself
             rather than by a rule between items: this row wraps on a narrow
             screen (and under a wide font stack), and a separate rule element
             gets left behind at the end of a line when it does. -->
        <router-link v-if="showAnalyses" :to="{ name: 'analyses' }" class="nav-analyses"
                     :class="{ 'router-link-active': sectionActive('analyses') }">{{ $t('nav.analyses') }}</router-link>
      </nav>
      <div class="header-controls">
        <a class="infolink" :href="FEEDBACK_URL" target="_blank" rel="noopener"
           :title="$t('footer.feedback')" :aria-label="$t('footer.feedback')">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
               stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
            <path d="M21 11.5a8.4 8.4 0 0 1-8.5 8.5 8.9 8.9 0 0 1-3.9-.9L3 21l1.4-4.6A8.4 8.4 0 0 1 3.5 11.5 8.4 8.4 0 0 1 12 3a8.4 8.4 0 0 1 9 8.5z" />
          </svg>
        </a>
        <router-link :to="{ name: 'about' }" class="infolink" :title="$t('nav.about')" :aria-label="$t('nav.about')">
          <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" focusable="false">
            <circle cx="12" cy="12" r="9.5" fill="none" stroke="currentColor" stroke-width="1.8" />
            <circle cx="12" cy="7.6" r="1.25" fill="currentColor" />
            <rect x="11" y="10.5" width="2" height="6.5" rx="1" fill="currentColor" />
          </svg>
        </router-link>
        <button class="lang" @click="toggleLang" :aria-label="'Language: ' + locale">
          {{ locale === 'hu' ? 'EN' : 'HU' }}
        </button>
        <CycleSelect />
      </div>
    </div>
  </header>

  </div>

  <div v-if="!isEmbed && inAnalyses" class="sectionhead" :class="{ compact: !atAnalysesIndex }">
    <div class="container">
      <component :is="atAnalysesIndex ? 'h1' : 'p'" class="sectionhead-title">
        {{ $t('nav.analyses') }}
      </component>
      <p v-if="atAnalysesIndex" class="sectionhead-lead">{{ $t('analyses.lead') }}</p>
      <nav class="subnav" :aria-label="$t('nav.submenu')">
        <router-link
          v-for="t in visibleTabs" :key="t.key"
          :to="{ name: t.name, query: t.query }" class="subtab" :class="{ active: tabActive(t) }"
        >{{ $t('nav.' + t.key) }}</router-link>
      </nav>
    </div>
  </div>

  <nav
    v-else-if="!isEmbed && visibleTabs.length > 1" class="subheader"
    :aria-label="$t('nav.submenu')"
  >
    <div class="container subnav">
      <template v-for="t in visibleTabs" :key="t.key">
        <span v-if="t.sep" class="subnav-sep" aria-hidden="true"></span>
        <router-link
          :to="{ name: t.name, query: t.query }" class="subtab" :class="{ active: tabActive(t) }"
        >{{ $t('nav.' + t.key) }}</router-link>
      </template>
    </div>
  </nav>

  <main id="main" :class="isEmbed ? 'embed-main' : 'container page'">
    <router-view v-slot="{ Component }">
      <component :is="Component" />
    </router-view>
  </main>

  <footer v-if="!isEmbed" class="site-footer">
    <div class="container footer-main">
      <div class="footer-brand">
        <a
          class="footer-logo" href="https://k-monitor.hu"
          target="_blank" rel="noopener noreferrer" :aria-label="$t('footer.kmonitorHome')"
        >
          <img src="/kmonitor-logo.jpg" alt="K-Monitor" />
        </a>
        <div class="footer-social">
          <a
            class="social-link" href="https://www.instagram.com/kmonitorhu/"
            target="_blank" rel="noopener noreferrer" :aria-label="$t('footer.instagram')"
          >
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor"
                 stroke-width="1.8" aria-hidden="true" focusable="false">
              <rect x="3" y="3" width="18" height="18" rx="5" />
              <circle cx="12" cy="12" r="4" />
              <circle cx="17.4" cy="6.6" r="1.1" fill="currentColor" stroke="none" />
            </svg>
          </a>
          <a
            class="social-link" href="https://www.facebook.com/Kmonitor/"
            target="_blank" rel="noopener noreferrer" :aria-label="$t('footer.facebook')"
          >
            <svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor"
                 aria-hidden="true" focusable="false">
              <path d="M14 8.5V6.9c0-.7.2-1.1 1.2-1.1h1.5V3.1C16.3 3 15.4 3 14.5 3 12 3 10.4 4.5 10.4 7v1.5H8v2.9h2.4V21H14v-9.6h2.4l.4-2.9H14z" />
            </svg>
          </a>
          <a
            class="social-link" href="https://bsky.app/profile/parlamonitor.bsky.social"
            target="_blank" rel="noopener noreferrer" :aria-label="$t('footer.bluesky')"
          >
            <svg viewBox="0 0 600 530" width="20" height="20" fill="currentColor"
                 aria-hidden="true" focusable="false">
              <path d="M135.7 44C202.6 94.3 274.5 195.9 301 250.6c26.5-54.7 98.4-156.3 165.3-206.6C514.6 7.8 593-30.5 593 58.9c0 17.9-10.2 149.9-16.2 171.3-20.9 74.5-96.9 93.5-164.5 82 118.1 20.1 148.2 86.7 83.3 153.3-123.2 126.5-177-31.7-190.8-72.2-2.6-7.4-3.8-10.9-3.8-7.9 0-3-1.2.5-3.8 7.9-13.8 40.5-67.6 198.7-190.8 72.2-64.9-66.6-34.8-133.2 83.3-153.3-67.6 11.5-143.6-7.5-164.5-82C10.2 208.8 0 76.8 0 58.9 0-30.5 78.4 7.8 135.7 44z" />
            </svg>
          </a>
        </div>
      </div>

      <nav class="footer-col" :aria-label="$t('footer.aboutHeading')">
        <h2 class="footer-h">{{ $t('footer.aboutHeading') }}</h2>
        <router-link :to="{ name: 'about' }">{{ $t('footer.about') }}</router-link>
        <router-link :to="{ name: 'archive' }">{{ $t('archive.title') }}</router-link>
        <a href="/api/docs" target="_blank" rel="noopener">API</a>
      </nav>

      <div class="footer-col">
        <h2 class="footer-h">{{ $t('footer.contact') }}</h2>
        <a href="mailto:info@k-monitor.hu">info@k-monitor.hu</a>
        <a href="tel:+3617895005">+36 1 789 5005</a>
      </div>
    </div>

    <div class="container footer-bar">
      <p class="small soft" style="margin:0;">
        {{ $t('app.sourceNote') }}
        <template v-if="store.meta">
          ·
          <a :href="store.meta.source_attribution.license_url" target="_blank" rel="noopener">{{ $t('app.dataTerms') }}</a>
        </template>
        <template v-if="dataUpdatedAt">
          · {{ $t('footer.lastUpdate') }}: {{ dataUpdatedAt }}
        </template>
      </p>
      <a
        class="donate-link"
        href="https://tamogatas.k-monitor.hu/?utm_source=parlamonitor"
        target="_blank" rel="noopener noreferrer"
      >
        <span aria-hidden="true">❤️</span> {{ $t('donate.footer') }}
      </a>
    </div>
  </footer>
</template>

<style scoped>
/* Sticky wrapper for the main nav, pinned to the top on scroll. The shadow sits
   at its bottom edge, separating the nav from the scrolling content beneath. */
.site-top { position: sticky; top: 0; z-index: 20; box-shadow: var(--shadow); }
.site-header {
  background: var(--accent); color: var(--accent-ink);
}
.site-header .container { padding-top: .6rem; padding-bottom: .6rem; }
/* Three zones: brand (left), nav (flexes), controls (pinned right). The bar
   itself never wraps, so the cycle/lang controls stay in the top-right corner;
   the nav could, but `fitHeader` never lets it show wrapped. */
.header-bar { display: flex; align-items: center; gap: .75rem; flex-wrap: nowrap; position: relative; }
.brand { display: inline-flex; align-items: center; gap: .5rem; color: #fff; font-weight: 800; font-size: 1.15rem; flex-shrink: 0; }
.brand:hover { text-decoration: none; }
.brand-mark { width: 2rem; height: 2rem; object-fit: contain; display: block; border-radius: .4rem; background: #fff; padding: .2rem; box-sizing: border-box; }
.mainnav { display: flex; align-items: center; gap: .2rem; flex-wrap: wrap; flex: 1 1 auto; }
.header-controls { display: flex; align-items: center; gap: .4rem; flex-shrink: 0; margin-left: auto; }
/* Six sections have to sit on one line inside the 1100 px container next to the
   brand and the controls — at the old .7rem/.95rem the sixth (Elemzések, §4E)
   wrapped onto a second row and made the sticky header a third taller on every
   page. The row has to hold under whatever the reader's system resolves
   "Segoe UI" to, and the widest of those (Adwaita Sans) needs ~40 px more than
   the narrowest — sizes alone cannot promise that, so where they fall short
   `fitHeader` folds the row instead; the folded panel overrides both, so its
   tap targets are unaffected. */
.mainnav a {
  color: #f6dcd7; padding: .4rem .5rem; border-radius: 8px; font-weight: 600; font-size: .92rem;
}
.mainnav a:hover { background: rgba(255,255,255,.14); text-decoration: none; }
.mainnav a.router-link-active { background: rgba(255,255,255,.2); color: #fff; }
.mainnav a.nav-analyses {
  border: 1px solid rgba(255,255,255,.45); color: #fff;
  margin-left: .45rem;
  padding-top: calc(.4rem - 1px); padding-bottom: calc(.4rem - 1px);
}
.mainnav a.nav-analyses:hover { background: rgba(255,255,255,.2); }
/* Inside the section: the chip takes the masthead band's tone, so the entry and
   the band beneath it are visibly the same place. */
.mainnav a.nav-analyses.router-link-active {
  background: var(--section-band); border-color: var(--section-band); color: var(--ink);
}
.mainnav a.nav-analyses.router-link-active:hover { background: #f2ede1; }

/* Elemzések (§4E) — the section masthead that stands in for the plain bar below.
   The band is a shade deeper than the page ground it sits on, so the derived
   pages read as their own part of the site rather than as another browse
   section; the reader is told what the section is before being handed its tabs.
   The tabs inside it are the same `.subtab`s, on a darker ground. */
.sectionhead {
  background: var(--section-band);
  border-bottom: 1px solid var(--section-line);
}
.sectionhead .container { padding-top: 1.15rem; }
.sectionhead-title {
  margin: 0; font-size: 1.55rem; font-weight: 800; color: var(--ink);
  letter-spacing: -.01em;
}
.sectionhead-lead { margin: .15rem 0 0; color: var(--ink-soft); max-width: 62ch; }
.sectionhead .subnav { margin-top: .9rem; padding-bottom: 0; }
.sectionhead .subtab:hover { background: rgba(255,255,255,.75); }
/* On an analysis's own page the band shrinks to a label + the tabs: the page
   below has its own title and its own framing, and a second big heading above it
   would compete with the one the reader came for. What stays is the answer to
   "where am I". */
.sectionhead.compact .container { padding-top: .7rem; }
.sectionhead.compact .sectionhead-title {
  font-size: .78rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase;
  color: var(--ink-faint);
}
.sectionhead.compact .subnav { margin-top: .35rem; }

/* Contextual second-level bar (Képviselők ↔ Frakciók, Törvényjavaslatok ↔
   Kérdések). Shown only while inside the section — no hover/dropdown. */
.subheader { background: var(--surface); border-bottom: 1px solid var(--line); }
.subnav { display: flex; gap: .2rem; padding-top: .25rem; padding-bottom: 0; flex-wrap: wrap; }
.subtab {
  padding: .55rem .9rem; font-weight: 600; font-size: .92rem; color: var(--ink-soft);
  border-bottom: 2px solid transparent; border-radius: 6px 6px 0 0;
}
.subtab:hover { color: var(--accent); background: var(--accent-soft); text-decoration: none; }
.subtab.active { color: var(--accent); border-bottom-color: var(--accent); }
/* Groups the tabs without adding a second row: the rule sits inside the bar's own
   line, short enough to stay under the underline of an active tab beside it. */
.subnav-sep {
  align-self: center; flex: 0 0 auto; width: 1px; height: 1.15rem;
  margin: 0 .45rem; background: var(--line);
}

/* The header controls share one height + box model so they line up (the cycle
   chooser next to them matches it from its own scoped styles). */
.infolink, .lang {
  box-sizing: border-box; height: 34px; border: 1px solid rgba(255,255,255,.35);
  background: rgba(255,255,255,.15); border-radius: 8px; color: #fff;
}
.infolink {
  display: inline-flex; align-items: center; justify-content: center; padding: 0 .6rem;
}
.infolink:hover { background: rgba(255,255,255,.28); text-decoration: none; }
.lang {
  display: inline-flex; align-items: center; padding: 0 .7rem; cursor: pointer;
  font-weight: 700; font-size: .8rem;
}
/* Embed layout: no site chrome, no page gutters — the EmbedView fills the whole
   iframe viewport (it supplies its own compact padding). */
.embed-main { display: block; }

.site-footer { border-top: 1px solid var(--line); padding: 2rem 0 1.5rem; margin-top: 2rem; background: var(--surface); }

/* Upper footer: K-Monitor brand + socials, an "about" link column and a contact
   column. Columns wrap onto their own rows on narrow screens. */
.footer-main {
  display: flex; flex-wrap: wrap; gap: 2rem 3rem; align-items: flex-start;
  padding-bottom: 1.25rem; margin-bottom: 1.25rem; border-bottom: 1px solid var(--line);
}
.footer-brand { display: flex; flex-direction: column; gap: .8rem; }
.footer-logo { display: inline-block; }
.footer-logo img { height: 52px; width: auto; display: block; }
.footer-social { display: flex; gap: .5rem; }
.social-link {
  display: inline-flex; align-items: center; justify-content: center;
  width: 36px; height: 36px; border-radius: 8px; color: var(--ink-soft);
  border: 1px solid var(--line); background: var(--surface);
}
.social-link:hover, .social-link:focus-visible { color: var(--accent); border-color: var(--accent); text-decoration: none; }
.footer-col { display: flex; flex-direction: column; gap: .35rem; }
.footer-h { font-size: .95rem; font-weight: 700; color: var(--ink); margin: 0 0 .35rem; }
.footer-col a { color: var(--ink-soft); font-size: .9rem; }
.footer-col a:hover, .footer-col a:focus-visible { color: var(--accent); }

.footer-bar { display: flex; align-items: center; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
.donate-link {
  display: inline-flex; align-items: center; gap: .4rem; flex-shrink: 0;
  padding: .4rem .9rem; border-radius: 999px; font-weight: 700; font-size: .9rem;
  color: var(--accent); background: var(--accent-soft); border: 1px solid #f0cfc9;
}
.donate-link:hover, .donate-link:focus-visible { background: #f4d8d3; text-decoration: none; }

/* Hamburger toggle: hidden while the nav links fit on the bar's one row — on a
   phone, always (see `fitHeader`). */
.navtoggle {
  display: none; box-sizing: border-box; height: 34px; width: 38px; flex-shrink: 0;
  align-items: center; justify-content: center; cursor: pointer;
  border: 1px solid rgba(255,255,255,.35); background: rgba(255,255,255,.15);
  border-radius: 8px; color: #fff; padding: 0;
}
.navtoggle:hover { background: rgba(255,255,255,.28); }
.navtoggle-bars, .navtoggle-bars span { display: block; }
.navtoggle-bars { width: 18px; height: 14px; position: relative; }
.navtoggle-bars span {
  position: absolute; left: 0; width: 100%; height: 2px; background: #fff; border-radius: 2px;
  transition: transform .2s ease, opacity .2s ease, top .2s ease;
}
.navtoggle-bars span:nth-child(1) { top: 0; }
.navtoggle-bars span:nth-child(2) { top: 6px; }
.navtoggle-bars span:nth-child(3) { top: 12px; }
.navtoggle.open .navtoggle-bars span:nth-child(1) { top: 6px; transform: rotate(45deg); }
.navtoggle.open .navtoggle-bars span:nth-child(2) { opacity: 0; }
.navtoggle.open .navtoggle-bars span:nth-child(3) { top: 6px; transform: rotate(-45deg); }
@media (prefers-reduced-motion: reduce) { .navtoggle-bars span { transition: none; } }

/* Short of room (`fitHeader` decides, from what the row measures): first the
   wordmark goes, then the links. Folded, the wordmark has room again — on a
   desktop, that is; a phone drops it for good below. */
.header-bar[data-fit="compact"] .brand-text { display: none; }
.header-bar[data-fit="collapsed"] .navtoggle { display: inline-flex; order: 3; }
.header-bar[data-fit="collapsed"] .header-controls { order: 2; }
/* The nav drops out of the bar into a full-width panel beneath the header,
   toggled by the hamburger. The bar itself stays a single tidy row. */
.header-bar[data-fit="collapsed"] .mainnav {
  display: none; position: absolute; top: 100%;
  left: calc(-1 * var(--gutter)); right: calc(-1 * var(--gutter));
  flex-direction: column; align-items: stretch; gap: .15rem;
  background: var(--accent); padding: .5rem var(--gutter) .75rem;
  box-shadow: 0 8px 16px rgba(0,0,0,.18); border-top: 1px solid rgba(255,255,255,.18);
}
.header-bar[data-fit="collapsed"] .mainnav.open { display: flex; }
.header-bar[data-fit="collapsed"] .mainnav a { padding: .65rem .75rem; font-size: 1rem; }
/* In the panel the entries are full-width rows, where a chip would look like a
   stray button — the same separation is a rule and a little air above it. */
.header-bar[data-fit="collapsed"] .mainnav a.nav-analyses {
  border: 0; border-top: 1px solid rgba(255,255,255,.25);
  margin: .4rem 0 0; padding: .9rem .75rem .65rem;
}
.header-bar[data-fit="collapsed"] .mainnav a.nav-analyses.router-link-active { border-top-color: transparent; }

@media (max-width: 760px) {
  .brand-text { display: none; }
  /* Tight on a phone: pull the spacing in, and let the control cluster be the
     part that gives when the row still doesn't fit — everything in it holds its
     size except the cycle chooser, which ellipsises (see CycleSelect). Without
     this the hamburger, as the only shrinkable item left, got squashed to a
     sliver at the screen edge. */
  .header-bar { gap: .5rem; }
  .header-controls { gap: .3rem; flex-shrink: 1; min-width: 0; }
  .infolink, .lang { flex-shrink: 0; }
}

/* Smallest phones (≈320 px): claw back a couple of dozen pixels from the icon
   buttons' padding so the cycle chooser can still spell out its scope instead of
   ellipsising to a single character. Tap targets keep their 34 px height. */
@media (max-width: 380px) {
  .infolink { padding: 0 .4rem; }
  .lang { padding: 0 .45rem; }
}
</style>
