// The archive index (SEO-11): which by-cycle lists there are, and where each one is.
// The browse pages, the hub and the footer of every list ask for the same small
// document, so it is fetched once per visit.
import { api } from '../api.js'

let inflight = null
export function loadArchiveIndex() {
  inflight ??= api.archive().then((r) => r.kinds).catch((e) => {
    inflight = null // let the next page try again
    throw e
  })
  return inflight
}
