from datetime import datetime
from app.core.price_time import as_naive_utc, db_now, OBSERVATION_SKEW
from typing import Literal
from urllib.parse import urlsplit,parse_qs
from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator
import re
from app.core.stores import STORES, PUBLIC_CATALOG_SOURCES
from app.services.network_policy import NetworkPolicyError, Policy, validate_url

Source = Literal["ozon", "avito", "wb", "yandex", "dns", "citilink", "regard", "oldi", "kns", "xcom", "onlinetrade", "nix", "upgradelab", "e2e4", "compday"]
Category = Literal["CPU", "GPU", "motherboard", "memory", "storage", "psu", "case", "cooler"]
DOMAINS = {key: store["domain"] for key, store in STORES.items()}
LABELS = {key: store["name"] for key, store in STORES.items()}
LABELS["upgradelab"]="Биржа UpgradeLab"


def store_url(source, url):
    try:
        target=validate_url(url,Policy(domains=(DOMAINS[source],)))
        path=urlsplit(target.url).path
        if source=='regard' and re.fullmatch(r'/product/[1-9][0-9]*',path):
            return True
        if source=='e2e4' and re.fullmatch(r'/catalog/item/[1-9][0-9]*/?',path):
            return True
        if source=='kns' and path=='/search.html':
            query=parse_qs(urlsplit(target.url).query,keep_blank_values=False)
            return len(query)==1 and bool(query.get('s_word')) and len(query['s_word'][0])<=300
        return bool(re.search(STORES[source]["product"],path,re.I))
    except (NetworkPolicyError,KeyError,ValueError):
        return False


class OfferInput(BaseModel):
    source: Source
    name: str = Field(min_length=2, max_length=300)
    category: Category
    price_rub: int = Field(gt=0, le=100000000)
    url: str = Field(max_length=2000)
    condition: Literal["new", "used"] = "new"
    observed_at: datetime
    model_name: str | None = Field(default=None, max_length=200)
    attributes: dict = Field(default_factory=dict)
    available: bool = True

    @field_validator("attributes")
    @classmethod
    def typed_attributes(cls, value):
        if 'nvme_2280' in value and type(value['nvme_2280']) is not bool:
            raise ValueError('Параметр nvme_2280 должен быть логическим значением')
        for key in ("capacity_gb", "modules", "watts"):
            if key in value and (type(value[key]) is not int or value[key] <= 0):
                raise ValueError(f"Параметр {key} должен быть положительным целым числом")
        for key in ("sockets", "board_formats", "psu_formats"):
            if key in value and (not isinstance(value[key], list) or not all(isinstance(v, str) for v in value[key])):
                raise ValueError(f"Параметр {key} должен содержать список строк")
        for key in ("socket", "ram_type", "form_factor", "interface"):
            if key in value and not isinstance(value[key], str):
                raise ValueError(f"Параметр {key} должен быть строкой")
        return value

    @field_validator("observed_at")
    @classmethod
    def utc_date(cls, value):
        value = as_naive_utc(value)
        if value is None or value > db_now() + OBSERVATION_SKEW:
            raise ValueError("Дата цены не может быть в будущем")
        return value

    @model_validator(mode="after")
    def correct_store(self):
        if not store_url(self.source, self.url):
            raise ValueError("Ссылка не принадлежит выбранной площадке")
        if self.source != "avito" and self.condition == "used":
            raise ValueError("Б/у предложения поддерживаются для Avito")
        return self


from app.schemas.geography import GeoQuery

class SearchOffers(GeoQuery):
    _catalog_only: bool = PrivateAttr(default=False)
    _catalog_sources: set[str] = PrivateAttr(default_factory=set)
    _deadline: float | None = PrivateAttr(default=None)
    _source_timeout: float | None = PrivateAttr(default=None)
    query: str = Field(default='', max_length=160)
    category: Category | None = None
    sources: list[Source] = Field(default_factory=lambda: list(LABELS), min_length=1, max_length=len(STORES)+1)
    hardware_id: int | None = Field(default=None, gt=0)
    method: Literal["http", "web", "browser", "discovery"] = "http"
    offset: int = Field(default=0, ge=0, le=100000)
    sort: Literal['price', 'expensive', 'newest', 'name'] = 'price'
    min_price: int | None = Field(default=None, gt=0, le=100000000)
    facets: dict[str, list[str]] = Field(default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def browser_batch(self):
        from app.services.catalog_facets import FACET_KEYS
        self.query = self.query.strip()
        if (set(self.facets) - FACET_KEYS or any(len(values) > 20 or any(not 1 <= len(value) <= 80 for value in values)
                                                for values in self.facets.values())):
            raise ValueError('Недопустимые фильтры каталога.')
        if self.min_price and self.max_price and self.min_price > self.max_price:
            raise ValueError('Минимальная цена больше максимальной.')
        if self.catalog_only and (self.method != 'http' or not set(self.sources) <= set(PUBLIC_CATALOG_SOURCES)):
            raise ValueError('В каталоге доступны только подключённые локальные источники.')
        local_browse = self.catalog_only or (self.method == 'http' and set(self.sources) <= {'regard', 'upgradelab'})
        if self.category is None and (not self.catalog_only or not self.query):
            raise ValueError('Выберите категорию или введите название модели.')
        if len(self.query) == 1 or (not self.query and not local_browse):
            raise ValueError('Для поиска укажите минимум два символа.')
        if self.method != "http" and len(set(self.sources)) > 3:
            raise ValueError("Для браузерного поиска выберите не больше трёх площадок за запрос")
        return self


class OfferLink(BaseModel):
    source: Source
    category: Category
    url: str = Field(max_length=2000)
    method: Literal["http", "browser"] = "http"

    @model_validator(mode="after")
    def product_link(self):
        if not store_url(self.source, self.url):
            raise ValueError("Нужна HTTPS-ссылка на товар выбранной площадки")
        return self
