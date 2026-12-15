import { sortRows } from '../pages/Consensus'
import { groupStocks, pricesCsv } from '../pages/Stocks'

const row = (name: string, y2026: number | null, y2027: number | null, y2028: number | null) =>
  ({ stock_id: name.length, symbol: '000000', name, y2026, y2027, y2028, updated_at: null, group_name: 'g' }) as any

describe('컨센서스 정렬 (레거시 동일)', () => {
  const rows = [row('나', 100, 150, 120), row('가', 200, 210, null), row('다', null, 50, 80)]
  it('종목명순', () => expect(sortRows(rows, 'name').map((r) => r.name)).toEqual(['가', '나', '다']))
  it('26년 높은순 (null 최하위)', () => expect(sortRows(rows, 'y2026_desc').map((r) => r.name)).toEqual(['가', '나', '다']))
  it('27 YoY 높은순', () => expect(sortRows(rows, 'yoy27_desc').map((r) => r.name)).toEqual(['나', '가', '다']))
})

describe('주식', () => {
  it('그룹 미지정 라벨', () => {
    const g = groupStocks([{ id: 1, name: 'A', group_name: null } as any, { id: 2, name: 'B', group_name: '반도체' } as any])
    expect(g.map(([k]) => k)).toEqual(['미지정 (기본)', '반도체'])
  })
  it('CSV 헤더', () => {
    expect(pricesCsv([]).split('\n')[0]).toBe('날짜,시가,고가,저가,종가,거래량,시가총액')
  })
})
