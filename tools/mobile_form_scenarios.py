import json,re,os
from pathlib import Path
from urllib.parse import parse_qs,urlparse
from playwright.sync_api import sync_playwright,expect
out=Path(__file__).resolve().parents[1]/'.artifacts/mobile-audit';out.mkdir(exist_ok=True)
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=(r'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe' if os.name=='nt' else None),headless=True)
 page=b.new_page(has_touch=True);errors=[];auth=True;page.on('pageerror',lambda e:errors.append(str(e)))
 hw=[{'id':1,'name':'AMD Ryzen 5 5600','type':'CPU','raw_score':21500,'normalized_score':50,'socket':'AM4'},{'id':2,'name':'GeForce RTX 3060 Ti','type':'GPU','raw_score':20210,'normalized_score':60}]
 queries=[]
 build_requests=[]
 offer_requests=[]
 build_parts=[{'type':kind,'name':name,'price':10000} for kind,name in (
  ('CPU','AMD Ryzen 5 5600'),('GPU','GeForce RTX 3060 Ti'),('motherboard','Плата AM4'),
  ('memory','Память DDR4'),('storage','SSD'),('psu','Блок питания'),
  ('case','Совместимый корпус'),('cooler','Кулер'))]
 listing={'id':1,'title':'GeForce RTX 3060 Ti очень длинное название видеокарты','price':'30000','category':'GPU','condition':'Б/У','description':'Описание тестового объявления','created_at':'2026-11-16T10:00:00Z','publication_status':'active','owner_id':1,'seller_id':1,'listing_type':'sale'}
 def mock(route):
  path=urlparse(route.request.url).path
  if not path.startswith('/api/'):return route.continue_()
  if path=='/api/auth/me':return route.fulfill(status=200 if auth else 401,json={'id':1,'name':'Тестовый пользователь','email':'test@example.invalid'} if auth else {'detail':'Not authenticated'})
  if path in ('/api/hardware','/api/hardware/selectors'):return route.fulfill(json=hw)
  if path in ('/api/listings','/api/my/listings'):return route.fulfill(json=[listing])
  if path=='/api/cities':
   return route.fulfill(json=[{'city_id':'kem','name':'Кемерово','region':'Кузбасс'}])
  if path=='/api/offers/search':
   body=route.request.post_data_json
   offer_requests.append(body)
   return route.fulfill(json={'offers':[],'diagnostics':{'reason':'filtered' if body['city_id'] else 'no_matches'},
     'sources':[{'source':'regard','label':'Регард','catalog_result':'catalog_empty'},
                {'source':'upgradelab','label':'Биржа','matched_count':0}]})
  if path=='/api/games':
   queries.append(parse_qs(urlparse(route.request.url).query).get('q',[''])[0])
   return route.fulfill(json={'items':[{'name':'Cyberpunk 2077'}]})
  if path=='/api/search-jobs' and route.request.method=='POST':
   body=route.request.post_data_json
   build_requests.append(body)
   return route.fulfill(json={'id':'fixture-build','status':'completed','result':{
    'title':'Игровая сборка','status':'draft','purchase_ready':False,
    'budget_unlimited':body['payload']['budget'] is None,
    'remaining_budget':None if body['payload']['budget'] is None else body['payload']['budget']-80000,
    'workload':body['payload']['workload'],
    'total_price':80000,'parts':build_parts,'compatibility_notes':[],'alternatives':[]}})
  if path=='/api/builds':return route.fulfill(json=[{'id':1,'created_at':'2026-11-16T10:00:00Z','config':{'scenario':'build','game':'CS2','mode':'1080p_low'},'result':{'parts':[{'type':'CPU','name':hw[0]['name']},{'type':'GPU','name':hw[1]['name']}],'total_price':80000,'fps':150,'status':'draft'}}])
  return route.fulfill(json={'items':[],'total':0,'status':'local_ready'})
 page.route('**/*',mock)
 def check(name):
  assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),name
  page.screenshot(path=str(out/name),full_page=True)
 for width,height in ((320,640),(390,844)):
  page.set_viewport_size({'width':width,'height':height})
  page.goto('http://127.0.0.1:5174/?tab=search')
  page.get_by_role('button',name='Открыть меню').tap()
  navigation = page.get_by_role('navigation', name='Разделы')
  expect(navigation.get_by_role('button',name='Комплектующие')).to_have_text('КомплектующиеДетали')
  assert navigation.get_by_role('button').evaluate_all(
   "(buttons) => buttons.every(b => getComputedStyle(b).whiteSpace === 'nowrap' && b.scrollWidth <= b.clientWidth)")
  page.get_by_role('button',name='Закрыть меню').tap()
  page.get_by_role('button',name='Видеокарты',exact=True).tap()
  model=page.locator('.store-offers input[maxlength="160"]')
  model.fill('RTX 3070')
  page.get_by_text('Город, доставка и цена',exact=True).click()
  page.locator('.store-offers').get_by_placeholder('Город или регион').fill('Кемерово')
  page.get_by_role('option',name='Кемерово',exact=False).click()
  page.get_by_role('button',name='Найти комплектующие',exact=True).click()
  page.get_by_role('button',name='Искать во всех городах без ограничения цены').click()
  expect(page.locator('.offer-results')).to_be_visible()
  local,wide=offer_requests[-2:]
  assert (local['geo_mode'],wide['geo_mode'])==('local','all')
  assert local['query']==wide['query'] and set(local['sources'])==set(wide['sources'])=={'regard','upgradelab','e2e4','compday','xcom','kns'}
  model.fill('RTX 5060')
  expect(page.locator('.offer-results')).to_have_count(0)
  page.goto('http://127.0.0.1:5174/?tab=benchmarks');submit=page.get_by_role('button',name='Отправить свой бенчмарк',exact=True);expect(submit).to_be_visible();assert submit.bounding_box()['y']<400;submit.click();expect(page).to_have_url('http://127.0.0.1:5174/?tab=benchmark-submit')
  page.goto('http://127.0.0.1:5174/?tab=calculator&scenario=build')
  queries.clear()
  game=page.get_by_role('combobox',name='Игра',exact=True).filter(visible=True)
  game.click()
  expect(page.get_by_role('listbox',name='Игра')).to_have_count(0)
  game.fill('Cy')
  page.wait_for_timeout(420)
  assert not queries,queries
  expect(page.get_by_role('listbox',name='Игра')).to_have_count(0)
  game.press_sequentially('ber',delay=40)
  page.wait_for_function('document.querySelector("[aria-label=Игра][aria-expanded=true]") !== null')
  expect(page.get_by_role('listbox',name='Игра')).to_have_attribute('aria-busy','false')
  assert queries==['cyber'],queries
  page.get_by_role('option',name='Cyberpunk 2077',exact=True).tap()
  expect(game).to_have_value('Cyberpunk 2077')
  page.get_by_role('button',name='Подобрать сборки',exact=True).click()
  expect(page.get_by_role('dialog')).to_be_visible()
  expect(page.get_by_role('button',name='Посмотреть состав')).to_be_visible()
  assert build_requests[-1]['kind']=='assemble'
  assert build_requests[-1]['payload']['game']=='Cyberpunk 2077'
  assert build_requests[-1]['payload']['budget'] is None
  assert build_requests[-1]['payload']['case_style']=='any'
  page.get_by_role('button',name='Посмотреть состав').click()
  expect(page.get_by_role('complementary',name='Итоговая сборка')).to_be_visible()
  expect(page.locator('.build-result').get_by_text('Совместимый корпус',exact=True)).to_be_visible()
  check(f'form-{width}-build-result.png')
  page.reload()
  page.locator('input[name=build_budget]').fill('120000')
  expect(page.get_by_role('combobox',name='Игра',exact=True).filter(visible=True)).to_have_value('')
  check(f'form-{width}-build.png')
  page.get_by_text('Расширенные настройки',exact=False).filter(visible=True).first.click()
  expect(page.get_by_role('combobox',name='Фиксированный CPU')).to_be_visible()
  check(f'form-{width}-build-advanced.png')
  expect(page.get_by_role('button',name='Подобрать сборки',exact=True)).to_be_visible()
  page.goto('http://127.0.0.1:5174/?tab=calculator&scenario=upgrade')
  page.get_by_placeholder('Найти процессор',exact=True).fill('5600');expect(page.get_by_role('option',name=re.compile('AMD Ryzen 5 5600'))).to_be_visible()
  box=page.get_by_role('listbox').bounding_box();assert box['x']>=0 and box['x']+box['width']<=width
  page.get_by_role('option',name=re.compile('AMD Ryzen 5 5600')).click()
  page.get_by_placeholder('Найти видеокарту',exact=True).fill('3060');page.get_by_role('option',name=re.compile('GeForce RTX 3060 Ti')).click()
  upgrade_game=page.get_by_role('combobox',name='Игра',exact=True).filter(visible=True)
  upgrade_game.fill('cyber')
  page.get_by_role('option',name='Cyberpunk 2077',exact=True).tap()
  expect(upgrade_game).to_have_value('Cyberpunk 2077')
  expect(page.get_by_role('button',name='Подобрать апгрейд',exact=True)).to_be_visible()
  check(f'form-{width}-upgrade.png')
  page.goto('http://127.0.0.1:5174/?tab=marketplace');page.get_by_role('button',name='Разместить объявление').click()
  dialog=page.get_by_role('dialog');expect(dialog).to_be_visible();page.wait_for_timeout(300);box=dialog.bounding_box();assert box['x']>=0 and box['y']>=0 and box['width']<=width and box['y']+box['height']<=height+1
  check(f'form-{width}-new-listing.png');page.get_by_role('button',name='Закрыть окно',exact=True).click();expect(dialog).not_to_be_visible();assert page.evaluate('getComputedStyle(document.body).overflow')!='hidden'
  page.goto('http://127.0.0.1:5174/?tab=account');page.locator('.saved-account-build > summary').click();check(f'form-{width}-saved-build-details.png')
  page.get_by_text('Мои объявления', exact=False).click()
  page.get_by_role('button',name='Редактировать',exact=True).click();expect(page.get_by_role('dialog')).to_be_visible();check(f'form-{width}-edit-listing.png');page.get_by_role('button',name='Закрыть окно',exact=True).click()
  page.get_by_role('button',name='Бенчмарки',exact=True).click()
  expect(page.get_by_role('heading',name='Бенчмарки',exact=True)).to_be_visible()
  page.get_by_role('button',name='← К профилю',exact=True).click()
  expect(page.get_by_text('Мои объявления',exact=False)).to_be_visible()
  auth=False;page.goto('http://127.0.0.1:5174/?tab=account');expect(page.get_by_placeholder('mail@example.com')).to_be_visible();check(f'form-{width}-login.png')
  page.locator('.auth-tabs').get_by_role('button',name='Регистрация',exact=True).click();expect(page.get_by_placeholder('Ваше имя')).to_be_visible();check(f'form-{width}-register.png');auth=True
 page.set_viewport_size({'width':1440,'height':900})
 page.goto('http://127.0.0.1:5174/?tab=home')
 page.get_by_role('button',name='Собрать ПК',exact=True).click()
 page.locator('input[name=build_budget]').fill('80000')
 page.get_by_role('checkbox',name='Буду играть',exact=True).uncheck()
 page.get_by_role('textbox',name='Задачи и программы',exact=True).filter(visible=True).fill('Docker и виртуальные машины')
 expect(page.get_by_role('combobox',name='Игра',exact=True).filter(visible=True)).to_have_count(0)
 page.get_by_role('button',name='Подобрать сборки',exact=True).click()
 expect(page.get_by_role('button',name='Посмотреть состав')).to_be_visible()
 desktop=build_requests[-1]['payload']
 assert desktop['budget']==80000 and desktop['purpose']=='programming'
 assert desktop['workload']=='cpu_work' and desktop['task_description']=='Docker и виртуальные машины'
 page.get_by_role('button',name='Посмотреть состав').click()
 expect(page.get_by_role('complementary',name='Итоговая сборка')).to_be_visible()
 check('form-1440-work-build-result.png')
 assert not errors,errors
 print('PASS: gaming build submission and selection, desktop work build from home, upgrade form touch selection, selectors within viewport, new/edit listing modals, scroll restored, saved build details, login/register; 320/390; fixture API only')
 b.close()
