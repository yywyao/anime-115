import { useEffect, useState } from 'react'
import Modal from './Modal'
import Icon from './Icon'
import { HelpBody } from './HelpTip'
import { useToast } from '../App'
import { HELP_CONTENT, HELP_TOPIC_ORDER, type HelpTopic } from '../helpContent'
import { resetOnboarding } from './OnboardingCard'

export default function HelpGuideModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const toast = useToast()
  const [active, setActive] = useState<HelpTopic | null>(null)

  useEffect(() => {
    if (open) setActive(null)
  }, [open])

  return (
    <Modal open={open} onClose={onClose} title="使用指南" width="max-w-lg">
      {active ? (
        <div>
          <button
            type="button"
            onClick={() => setActive(null)}
            className="mb-3 inline-flex min-h-[36px] items-center gap-1 text-[12px] text-fg-3 transition-colors hover:text-fg-1"
          >
            <Icon name="chevron-left" size={14} />
            返回全部主题
          </button>
          <div className="mb-3 text-[15px] font-semibold text-fg-1">{HELP_CONTENT[active].title}</div>
          <HelpBody content={HELP_CONTENT[active]} onNavigate={onClose} />
        </div>
      ) : (
        <div>
          <p className="text-[12px] leading-5 text-fg-3">
            按模块查看说明。设置页复杂卡片旁的问号也能直接打开对应主题。
          </p>
          <div className="mt-3 space-y-1.5">
            {HELP_TOPIC_ORDER.map((topic) => {
              const c = HELP_CONTENT[topic]
              return (
                <button
                  key={topic}
                  type="button"
                  onClick={() => setActive(topic)}
                  className="flex w-full items-center gap-3 rounded-xl bg-surface-1 px-3 py-2.5 text-left transition-colors hover:bg-surface-2"
                >
                  <span className="min-w-0 flex-1">
                    <span className="block text-[12.5px] font-medium text-fg-1">{c.title}</span>
                    <span className="mt-0.5 block truncate text-[11px] text-fg-4">{c.intro}</span>
                  </span>
                  <Icon name="chevron-right" size={15} className="text-fg-4" />
                </button>
              )
            })}
          </div>
          <div className="mt-4 border-t border-line-1 pt-3">
            <button
              type="button"
              className="btn-secondary btn-sm min-h-[36px]"
              onClick={() => {
                resetOnboarding()
                toast.push('已重新显示首次使用引导', 'ok')
                onClose()
              }}
            >
              重新显示首次引导
            </button>
            <p className="mt-2 text-[11px] leading-5 text-fg-4">
              会清除“暂时隐藏”和“不再提示”的标记，下次进入发现页或设置页时会重新展示配置清单。
            </p>
          </div>
        </div>
      )}
    </Modal>
  )
}