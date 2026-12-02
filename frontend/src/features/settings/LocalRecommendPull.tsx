import { useCallback, useEffect, useRef, useState } from 'react'
import { t } from '../../i18n'
import { useTranslation } from 'react-i18next'
import { Btn, ProgressLine, StatusDot } from '../../ui'
import { modelSettingsApi } from './modelSettingsApi'
import { LOCAL_RECOMMENDED_MODELS, localRecommendCopy } from './localModelGate'

interface OllamaModelDetail {
  name: string
  size_bytes: number
  size_mb: number
  parameter_size: string
  quantization_level: string
}

const COMPACT_OLLAMA_MODELS = [
  { id: 'qwen2.5:3b', label: 'qwen2.5:3b' },
  { id: 'gemma3:4b', label: 'gemma3:4b' },
  ...LOCAL_RECOMMENDED_MODELS,
]

function formatModelSize(sizeMb: number): string {
  if (!sizeMb || sizeMb <= 0) return ''
  return sizeMb >= 1024 ? `${(sizeMb / 1024).toFixed(1)} GB` : `${Math.round(sizeMb)} MB`
}

function isModelInstalled(installed: OllamaModelDetail[], targetId: string): boolean {
  return installed.some(m => m.name === targetId || (!targetId.includes(':') && m.name === `${targetId}:latest`))
}

/** T3 + Docker Ollama manager: inspect installed models, pull custom/recommended tags, and delete models. */
export default function LocalRecommendPull({
  baseUrl,
  provider,
  onPulled,
  onDetectedUrl,
}: {
  baseUrl: string
  provider?: string | null
  onPulled?: (model: string) => void
  onDetectedUrl?: (detectedBaseUrl: string) => void
}) {
  useTranslation()
  const [pulling, setPulling] = useState<string | null>(null)
  const [pullPercent, setPullPercent] = useState<number | null>(null)
  const [customModel, setCustomModel] = useState('')
  const [progress, setProgress] = useState('')
  const [error, setError] = useState('')
  const [checking, setChecking] = useState(false)
  const [available, setAvailable] = useState<boolean | null>(null)
  const [resolvedUrl, setResolvedUrl] = useState('')
  const [installedModels, setInstalledModels] = useState<OllamaModelDetail[]>([])
  const [deleting, setDeleting] = useState<string | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  const refreshInstalled = useCallback(async () => {
    setChecking(true)
    try {
      const info = await modelSettingsApi.ollamaDetect(baseUrl || undefined)
      setAvailable(Boolean(info?.available))
      if (info?.base_url) {
        setResolvedUrl(info.base_url)
        if (info.available) onDetectedUrl?.(info.base_url)
      }
      if (Array.isArray(info?.model_details) && info.model_details.length > 0) {
        setInstalledModels(info.model_details)
      } else {
        setInstalledModels(
          (info?.models || []).map(name => ({
            name,
            size_bytes: 0,
            size_mb: 0,
            parameter_size: '',
            quantization_level: '',
          })),
        )
      }
    } catch {
      setAvailable(false)
      setInstalledModels([])
    } finally {
      setChecking(false)
    }
  }, [baseUrl, onDetectedUrl])

  useEffect(() => {
    if (provider !== 'ollama') return
    void refreshInstalled()
  }, [provider, refreshInstalled])

  if (provider !== 'ollama') return null

  const effectiveBaseUrl = resolvedUrl || baseUrl || ''

  const pull = async (rawModel: string) => {
    const model = rawModel.trim()
    if (!model) return
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    setPulling(model)
    setPullPercent(null)
    setProgress(t('正在拉取…'))
    setError('')
    try {
      const response = await modelSettingsApi.ollamaPull(model, effectiveBaseUrl, controller.signal)
      if (!response.ok || !response.body) {
        setError(t('拉取失败，请确认本机 Ollama 已启动。'))
        return
      }
      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let reading = true
      while (reading) {
        const { done, value } = await reader.read()
        if (done) { reading = false; break }
        buffer += decoder.decode(value, { stream: true })
        const chunks = buffer.split('\n\n')
        buffer = chunks.pop() || ''
        for (const chunk of chunks) {
          const line = chunk.split('\n').find(row => row.startsWith('data: '))
          if (!line) continue
          let payload: { status?: string; completed?: number; total?: number; done?: boolean; error?: string } = {}
          try { payload = JSON.parse(line.slice(6)) } catch { continue }
          if (payload.error) {
            setError(t('拉取失败，请确认本机 Ollama 已启动。'))
            return
          }
          if (typeof payload.completed === 'number' && typeof payload.total === 'number' && payload.total > 0) {
            const pct = Math.min(100, Math.round((payload.completed / payload.total) * 100))
            setPullPercent(pct)
            setProgress(t('正在拉取 {{model}}… {{pct}}%', { model, pct }))
          } else if (payload.status) {
            setProgress(`${payload.status}`)
          }
          if (payload.done) {
            setPullPercent(100)
            setProgress(t('已拉取 {{model}}', { model }))
            setCustomModel('')
            await refreshInstalled()
            onPulled?.(model)
            return
          }
        }
      }
    } catch (e) {
      if ((e as { name?: string })?.name === 'AbortError') return
      setError(t('拉取失败，请确认本机 Ollama 已启动。'))
    } finally {
      if (abortRef.current === controller) abortRef.current = null
      setPulling(null)
      setPullPercent(null)
    }
  }

  const removeModel = async (name: string) => {
    setDeleting(name)
    setConfirmDelete(null)
    setError('')
    try {
      await modelSettingsApi.ollamaDelete(name, effectiveBaseUrl || undefined)
      await refreshInstalled()
    } catch {
      setError(t('ollama.delete_failed'))
    } finally {
      setDeleting(null)
    }
  }

  return (
    <div className="ac-local-recommend ac-ollama-box" data-testid="local-recommend-pull">
      <div className="ac-ollama-head">
        <StatusDot
          tone={available ? 'ok' : available === false ? 'error' : 'muted'}
          label={
            available
              ? t('ollama.connected', { url: effectiveBaseUrl || 'http://ollama:11434/v1' })
              : checking
                ? t('ollama.checking')
                : t('ollama.offline')
          }
        />
        <Btn size="sm" variant="text" loading={checking} onClick={() => void refreshInstalled()}>
          {t('刷新')}
        </Btn>
      </div>

      {installedModels.length > 0 && (
        <div>
          <p className="ac-note" style={{ margin: '0 0 6px' }}>{t('ollama.installed_models')}</p>
          <div className="ac-ollama-list">
            {installedModels.map(item => {
              const sizeText = formatModelSize(item.size_mb)
              const meta = [item.parameter_size, item.quantization_level, sizeText].filter(Boolean).join(' · ')
              const confirming = confirmDelete === item.name
              return (
                <div key={item.name} className="ac-ollama-row">
                  <span className="ac-ollama-row-info">
                    {item.name}{meta ? ` (${meta})` : ''}
                  </span>
                  <div className="ac-ollama-row-actions">
                    <Btn size="sm" onClick={() => onPulled?.(item.name)}>{t('ollama.use_model')}</Btn>
                    {confirming ? (
                      <>
                        <Btn
                          size="sm"
                          variant="danger"
                          loading={deleting === item.name}
                          onClick={() => void removeModel(item.name)}
                        >
                          {t('确认删除')}
                        </Btn>
                        <Btn size="sm" variant="text" onClick={() => setConfirmDelete(null)}>
                          {t('取消')}
                        </Btn>
                      </>
                    ) : (
                      <Btn
                        size="sm"
                        variant="danger"
                        loading={deleting === item.name}
                        disabled={!!deleting && deleting !== item.name}
                        onClick={() => setConfirmDelete(item.name)}
                      >
                        {t('ollama.delete_model')}
                      </Btn>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      <div className="ac-ollama-pull-bar">
        <input
          className="ac-input"
          aria-label={t('ollama.custom_model')}
          placeholder={t('ollama.custom_model_placeholder')}
          value={customModel}
          disabled={!!pulling}
          onChange={e => setCustomModel(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && customModel.trim() && !pulling) {
              e.preventDefault()
              void pull(customModel)
            }
          }}
        />
        <Btn
          size="sm"
          variant="cta"
          loading={!!pulling && pulling === customModel.trim()}
          disabled={!customModel.trim() || !!pulling}
          onClick={() => void pull(customModel)}
        >
          {t('ollama.install_btn')}
        </Btn>
      </div>

      <p className="ac-note" style={{ margin: 0 }}>{t(localRecommendCopy())}</p>
      <div className="ac-ollama-pills">
        {COMPACT_OLLAMA_MODELS.map(item => {
          const alreadyInstalled = isModelInstalled(installedModels, item.id)
          return (
            <Btn
              key={item.id}
              size="sm"
              className="ac-btn--pill"
              loading={pulling === item.id}
              disabled={alreadyInstalled || (!!pulling && pulling !== item.id)}
              onClick={() => void pull(item.id)}
            >
              {alreadyInstalled ? `✓ ${item.label}` : `${t('一键拉取')} ${item.label}`}
            </Btn>
          )
        })}
        {pulling && (
          <Btn size="sm" variant="text" onClick={() => abortRef.current?.abort()}>{t('取消')}</Btn>
        )}
      </div>
      {(pulling || progress) && (
        <div className="ac-ollama-progress">
          {pulling && <ProgressLine percent={pullPercent ?? undefined} busy={pullPercent === null} />}
          {progress && <p className="ac-note" role="status" data-testid="ollama-pull-progress">{progress}</p>}
        </div>
      )}
      {error && <p className="ac-note ac-note--error" role="alert">{error}</p>}
    </div>
  )
}
