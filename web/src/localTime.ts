const formatter = new Intl.DateTimeFormat('sv-SE', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

export function localTime(value?: string | null): string {
  if (!value) return ''
  const iso = value.replace(' ', 'T')
  // SQLite-backed timestamps without an offset are stored in UTC.
  const date = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(iso) ? iso : iso + 'Z')
  return Number.isNaN(date.getTime()) ? value : formatter.format(date)
}
