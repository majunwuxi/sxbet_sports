export const COMBO_DRAFT_KEY = 'sxbet_parlay_legs'
export const COMBO_DRAFT_EVENT = 'sxbet:parlay-draft-changed'

export interface ParlayDraftLeg {
  game_id: string
  market_link_id: string
  outcome_id: string
  market_hash: string
  home: string
  away: string
  market_question: string
  outcome_label: string
  reference_decimal_odds?: string
  starts_at?: string
}

export function notifyComboDraftChanged() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(COMBO_DRAFT_EVENT))
  }
}

export function readComboDraft(): ParlayDraftLeg[] {
  try {
    const raw = JSON.parse(localStorage.getItem(COMBO_DRAFT_KEY) || '[]')
    return Array.isArray(raw) ? raw : []
  } catch {
    return []
  }
}

export function saveComboDraft(legs: ParlayDraftLeg[]) {
  localStorage.setItem(COMBO_DRAFT_KEY, JSON.stringify(legs))
  notifyComboDraftChanged()
}

export function readComboDraftCount(): number {
  return readComboDraft().length
}
