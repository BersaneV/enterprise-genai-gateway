// WCAG AA contrast of the status colours, computed from the tokens in index.css (runs in CI, where
// the Playwright + axe check of the rendered page cannot run without a model).
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(path.join(import.meta.dirname, '../index.css'), 'utf8')

function token(name: string): [number, number, number] {
  const match = css.match(new RegExp(`--${name}: oklch\\(([\\d.]+) ([\\d.]+) ([\\d.]+)\\)`))
  if (!match) throw new Error(`token --${name} is not a literal oklch()`)
  return [Number(match[1]), Number(match[2]), Number(match[3])]
}

/** OKLCH -> linear sRGB (clamped). */
function linear([L, C, h]: [number, number, number]): number[] {
  const a = C * Math.cos((h * Math.PI) / 180)
  const b = C * Math.sin((h * Math.PI) / 180)
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ].map((x) => Math.min(Math.max(x, 0), 1))
}

const encode = (x: number) => (x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055)
const decode = (x: number) => (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4)
const luminance = (c: number[]) => 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
const ratio = (a: number[], b: number[]) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}
/** Foreground at `alpha` over a background, blended in gamma space like the browser does. */
const over = (fg: number[], bg: number[], alpha: number) =>
  fg.map((f, i) => decode(encode(f) * alpha + encode(bg[i]) * (1 - alpha)))

describe('contrast (WCAG AA, 4.5:1 for text)', () => {
  const background = linear(token('background'))
  const paper = linear(token('paper'))

  it.each(['tick', 'amber', 'pencil'])('%s badge text on its 8 percent tint', (name) => {
    const fg = linear(token(name))
    expect(ratio(fg, over(fg, background, 0.08))).toBeGreaterThanOrEqual(4.5)
    expect(ratio(fg, paper)).toBeGreaterThanOrEqual(4.5)
  })

  it.each([
    ['foreground', 'background'],
    ['muted-foreground', 'background'],
    ['binding-foreground', 'binding'],
  ])('%s on %s', (fg, bg) => {
    expect(ratio(linear(token(fg)), linear(token(bg)))).toBeGreaterThanOrEqual(4.5)
  })
})
