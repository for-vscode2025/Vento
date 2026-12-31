import { useState, useCallback } from 'react'
import PageHeader from '../components/PageHeader'

const KEYS = [
  ['AC', '±', '%', '÷'],
  ['7', '8', '9', '×'],
  ['4', '5', '6', '−'],
  ['1', '2', '3', '+'],
  ['0', '.', '⌫', '='],
]

function compute(a, op, b) {
  const x = parseFloat(a), y = parseFloat(b)
  if (Number.isNaN(x) || Number.isNaN(y)) return 'Xato'
  switch (op) {
    case '+': return String(x + y)
    case '−': return String(x - y)
    case '×': return String(x * y)
    case '÷': return y === 0 ? 'Nolga bo\'lish' : String(x / y)
    default: return String(b)
  }
}

function fmtDisplay(v) {
  if (v === 'Xato' || v === "Nolga bo'lish") return v
  const n = parseFloat(v)
  if (Number.isNaN(n)) return v
  const rounded = Math.round(n * 1e10) / 1e10
  return String(rounded)
}

export default function Calculator() {
  const [display, setDisplay] = useState('0')
  const [acc, setAcc] = useState(null)
  const [op, setOp] = useState(null)
  const [fresh, setFresh] = useState(true)

  const input = useCallback((k) => {
    if (/\d/.test(k) || k === '.') {
      if (fresh || display === '0') {
        setDisplay(k === '.' ? '0.' : k)
        setFresh(false)
      } else if (k === '.' && display.includes('.')) {
        return
      } else {
        setDisplay(d => d + k)
      }
    } else if (k === 'AC') {
      setDisplay('0'); setAcc(null); setOp(null); setFresh(true)
    } else if (k === '⌫') {
      if (fresh) return
      setDisplay(d => (d.length <= 1 || (d.length === 2 && d.startsWith('-')) ? '0' : d.slice(0, -1)))
    } else if (k === '±') {
      setDisplay(d => (d.startsWith('-') ? d.slice(1) : '-' + d))
    } else if (k === '%') {
      setDisplay(d => String(parseFloat(d) / 100))
      setFresh(true)
    } else if (['+', '−', '×', '÷'].includes(k)) {
      if (op && !fresh) {
        const r = compute(acc, op, display)
        setAcc(r); setDisplay(fmtDisplay(r)); setFresh(true)
      } else {
        setAcc(display)
      }
      setOp(k); setFresh(true)
    } else if (k === '=') {
      if (op && acc !== null) {
        const r = compute(acc, op, display)
        setDisplay(fmtDisplay(r)); setAcc(null); setOp(null); setFresh(true)
      }
    }
  }, [display, acc, op, fresh])

  const isOp = (k) => ['+', '−', '×', '÷'].includes(k)

  return (
    <div className="page">
      <PageHeader icon="🧮" title="Kalkulyator" subtitle="iOS 26 uslubida" />

      <div className="calc-glass">
        <div className="calc-display">{display}</div>
        <div className="calc-grid">
          {KEYS.flat().map(k => (
            <button
              key={k}
              className={`calc-key ${isOp(k) || k === '=' ? 'calc-op' : ''} ${k === 'AC' || k === '±' || k === '%' ? 'calc-fn' : ''}`}
              onClick={() => input(k)}
            >
              {k}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}
