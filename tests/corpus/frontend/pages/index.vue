<script setup lang="ts">
const { health } = useApi()
const status = await health()
</script>

<template>
  <main>
    <p>API: {{ status }}</p>
    <PostCard :id="1" title="First" date="2026-01-01" />
  </main>
</template>
