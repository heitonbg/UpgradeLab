import { publicSourceIds } from '../lib/publicSources'
import { runSearch } from './searchJobs'

export const calculateUpgrade = (payload, options) =>
  runSearch('calculate', {...payload, price_sources: publicSourceIds(payload.price_sources)}, {...options, withSelection: true})
