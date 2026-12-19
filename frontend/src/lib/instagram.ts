// URL 종류 판별 (서버 backend/services/instagram.py와 같은 규칙: reel/reels/p, 모바일 /share/ 링크)
const IG_HOST = /(^|\.)instagram\.com$/i
const IG_PATH = /^\/(?:[A-Za-z0-9._]+\/)?(?:reels?|p|tv)\/[A-Za-z0-9_-]{5,}/i

function parse(raw: string): URL | null {
  const s = raw.trim()
  if (!s) return null
  try { return new URL(s.includes('://') ? s : `https://${s}`) } catch { return null }
}

export function isInstagramUrl(raw: string): boolean {
  const u = parse(raw)
  return !!u && IG_HOST.test(u.hostname)
}

/** 인스타 URL 중 분석 가능한 형태(릴스/게시물/공유 링크)인지 */
export function isInstagramReelUrl(raw: string): boolean {
  const u = parse(raw)
  if (!u || !IG_HOST.test(u.hostname)) return false
  return u.pathname.startsWith('/share/') || (IG_PATH.test(u.pathname))
}

export function isYoutubeUrl(raw: string): boolean {
  const u = parse(raw)
  return !!u && /(^|\.)(youtube\.com|youtu\.be)$/i.test(u.hostname)
}
