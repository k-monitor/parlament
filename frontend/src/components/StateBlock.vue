<script setup>
// Reusable loading / error / empty state with an accessible live region.
// `errorText` overrides the generic failure message when the caller knows what
// actually went wrong; `retryable` (default true) hides the retry button for
// failures repeating the request cannot fix.
//
// A failure on the page the reader landed on puts the server's own rendering of
// it back under the message (lib/landing.js) — the text was there a moment ago.
import { onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { claimLanding, releaseLanding } from '../lib/landing.js'

const props = defineProps({
  loading: Boolean,
  error: Boolean,
  empty: Boolean,
  emptyText: String,
  errorText: String,
  retryable: { type: Boolean, default: true },
})
const emit = defineEmits(['retry'])

const route = useRoute()
const me = {}
const landing = ref('')
watch(() => props.error && !props.loading, (failed) => {
  if (!failed) releaseLanding(me)
  landing.value = failed ? claimLanding(me, route.path) : ''
}, { immediate: true })
onBeforeUnmount(() => releaseLanding(me))
</script>

<template>
  <div v-if="loading" class="state" role="status" aria-live="polite">
    <div class="spinner" aria-hidden="true"></div>
    {{ $t('app.loading') }}
  </div>
  <template v-else-if="error">
    <div class="state" role="alert">
      <p>{{ errorText || $t('app.error') }}</p>
      <button v-if="retryable" class="btn secondary" @click="emit('retry')">{{ $t('app.retry') }}</button>
    </div>
    <div v-if="landing" v-html="landing"></div>
  </template>
  <div v-else-if="empty" class="state">{{ emptyText }}</div>
  <slot v-else />
</template>
