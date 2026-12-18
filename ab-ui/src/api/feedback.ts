import { request, API, APP } from './http'
import type {
  FeedbackConfig,
  FeedbackReport,
  FeedbackReportMeta,
} from '../types'

export const feedbackApi = {
  createFeedback(payload: {
    category: string
    title: string
    description: string
    steps?: string
    expected?: string
    contact?: string
    page_url?: string
    user_agent?: string
    browser_errors?: string[]
  }): Promise<FeedbackReport> {
    return request(`${APP}/feedback`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  submitFeedback(payload: {
    category: string
    title: string
    description: string
    steps?: string
    expected?: string
    contact?: string
    page_url?: string
    user_agent?: string
    browser_errors?: string[]
  }): Promise<FeedbackReport> {
    return request(`${APP}/feedback/submit`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  feedbackConfig(): Promise<FeedbackConfig> {
    return request(`${APP}/feedback/config`)
  },

  saveFeedbackConfig(token: string, clear = false): Promise<FeedbackConfig> {
    return request(`${APP}/feedback/config`, {
      method: 'POST',
      body: JSON.stringify({ token, clear }),
    })
  },

  feedbackReports(): Promise<{ items: FeedbackReportMeta[] }> {
    return request(`${APP}/feedback/reports`)
  },

  feedbackReport(id: string): Promise<{ id: string; markdown: string; report: any }> {
    return request(`${APP}/feedback/reports/${encodeURIComponent(id)}`)
  },
}
