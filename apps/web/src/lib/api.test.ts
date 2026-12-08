import { describe, expect, it } from 'vitest'
import { parseSse } from './api'

describe('parseSse', () => {
  it('emits complete events and keeps the partial tail', () => {
    const seen: [string, unknown][] = []
    const tail = parseSse('event: plan\ndata: {"a":1}\n\nevent: token\ndata: {"te', (e, d) => seen.push([e, d]))
    expect(seen).toEqual([['plan', { a: 1 }]])
    expect(parseSse(tail + 'xt":"hi"}\n\n', (e, d) => seen.push([e, d]))).toBe('')
    expect(seen[1]).toEqual(['token', { text: 'hi' }])
  })

  it('handles CRLF and unnamed events', () => {
    const seen: [string, unknown][] = []
    parseSse('data: 1\r\n\r\n', (e, d) => seen.push([e, d]))
    expect(seen).toEqual([['message', 1]])
  })
})
