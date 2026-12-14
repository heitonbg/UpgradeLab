import { request } from './client'

export const createListing = (payload) =>
  request('/api/listings', { method: 'POST', body: payload })
