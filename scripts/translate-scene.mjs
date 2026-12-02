import { readFile } from "node:fs/promises"

const endpoint = "https://translation.googleapis.com/language/translate/v2"
const maxBatchSize = 128
const maxBatchCharacters = 5000
const sourceCredit = "Bản chép kịch bản do **NorseFTX** biên soạn (2011, phiên bản 0.81)."

function markdownText(value) {
  return value.replace(/[!-/:-@\[-`{-~]/g, "\\$&").replace(/\r?\n/g, "\\\n")
}

async function translateBatch(paragraphs, apiKey) {
  const response = await fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-goog-api-key": apiKey },
    body: JSON.stringify({ q: paragraphs, source: "en", target: "vi", format: "text" }),
    signal: AbortSignal.timeout(30_000),
  })
  if (!response.ok) {
    throw new Error(`Google Cloud Translation trả về HTTP ${response.status}.`)
  }

  const { data } = await response.json()
  const translations = data?.translations?.map(({ translatedText }) => translatedText)
  if (translations?.length !== paragraphs.length || translations.some((text) => !text?.trim())) {
    throw new Error("Google Cloud Translation trả về bản dịch thiếu hoặc trống.")
  }
  return translations
}

async function main() {
  const [sourceFile] = process.argv.slice(2)
  if (process.argv.length !== 3) {
    throw new Error("Cách dùng: node scripts/translate-scene.mjs <cảnh.txt>")
  }
  const apiKey = process.env.GOOGLE_TRANSLATE_API_KEY
  if (!apiKey) {
    throw new Error("Cần đặt biến môi trường GOOGLE_TRANSLATE_API_KEY.")
  }

  const source = (await readFile(sourceFile, "utf8")).replace(/\r\n/g, "\n").trim()
  if (!source) throw new Error("Tệp cảnh trống.")

  const paragraphs = source.split(/\n(?:[^\S\n]*\n)+/)
  const uniqueParagraphs = [...new Set(paragraphs)].map((text) => ({
    text,
    length: Array.from(text).length,
  }))
  if (uniqueParagraphs.some(({ length }) => length > maxBatchCharacters)) {
    throw new Error("Hãy chia đoạn dài hơn 5.000 ký tự thành các đoạn ngắn hơn.")
  }

  const translated = new Map()
  let batch = []
  let batchCharacters = 0
  for (const { text, length } of uniqueParagraphs) {
    if (batch.length === maxBatchSize || batchCharacters + length > maxBatchCharacters) {
      const results = await translateBatch(batch, apiKey)
      batch.forEach((paragraph, index) => translated.set(paragraph, results[index]))
      batch = []
      batchCharacters = 0
    }
    batch.push(text)
    batchCharacters += length
  }
  const results = await translateBatch(batch, apiKey)
  batch.forEach((paragraph, index) => translated.set(paragraph, results[index]))

  const markdown = paragraphs.map(
    (paragraph) => `${markdownText(paragraph)}\\\n${markdownText(translated.get(paragraph))}`,
  )
  process.stdout.write([sourceCredit, ...markdown].join("\n\n") + "\n")
}

main().catch((error) => {
  process.stderr.write(`${error.message}\n`)
  process.exitCode = 1
})
