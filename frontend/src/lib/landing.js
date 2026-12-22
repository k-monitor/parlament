// The server's own rendering of the page the reader landed on.
//
// The backend sends every page with its content already inside `#app` as plain
// HTML (backend app/og.py) — the speech's text, the sitting's running order, the
// member's details. Mounting the app wipes it, which is right as long as the app
// then draws the same page better. When it cannot (a script or an API request
// fails), an error message must not be what replaces text that was already there:
// that is a worse page for a reader, and for a search engine it is the *same*
// page 600 000 times over — "duplicate" is what Google called them.
//
// So the text is kept here, and the first failed StateBlock on that same address
// puts it back under its message.

let html = ''
let path = ''
let owner = null

// Call before the app mounts. Returns whether there was anything to keep.
export function keepLanding() {
  const body = document.querySelector('#app > article')
  html = body ? body.outerHTML : ''
  path = location.pathname
  return !!html
}

// The kept HTML, for one claimant at a time and only on the address it is of.
// It is this server's own output, escaped there (og.py `_esc`) and read back from
// the document it arrived in, so it is as safe to show again as it was the first
// time.
export function claimLanding(who, at) {
  if (!html || at !== path || (owner && owner !== who)) return ''
  owner = who
  return html
}

export function releaseLanding(who) {
  if (owner === who) owner = null
}
