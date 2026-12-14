import { gainPresentation } from '../../lib/upgradeResult'
const number=value=>Number(value.toFixed(1)).toLocaleString('ru-RU')
const signed=value=>(value>0?'+':'')+number(value)
export function FpsComparison({result}) {
 const data=gainPresentation(result)
 const comparison=result.fps_result||{}
 const after=comparison.after||comparison.current||{}
 const targetSource=after.result_type==='measured_system_fps'?'в опубликованном тесте':
  after.result_type==='estimated_system_fps'?'по расчётному прогнозу':'по доступным данным'
 return <figure className="fps-chart">
  <figcaption>{data.after == null ? 'FPS текущей системы' : 'FPS до и после апгрейда'}</figcaption>
  {data.delta!==null&&comparison.gain_type&&<div className="fps-chart-change" data-direction={data.delta>0?'up':data.delta<0?'down':'same'}>
   <div><span>{data.title}</span><strong>{Math.abs(data.delta)<=3?'Сопоставимый FPS':<>{signed(data.delta)} FPS{data.percent!==null&&<small> ({signed(data.percent)}%)</small>}</>}</strong></div>
   <p>{number(data.before)} → {number(data.after)} FPS. {data.note}</p>
  </div>}
  {data.delta!==null&&!comparison.gain_type&&<p className="field-hint">Оценки получены разными методами. Сопоставимый прирост не рассчитан.</p>}
  {data.points.map(([label,value],index)=><div className={'fps-chart-row '+(index===1?'fps-chart-upgraded':'')} key={label}><span>{label}</span><meter min="0" max={data.max} value={value} aria-label={`${label}: ${Math.round(value)} FPS`}/><strong>{Math.round(value)} FPS</strong></div>)}
  <div className="fps-chart-axis"><span>0 FPS</span><span>{data.max} FPS</span></div>
  {data.target!==null&&<p>Цель {data.target} FPS{data.targetReached===true?` · достигнута ${targetSource}`:data.targetReached===false?' · пока не достигнута':''}. Значения относятся к источникам и условиям, указанным в подробностях.</p>}
 </figure>
}
