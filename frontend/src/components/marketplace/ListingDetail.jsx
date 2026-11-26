import { listingPrice } from '../../lib/marketplace'
import { technicalText, deliveryText, SPEC_FIELDS } from '../../lib/listingDetails'
import { contactPreview } from '../../lib/contacts'
import { ListingPhoto } from './ListingPhoto'
import { CategoryImage } from '../CategoryImage'

const catalogLabels = {
  model: 'Модель', socket: 'Сокет', vram: 'Видеопамять, ГБ', watts: 'Мощность, Вт',
  ram_type: 'Тип памяти', capacity_gb: 'Объём, ГБ', interface: 'Интерфейс',
  form_factor: 'Форм-фактор', cooling_class: 'Класс охлаждения',
}
const publicationLabels = {active:'Активно', sold:'Продано', withdrawn:'Снято с публикации'}
const availabilityLabels = {
  seller_declared:'Продавец заявил наличие и цену',
  expired:'Сведения продавца устарели',
  not_confirmed:'Наличие не подтверждено',
  not_available:'Сейчас недоступно',
}
const date = value => value && !Number.isNaN(Date.parse(value))
  ? new Date(value).toLocaleDateString('ru-RU', {day:'numeric', month:'long', year:'numeric'}) : null

function Specifications({ rows }) {
  return <dl>{rows.map(([label, value]) => <div key={label}>
    <dt>{label}</dt><dd>{Array.isArray(value) ? value.join(', ') : String(value)}</dd>
  </div>)}</dl>
}

export function ListingDetail({ listing, owned, onEdit, onShare, shareMessage }) {
  const price = listingPrice(listing)
  const contact = contactPreview(listing.contact, listing.contact_type || undefined).contact
  const assessment = listing.technical_assessment
  const catalog = Object.entries(assessment?.catalog_fields || {})
    .filter(([key, value]) => catalogLabels[key] && value != null)
    .map(([key, value]) => [catalogLabels[key], value])
  const declared = (SPEC_FIELDS[listing.category] || [])
    .filter(([key]) => listing.characteristics?.[key] != null &&
      (assessment?.catalog_fields?.[key] == null || String(assessment.catalog_fields[key]) !== String(listing.characteristics[key])))
    .map(([key, label]) => [label, listing.characteristics[key]])
  const exchange = listing.listing_type === 'exchange'
  const published = date(listing.created_at)
  const updated = date(listing.updated_at)
  const reported = date(listing.availability_confirmed_at)
  const active = !listing.publication_status || listing.publication_status === 'active'

  return <div className="listing-detail">
    <div className="listing-detail-overview">
      <div className="listing-detail-media">
        {listing.photo_url ? <ListingPhoto src={listing.photo_url} alt={listing.title} zoom/>
          : <CategoryImage category={listing.category} label/>}
      </div>
      <section className="listing-detail-summary" aria-label="Цена и контакт">
        <div className="listing-detail-meta">
          {listing.condition && <span className="condition-badge">{listing.condition}</span>}
          <span>{publicationLabels[listing.publication_status] || 'Активно'}</span>
        </div>
        <strong className="listing-detail-amount">{exchange ? 'Обмен'
          : price === null ? 'Цена по договорённости' : price.toLocaleString('ru-RU') + ' ₽'}</strong>
        {exchange && listing.exchange_for && <p>Обмен на {listing.exchange_for}</p>}
        <p className="listing-detail-availability">{availabilityLabels[listing.seller_availability] || 'Наличие не подтверждено'}{reported && ' · ' + reported}</p>
        <div className="listing-detail-location">
          <strong>{listing.city_label || 'Город не указан'}</strong>
          <p>{deliveryText(listing.delivery)}</p>
          {listing.delivery?.terms && <p>{listing.delivery.terms}</p>}
          {Object.keys(listing.delivery?.city_labels || {}).length > 0 && <p>{Object.values(listing.delivery.city_labels).join(', ')}</p>}
        </div>
        <div className="listing-detail-actions">
          {active && contact && <a className="primary-btn" href={contact.href}
            target={contact.href.startsWith('https:') ? '_blank' : undefined}
            rel={contact.href.startsWith('https:') ? 'noopener noreferrer' : undefined}>{contact.label}</a>}
          {active && !contact && listing.contact && <p className="listing-detail-contact">{listing.contact}</p>}
          <button type="button" className="secondary-btn" onClick={onShare}>Поделиться</button>
          {owned && <button type="button" className="secondary-btn" onClick={onEdit}>Редактировать</button>}
        </div>
        {listing.seller_name && <p className="field-hint">Продавец · {listing.seller_name}</p>}
        {shareMessage && <p role="status" className="listing-share-toast">{shareMessage}</p>}
      </section>
    </div>
    {listing.description && <section><h3>Описание</h3><p className="listing-detail-description">{listing.description}</p></section>}
    <details className="listing-detail-specs">
      <summary>Характеристики и совместимость</summary>
      <p className="field-hint">{technicalText(assessment)}</p>
      {catalog.length > 0 && <section><h4>По данным каталога</h4><Specifications rows={catalog}/></section>}
      {declared.length > 0 && <section><h4>Со слов продавца</h4><Specifications rows={declared}/></section>}
      {assessment?.missing?.length > 0 && <p className="field-hint">{assessment.missing.join(' · ')}</p>}
      {assessment?.contradictions?.length > 0 && <ul>{assessment.contradictions.map(note => <li key={note}>{note}</li>)}</ul>}
    </details>
    {(published || updated) && <footer className="listing-detail-dates">
      {published && <span>Опубликовано {published}</span>}
      {updated && updated !== published && <span>Обновлено {updated}</span>}
    </footer>}
  </div>
}
