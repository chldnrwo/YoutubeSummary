import { describe, expect, it } from 'vitest'
import { extractSharedUrl, isInstagramReelUrl, isInstagramUrl, isYoutubeUrl } from '../lib/instagram'

describe('URL 감지', () => {
  it('인스타 릴스/게시물/공유 링크를 인식한다', () => {
    expect(isInstagramReelUrl('https://www.instagram.com/reel/ABCdef12345/?evlk=1')).toBe(true)
    expect(isInstagramReelUrl('https://instagram.com/reels/ABCdef12345/')).toBe(true)
    expect(isInstagramReelUrl('https://www.instagram.com/p/Cx_-1234567/')).toBe(true)
    expect(isInstagramReelUrl('https://www.instagram.com/share/reel/BAbc123/')).toBe(true)
  })
  it('프로필·타 도메인은 릴스로 보지 않는다', () => {
    expect(isInstagramUrl('https://www.instagram.com/someuser/')).toBe(true)
    expect(isInstagramReelUrl('https://www.instagram.com/someuser/')).toBe(false)
    expect(isInstagramUrl('https://evil.com/instagram.com/reel/ABCdef12345')).toBe(false)
  })
  it('유튜브는 그대로 인식', () => {
    expect(isYoutubeUrl('https://www.youtube.com/watch?v=dQw4w9WgXcQ')).toBe(true)
    expect(isYoutubeUrl('https://youtu.be/dQw4w9WgXcQ')).toBe(true)
    expect(isYoutubeUrl('https://www.instagram.com/reel/ABCdef12345/')).toBe(false)
  })
})

describe('공유 URL 추출', () => {
  const q = (s: string) => new URLSearchParams(s)
  it('url 파라미터를 그대로 쓴다', () => {
    expect(extractSharedUrl(q('url=' + encodeURIComponent('https://www.instagram.com/reel/ABCdef12345/?igsh=x')))).toBe('https://www.instagram.com/reel/ABCdef12345/?igsh=x')
  })
  it('설명이 섞인 text에서 링크만 뽑고 끝 구두점을 제거한다', () => {
    const text = '이거 보세요 https://www.instagram.com/reel/ABCdef12345/. 대박'
    expect(extractSharedUrl(q('text=' + encodeURIComponent(text)))).toBe('https://www.instagram.com/reel/ABCdef12345/')
  })
  it('유튜브도 허용, 지원하지 않는 URL·없는 경우는 null', () => {
    expect(extractSharedUrl(q('text=' + encodeURIComponent('https://youtu.be/abc123xyz')))).toBe('https://youtu.be/abc123xyz')
    expect(extractSharedUrl(q('text=' + encodeURIComponent('https://example.com/a')))).toBeNull()
    expect(extractSharedUrl(q(''))).toBeNull()
  })
})
