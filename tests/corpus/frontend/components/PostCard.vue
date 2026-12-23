<script setup lang="ts">
import { formatDate } from '@lib/format'

const props = defineProps<{ id: number; title: string; date: string }>()
const store = usePostsStore()

function onPublish() {
  useApi().publish(props.id)
}
</script>

<template>
  <article>
    <h2>{{ title }}</h2>
    <time>{{ formatDate(date) }}</time>
    <p>{{ store.summary(id) }}</p>
    <button @click="onPublish">Publish</button>
  </article>
</template>
