import { useEffect, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api'
import Icon from './Icon'

/** 115 CK 失效提示：定时查 /status，cookie_ok === false 时显示细横幅，点击去设置页重新填写 */
export default function CookieBanner() {
  const nav = useNavigate()
  const loc = useLocation()
  const [bad, setBad] = useState(false)

  useEffect(() => {
    let alive = true
    const check = () =>
      api
        .status()
        .then((st) => {
          if (!alive) return
          setBad(st?.cookie?.set === true && st?.cookie_ok === false)
        })
        .catch(() => {})
    check()
    const onRefresh = () => check()
    window.addEventListener('anime115:cookie', onRefresh)
    const iv = window.setInterval(check, 60000)
    return () => {
      alive = false
      window.clearInterval(iv)
      window.removeEventListener('anime115:cookie', onRefresh)
    }
  }, [])

  if (!bad || loc.pathname === '/settings') return null

  return (
    <button
      onClick={() => nav('/settings')}
      className="fixed left-1/2 top-[calc(0.75rem+env(safe-area-inset-top))] z-[90] inline-flex -translate-x-1/2 items-center gap-2 whitespace-nowrap rounded-full bg-amber-400/95 px-4 py-1.5 text-[12px] font-medium text-black shadow-popup transition-colors hover:bg-amber-300"
      title="115 CK 已被 115 拒绝，转存无法继续"
    >
      <Icon name="warning" size={14} />
      115 CK 已失效 · 重新填写
    </button>
  )
}