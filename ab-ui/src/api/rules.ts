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

  testRules(titles: string[]): Promise<{ ok: boolean; items: Array<{
    title: string; group?: string; resolution?: string; episode?: number | null;
    subtitle_tags?: string[]; matched?: { id: string; name: string; picked: [string, string] } | null
  }> }> {
    return request(`${APP}/rules/test`, {
      method: 'POST',
      body: JSON.stringify({ titles }),
    })
  },

  exportRules(): Promise<{ ok: boolean; version: number; rules: Rule[] }> {
    return request(`${APP}/rules/export`)
  },

  importRules(rules: Rule[], replace = false): Promise<{ ok: boolean; imported: number; items: Rule[] }> {
    return request(`${APP}/rules/import`, {
      method: 'POST',
      body: JSON.stringify({ rules, replace }),
    })
  },
}
