import { Select } from '../ui/Select'
import { useState } from 'react'
import { PUBLIC_SOURCES } from '../../lib/publicSources'

export function PurchaseSources({ value, onChange }) {
  return <fieldset className="purchase-source-options">
    <legend>Источники</legend>
    {PUBLIC_SOURCES.map(([id, label]) => <label className="checkbox-label" key={id}>
      <input type="checkbox" checked={value.includes(id)} onChange={event => onChange(
        event.target.checked ? [...value, id] : value.filter(source => source !== id)
      )}/><span>{label}</span>
    </label>)}
  </fieldset>
}
export function FlowSteps({ labels, step, onBack }) {
  return <nav className="flow-steps" aria-label="Шаги конфигуратора">
    {labels.map((label, index) => <button key={label} type="button"
      aria-current={index === step ? 'step' : undefined} disabled={index >= step}
      onClick={() => onBack(index)}><span className="step-number">{index + 1}</span> {label}</button>)}
  </nav>
}

const popular = [30, 60, 75, 90, 120, 144, 165, 200, 240, 300]

export function TargetFps({ value, onChange }) {
  const [custom, setCustom] = useState(!popular.includes(Number(value)))
  return <>
    <label>Желаемый FPS<Select value={custom ? 'custom' : String(value)}
      onChange={event => {
        setCustom(event.target.value === 'custom')
        onChange(event.target.value === 'custom' ? '' : event.target.value)
      }}>
      {popular.map(fps => <option key={fps} value={fps}>{fps} FPS</option>)}
      <option value="custom">Другое</option>
    </Select></label>
    {custom && <label>Своё значение FPS<input required type="number" min="1" max="1000"
      value={value} onChange={event => onChange(event.target.value)}/></label>}
  </>
}
