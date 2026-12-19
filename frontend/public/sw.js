// 설치 가능(PWA) 조건 충족용 최소 서비스워커. 캐시하지 않으므로 배포 갱신에 영향 없음.
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()))
self.addEventListener('fetch', () => {})
