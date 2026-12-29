import { useState } from 'react'

// Official Apple iOS emoji PNGs via emoji-datasource-apple (jsDelivr CDN).
// Falls back to the native OS emoji glyph if the image can't load.
const CDN = 'https://cdn.jsdelivr.net/npm/emoji-datasource-apple@15.1.2/img/apple/64/'

export function emojiCodepoints(emoji) {
  return Array.from(String(emoji || ''))
    .map(c => c.codePointAt(0).toString(16))
    .join('-')
}

export default function AppleEmoji({ emoji, size = 22, className = '', style, alt }) {
  const [failed, setFailed] = useState(false)
  if (!emoji) return null

  if (failed) {
    return (
      <span className={className} style={{ fontSize: size, lineHeight: 1, display: 'inline-block', ...style }}>
        {emoji}
      </span>
    )
  }

  return (
    <img
      className={`ae ${className}`}
      src={`${CDN}${emojiCodepoints(emoji)}.png`}
      width={size}
      height={size}
      style={{ width: size, height: size, display: 'inline-block', verticalAlign: 'middle', ...style }}
      alt={alt || emoji}
      loading="lazy"
      draggable={false}
      onError={() => setFailed(true)}
    />
  )
}

// Renders a string, swapping every emoji char/sequence for an Apple PNG inline.
const EMOJI_RE = /(\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic})*|\p{Regional_Indicator}{2}|[☀-➿⬀-⯿])/gu

export function RichEmoji({ text, size = 15, className = '', style }) {
  if (text == null) return null
  const parts = String(text).split(EMOJI_RE)
  return (
    <span className={className} style={{ display: 'inline', ...style }}>
      {parts.map((p, i) =>
        i % 2 === 1 && p ? <AppleEmoji key={i} emoji={p} size={size} /> : <span key={i}>{p}</span>
      )}
    </span>
  )
}
