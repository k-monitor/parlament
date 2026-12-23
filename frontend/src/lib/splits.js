import { store } from '../store.js'

// Whether the site shows the governing side's divisions (SPL) at all: the operator
// can switch off the analysis and every mark leading to it (PARLAMONITOR_SPLITS_UI).
export const splitsShown = () => store.featureEnabled('government_splits')

// What a flagged roll call's mark says: how each governing group divided on it
// ("TISZA: 45 igen, 67 nem, 22 tartózkodás").
export function splitHint(t, groups) {
  return (groups || []).map((g) => t('splits.hint.plenary',
    { name: g.name, yes: g.yes, no: g.no, abstain: g.abstain })).join('; ')
}
