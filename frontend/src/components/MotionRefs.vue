<script setup>
// The amendment point(s) a committee decided on, by number ("950/256/1"), each
// opening the amendment's own PDF — on the point's page where that is known.
defineProps({ refs: { type: Array, required: true } })
</script>

<template>
  <span>
    <template v-for="(r, i) in refs" :key="i">
      <template v-if="i">, </template>
      <a v-if="r.url" :href="r.url" target="_blank" rel="noopener">↗ {{ r.motion }}/{{ r.point }}</a>
      <template v-else>{{ r.motion }}/{{ r.point }}</template>
    </template>
  </span>
</template>

<style scoped>
a { white-space: nowrap; }
</style>
