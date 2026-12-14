import test from 'node:test'
import assert from 'node:assert/strict'
import {buildTrust,distinctBuilds,variantHeading} from './buildPresentation.js'
import {compactPart} from './buildPresentation.js'
import {gpuClearanceText, buildFormState} from './buildPresentation.js'
test('changing only resolution is reachable after a completed search',()=>{
 const form={budget:'150000',mode:'1080p_high'}
 const previous=JSON.stringify(form)
 assert.equal(buildFormState(form,previous,0).blockSubmit,false)
 assert.equal(buildFormState(form,previous,2).blockSubmit,true)
 for(const change of [{mode:'4k_high'},{budget:'235000'}]){
  assert.deepEqual(buildFormState({...form,...change},previous,2),{stale:true,blockSubmit:false})
 }
})
test('length clearance never certifies height, thickness or missing dimensions',()=>{
 assert.match(gpuClearanceText({gpu_length_mm:280,case_gpu_limit_mm:370,gpu_clearance_mm:90}),/280.*370.*90/)
 assert.match(gpuClearanceText({missing:['case_gpu_length']}),/не подтверждена/)
 assert.equal(gpuClearanceText({}),null)
})
test('comparison preserves the RTX regional revision', () => {
 assert.equal(compactPart({type:'GPU',name:'GeForce RTX 5090D V2',vram_gb:24},{}),'RTX 5090 D V2, 24 ГБ')
})
test('reference prices remain analytical even with inconsistent readiness flags',()=>assert.equal(buildTrust({status:'complete',purchase_ready:true,prices_confirmed:true,parts:[{price_basis:'reference'}]}).kind,'reference'))
test('missing price confirmation cannot be displayed as verified',()=>assert.equal(buildTrust({status:'complete',purchase_ready:true}).kind,'draft'))
test('complete confirmed purchase receives a factual price-check label',()=>assert.equal(buildTrust({status:'complete',purchase_ready:true,prices_confirmed:true,parts:[]}).kind,'verified'))
test('same full configuration is not offered three times under different titles',()=>{const parts=[{type:'CPU',id:1,price:100},{type:'GPU',id:2,price:200}];assert.equal(distinctBuilds([{parts,title:'A'},{parts:[...parts].reverse(),title:'B'},{parts,title:'C'}]).length,1)})
test('different actual source offers are preserved',()=>assert.equal(distinctBuilds([{parts:[{type:'GPU',offer_id:1,price:100}]},{parts:[{type:'GPU',offer_id:2,price:100}]}]).length,2))
test('value title does not claim an unproven cheapest configuration',()=>assert.equal(variantHeading({variant_key:'value'}),'Цена и возможности'))
import {compatibilityLabel} from './buildPresentation.js'
test('missing dimensions leave the preliminary build without a compatibility alarm',()=>{
 assert.equal(compatibilityLabel({technical_compatibility_confirmed:true,compatibility_status:'unknown'}),null)
 assert.equal(buildTrust({compatibility_status:'unknown',status:'draft'}).label,'Предварительный подбор')
})
test('known incompatibility takes precedence over contradictory readiness',()=>assert.match(compatibilityLabel({technical_compatibility_confirmed:true,compatibility_status:'incompatible'}),/Есть несовместимость/))
test('only explicit compatible evidence gets the checked label',()=>assert.match(compatibilityLabel({technical_compatibility_confirmed:true,compatibility_status:'compatible'}),/характеристикам проверена/))
import {buildMetric,buildTargetSummary} from './buildPresentation.js'
test('developer preset stays separate from a forecast for the selected PC',()=>{
 const details={reference_status:'unknown',game_requirements:[{target_resolution:'1080p',target_fps:60,target_preset:'balanced'}]}
 const choice={recommendation_details:details,fps_result:{result_type:'gpu_reference_only'}}
 assert.match(buildTargetSummary(choice,60),/неполное.*1080p.*balanced.*60 FPS.*не подтверждён/i)
 details.reference_status='below'
 assert.match(buildTargetSummary(choice,60),/ниже рекомендован/i)
 details.reference_status='meets_reference'
 assert.match(buildTargetSummary({...choice,mode:'4k_high'},60),/4K High.*1080p.*не подтверждён/i)
})
test('a range crossing the target cannot confirm it even with an optimistic legacy flag', () => {
 const choice = {fps:130, fps_outlook:{minimum:75,maximum:180}, target_reached_by_model:true}
 assert.match(buildTargetSummary(choice,120),/75–180.*130.*не подтверждена/)
})
test('a model estimate and a range crossing the target are displayed separately', () => {
 const choice = {fps:130, fps_outlook:{minimum:75,maximum:180},
  fps_result:{result_type:'estimated_system_fps',average_fps:130,technical_details:{status:'legacy_profile_estimate'}}}
 assert.match(buildMetric(choice).value,/130/)
 assert.match(buildTargetSummary(choice,120),/75–180.*не подтверждена/)
})
test('the upper end of a range is not a central estimate', () => {
 const choice = {fps_outlook:{minimum:75,maximum:180}, target_reached_by_model:true}
 assert.match(buildTargetSummary(choice,120),/75–180.*не подтверждена/)
})
test('CPU work displays the existing hardware proxy instead of a hidden game forecast',()=>{const metric=buildMetric({workload:'cpu_work',selection_score:21000,fps:999});assert.equal(metric.label,'CPU Mark');assert.equal(metric.kind,'cpu');assert.match(metric.value,/21/);assert.ok(!metric.value.includes('999'))})
test('missing CPU work score never falls back to unrelated FPS',()=>assert.equal(buildMetric({workload:'cpu_work',fps:999}).value,'Нет данных'))
test('gaming still displays the given FPS range',()=>assert.equal(buildMetric({fps:63,fps_outlook:{minimum:45,maximum:70}}).value,'45–70'))
test('one adaptive system measurement is shown without a second engine value',()=>{const metric=buildMetric({fps:900,fps_result:{result_type:'measured_system_fps',average_fps:179.13,result_label:'FPS по тесту'}});assert.equal(metric.kind,'system_fps');assert.equal(metric.value,'179');assert.equal(metric.label,'FPS по тесту');assert.match(metric.note,/не повторный тест/);assert.ok(!metric.value.includes('900'))})
test('external GPU-only evidence stays separate from whole-system FPS',()=>{const metric=buildMetric({fps:null,fps_result:{result_type:'gpu_reference_only',average_fps:null,gpu_oriented_fps:325,result_label:'Ориентир FPS видеокарты'}});assert.equal(metric.kind,'gpu_oriented');assert.equal(metric.label,'Ориентир FPS видеокарты');assert.equal(metric.value,'~325');assert.match(metric.note,/не FPS полной системы/)})
test('adaptive estimate is marked as an estimate, not a measured run',()=>{const metric=buildMetric({fps_result:{result_type:'estimated_system_fps',average_fps:94.8,confidence_label:'ограниченный ориентир'}});assert.equal(metric.value,'~95');assert.equal(metric.label,'Прогноз FPS');assert.equal(metric.note,'ограниченный ориентир')})
test('profile frame-time forecasts round to whole FPS for comparison',()=>{
 const metric=average_fps=>buildMetric({fps_result:{result_type:'estimated_system_fps',average_fps,technical_details:{method:'profile_frame_time_v1'}}})
 assert.equal(metric(44.7).value,'~45')
 assert.equal(metric(44.9).value,'~45')
})
test('work assembly presents actual VRAM ahead of synthetic marks', () => {
 const metric=buildMetric({workload:'cpu_work', selection_score:28678, work_assessment:{vram_gb:16, ram_gb:32}})
 assert.equal(metric.label,'Видеопамять')
 assert.equal(metric.value,'16 ГБ')
})
test('build target uses the adaptive system result, not the legacy interval',()=>assert.match(buildTargetSummary({fps:900,fps_outlook:{minimum:900,maximum:950},fps_result:{result_type:'estimated_system_fps',average_fps:94.8}},120),/около 95 FPS.*не хватает 25 FPS/))
test('GPU-only build result does not claim a system FPS target',()=>assert.match(buildTargetSummary({fps_result:{result_type:'gpu_reference_only',gpu_oriented_fps:325}},60),/FPS всей системы не проверен/))
test('unavailable adaptive result never falls back to an unrelated legacy FPS field',()=>{const metric=buildMetric({fps:240,fps_result:{result_type:'unavailable'}});assert.equal(metric.kind,'unavailable');assert.equal(metric.value,'—');assert.equal(metric.label,'Оценка недоступна')})

test('experimental CPU and GPU scenario is visible but never treated as measured system FPS',()=>{const result={result_type:'gpu_reference_only',average_fps:null,gpu_oriented_fps:120,requirements_anchored_estimate:{available:true,scenario_fps:105,scenario_fps_sensitivity_range:[80,130]}};const metric=buildMetric({fps_result:result});assert.equal(metric.kind,'experimental_scenario');assert.ok(metric.value.startsWith('~105 (80'));assert.equal(metric.kind,'experimental_scenario');assert.ok(buildTargetSummary({fps_result:result},120).length>0)})
test('catalog fallback remains a GPU reference and exposes its cross-game population spread',()=>{const metric=buildMetric({fps_result:{result_type:'gpu_reference_only',average_fps:null,gpu_oriented_fps:87,gpu_reference_range:[31,142],gpu_reference_range_type:'catalog_game_population_percentiles_not_prediction_interval',technical_details:{status:'catalog_gpu_reference_only'},requirements_anchored_estimate:{available:false},confidence_label:'Общий ориентир GPU по каталогу'}});assert.equal(metric.kind,'gpu_oriented');assert.equal(metric.value,'~87');assert.match(metric.label,/Широкий GPU-ориентир/);assert.match(metric.note,/[Рр]азброс центральных 80% игр/)})
test('nearest same-game GPU anchor is presented as GPU-only evidence',()=>{const metric=buildMetric({fps_result:{result_type:'gpu_reference_only',average_fps:null,gpu_oriented_fps:360,result_label:'Ближайшая GPU-опора той же игры',technical_details:{status:'external_model_nearest_anchor_fallback'},confidence_label:'Это точка другой видеокарты, а не прогноз выбранной системы.'}});assert.equal(metric.kind,'gpu_oriented');assert.equal(metric.label,'Ближайшая GPU-опора той же игры');assert.match(metric.note,/не прогноз выбранной системы/)})
