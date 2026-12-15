import { fmtEok, yoy } from '../lib/format'

// 기대값은 레거시 Python fmt_val / calc_yoy 출력에서 생성
describe('레거시 포맷 동등성', () => {
  it('fmtEok', () => {
    const vals = [null, 0, 1234, 9999, 10000, 123456, -2500, -15000.4, 98765.43]
    expect(vals.map(fmtEok)).toEqual(['-', '0억', '1,234억', '9,999억', '1.0조', '12.3조', '-2,500억', '-1.5조', '9.9조'])
  })
  it('yoy', () => {
    const pairs: [number | null, number | null][] = [[null, 1], [1, null], [5, 0], [120, 100], [80, 100], [-50, 100], [100, -50], [1234.5, 987.6]]
    expect(pairs.map(([a, b]) => yoy(a, b))).toEqual(['-', '-', '-', '+20.0%', '-20.0%', '-150.0%', '+300.0%', '+25.0%'])
  })
})
