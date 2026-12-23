export function formatDate(value: string): string {
  return new Date(value).toLocaleDateString()
}

export function excerpt(text: string, size = 80): string {
  return text.length > size ? text.slice(0, size) + '…' : text
}
