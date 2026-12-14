"""Exercise config steps and responsive layout against a built frontend."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


def mock(route):
    path = urlparse(route.request.url).path
    if not path.startswith('/api/'):
        return route.continue_()
    if path == '/api/auth/me':
        return route.fulfill(status=401, json={'detail': 'Not authenticated'})
    if path == '/api/games':
        return route.fulfill(json={'items': [{'name': 'Cyberpunk 2077'}]})
    if path in ('/api/hardware', '/api/hardware/selectors'):
        return route.fulfill(json=[
            {'id': 1, 'type': 'CPU', 'name': 'AMD Ryzen 5 5600', 'raw_score': 21000, 'socket': 'AM4'},
            {'id': 2, 'type': 'GPU', 'name': 'GeForce RTX 3060', 'raw_score': 17000},
        ])
    if path.startswith('/api/search-jobs'):
        return route.fulfill(json={'id': 'test-job', 'status': 'completed', 'result': {'options': []}})
    if path in ('/api/listings', '/api/cities'):
        return route.fulfill(json=[])
    return route.fulfill(json={'items': [], 'total': 0, 'categories': []})


class QuietFiles(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # Browser navigated away before finishing a download.


def run(directory, executable):
    with ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietFiles, directory=directory)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=executable)
                page = browser.new_page(has_touch=True)
                page.route('**/*', mock)
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                tabs = ('home', 'search', 'marketplace', 'account',
                        'calculator&scenario=upgrade', 'calculator&scenario=custom',
                        'calculator&scenario=build')
                for width in (320, 360, 390, 768, 1024, 1440):
                    page.set_viewport_size({'width': width, 'height': 900})
                    for tab in tabs:
                        page.goto(f'http://127.0.0.1:{server.server_port}/?tab={tab}')
                        expect(page.locator('#root > *').first).to_be_visible()
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (width, tab)
                    tasks = page.locator('textarea:visible')
                    tasks.fill('DaVinci Resolve и Docker')
                    page.get_by_text('Буду играть', exact=True).click()
                    page.get_by_role('button', name='Продолжить', exact=True).click()
                    expect(page.get_by_role('button', name='Подобрать сборки', exact=True)).to_be_visible()
                    page.get_by_role('navigation', name='Шаги конфигуратора').get_by_role('button', name='Задачи').click()
                    expect(tasks).to_have_value('DaVinci Resolve и Docker')
                    print(width, 'OK', flush=True)
                state = {'cancelled': False}

                def queued_search(route):
                    if route.request.method == 'DELETE':
                        state['cancelled'] = True
                    return route.fulfill(json={'id': 'test-job', 'status': 'cancelled' if state['cancelled'] else 'queued',
                                               'progress': 'Поиск отменён' if state['cancelled'] else 'Поиск в очереди'})

                page.route('**/api/search-jobs**', queued_search)
                page.get_by_role('button', name='Продолжить', exact=True).click()
                page.get_by_role('button', name='Подобрать сборки', exact=True).click()
                expect(page.get_by_text('Поиск в очереди')).to_be_visible()
                page.get_by_role('button', name='Отменить поиск').click()
                expect(page.get_by_role('alert').get_by_text('Поиск отменён.')).to_be_visible()
                page.unroute('**/api/search-jobs**', queued_search)
                print('Queue and cancellation OK', flush=True)
                page.goto(f'http://127.0.0.1:{server.server_port}/?tab=calculator&scenario=upgrade')
                page.get_by_placeholder('Найти процессор').fill('5600')
                page.get_by_role('option', name='AMD Ryzen 5 5600', exact=False).click()
                page.get_by_placeholder('Найти видеокарту').fill('3060')
                page.get_by_role('option', name='GeForce RTX 3060', exact=False).click()
                page.get_by_text('Остальное железо', exact=True).click()
                page.get_by_label('Материнская плата').fill('Неизвестная тестовая плата')
                page.get_by_role('button', name='Продолжить', exact=True).click()
                page.get_by_label('Игры', exact=True).uncheck()
                page.locator('textarea:visible').fill('Docker')
                page.get_by_role('button', name='Продолжить', exact=True).click()
                with page.expect_response(lambda response: response.url.endswith('/api/search-jobs')) as sent:
                    page.get_by_role('button', name='Подобрать апгрейд', exact=True).click()
                assert sent.value.request.post_data_json['kind'] == 'calculate_work'
                payload = sent.value.request.post_data_json['payload']
                assert payload['installed_models']['motherboard'] == 'Неизвестная тестовая плата'
                assert payload.get('current_motherboard_offer_id') is None
                print('Manual motherboard payload OK', flush=True)
                upgrade_url = f'http://127.0.0.1:{server.server_port}/?tab=calculator&scenario=upgrade'
                page.goto(upgrade_url)
                page.get_by_text('Заполнить из отчёта компьютера', exact=False).first.click()
                page.get_by_role('button', name='Вставить текст').click()
                dialog = page.get_by_role('dialog', name='Импорт конфигурации')
                dialog.locator('textarea').fill('{"cpus":[{"name":"Неизвестный CPU"}],"gpus":[{"name":"Неизвестный GPU"}]}')
                dialog.get_by_role('button', name='Заполнить конфигурацию').click()
                expect(dialog).to_be_hidden()
                page.reload()
                assert page.evaluate("JSON.parse(localStorage.getItem('upgradelab-installed-models'))") == {
                    'cpu': 'Неизвестный CPU', 'gpu': 'Неизвестный GPU',
                }
                page.get_by_role('button', name='Продолжить', exact=True).click()
                page.get_by_label('Игры', exact=True).uncheck()
                page.locator('textarea:visible').fill('Docker')
                page.get_by_role('button', name='Продолжить', exact=True).click()
                page.get_by_role('button', name='Подобрать апгрейд', exact=True).click()
                expect(page.get_by_text('Названия сохранены.', exact=False)).to_be_visible()
                print('Unknown hardware import and reload OK', flush=True)
                assert not errors, errors
                browser.close()
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory')
    parser.add_argument('--browser')
    args = parser.parse_args()
    run(args.directory, args.browser)
