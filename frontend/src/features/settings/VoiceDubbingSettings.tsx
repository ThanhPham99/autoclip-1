import { useEffect, useRef, useState } from 'react'
import { Select, Switch, message } from 'antd'
import { t } from '../../i18n'
import {
  voiceDubbingApi,
  type ApplioHealth,
  type DubbingLanguageItem,
  type EdgeVoiceItem,
  type RvcModelItem,
  type VoiceDubbingSettings as VoiceDubbingSettingsData,
} from '../../services/api'
import { Btn, Row, Section, Segmented, StatusDot } from '../../ui'

const DEFAULT_SETTINGS: VoiceDubbingSettingsData = {
  enabled: false,
  target_language: 'vi',
  edge_voice: 'vi-VN-HoaiMyNeural',
  edge_rate: '+0%',
  edge_pitch: '+0Hz',
  edge_volume: '+0%',
  original_audio_mode: 'duck',
  original_audio_gain_db: -18,
  dubbing_gain_db: 0,
  max_speedup: 1.3,
  rvc: {
    enabled: true,
    applio_url: 'http://applio:6969',
    model_name: '',
    index_name: '',
    pitch: 0,
    f0_method: 'rmvpe',
    index_rate: 0.75,
    rms_mix_rate: 0.25,
    protect: 0.33,
    filter_radius: 3,
    timeout_sec: 120,
  },
}

const RATE_OPTIONS = ['-30%', '-20%', '-10%', '+0%', '+10%', '+20%', '+30%'].map(v => ({ value: v, label: v }))
const PITCH_OPTIONS = ['-20Hz', '-10Hz', '-5Hz', '+0Hz', '+5Hz', '+10Hz', '+20Hz'].map(v => ({ value: v, label: v }))
const F0_METHODS = ['rmvpe', 'fcpe', 'pm', 'harvest', 'crepe'].map(v => ({ value: v, label: v.toUpperCase() }))

export default function VoiceDubbingSettings() {
  const [settings, setSettings] = useState<VoiceDubbingSettingsData>(DEFAULT_SETTINGS)
  const [languages, setLanguages] = useState<DubbingLanguageItem[]>([])
  const [voices, setVoices] = useState<EdgeVoiceItem[]>([])
  const [rvcModels, setRvcModels] = useState<RvcModelItem[]>([])
  const [health, setHealth] = useState<ApplioHealth | null>(null)
  const [testingConn, setTestingConn] = useState(false)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [deletingModel, setDeletingModel] = useState<string | null>(null)
  const [confirmDeleteModel, setConfirmDeleteModel] = useState<string | null>(null)
  const [pendingIndexFile, setPendingIndexFile] = useState<File | null>(null)
  const [previewText, setPreviewText] = useState('')
  const [previewUrl, setPreviewUrl] = useState('')
  const [previewProvider, setPreviewProvider] = useState('')
  const [previewWarning, setPreviewWarning] = useState('')
  const pthInputRef = useRef<HTMLInputElement>(null)
  const indexInputRef = useRef<HTMLInputElement>(null)
  const previewUrlRef = useRef('')
  const debounceTimerRef = useRef<number | null>(null)

  useEffect(() => {
    let active = true
    voiceDubbingApi.getSettings().then(loaded => {
      if (!active) return
      setSettings(loaded)
      void voiceDubbingApi.listVoices(loaded.target_language).then(res => {
        if (!active) return
        setLanguages(res.languages)
        setVoices(res.voices)
      }).catch(() => undefined)
      void voiceDubbingApi.listRvcModels(loaded.rvc.applio_url).then(res => {
        if (active) setRvcModels(res.models)
      }).catch(() => undefined)
      if (loaded.rvc.enabled && loaded.rvc.applio_url) {
        void voiceDubbingApi.testApplio(loaded.rvc.applio_url).then(res => {
          if (active) setHealth(res)
        }).catch(() => undefined)
      }
    }).catch(() => undefined)
    return () => {
      active = false
      if (debounceTimerRef.current !== null) window.clearTimeout(debounceTimerRef.current)
      if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
    }
  }, [])

  const persist = async (next: VoiceDubbingSettingsData) => {
    if (debounceTimerRef.current !== null) {
      window.clearTimeout(debounceTimerRef.current)
      debounceTimerRef.current = null
    }
    setSettings(next)
    try {
      const saved = await voiceDubbingApi.saveSettings(next)
      setSettings(saved)
    } catch {
      message.warning(t('voice.save_failed'))
    }
  }

  const persistDebounced = (next: VoiceDubbingSettingsData) => {
    setSettings(next)
    if (debounceTimerRef.current !== null) window.clearTimeout(debounceTimerRef.current)
    debounceTimerRef.current = window.setTimeout(() => {
      debounceTimerRef.current = null
      void persist(next)
    }, 250)
  }

  const refreshVoices = async (lang: string, currentVoice: string): Promise<string> => {
    try {
      const res = await voiceDubbingApi.listVoices(lang, true)
      setLanguages(res.languages)
      setVoices(res.voices)
      if (res.voices.length > 0 && !res.voices.some(v => v.id === currentVoice)) {
        return res.voices[0].id
      }
    } catch { /* keep existing voices */ }
    return currentVoice
  }

  const refreshModels = async (url: string) => {
    try {
      const res = await voiceDubbingApi.listRvcModels(url)
      setRvcModels(res.models)
    } catch { /* ignore */ }
  }

  const handleLanguageChange = async (lang: VoiceDubbingSettingsData['target_language']) => {
    const nextVoice = await refreshVoices(lang, settings.edge_voice)
    await persist({ ...settings, target_language: lang, edge_voice: nextVoice })
  }

  const handleTestApplio = async () => {
    setTestingConn(true)
    try {
      const res = await voiceDubbingApi.testApplio(settings.rvc.applio_url)
      setHealth(res)
      if (res.ok) {
        await refreshModels(settings.rvc.applio_url)
      }
    } catch {
      setHealth({ ok: false, url: settings.rvc.applio_url, engine: 'unknown', device: '', models_count: 0, error: 'Request failed' })
    } finally {
      setTestingConn(false)
    }
  }

  const handleUploadPth = async (file: File | undefined) => {
    if (!file) return
    setUploading(true)
    try {
      const res = await voiceDubbingApi.uploadRvcModel(file, pendingIndexFile)
      message.success(t('voice.upload_success', { name: res.model.name }))
      setPendingIndexFile(null)
      if (indexInputRef.current) indexInputRef.current.value = ''
      await refreshModels(settings.rvc.applio_url)
      await persist({
        ...settings,
        rvc: {
          ...settings.rvc,
          model_name: res.model.model_path,
          index_name: res.model.index_path || settings.rvc.index_name,
        },
      })
    } catch {
      message.error(t('voice.upload_failed'))
    } finally {
      setUploading(false)
      if (pthInputRef.current) pthInputRef.current.value = ''
    }
  }

  const handleDeleteModel = async (modelPath: string) => {
    setDeletingModel(modelPath)
    setConfirmDeleteModel(null)
    try {
      const res = await voiceDubbingApi.deleteRvcModel(modelPath)
      message.success(t('voice.delete_model_success', { name: res.name }))
      await refreshModels(settings.rvc.applio_url)
      if (settings.rvc.model_name === modelPath) {
        const reloaded = await voiceDubbingApi.getSettings().catch(() => null)
        if (reloaded) setSettings(reloaded)
      }
    } catch {
      message.error(t('voice.delete_model_failed'))
    } finally {
      setDeletingModel(null)
    }
  }

  const handlePreview = async () => {
    setPreviewBusy(true)
    setPreviewWarning('')
    try {
      const res = await voiceDubbingApi.previewVoice({
        text: previewText.trim() || undefined,
        target_language: settings.target_language,
        edge_voice: settings.edge_voice,
        edge_rate: settings.edge_rate,
        edge_pitch: settings.edge_pitch,
        rvc_enabled: settings.rvc.enabled,
        applio_url: settings.rvc.applio_url,
        rvc_model: settings.rvc.model_name,
        rvc_index: settings.rvc.index_name,
        rvc_pitch: settings.rvc.pitch,
        rvc_f0_method: settings.rvc.f0_method,
        rvc_index_rate: settings.rvc.index_rate,
        rvc_rms_mix_rate: settings.rvc.rms_mix_rate,
        rvc_protect: settings.rvc.protect,
      })
      if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
      const url = URL.createObjectURL(res.blob)
      previewUrlRef.current = url
      setPreviewUrl(url)
      setPreviewProvider(res.provider)
      setPreviewWarning(res.warning)
    } catch {
      message.error(t('voice.preview_failed'))
    } finally {
      setPreviewBusy(false)
    }
  }

  const languageOptions = (languages.length
    ? languages
    : [
        { code: 'vi', label: 'Tiếng Việt', english_name: 'Vietnamese' },
        { code: 'en', label: 'English', english_name: 'English' },
        { code: 'zh', label: '简体中文', english_name: 'Simplified Chinese' },
        { code: 'ja', label: '日本語', english_name: 'Japanese' },
      ]
  ).map(l => ({ value: l.code, label: l.label }))

  return (
    <Section title={t('voice.title')} description={t('voice.description')} id="voice-dubbing-settings">
      <div className="ac-rows">
        <Row label={t('voice.enable')} hint={t('voice.enable_hint')}>
          <Switch
            aria-label={t('voice.enable')}
            checked={settings.enabled}
            onChange={enabled => void persist({ ...settings, enabled })}
          />
        </Row>

        <Row label={t('voice.target_language')} hint={t('voice.target_language_hint')}>
          <Select
            aria-label={t('voice.target_language')}
            size="small"
            style={{ width: 170 }}
            value={settings.target_language}
            options={languageOptions}
            onChange={v => void handleLanguageChange(v as VoiceDubbingSettingsData['target_language'])}
          />
        </Row>

        <Row label={t('voice.edge_voice')} hint={t('voice.edge_voice_hint')}>
          <Select
            aria-label={t('voice.edge_voice')}
            size="small"
            showSearch
            style={{ width: 240 }}
            value={settings.edge_voice}
            options={voices.map(v => ({ value: v.id, label: v.name }))}
            onChange={edge_voice => void persist({ ...settings, edge_voice })}
          />
        </Row>

        <Row label={t('voice.edge_rate')}>
          <Select
            aria-label={t('voice.edge_rate')}
            size="small"
            style={{ width: 110 }}
            value={settings.edge_rate}
            options={RATE_OPTIONS}
            onChange={edge_rate => void persist({ ...settings, edge_rate })}
          />
        </Row>

        <Row label={t('voice.edge_pitch')}>
          <Select
            aria-label={t('voice.edge_pitch')}
            size="small"
            style={{ width: 110 }}
            value={settings.edge_pitch}
            options={PITCH_OPTIONS}
            onChange={edge_pitch => void persist({ ...settings, edge_pitch })}
          />
        </Row>

        <Row label={t('voice.original_audio_mode')}>
          <Segmented
            size="sm"
            ariaLabel={t('voice.original_audio_mode')}
            value={settings.original_audio_mode}
            options={[
              { value: 'duck', label: t('voice.original_audio_duck') },
              { value: 'mute', label: t('voice.original_audio_mute') },
            ]}
            onChange={original_audio_mode => void persist({ ...settings, original_audio_mode })}
          />
        </Row>

        {settings.original_audio_mode === 'duck' && (
          <Row stack label={t('voice.original_audio_gain')}>
            <div className="ac-range-control">
              <input
                className="ac-range"
                aria-label={t('voice.original_audio_gain')}
                type="range"
                min="-36"
                max="0"
                step="1"
                value={settings.original_audio_gain_db}
                onChange={e => persistDebounced({ ...settings, original_audio_gain_db: Number(e.target.value) })}
              />
              <span className="ac-range-value">{settings.original_audio_gain_db} dB</span>
            </div>
          </Row>
        )}

        <Row label={t('voice.rvc_enable')} hint={t('voice.rvc_enable_hint')}>
          <Switch
            aria-label={t('voice.rvc_enable')}
            checked={settings.rvc.enabled}
            onChange={enabled => void persist({ ...settings, rvc: { ...settings.rvc, enabled } })}
          />
        </Row>

        {settings.rvc.enabled && (
          <>
            <Row stack label={t('voice.applio_url')}>
              <div className="ac-voice-inline">
                <input
                  className="ac-input"
                  aria-label={t('voice.applio_url')}
                  value={settings.rvc.applio_url}
                  onChange={e => setSettings({ ...settings, rvc: { ...settings.rvc, applio_url: e.target.value } })}
                  onBlur={() => void persist(settings)}
                />
                <Btn size="sm" loading={testingConn} onClick={() => void handleTestApplio()}>
                  {t('voice.test_connection')}
                </Btn>
              </div>
              {health && (
                <div className="ac-voice-status-row">
                  <StatusDot
                    tone={health.ok ? 'ok' : 'error'}
                    label={
                      health.ok
                        ? t('voice.connection_ok', { engine: health.engine, count: health.models_count })
                        : t('voice.connection_failed', { error: health.error || 'offline' })
                    }
                  />
                </div>
              )}
            </Row>

            <Row stack label={t('voice.rvc_model')}>
              <div className="ac-voice-inline">
                <Select
                  aria-label={t('voice.rvc_model')}
                  size="small"
                  allowClear
                  style={{ flex: 1, minWidth: 200 }}
                  placeholder={rvcModels.length ? t('voice.rvc_model_placeholder') : t('voice.rvc_model_none')}
                  value={settings.rvc.model_name || undefined}
                  options={rvcModels.map(m => ({ value: m.model_path, label: `${m.name} (${m.size_mb} MB)` }))}
                  onChange={val => {
                    const picked = rvcModels.find(m => m.model_path === val)
                    void persist({
                      ...settings,
                      rvc: {
                        ...settings.rvc,
                        model_name: val || '',
                        index_name: picked?.index_path || '',
                      },
                    })
                  }}
                />
                <Btn size="sm" onClick={() => void refreshModels(settings.rvc.applio_url)}>
                  {t('voice.refresh_models')}
                </Btn>
                <Btn size="sm" variant={pendingIndexFile ? 'default' : 'text'} onClick={() => indexInputRef.current?.click()}>
                  {pendingIndexFile ? pendingIndexFile.name : t('voice.select_index_optional')}
                </Btn>
                {pendingIndexFile && (
                  <Btn size="sm" variant="text" onClick={() => {
                    setPendingIndexFile(null)
                    if (indexInputRef.current) indexInputRef.current.value = ''
                  }}>
                    {t('取消')}
                  </Btn>
                )}
                <Btn size="sm" variant="cta" loading={uploading} onClick={() => pthInputRef.current?.click()}>
                  {t('voice.upload_model')}
                </Btn>
                <input
                  ref={indexInputRef}
                  type="file"
                  accept=".index"
                  hidden
                  onChange={e => setPendingIndexFile(e.target.files?.[0] || null)}
                />
                <input
                  ref={pthInputRef}
                  type="file"
                  accept=".pth"
                  hidden
                  onChange={e => void handleUploadPth(e.target.files?.[0])}
                />
              </div>

              {rvcModels.length > 0 && (
                <div className="ac-voice-models">
                  {rvcModels.map(m => {
                    const active = settings.rvc.model_name === m.model_path
                    const confirming = confirmDeleteModel === m.model_path
                    const canDelete = m.source !== 'applio'
                    return (
                      <div key={m.model_path} className="ac-voice-model-row">
                        <span className="ac-voice-model-meta">
                          <span className="ac-mono">{m.name}</span>
                          <span className="ac-badge">{m.size_mb} MB</span>
                          {m.index_path && <span className="ac-badge">+index</span>}
                          {active && <StatusDot tone="ok" label={t('voice.active_badge')} />}
                        </span>
                        <div className="ac-voice-model-actions">
                          {!active && (
                            <Btn size="sm" onClick={() => void persist({
                              ...settings,
                              rvc: { ...settings.rvc, model_name: m.model_path, index_name: m.index_path || '' },
                            })}>
                              {t('ollama.use_model')}
                            </Btn>
                          )}
                          {canDelete && (confirming ? (
                            <>
                              <Btn size="sm" variant="danger" loading={deletingModel === m.model_path} onClick={() => void handleDeleteModel(m.model_path)}>
                                {t('确认删除')}
                              </Btn>
                              <Btn size="sm" variant="text" onClick={() => setConfirmDeleteModel(null)}>
                                {t('取消')}
                              </Btn>
                            </>
                          ) : (
                            <Btn
                              size="sm"
                              variant="danger"
                              loading={deletingModel === m.model_path}
                              disabled={!!deletingModel && deletingModel !== m.model_path}
                              onClick={() => setConfirmDeleteModel(m.model_path)}
                            >
                              {t('ollama.delete_model')}
                            </Btn>
                          ))}
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </Row>

            <Row label={t('voice.rvc_f0_method')}>
              <Select
                aria-label={t('voice.rvc_f0_method')}
                size="small"
                style={{ width: 120 }}
                value={settings.rvc.f0_method}
                options={F0_METHODS}
                onChange={f0_method => void persist({ ...settings, rvc: { ...settings.rvc, f0_method } })}
              />
            </Row>

            <Row stack label={t('voice.rvc_pitch')}>
              <div className="ac-range-control">
                <input
                  className="ac-range"
                  aria-label={t('voice.rvc_pitch')}
                  type="range"
                  min="-24"
                  max="24"
                  step="1"
                  value={settings.rvc.pitch}
                  onChange={e => persistDebounced({ ...settings, rvc: { ...settings.rvc, pitch: Number(e.target.value) } })}
                />
                <span className="ac-range-value">{settings.rvc.pitch >= 0 ? `+${settings.rvc.pitch}` : settings.rvc.pitch} st</span>
              </div>
            </Row>

            <Row stack label={t('voice.rvc_index_rate')}>
              <div className="ac-range-control">
                <input
                  className="ac-range"
                  aria-label={t('voice.rvc_index_rate')}
                  type="range"
                  min="0"
                  max="1"
                  step="0.05"
                  value={settings.rvc.index_rate}
                  onChange={e => persistDebounced({ ...settings, rvc: { ...settings.rvc, index_rate: Number(e.target.value) } })}
                />
                <span className="ac-range-value">{settings.rvc.index_rate.toFixed(2)}</span>
              </div>
            </Row>
          </>
        )}

        <details className="ac-disclosure">
          <summary>{t('voice.advanced_tuning')}</summary>
          <Row stack label={t('voice.dubbing_gain')}>
            <div className="ac-range-control">
              <input
                className="ac-range"
                aria-label={t('voice.dubbing_gain')}
                type="range"
                min="-12"
                max="12"
                step="1"
                value={settings.dubbing_gain_db}
                onChange={e => persistDebounced({ ...settings, dubbing_gain_db: Number(e.target.value) })}
              />
              <span className="ac-range-value">{settings.dubbing_gain_db >= 0 ? `+${settings.dubbing_gain_db}` : settings.dubbing_gain_db} dB</span>
            </div>
          </Row>
          <Row stack label={t('voice.max_speedup')}>
            <div className="ac-range-control">
              <input
                className="ac-range"
                aria-label={t('voice.max_speedup')}
                type="range"
                min="1"
                max="1.6"
                step="0.05"
                value={settings.max_speedup}
                onChange={e => persistDebounced({ ...settings, max_speedup: Number(e.target.value) })}
              />
              <span className="ac-range-value">{settings.max_speedup.toFixed(2)}×</span>
            </div>
          </Row>
          {settings.rvc.enabled && (
            <>
              <Row stack label={t('voice.rvc_rms_mix_rate')}>
                <div className="ac-range-control">
                  <input
                    className="ac-range"
                    aria-label={t('voice.rvc_rms_mix_rate')}
                    type="range"
                    min="0"
                    max="1"
                    step="0.05"
                    value={settings.rvc.rms_mix_rate}
                    onChange={e => persistDebounced({ ...settings, rvc: { ...settings.rvc, rms_mix_rate: Number(e.target.value) } })}
                  />
                  <span className="ac-range-value">{settings.rvc.rms_mix_rate.toFixed(2)}</span>
                </div>
              </Row>
              <Row stack label={t('voice.rvc_protect')}>
                <div className="ac-range-control">
                  <input
                    className="ac-range"
                    aria-label={t('voice.rvc_protect')}
                    type="range"
                    min="0"
                    max="0.5"
                    step="0.01"
                    value={settings.rvc.protect}
                    onChange={e => persistDebounced({ ...settings, rvc: { ...settings.rvc, protect: Number(e.target.value) } })}
                  />
                  <span className="ac-range-value">{settings.rvc.protect.toFixed(2)}</span>
                </div>
              </Row>
            </>
          )}
        </details>

        <Row stack label={t('voice.preview_sample')}>
          <div className="ac-voice-preview-box">
            <div className="ac-voice-inline">
              <input
                className="ac-input"
                aria-label={t('voice.preview_text_placeholder')}
                placeholder={t('voice.preview_text_placeholder')}
                maxLength={600}
                value={previewText}
                onChange={e => setPreviewText(e.target.value)}
              />
              <Btn size="sm" loading={previewBusy} onClick={() => void handlePreview()}>
                {t('voice.preview_sample')}
              </Btn>
            </div>
            {(previewProvider || previewWarning) && (
              <div className="ac-voice-status-row">
                {previewProvider && (
                  <span className="ac-badge">
                    {previewProvider === 'edge_tts+rvc' ? t('voice.provider_rvc') : t('voice.provider_edge')}
                  </span>
                )}
                {previewWarning && <span className="ac-note" style={{ margin: 0 }}>{t(previewWarning)}</span>}
              </div>
            )}
            {previewUrl && <audio controls className="ac-voice-audio" src={previewUrl} />}
          </div>
        </Row>
      </div>
    </Section>
  )
}
