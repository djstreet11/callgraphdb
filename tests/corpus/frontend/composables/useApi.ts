export function useApi() {
  const config = useRuntimeConfig()

  async function getPost(id: number) {
    return await $fetch(`/api/posts/${id}`, { baseURL: config.public.apiBase })
  }

  async function health() {
    return await $fetch('/api/health')
  }

  async function publish(id: number) {
    return await $fetch(`/posts/${id}/publish`, { method: 'POST' })
  }

  return { getPost, health, publish }
}
