import { describe, expect, it } from 'vitest'
import { isInstagramReelUrl, isInstagramUrl, isYoutubeUrl } from '../lib/instagram'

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
