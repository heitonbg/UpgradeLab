import { fpsChartData } from './fpsChart.js'

export function upgradePrice(result) {
 const quote=result.upgrade_price||{}
 const valid=value=>typeof value==='number'&&Number.isFinite(value)&&value>0
 const amount=valid(quote.avg_price)?quote.avg_price:valid(result.avg_price)?result.avg_price:null
 return {visible:Boolean(result.upgrade_name),amount,quote:{...quote,avg_price:amount}}
}

export function gainPresentation(result) {
 const before=result.fps_result?.current?.average_fps??result.current_fps
 const after=result.fps_result?.after?.average_fps??result.upgraded_fps
 const data=fpsChartData(before,after,result.target_fps)
 const targetReached=typeof result.target_reached==='boolean'?result.target_reached:null
 const assessed=after??before
 const shortfall=targetReached===false&&data.target!==null&&Number.isFinite(assessed)&&assessed<data.target
  ?Number((data.target-assessed).toFixed(2)):null
 const type=result.fps_result?.gain_type
 return {...data,before,after,targetReached,shortfall,title:type?'Изменение после апгрейда':'Разница оценок',
  note:type==='measured_comparison'?'Сопоставление опубликованных тестов одной серии.':type?
   'Обе оценки рассчитаны одной моделью; это не измерение в игре.':
   'Разные методы оценки: процент приблизительный, реальный прирост может отличаться.'}
}
