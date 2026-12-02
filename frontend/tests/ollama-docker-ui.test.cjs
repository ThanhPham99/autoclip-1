const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

const ROOT = path.resolve(__dirname, '../..')
const read = rel => fs.readFileSync(path.join(ROOT, rel), 'utf8')

test('LocalRecommendPull and ProviderDetail support in-app Docker Ollama model management', () => {
  const pullComp = read('frontend/src/features/settings/LocalRecommendPull.tsx')
  const detail = read('frontend/src/features/settings/ProviderDetail.tsx')
  const api = read('frontend/src/features/settings/modelSettingsApi.ts')

  assert.match(pullComp, /ollamaDetect/)
  assert.match(pullComp, /ollamaPull/)
  assert.match(pullComp, /ollamaDelete/)
  assert.match(pullComp, /ProgressLine/)
  assert.match(pullComp, /confirmDelete/)
  assert.match(pullComp, /data-testid="local-recommend-pull"/)
  assert.match(pullComp, /data-testid="ollama-pull-progress"/)
  assert.match(detail, /import .*useState.*from 'react'/)
  assert.match(detail, /import LocalRecommendPull from '\.\/LocalRecommendPull'/)
  assert.match(detail, /preset\.id === 'ollama'/)
  assert.match(detail, /ollama\.model_activated/)
  assert.match(api, /ollamaDelete:/)
})

test('ollama.* i18n keys exist across en, vi, and zh locales', () => {
  const en = JSON.parse(read('frontend/src/i18n/locales/en.json'))
  const vi = JSON.parse(read('frontend/src/i18n/locales/vi.json'))
  const zh = JSON.parse(read('frontend/src/i18n/locales/zh.json'))
  const keys = Object.keys(en).filter(k => k.startsWith('ollama.'))
  assert.ok(keys.length >= 10)
  for (const k of keys) {
    assert.ok(vi[k] && vi[k].trim(), `Missing vi key ${k}`)
    assert.ok(zh[k] && zh[k].trim(), `Missing zh key ${k}`)
  }
})
