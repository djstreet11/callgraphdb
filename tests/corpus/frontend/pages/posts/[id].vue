<script setup lang="ts">
const route = useRoute()
const store = usePostsStore()
await store.load(Number(route.params.id))
</script>

<template>
  <PostCard :id="Number(route.params.id)" title="Post" date="2026-01-01" />
</template>
