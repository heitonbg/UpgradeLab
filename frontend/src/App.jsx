import { useConfirm } from './components/ui/useConfirm'
import { HomePage } from './components/HomePage'
import { Modal } from './components/ui/Modal'
import { ListingForm } from './components/marketplace/ListingForm'
import { money as savedMoney } from './lib/savedPrices'
import { Icon } from './components/ui/Icon'
import { NetworkActivity } from './components/ui/LoadingPanel'
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { request } from './api/client'
import { useHardware } from './hooks/useHardware'
import { useListings } from './hooks/useListings'
import { CalculatorSection } from './components/calculator/CalculatorSection'
import { MarketplaceSection } from './components/marketplace/MarketplaceSection'
import { BuildSection } from './components/calculator/BuildSection'
import { AccountBuilds } from './components/saved/AccountBuilds'
import { useSavedBuilds } from './hooks/useSavedBuilds'
import { ResetPassword } from './components/PasswordRecovery'
import { StoreOffers } from './components/StoreOffers'
import { AuthForm, AccountSettings } from './components/AccountPanel'
import { CustomConfigurator } from './components/CustomConfigurator'
import './custom-configurator.css'
import './navigation-overhaul.css'
import './flow-steps.css'

const CatalogPriceAdmin = lazy(() => import('./components/CatalogPriceAdmin').then(module => ({default: module.CatalogPriceAdmin})))

const BenchmarkUpload = lazy(() => import('./components/BenchmarkUpload').then(module => ({default: module.BenchmarkUpload})))

const BenchmarkExplorer = lazy(() => import('./components/BenchmarkExplorer').then(module => ({default: module.BenchmarkExplorer})))

const tabs = [['home','Главная'],['about','О проекте'],['calculator','Подбор ПК'],['search','Поиск комплектующих'],['benchmarks','Бенчмарки'],['benchmark-submit','Отправить замер'],['marketplace','Биржа'],['account','Профиль'],['catalog-admin','Администрирование каталога']]

function NavIcon({ name }) {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">{name==='calculator'?<><rect x="5" y="3" width="14" height="18" rx="2"/><path d="M8 7h8M8 11h2m4 0h2m-8 4h2m4 0h2"/></>:name==='marketplace'?<><path d="M3 9h18l-2-6H5L3 9Zm1 0v12h16V9M8 21v-7h8v7"/></>:<><circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/></>}</svg>
}

export default function App() {
  const [mobileMenu,setMobileMenu]=useState(false)
  const [resetToken,setResetToken]=useState('')
  const [scenario,setScenario] = useState(()=>new URLSearchParams(window.location.search).has('shared')||new URLSearchParams(window.location.hash.slice(1)).has('config')?'custom':['upgrade','custom'].includes(new URLSearchParams(window.location.search).get('scenario'))?new URLSearchParams(window.location.search).get('scenario'):'build')
  const [marketIntent,setMarketIntent] = useState(null)
  const localBuilds = useSavedBuilds()
  const pendingBuild = useRef(null)
  const accountId = useRef(null)
  const [authMode,setAuthMode] = useState('login')
  const [importing,setImporting] = useState(false)
  const [editingListing,setEditingListing] = useState(null)
  const [editingDirty,setEditingDirty] = useState(false)
  const {confirm,confirmation}=useConfirm()
  const closeEditor=async()=>{if(!editingDirty||await confirm({title:'Закрыть без сохранения?',description:'Изменения в объявлении будут потеряны.',cancel:'Продолжить редактирование',action:'Не сохранять'}))setEditingListing(null)}
  const setAccount = useCallback(account=>{
    accountId.current=account?.id??null
    setUser(account);setBuilds([]);setMine([]);setEditingListing(null)
  },[])
  const findOnMarket = intent=>{setMarketIntent(intent||{});setActiveTab('marketplace')}
  const consumeIntent = useCallback(()=>setMarketIntent(null),[])
  const [activeTab,setActiveTab] = useState(()=>{const tab=new URLSearchParams(window.location.search).get('tab');return tab==='configurator'||new URLSearchParams(window.location.search).has('shared')?'calculator':tabs.some(([key])=>key===tab)?tab:'home'})
  useEffect(()=>setMobileMenu(false),[activeTab])
  const urlStateReady = useRef(false)
  const lastUrlState = useRef(null)
  const [searchCategory,setSearchCategory]=useState(null)
  const [customSeed,setCustomSeed]=useState(null)
  const selectSearchOffer=offer=>{
    setCustomSeed({offer})
    startScenario('custom')
  }
  const customizeBuild=build=>{
    setCustomSeed({build})
    startScenario('custom')
  }
  const startScenario=kind=>{setScenario(kind);setActiveTab('calculator')}
  const openSearch=category=>{setSearchCategory(category||null);setActiveTab('search')}
  useEffect(()=>{
    const syncFromHistory=()=>{
      const params=new URLSearchParams(window.location.search)
      const tab=params.get('tab');const nextTab=tabs.some(([key])=>key===tab)?tab:'home'
      const nextScenario=['upgrade','custom'].includes(params.get('scenario'))?params.get('scenario'):'build'
      lastUrlState.current=`${nextTab}:${nextTab==='calculator'?nextScenario:'-'}`
      urlStateReady.current=true
      setActiveTab(nextTab);setScenario(nextScenario)
    }
    window.addEventListener('popstate',syncFromHistory)
    return()=>window.removeEventListener('popstate',syncFromHistory)
  },[])
  useEffect(()=>{const openUpgrade=()=>{setScenario('upgrade');setActiveTab('calculator')};window.addEventListener('upgradelab:open-upgrade',openUpgrade);return()=>window.removeEventListener('upgradelab:open-upgrade',openUpgrade)},[])
  useEffect(()=>{
    const routeKey=`${activeTab}:${activeTab==='calculator'?scenario:'-'}`
    if(lastUrlState.current===routeKey)return
    const url=new URL(window.location.href);url.searchParams.set('tab',activeTab)
    if(activeTab==='calculator')url.searchParams.set('scenario',scenario);else url.searchParams.delete('scenario')
    const method=urlStateReady.current?'pushState':'replaceState'
    window.history[method]({tab:activeTab,scenario},'',url.pathname+url.search+url.hash)
    lastUrlState.current=routeKey
    urlStateReady.current=true
  },[activeTab,scenario])
  const [user,setUser] = useState(null)
  const [authReady,setAuthReady] = useState(false)
  const [canManageCatalog,setCanManageCatalog] = useState(false)
  useEffect(()=>{
    let active=true
    setCanManageCatalog(false)
    if(user) request('/api/admin/catalog-import/status').then(()=>{if(active)setCanManageCatalog(true)}).catch(()=>{})
    return()=>{active=false}
  },[user?.id])
  const [builds,setBuilds] = useState([])
  const [mine,setMine] = useState([])
  const [accountListingLimit,setAccountListingLimit] = useState(5)
  const [notice,setNotice] = useState('')
  const {cpus,gpus,rams,loading:hwLoading,error:hwError} = useHardware((activeTab==='calculator'&&scenario!=='custom') || activeTab==='account')
  const {listings,loading:lstLoading,error:lstError,add:addListing,reload:refreshListings} = useListings(activeTab==='marketplace')
  const loadAccount = useCallback(async()=>{
    const owner=accountId.current
    try { const [saved,own] = await Promise.all([request('/api/builds'),request('/api/my/listings')]);if(owner!==null&&accountId.current===owner){setBuilds(saved);setMine(own)} }
    catch(e) { setNotice(e.message) }
  },[])
  useEffect(()=>{
    const readResetLink=()=>{
      const token=new URLSearchParams(window.location.hash.slice(1)).get('reset_token')
      if(token){setResetToken(token);setActiveTab('account');window.history.replaceState(null,'',window.location.pathname+window.location.search)}
    }
    readResetLink()
    window.addEventListener('hashchange',readResetLink)
    request('/api/auth/me').then(setAccount).catch(e=>{if(e.status!==401)setNotice('Не удалось связаться с сервером. Проверьте запуск backend.')}).finally(()=>setAuthReady(true))
    const expired=()=>{setAccount(null);setActiveTab('account');setNotice('Сеанс завершён. Войдите ещё раз.')}
    window.addEventListener('upgradelab:session-expired',expired)
    return()=>{window.removeEventListener('upgradelab:session-expired',expired);window.removeEventListener('hashchange',readResetLink)}
  },[])
  useEffect(()=>{if(user)loadAccount();else{setBuilds([]);setMine([])}},[user,loadAccount])
  async function saveBuild(result) {
    if(!result?.config)return
    if(!user){pendingBuild.current=result;setAuthMode('login');setActiveTab('account');setNotice('Войдите или зарегистрируйтесь — затем этот результат сохранится в вашем аккаунте.');return}
    try{await request('/api/builds',{method:'POST',body:result.config});await loadAccount();setNotice('Результат сохранён на сервере в вашем аккаунте.')}
    catch(e){setNotice(e.message)}
  }
  async function onAuth(account) {
    setAccount(account);setNotice('Вы вошли в аккаунт.')
    if(pendingBuild.current){
      try{
        await request('/api/builds',{method:'POST',body:pendingBuild.current.config})
        pendingBuild.current=null
        await loadAccount();setNotice('Вы вошли в аккаунт. Результат сохранён на сервере.')
      }catch(e){setNotice(`Вы вошли, но сохранить результат не удалось: ${e.message}. Повторите сохранение в конфигураторе.`)}
    }
  }
  async function importLocalBuilds(){
    if(!user||importing)return
    setImporting(true)
    let count=0
    try{
      for(const build of localBuilds.builds){
        await request('/api/builds',{method:'POST',body:build.config})
        count++
      }
      setNotice(`Создано новых расчётов: ${count}. Исторические локальные снимки оставлены в браузере.`)
    }catch(e){setNotice(`Создано новых расчётов: ${count}. Исходные локальные снимки остались в браузере. ${e.message}`)}
    finally{await loadAccount();setImporting(false)}
  }

  async function updateListing(data) {
    const owner=accountId.current
    await request(`/api/listings/${editingListing.id}`,{method:'PATCH',body:data})
    if(owner!==accountId.current)return
    setEditingListing(null)
    await Promise.all([loadAccount(),refreshListings()])
    setNotice('Объявление обновлено.')
  }
  async function createListing(data){const item=await addListing(data);await loadAccount();return item}
  async function removeListing(id){
    if(!await confirm({title:'Удалить объявление?',description:'Объявление будет удалено из биржи.',action:'Удалить'}))return
    try{await request(`/api/listings/${id}`,{method:'DELETE'});await Promise.all([loadAccount(),refreshListings()]);setNotice('Объявление удалено.')}
    catch(e){setNotice(e.message)}
  }
  async function removeBuild(id){if(!await confirm({title:'Удалить сохранённый расчёт?',description:'Это действие нельзя отменить.',action:'Удалить'}))return;try{await request(`/api/builds/${id}`,{method:'DELETE'});await loadAccount()}catch(e){setNotice(e.message)}}
  async function recalculateSaved(build){await request('/api/builds',{method:'POST',body:build.config});await loadAccount();setNotice('Создан новый расчёт. Историческая сборка сохранена.')}
  async function logout(){try{await request('/api/auth/logout',{method:'POST'});setAccount(null);setNotice('Вы вышли из аккаунта.')}catch(e){setNotice(e.message)}}

  return <div className="app-shell">{confirmation}<NetworkActivity/><div className="workspace"><header className={"site-header"+(mobileMenu?" mobile-menu-open":"")}><a href="?tab=home" className="brand" onClick={e=>{e.preventDefault();setActiveTab('home')}} aria-label="UpgradeLab — главная"><svg width="27" height="30" viewBox="0 0 27 30" fill="none" aria-hidden="true"><path d="M4 4v13a9.5 9.5 0 0 0 19 0V4h-5v13a4.5 4.5 0 0 1-9 0V4H4Z" fill="currentColor"/><path d="M13.5 1v12" stroke="var(--accent-text)" strokeWidth="3"/></svg>Upgrade<span>Lab</span></a><button type="button" className="mobile-menu-toggle" aria-label={mobileMenu?"Закрыть меню":"Открыть меню"} aria-expanded={mobileMenu} aria-controls="site-navigation" onClick={()=>setMobileMenu(value=>!value)}>{mobileMenu?"Закрыть":"Меню"}</button><nav id="site-navigation" className="main-nav" aria-label="Разделы" onClick={()=>setMobileMenu(false)}>{[['calculator','Конфигуратор'],['search','Комплектующие'],['marketplace','Биржа']].map(([key,label])=><button key={key} className={(activeTab===key||(key==='benchmarks'&&activeTab==='benchmark-submit'))?'active':''} aria-current={(activeTab===key||(key==='benchmarks'&&activeTab==='benchmark-submit'))?'page':undefined} onClick={()=>key==='calculator'?startScenario('build'):key==='upgrade'?startScenario('upgrade'):setActiveTab(key)} aria-label={label}>{key==='search'?<><span className="nav-search-full">{label}</span><span className="nav-search-short">Детали</span></>:label}</button>)}</nav><div className="header-account"><button className="account-chip" aria-current={['account','benchmarks','benchmark-submit'].includes(activeTab)?'page':undefined} onClick={()=>{setAuthMode('login');setActiveTab('account')}}><NavIcon name="account"/><span>{user?.name||'Войти'}</span></button>{!user&&authReady&&<button className="text-btn register-link" onClick={()=>{setAuthMode('register');setActiveTab('account')}}>Регистрация</button>}</div></header><main className="content">{notice&&<div className="notice" role="status">{notice}<button aria-label="Закрыть уведомление" onClick={()=>setNotice('')}>×</button></div>}
    {activeTab==='home'&&<HomePage onBuild={()=>startScenario('build')} onUpgrade={()=>startScenario('upgrade')} onSearch={openSearch} onMarketplace={()=>setActiveTab('marketplace')}/>}
    {activeTab==='search'&&<><header className="page-heading"><h1>Комплектующие</h1><p>Выберите категорию или найдите деталь по модели. Цены сравниваются по всем подключённым площадкам.</p></header><StoreOffers key={searchCategory} initialCategory={searchCategory} browseCategories onSelect={selectSearchOffer} selectLabel={offer=>['CPU','GPU'].includes(offer.category)?'К вариантам сборки':'Добавить в сборку'}/></>}
    {activeTab==='benchmarks'&&<><button type="button" className="text-btn benchmark-profile-back" onClick={()=>setActiveTab('account')}>← К профилю</button><Suspense fallback={<p role="status">Загрузка…</p>}><BenchmarkExplorer onAdd={()=>setActiveTab('benchmark-submit')}/></Suspense></>}
    {activeTab==='benchmark-submit'&&<section className="benchmark-submit-page"><button type="button" className="secondary-btn" onClick={()=>setActiveTab('benchmarks')}>← К бенчмаркам</button><header className="page-heading"><p className="eyebrow">Пользовательские измерения</p><h1>Отправить игровой замер</h1><p>Загрузите запись игрового теста, проверьте распознанные данные и отправьте на модерацию.</p></header><Suspense fallback={<p role="status">Загрузка…</p>}><BenchmarkUpload/></Suspense></section>}
    {activeTab==='catalog-admin'&&<Suspense fallback={<p role="status">Загрузка…</p>}><CatalogPriceAdmin/></Suspense>}
    {activeTab==='calculator'&&<div className="configurator-modebar" role="group" aria-label="Режим конфигуратора"><button type="button" data-mode="build" aria-pressed={scenario==='build'} className={scenario==='build'?'active':''} onClick={()=>setScenario('build')}>Подбор ПК</button><button type="button" data-mode="upgrade" aria-pressed={scenario==='upgrade'} className={scenario==='upgrade'?'active':''} onClick={()=>setScenario('upgrade')}>Апгрейд</button><button type="button" data-mode="custom" aria-pressed={scenario==='custom'} className={scenario==='custom'?'active':''} onClick={()=>setScenario('custom')}>Своя сборка</button></div>}
    {activeTab==='calculator'&&scenario==='custom'&&<CustomConfigurator seed={customSeed} onSeedConsumed={()=>setCustomSeed(null)}/>}
    <div className="configurator-stack" hidden={activeTab!=='calculator'}><button type="button" className="text-btn configurator-back" onClick={()=>setActiveTab('home')} aria-label="Назад на главную">← Назад</button><header className="page-heading configurator-heading"><div><p className="eyebrow">Конфигуратор UpgradeLab</p><h1>{scenario==='build'?'Новый ПК. В вашем бюджете.':'Ваш следующий апгрейд'}</h1><p>{scenario==='build'?'Сравните конфигурации под ваши задачи и бюджет.':'Найдите ограничение производительности и решите, что действительно стоит менять.'}</p></div><div className="hero-mark"><Icon name={scenario==='build'?'box':'chip'} size={38}/></div></header>{hwError&&<p className="error">Не удалось загрузить каталог: {hwError.message}</p>}<div className="scenario-switch scenario-tabs" role="group" aria-label="Сценарий подбора"><button className={scenario==='upgrade'?'selected':''} aria-pressed={scenario==='upgrade'} onClick={()=>setScenario('upgrade')}><Icon name="chip" size={23}/><span><strong>У меня есть ПК</strong><small>Найти нужный апгрейд</small></span><Icon name="arrow" size={17}/></button><button className={scenario==='build'?'selected':''} aria-pressed={scenario==='build'} onClick={()=>setScenario('build')}><Icon name="box" size={23}/><span><strong>Собрать с нуля</strong><small>Подобрать весь компьютер</small></span><Icon name="arrow" size={17}/></button></div><div hidden={scenario!=='upgrade'}><CalculatorSection cpus={cpus} gpus={gpus} rams={rams} hardwareLoading={hwLoading} onFindOnMarketplace={findOnMarket} onSaveBuild={saveBuild} active={activeTab==='calculator'&&scenario==='upgrade'} onExit={()=>setActiveTab('home')}/></div><div hidden={scenario!=='build'}><BuildSection onCustomize={customizeBuild} active={activeTab==='calculator'&&scenario==='build'} onSave={saveBuild} onFind={findOnMarket} onExit={()=>setActiveTab('home')}/></div></div>
    {activeTab==='marketplace'&&<><MarketplaceSection ownedIds={mine.map(item=>item.id)} onEdit={setEditingListing} onRetry={refreshListings} listings={listings} loading={lstLoading} error={lstError} onCreate={createListing} onLogin={()=>setActiveTab('account')} user={user} intent={marketIntent} onConsumed={consumeIntent}/></>}
    {activeTab==='account'&&<>{resetToken?<ResetPassword token={resetToken} onDone={message=>{setResetToken('');setAccount(null);setAuthMode('login');setNotice(message)}}/>:!authReady?<div className="panel">Проверяем сеанс…</div>:!user?<AuthForm key={authMode} initialMode={authMode} onAuth={onAuth}/>:<><header className="page-heading"><p className="eyebrow">Личный кабинет</p><h1>{user.name}</h1><p>{user.email}</p></header><div className="account-toolbar"><p>{builds.length} сохранённых расчётов · {mine.length} объявлений</p><div className="result-actions"><button type="button" className="secondary-btn" onClick={()=>setActiveTab('benchmarks')}>Бенчмарки</button>{canManageCatalog&&<button type="button" className="secondary-btn" onClick={()=>setActiveTab('catalog-admin')}>Загрузка прайсов</button>}<button className="secondary-btn" onClick={logout}>Выйти из аккаунта</button></div></div>{localBuilds.builds.length>0&&<section className="panel"><h2>Ранее сохранено в этом браузере</h2><p>Найдено результатов: {localBuilds.builds.length}. Это исторические снимки с неподтверждёнными текущими ценами. Можно создать новые расчёты в аккаунте по их настройкам; исходные снимки останутся в браузере.</p>{localBuilds.builds.map(build=><p className="field-hint" key={build.id}>Историческая стоимость: {savedMoney(build.result?.total_price ?? build.total_price ?? build.result?.avg_price ?? build.avg_price)} · {build.createdAt ? new Date(build.createdAt).toLocaleString('ru-RU') : 'Дата неизвестна'}. Актуальность не подтверждена.</p>)}<button className="secondary-btn" disabled={importing} onClick={importLocalBuilds}>{importing?'Рассчитываем…':'Создать новые расчёты по настройкам'}</button></section>}<div className="account-grid"><AccountBuilds builds={builds} cpus={cpus} gpus={gpus} onFind={findOnMarket} onRemove={removeBuild} onRecalculate={recalculateSaved}/><details className="panel account-list"><summary>Мои объявления <small>{mine.length}</small></summary>{mine.length?mine.slice(0,accountListingLimit).map(item=><div className="account-item" key={item.id}><div><strong>{item.title}</strong><span>{item.price != null ? savedMoney(item.price) : 'Договорная цена'} · {item.condition}</span><small>{new Date(item.created_at).toLocaleDateString('ru-RU')}</small></div><button className="secondary-btn" onClick={()=>setEditingListing(item)}>Редактировать</button><button aria-label="Удалить объявление" onClick={()=>removeListing(item.id)}>Удалить</button></div>):<p className="empty-copy">Ваши объявления появятся здесь после публикации на бирже.</p>}{mine.length>accountListingLimit&&<button type="button" className="secondary-btn account-more" onClick={()=>setAccountListingLimit(limit=>limit+5)}>Показать ещё объявления</button>}</details></div><AccountSettings user={user} onUser={setAccount} onNotice={setNotice}/></>}
    </>}
  {activeTab==='about'&&<section className="page-heading" id="about"><h1>О проекте</h1><p>UpgradeLab помогает подобрать комплектующие и оценить варианты модернизации компьютера.</p><h2 id="sources">Источники данных</h2><p>Цены поступают из загруженных прайс-листов и объявлений пользователей. Источники расчётов производительности указаны в результатах.</p></section>}
  <footer className="project-footer site-footer"><div><strong>UpgradeLab</strong><p>Подбор комплектующих и модернизация ПК</p></div><nav aria-label="Навигация в подвале"><strong>Навигация</strong><button type="button" onClick={()=>startScenario('build')}>Сборка ПК</button><button type="button" onClick={()=>startScenario('upgrade')}>Апгрейд</button><button type="button" onClick={()=>openSearch()}>Каталог</button><button type="button" onClick={()=>setActiveTab('marketplace')}>Биржа</button></nav><nav aria-label="Информация"><strong>Информация</strong><button type="button" onClick={()=>{setActiveTab('about');requestAnimationFrame(()=>document.getElementById('about')?.scrollIntoView())}}>О проекте</button><button type="button" onClick={()=>{setActiveTab('about');requestAnimationFrame(()=>document.getElementById('sources')?.scrollIntoView())}}>Источники данных</button></nav><div className="footer-bottom"><span>© 2026 UpgradeLab</span><span>Цены и наличие уточняйте у продавцов</span></div></footer>
  {editingListing&&<Modal open title="Редактировать объявление" size="lg" onClose={closeEditor}><ListingForm key={editingListing.id} initial={editingListing} onSubmit={updateListing} onCancel={closeEditor} onDirtyChange={setEditingDirty}/></Modal>}
  </main></div></div>
}
