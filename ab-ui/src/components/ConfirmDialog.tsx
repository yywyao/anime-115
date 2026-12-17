import { useEffect, useRef } from 'react'
import Modal from './Modal'

interface ConfirmDialogProps {
  open: boolean
  title: string
  desc?: string
  confirmText?: string
  cancelText?: string
  danger?: boolean
  busy?: boolean
  onConfirm: () => void
  onCancel: () => void
}

/** 破坏性操作确认：替代原生 window.confirm，样式与站内弹窗统一 */
export default function ConfirmDialog({
  open,
  title,
  desc,
  confirmText = '确认',
  cancelText = '取消',
  danger = true,
  busy = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const confirmRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (open) confirmRef.current?.focus()
  }, [open])

  return (
    <Modal
      open={open}
      onClose={onCancel}
      title={title}
      width="max-w-md"
      footer={
        <>
          <button className="btn-ghost" onClick={onCancel} disabled={busy}>
            {cancelText}
          </button>
          <button
            ref={confirmRef}
            className={danger ? 'btn-danger min-w-[88px]' : 'btn-primary min-w-[88px]'}
            onClick={onConfirm}
            disabled={busy}
          >
            {busy ? '处理中…' : confirmText}
          </button>
        </>
      }
    >
      {desc && <p className="text-[13px] leading-6 text-fg-3">{desc}</p>}
    </Modal>
  )
}
