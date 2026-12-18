import { request, API, APP } from './http'
import type {
  Rule,
  RulesResponse,
} from '../types'

export const rulesApi = {
  // ---------------- 全局订阅规则 ----------------
  rules(): Promise<RulesResponse> {
    return request(`${APP}/rules`)
  },

  saveRule(rule: Partial<Rule>): Promise<{ ok: boolean; rule: Rule; items: Rule[] }> {
    return request(`${APP}/rules`, {
      method: 'POST',
      body: JSON.stringify(rule),
    })
  },

  deleteRule(id: string): Promise<{ ok: boolean; items: Rule[] }> {
    return request(`${APP}/rules/delete`, {
      method: 'POST',
      body: JSON.stringify({ id }),
    })
  },

  reorderRules(ids: string[]): Promise<{ ok: boolean; items: Rule[] }> {
    return request(`${APP}/rules/reorder`, {
      method: 'POST',
      body: JSON.stringify({ ids }),
    })
  },
}
