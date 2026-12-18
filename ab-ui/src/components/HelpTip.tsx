import { useState } from 'react'
import { Link } from 'react-router-dom'
import Modal from './Modal'
import Icon from './Icon'
import { HELP_CONTENT, type HelpContent, type HelpTopic } from '../helpContent'

export function HelpBody({ content, onNavigate }: { content: HelpContent; onNavigate?: () => void }) {
  return (
    <div>
      <p className="text-[12.5px] leading-6 text-fg-2">{content.intro}</p>
      <ul className="mt-3 space-y-2">
        {content.bullets.map((line, i) => (
          <li key={i} className="flex items-start gap-2 text-[12px] leading-5 text-fg-3">
            <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-brand-300/70" aria-hidden="true" />
            <span>{line}</span>
          </li>
        ))}
      </ul>
      {content.tip && (
        <div className="mt-4 rounded-xl bg-brand-500/10 px-3 py-2.5 text-[11.5px] leading-5 text-brand-200">
          <span className="font-medium">小提示：</span>
          {content.tip}
        </div>
      )}
      {content.action && (
        <div className="mt-4">
          <Link
            to={content.action.to}
            className="btn-secondary btn-sm min-h-[36px]"
            onClick={onNavigate}
          >
            {content.action.label}
          </Link>
        </div>
      )}
    </div>
  )
}

export default function HelpTip({ topic, className = '' }: { topic: HelpTopic; className?: string }) {
  const [open, setOpen] = useState(false)
  const content = HELP_CONTENT[topic]
  return (
    <>
      <button
        type="button"
        aria-label={`帮助：${content.title}`}
        title="使用说明"
        onClick={(e) => {
          e.preventDefault()
          e.stopPropagation()
          setOpen(true)
        }}
        className={`inline-grid h-9 w-9 shrink-0 place-items-center rounded-full text-fg-4 transition-colors hover:bg-surface-3 hover:text-fg-1 ${className}`}
      >
        <Icon name="help" size={17} />
      </button>
      <Modal open={open} onClose={() => setOpen(false)} title={content.title} width="max-w-md">
        <HelpBody content={content} onNavigate={() => setOpen(false)} />
      </Modal>
    </>
  )
}