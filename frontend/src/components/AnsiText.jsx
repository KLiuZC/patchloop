import Anser from 'anser'

export default function AnsiText({ text }) {
  if (!text.includes('\u001b')) return text
  return Anser.ansiToJson(text, { remove_empty: true, hyperlinks: true }).map((part, index) => (
    <span
      key={index}
      style={{
        color: part.fg ? `rgb(${part.fg})` : undefined,
        backgroundColor: part.bg ? `rgb(${part.bg})` : undefined,
        fontWeight: part.decorations.includes('bold') ? 700 : undefined,
      }}
    >
      {part.content}
    </span>
  ))
}
