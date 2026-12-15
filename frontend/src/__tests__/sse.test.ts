import { parseBlock } from '../api/client'

describe('SSE 블록 파싱', () => {
  it('event + JSON data', () => {
    expect([...parseBlock('event: delta\ndata: {"text":"안녕"}')]).toEqual([{ event: 'delta', data: { text: '안녕' } }])
  })
  it('event 없으면 message', () => {
    const [m] = [...parseBlock('data: {"a":1}')]
    expect(m.event).toBe('message')
    expect(m.data).toEqual({ a: 1 })
  })
  it('주석/빈 블록 무시', () => {
    expect([...parseBlock(': ping')]).toEqual([])
  })
})
