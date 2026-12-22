// What a flagged roll call's mark says: how each governing group divided on it
// ("TISZA: 45 igen, 67 nem, 22 tartózkodás").
export function splitHint(t, groups) {
  return (groups || []).map((g) => t('splits.hint.plenary',
    { name: g.name, yes: g.yes, no: g.no, abstain: g.abstain })).join('; ')
}
