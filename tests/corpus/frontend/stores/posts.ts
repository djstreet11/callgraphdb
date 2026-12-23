import { defineStore } from 'pinia'
import { excerpt } from '@lib/format'

export const usePostsStore = defineStore('posts', {
  state: () => ({ items: [] as Array<{ id: number; body: string }> }),
  actions: {
    async load(id: number) {
      const { getPost } = useApi()
      const post = await getPost(id)
      this.items.push(post)
    },
    summary(id: number) {
      const post = this.items.find((p) => p.id === id)
      return post ? excerpt(post.body) : ''
    },
  },
})
