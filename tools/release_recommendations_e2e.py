"""Browser acceptance of the release presentation against fixture API responses."""
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright
from pathlib import Path


BASE = "http://127.0.0.1:5174"
OUT = Path(__file__).resolve().parents[1] / ".artifacts/product-review"
PARTS = [
    {"type": kind, "name": name, "price": price, "price_source": "Регард",
     "availability_evidence": "unknown"}
    for kind, name, price in [
        ("CPU", "Ryzen 5 5600", 10000), ("GPU", "RTX 3060 Ti", 30000),
        ("motherboard", "B550", 9500), ("memory", "DDR4 2×8 ГБ", 10000),
        ("storage", "SSD", 6000), ("psu", "БП", 6500),
        ("case", "Корпус", 4000), ("cooler", "Кулер", 2000),
    ]
]
DETAILS = {
    "hardware": {"CPU":"Ryzen 5 5600","GPU":"RTX 3060 Ti","motherboard":"B550","memory":"DDR4 2×8 ГБ"},
    "retain": [], "replace": [], "budget_remaining": 2000,
    "basis": "target_fps_then_complete_cost", "compatibility":"compatible",
    "limiting_component":"GPU", "gpu_budget_share_pct":38,
}
BUILD = {
    "parts": PARTS, "purchase_state": "verify_offers", "purchase_ready": False,
    "status":"draft", "fps":60, "workload":"gaming", "selection_policy":"target_fps",
    "title":"Цель в бюджете", "total_price":78000,
    "remaining_budget":2000, "compatibility_notes":[],
    "recommendation_details":{**DETAILS,"short_reason":"Цель 60 FPS по прогнозу при меньшей стоимости."},
    "fps_result":{"average_fps":60,"result_type":"estimated_system_fps"},
}


ALTERNATIVE = {
    **BUILD, "variant_key":"fixture-am5", "title":"Больше памяти", "total_price":80000, "remaining_budget":0,
    "parts":[{**part, **{
        "CPU":{"name":"Ryzen 5 7500F","price":13000},
        "motherboard":{"name":"B650","price":10500},
        "memory":{"name":"DDR5 2×16 ГБ","price":8000},
    }.get(part["type"], {})} for part in PARTS],
    "fps":60, "fps_result":{"average_fps":60,"result_type":"estimated_system_fps"},
    "recommendation_details":{
        **DETAILS, "budget_remaining":0, "short_reason":"Больше оперативной памяти: 32 ГБ вместо 16 ГБ.",
        "hardware":{**DETAILS["hardware"],"CPU":"Ryzen 5 7500F","motherboard":"B650","memory":"DDR5 2×16 ГБ"},
        "comparison":{"extra_price":2000,"fps_delta":0,"fps_kind":"estimated_system_fps",
                      "socket":"AM5","base_socket":"AM4"},
    },
}


def run(browser):
    page = browser.new_page()
    page.set_default_timeout(7000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    payloads = []

    def mock(route):
        path = urlparse(route.request.url).path
        if not path.startswith("/api/"):
            return route.continue_()
        if path == "/api/search-jobs":
            payloads.append(route.request.post_data_json)
            return route.fulfill(json={"id":"release-fixture","status":"completed","result":{**BUILD,"alternatives":[BUILD, ALTERNATIVE]}})
        if path == "/api/games":
            return route.fulfill(json={"items":[{"name":"Cyberpunk 2077"}] if "cyber" in route.request.url else [{"name":"Portal 2"}]})
        if path == "/api/calculate":
            payloads.append(route.request.post_data_json)
            package = PARTS[:1] + PARTS[2:4]
            details = {**DETAILS, "retain":["RTX 3060 Ti"], "replace":[part["name"] for part in package]}
            return route.fulfill(json={
                "current_fps":40,"upgraded_fps":60,"target_fps":60,
                "target_reached":True,"upgrade_kind":"platform","upgrade_name":"Комплект AM4",
                "upgrade_parts":package,"avg_price":29500,"alternatives":[],
                "upgrade_price":{"avg_price":29500,"price_source":"Сумма комплектующих","price_origin":"platform_total"},
                "recommendation_details":details,"compatibility_notes":[],
            })
        if path in ("/api/hardware","/api/hardware/selectors"):
            return route.fulfill(json=[
                {"id":1,"type":"CPU","name":"AMD Ryzen 5 5600","socket":"AM4","raw_score":21000},
                {"id":2,"type":"GPU","name":"GeForce RTX 3060 Ti","raw_score":21000},
            ])
        if path.startswith("/api/games/requirements"):
            return route.fulfill(json={"status":"local_ready"})
        return route.fulfill(json=[])

    page.route("**/*", mock)
    for width in (360, 390, 768, 1024, 1440):
        page.set_viewport_size({"width":width,"height":900})
        page.goto(BASE + "/?tab=home")
        expect(page.get_by_role("button",name="Найти комплектующие",exact=True)).to_be_visible()
        page.get_by_role("button",name="Собрать ПК",exact=True).click()
        page.locator("input[name=build_budget]").fill("80000")
        assert page.get_by_role("button",name="Бенчмарки",exact=True).count() == 0
        purchase = page.locator(".builder-form details").filter(has_text="Где покупать")
        purchase.locator("summary").click()
        expect(purchase.get_by_placeholder("Город или регион")).to_be_visible()
        expect(purchase.get_by_text("Оба источника",exact=True)).to_have_count(0)
        purchase.locator("summary").click()
        game = page.get_by_role("combobox",name="Игра",exact=True).filter(visible=True)
        game.fill("Cyber")
        page.get_by_role("option",name="Cyberpunk 2077",exact=True).click()
        if width == 1440:
            page.get_by_role("button",name="Добавить игру",exact=True).click()
            page.get_by_role("combobox",name="Игра 2",exact=True).fill("Portal")
            page.get_by_role("option",name="Portal 2",exact=True).click()
        page.get_by_role("button",name="Подобрать сборки",exact=True).click()
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_text("AM5 вместо AM4",exact=False)).to_be_visible()
        first = dialog.get_by_role("article").first
        expect(dialog.get_by_text("Тот же FPS",exact=False)).to_be_visible()
        expect(dialog.get_by_text("Цена предварительная.",exact=False)).to_be_visible()
        expect(first.get_by_text("Подробнее о подборе",exact=True)).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width in (390, 1440):
            dialog.screenshot(path=str(OUT/f"build-options-{width}.png"))
        expect(first.get_by_role("button",name="Посмотреть состав")).to_be_visible()
        assert payloads[-1]["payload"]["budget"] == 80000
        assert payloads[-1]["payload"]["objective"] == "balanced"
        assert payloads[-1]["payload"]["catalog_only"]
        assert payloads[-1]["payload"]["socket"] == payloads[-1]["payload"]["ram_type"] == "AUTO"
        if width == 1440:
            assert payloads[-1]["payload"]["additional_games"] == ["Portal 2"]
        assert "secondary-btn" in first.get_by_role("button",name="Посмотреть состав").get_attribute("class")
        first.get_by_role("button",name="Посмотреть состав").click()
        expect(page.get_by_role("button",name="Параметры не изменились",exact=True).filter(visible=True)).to_be_disabled()
        page.locator("input[name=build_budget]").fill("81000")
        expect(page.get_by_role("button",name="Подобрать сборки",exact=True)).to_be_enabled()
        expert = page.locator(".build-result").get_by_text("Подробнее о подборе",exact=True)
        expert.focus()
        expert.press("Enter")
        expect(page.locator(".build-result").get_by_text("Варианты, достигшие цели",exact=False)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        result_box = page.locator(".build-result").bounding_box()
        last_child = page.locator(".build-result-main").bounding_box()
        assert result_box and last_child
        if width > 800:
            assert result_box["y"] + result_box["height"] - (last_child["y"] + last_child["height"]) < 45
    page.set_viewport_size({"width":390,"height":844})
    page.goto(BASE + "/?tab=calculator&scenario=upgrade")
    form = page.locator(".upgrade-flow").filter(visible=True)
    form.get_by_role("combobox",name="Процессор",exact=True).fill("5600")
    page.get_by_role("option",name="AMD Ryzen 5 5600",exact=False).click()
    form.get_by_role("combobox",name="Видеокарта",exact=True).fill("3060")
    page.get_by_role("option",name="GeForce RTX 3060 Ti",exact=False).click()
    form.get_by_role("combobox",name="Игра",exact=True).fill("Cyber")
    page.get_by_role("option",name="Cyberpunk 2077",exact=True).click()
    form.get_by_text("Остальное железо", exact=True).click()
    form.get_by_label("Корпус", exact=True).fill("Мой компактный корпус")
    form.get_by_role("button",name="Подобрать апгрейд",exact=True).click()
    result = page.locator(".upgrade-result")
    result.get_by_role("button",name="Посмотреть комплект апгрейда").click()
    expect(result.get_by_role("heading",name="Что купить")).to_be_visible()
    assert payloads[-1]["installed_models"]["case"] == "Мой компактный корпус"
    result.screenshot(path=str(OUT/"upgrade-mobile.png"))
    result.get_by_text("Подробнее о подборе", exact=True).click()
    expect(result.get_by_text("Остаются RTX 3060 Ti.",exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    page.close()


def run_catalog_and_shopping(browser):
    page = browser.new_page(viewport={"width":390,"height":844})
    page.set_default_timeout(7000)
    errors = []
    requests = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value:{writeText: async text => window.copiedList = text}})")
    primary = {
        "id":10,"name":"AMD Ryzen 5 7600 OEM","category":"CPU","source":"regard","source_label":"Регард",
        "origin":"catalog_import","condition":"new","price_rub":15000,"url":"https://www.regard.ru/product/101/test",
        "observed_at":"2026-11-20T10:00:00Z","catalog_specs":{"socket":["AM5"]},"attributes":{"catalog_product":{"brand":"AMD","vendor_code":"100-000001015"}},
    }
    rows = [primary, {**primary,"id":11,"name":"Процессор Ryzen 5 7600 Tray","source":"e2e4","source_label":"e2e4",
                      "price_rub":14000,"url":"https://e2e4online.ru/catalog/item/amd-ryzen-7600-102/"},
            {**primary,"id":12,"name":"AMD Ryzen 5 7600 BOX","url":"https://www.regard.ru/product/103/test"}]

    def mock(route):
        path = urlparse(route.request.url).path
        if path == "/api/shared-builds" and route.request.method == "POST":
            payload=route.request.post_data_json
            assert all("catalog_specs" not in part for part in payload["parts"])
            assert len(payload["parts"])==2
            return route.fulfill(json={"id":"demo"})
        if path == "/api/shared-builds/demo":
            return route.fulfill(json={"created_at":"2026-11-20T10:00:00Z","snapshot":{"parts":[
                {"category":"Выбранный апгрейд","name":"Ryzen 7 5700X","price":17000,"url":"","image_url":""}
            ]}})
        if path == "/api/catalog/categories":
            return route.fulfill(json={"categories":{"CPU":{"count":3,"min_price_rub":14000,"quick_filter":{"key":"socket","values":["AM5"]}}}})
        if path == "/api/offers/search":
            requests.append(route.request.post_data_json)
            return route.fulfill(json={"offers":rows,"diagnostics":{"matched":len(rows)},"facets":{"socket":{"AM5":3},"manufacturer":{"AMD":3}}})
        if path.startswith("/api/"):
            return route.fulfill(json=[])
        return route.continue_()

    page.route("**/*", mock)
    page.goto(BASE + "/?tab=search")
    expect(page.get_by_text("от 14",exact=False)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=str(OUT/"catalog-mobile.png"),full_page=True)
    page.get_by_role("button",name="Процессоры",exact=True).click()
    page.get_by_role("button",name="AM5 3",exact=True).click()
    expect(page.get_by_role("button",name="AM5 3",exact=True)).to_have_attribute("aria-pressed","true")
    assert requests[-1]["facets"] == {"socket":["AM5"]}
    compare = page.get_by_role("button",name="Сравнить цены (2)")
    expect(compare).to_be_visible()
    expect(page.get_by_text("Процессор Ryzen 5 7600 Tray",exact=True)).to_be_visible()
    assert requests[-1]["query"] == "" and requests[-1]["category"] == "CPU"
    assert set(requests[-1]["sources"]) == {"regard","upgradelab","e2e4","compday","xcom","kns"}
    assert requests[-1]["catalog_only"] and requests[-1]["offset"] == 0
    expect(page.get_by_text("AMD Ryzen 5 7600 BOX",exact=True)).to_be_visible()
    compare.click()
    expect(page.get_by_role("dialog").get_by_role("link",name="К предложению")).to_have_count(2)
    expect(page.get_by_role("dialog").get_by_text("e2e4",exact=True)).to_be_visible()
    page.get_by_role("button",name="Закрыть окно").click()
    expect(page.get_by_role("link",name="Открыть e2e4")).to_have_attribute("href","https://e2e4online.ru/")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width":1440,"height":900})
    page.evaluate("scrollTo(0,0)")
    card = page.locator(".catalog-browser .compact-offer").first
    dimensions = card.evaluate("el => [el.offsetHeight, getComputedStyle(el).gridTemplateRows, ...Array.from(el.children, child => [child.className, child.offsetHeight, getComputedStyle(child).gridRow, getComputedStyle(child).gridColumn])]")
    assert dimensions[0] < 190, dimensions
    page.screenshot(path=str(OUT/"catalog-desktop.png"),full_page=True)
    page.get_by_role("button",name="← Все категории").click()
    page.get_by_label("Модель",exact=True).fill("Ryzen 7600")
    page.get_by_role("button",name="Найти комплектующие",exact=True).click()
    expect(page.get_by_role("heading",name="Поиск по каталогу")).to_be_visible()
    assert requests[-1]["category"] is None and requests[-1]["query"] == "Ryzen 7600"
    page.set_viewport_size({"width":390,"height":844})
    page.goto(BASE + "/?tab=calculator&scenario=custom")
    cpu_slot = page.get_by_role("article",name="Процессор",exact=True)
    cpu_slot.get_by_role("button",name="Подобрать",exact=True).click()
    expect(cpu_slot.get_by_role("button",name="Выбрать",exact=True).first).to_be_visible()
    assert cpu_slot.locator(".catalog-offer-buy").first.bounding_box()["width"] > 150
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=str(OUT/"custom-picker-mobile.png"))
    cpu_slot.get_by_role("button",name="Выбрать",exact=True).first.click()
    expect(cpu_slot.get_by_text("Процессор Ryzen 5 7600 Tray",exact=True)).to_be_visible()
    expect(cpu_slot.get_by_role("button",name="Подобрать",exact=True)).to_have_attribute("aria-expanded","false")
    cooler_slot = page.get_by_role("article",name="Кулер",exact=True)
    cooler_slot.get_by_role("button",name="Вставить ссылку",exact=True).click()
    page.get_by_label("Название детали").fill("Кулер из e2e4")
    page.get_by_label("Ссылка на товар (HTTPS)",exact=True).fill("https://e2e4online.ru/")
    page.get_by_role("button",name="Добавить вручную").click()
    page.get_by_text("Список покупок по магазинам").click()
    page.get_by_role("button",name="Скопировать список покупок").click()
    expect(page.get_by_role("status").filter(has_text="Список покупок скопирован")).to_be_visible()
    copied = page.evaluate("window.copiedList")
    assert "14" in copied and "Кулер из e2e4 · Цена не указана" in copied
    assert "Известная часть суммы" in copied
    page.get_by_role("button",name="Поделиться сборкой").click()
    expect(page.get_by_role("status").filter(has_text="Сборка сохранена")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=str(OUT/"shopping-list-mobile.png"), full_page=True)
    page.reload()
    expect(page.get_by_text("Кулер из e2e4",exact=True)).to_be_visible()
    page.goto(BASE+"/?tab=calculator&scenario=custom&shared=demo")
    expect(page.get_by_text("Ryzen 7 5700X",exact=True)).to_be_visible()
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
        browser = playwright.chromium.launch(**({"executable_path": str(edge)} if edge.exists() else {}))
        run(browser)
        run_catalog_and_shopping(browser)
        browser.close()
    print("PASS: 80 000 RUB, purchase state, keyboard expert panel selected result at five widths, platform upgrade on mobile, local category browsing, price comparison, shopping list and draft persistence")
