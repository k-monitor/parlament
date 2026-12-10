<script setup>
// The bills a computed law diff was applied on top of (the law's `includes`):
// passed by Parliament but not in njt.hu's text yet — awaiting the President's
// signature, or promulgated days ago — so the bill reads against the law as it
// will stand (TRUST-1: the reader is told the base is more than njt's text).
defineProps({ includes: { type: Array, default: () => [] } })
</script>

<template>
  <span v-if="includes.length" class="lawincludes">
    {{ $t('lawChanges.includes') }}
    <template v-for="(b, i) in includes" :key="b.billId">
      <template v-if="i">, </template>
      <router-link :to="{ name: 'bill', params: { id: b.billId } }">{{ b.number }}</router-link>
      <template v-if="b.act"> ({{ b.act }})</template>
    </template>.
  </span>
</template>
