import { useEffect, useState } from 'react'
import { Select, Switch, message } from 'antd'
import { useNavigate } from 'react-router-dom'
import { t } from '../../i18n'
import {
  voiceDubbingApi,
  type DubbingLanguageItem,
  type EdgeVoiceItem,
  type RvcModelItem,
} from '../../services/api'
import { Btn, Row, Segmented } from '../../ui'
import { studioApi, errorText } from './api'
import type { Draft, DraftVoiceDubbing, Language } from './types'

const DEFAULT_DRAFT_DUBBING: DraftVoiceDubbing = {
  enabled: false,
  target_language: 'vi',
  edge_voice: 'vi-VN-HoaiMyNeural',
  edge_rate: '+0%',
  edge_pitch: '+0Hz',
  original_audio_mode: 'duck',
  original_audio_gain_db: -18,
  dubbing_gain_db: 0,
  rvc_enabled: true,
  rvc_model: '',
  rvc_index: '',
  rvc_pitch: 0,
  rvc_index_rate: 0.75,
  rvc_f0_method: 'rmvpe',
  rvc_rms_mix_rate: 0.25,
  rvc_protect: 0.33,
}

const RATE_OPTIONS = ['-30%', '-20%', '-10%', '+0%', '+10%', '+20%', '+30%'].map(v => ({ value: v, label: v }))
const PITCH_OPTIONS = ['-20Hz', '-10Hz', '-5Hz', '+0Hz', '+5Hz', '+10Hz', '+20Hz'].map(v => ({ value: v, label: v }))
const F0_METHODS = ['rmvpe', 'fcpe', 'pm', 'harvest', 'crepe'].map(v => ({ value: v, label: v.toUpperCase() }))

export default function VoiceDubbingPanel({
  projectId,
  draft,
  patch,
}: {
  projectId?: string
  draft: Draft
  patch: (changes: Partial<Draft>, coalesceKey?: string) => void
}) {
  const navigate = useNavigate()
  const [languages, setLanguages] = useState<DubbingLanguageItem[]>([])
  const [voices, setVoices] = useState<EdgeVoiceItem[]>([])
  const [rvcModels, setRvcModels] = useState<RvcModelItem[]>([])
  const [previewBusy, setPreviewBusy] = useState(false)
  const [previewAudioUrl, setPreviewAudioUrl] = useState('')
  const [previewWarnings, setPreviewWarnings] = useState<string[]>([])

  const dub = draft.voice_dubbing ?? DEFAULT_DRAFT_DUBBING
  const activeLang = dub.target_language === 'source' ? 'vi' : dub.target_language

  useEffect(() => {
    let active = true
    voiceDubbingApi.listVoices(activeLang).then(res => {
      if (!active) return
      setLanguages(res.languages)
      setVoices(res.voices)
    }).catch(() => undefined)
    return () => { active = false }
  }, [activeLang])

  useEffect(() => {
    if (!dub.enabled || !dub.rvc_enabled) return
    let active = true
    voiceDubbingApi.listRvcModels().then(res => {
      if (active) setRvcModels(res.models)
    }).catch(() => undefined)
    return () => { active = false }
  }, [dub.enabled, dub.rvc_enabled])

  const updateDub = (changes: Partial<DraftVoiceDubbing>, coalesceKey?: string) => {
    patch({ voice_dubbing: { ...dub, ...changes } }, coalesceKey)
  }

  const toggleEnabled = async (enabled: boolean) => {
    if (enabled && !draft.voice_dubbing) {
      try {
        const globalCfg = await voiceDubbingApi.getSettings()
        patch({
          voice_dubbing: {
            enabled: true,
            target_language: globalCfg.target_language,
            edge_voice: globalCfg.edge_voice,
            edge_rate: globalCfg.edge_rate,
            edge_pitch: globalCfg.edge_pitch,
            original_audio_mode: globalCfg.original_audio_mode,
            original_audio_gain_db: globalCfg.original_audio_gain_db,
            dubbing_gain_db: globalCfg.dubbing_gain_db,
            rvc_enabled: globalCfg.rvc.enabled,
            rvc_model: globalCfg.rvc.model_name,
            rvc_index: globalCfg.rvc.index_name,
            rvc_pitch: globalCfg.rvc.pitch,
            rvc_index_rate: globalCfg.rvc.index_rate,
            rvc_f0_method: globalCfg.rvc.f0_method,
            rvc_rms_mix_rate: globalCfg.rvc.rms_mix_rate,
            rvc_protect: globalCfg.rvc.protect,
          },
        })
        return
      } catch { /* fall back to local defaults */ }
    }
    updateDub({ enabled })
  }

  const handleLanguageChange = async (lang: Language) => {
    let nextVoice = dub.edge_voice
    try {
      const res = await voiceDubbingApi.listVoices(lang === 'source' ? 'vi' : lang)
      setLanguages(res.languages)
      setVoices(res.voices)
      if (res.voices.length > 0 && !res.voices.some(v => v.id === nextVoice)) {
        nextVoice = res.voices[0].id
      }
    } catch { /* keep voice */ }
    updateDub({ target_language: lang, edge_voice: nextVoice })
  }

  const handlePreviewClip = async () => {
    if (!projectId) return
    setPreviewBusy(true)
    setPreviewWarnings([])
    try {
      const res = await studioApi.dubbingPreview(projectId, draft, 'sample')
      setPreviewAudioUrl(`${studioApi.dubbingAudioUrl(projectId, res.filename)}?t=${Date.now()}`)
      setPreviewWarnings(res.warnings || [])
    } catch (err) {
      message.error(t(errorText(err) || 'voice.preview_failed'))
    } finally {
      setPreviewBusy(false)
    }
  }

  const langOptions = (languages.length
    ? languages
    : [
        { code: 'vi', label: 'Tiếng Việt', english_name: 'Vietnamese' },
        { code: 'en', label: 'English', english_name: 'English' },
        { code: 'zh', label: '简体中文', english_name: 'Simplified Chinese' },
        { code: 'ja', label: '日本語', english_name: 'Japanese' },
      ]
  ).map(l => ({ value: l.code, label: l.label }))

  return (
    <details className="ac-disclosure" open={dub.enabled || undefined}>
      <summary>
        <span className="studio-voice-summary">
          <span>{t('voice.title')}</span>
          {dub.enabled && (
            <span className="ac-badge">
              {activeLang.toUpperCase()}{dub.rvc_enabled ? ' · RVC' : ''}
            </span>
          )}
        </span>
      </summary>
      <Row label={t('voice.enable')} hint={t('voice.enable_hint')}>
        <Switch
          size="small"
          aria-label={t('voice.enable')}
          checked={dub.enabled}
          onChange={checked => void toggleEnabled(checked)}
        />
      </Row>

      {dub.enabled && (
        <>
          <Row stack label={t('voice.target_language')}>
            <Select
              className="studio-voice-select"
              aria-label={t('voice.target_language')}
              size="small"
              value={activeLang}
              options={langOptions}
              onChange={value => void handleLanguageChange(value as Language)}
            />
          </Row>

          <Row stack label={t('voice.edge_voice')}>
            <Select
              className="studio-voice-select"
              aria-label={t('voice.edge_voice')}
              size="small"
              showSearch
              value={dub.edge_voice}
              options={voices.map(v => ({ value: v.id, label: v.name }))}
              onChange={edge_voice => updateDub({ edge_voice })}
            />
          </Row>

          <Row label={t('voice.edge_rate')}>
            <Select
              aria-label={t('voice.edge_rate')}
              size="small"
              style={{ width: 96 }}
              value={dub.edge_rate}
              options={RATE_OPTIONS}
              onChange={edge_rate => updateDub({ edge_rate })}
            />
          </Row>

          <Row label={t('voice.edge_pitch')}>
            <Select
              aria-label={t('voice.edge_pitch')}
              size="small"
              style={{ width: 96 }}
              value={dub.edge_pitch}
              options={PITCH_OPTIONS}
              onChange={edge_pitch => updateDub({ edge_pitch })}
            />
          </Row>

          <Row label={t('voice.original_audio_mode')}>
            <Segmented
              size="sm"
              ariaLabel={t('voice.original_audio_mode')}
              value={dub.original_audio_mode}
              options={[
                { value: 'duck', label: t('voice.original_audio_duck') },
                { value: 'mute', label: t('voice.original_audio_mute') },
              ]}
              onChange={original_audio_mode => updateDub({ original_audio_mode })}
            />
          </Row>

          {dub.original_audio_mode === 'duck' && (
            <Row stack label={t('voice.original_audio_gain')}>
              <div className="ac-range-control">
                <input
                  className="ac-range"
                  aria-label={t('voice.original_audio_gain')}
                  type="range"
                  min="-36"
                  max="0"
                  step="1"
                  value={dub.original_audio_gain_db}
                  onChange={e => updateDub({ original_audio_gain_db: Number(e.target.value) }, 'dub:origGain')}
                />
                <span className="ac-range-value">{dub.original_audio_gain_db} dB</span>
              </div>
            </Row>
          )}

          <Row stack label={t('voice.dubbing_gain')}>
            <div className="ac-range-control">
              <input
                className="ac-range"
                aria-label={t('voice.dubbing_gain')}
                type="range"
                min="-12"
                max="12"
                step="1"
                value={dub.dubbing_gain_db}
                onChange={e => updateDub({ dubbing_gain_db: Number(e.target.value) }, 'dub:dubGain')}
              />
              <span className="ac-range-value">{dub.dubbing_gain_db >= 0 ? `+${dub.dubbing_gain_db}` : dub.dubbing_gain_db} dB</span>
            </div>
          </Row>

          <Row label={t('voice.rvc_enable')} hint={t('voice.rvc_enable_hint')}>
            <Switch
              size="small"
              aria-label={t('voice.rvc_enable')}
              checked={dub.rvc_enabled}
              onChange={rvc_enabled => updateDub({ rvc_enabled })}
            />
          </Row>

          {dub.rvc_enabled && (
            <>
              <Row stack label={t('voice.rvc_model')}>
                <Select
                  className="studio-voice-select"
                  aria-label={t('voice.rvc_model')}
                  size="small"
                  allowClear
                  placeholder={rvcModels.length ? t('voice.rvc_model_placeholder') : t('voice.rvc_model_none')}
                  value={dub.rvc_model || undefined}
                  options={rvcModels.map(m => ({ value: m.model_path, label: m.name }))}
                  onChange={val => {
                    const picked = rvcModels.find(m => m.model_path === val)
                    updateDub({ rvc_model: val || '', rvc_index: picked?.index_path || '' })
                  }}
                />
                {rvcModels.length === 0 && (
                  <Btn size="sm" variant="text" onClick={() => navigate('/settings?section=voice')}>
                    {t('voice.open_settings')}
                  </Btn>
                )}
              </Row>

              <Row label={t('voice.rvc_f0_method')}>
                <Select
                  aria-label={t('voice.rvc_f0_method')}
                  size="small"
                  style={{ width: 110 }}
                  value={dub.rvc_f0_method}
                  options={F0_METHODS}
                  onChange={rvc_f0_method => updateDub({ rvc_f0_method })}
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
                    value={dub.rvc_pitch}
                    onChange={e => updateDub({ rvc_pitch: Number(e.target.value) }, 'dub:rvcPitch')}
                  />
                  <span className="ac-range-value">{dub.rvc_pitch >= 0 ? `+${dub.rvc_pitch}` : dub.rvc_pitch} st</span>
                </div>
              </Row>
            </>
          )}

          {projectId && (
            <Row stack label={t('voice.preview_clip')}>
              <div className="studio-voice-actions">
                <Btn size="sm" loading={previewBusy} onClick={() => void handlePreviewClip()}>
                  {t('voice.preview_clip')}
                </Btn>
                {previewAudioUrl && <audio controls className="ac-voice-audio" src={previewAudioUrl} />}
                {previewWarnings.map(w => (
                  <small key={w} className="studio-muted">{t(w)}</small>
                ))}
              </div>
            </Row>
          )}
        </>
      )}
    </details>
  )
}
