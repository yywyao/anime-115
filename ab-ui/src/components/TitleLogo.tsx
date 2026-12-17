import { useCallback, useEffect, useRef, useState } from 'react'
import { tmdbSrc } from '../api'

interface TitleLogoProps {
  logo?: string | null
  title: string
  mobile?: boolean
  align?: 'left' | 'center'
  textClassName?: string
  className?: string
}

/** 首页 Hero 与详情页共用的标题 Logo；无图或加载失败时回退中文文本标题 */
export default function TitleLogo({
  logo,
  title,
  mobile = false,
  align = 'center',
  textClassName = '',
  className = '',
}: TitleLogoProps) {
  const [failed, setFailed] = useState(false)
  const [darkLogo, setDarkLogo] = useState(false)
  const imgRef = useRef<HTMLImageElement | null>(null)

  useEffect(() => {
    setFailed(false)
    setDarkLogo(false)
  }, [logo, title])

  // 采样 Logo 不透明像素判断明暗：深色/黑色 Logo 在暗背景上补白色外发光，亮色 Logo 保持原样
  const detectTone = useCallback(() => {
    const img = imgRef.current
    if (!img || !img.naturalWidth || !img.naturalHeight) return
    try {
      const size = 40
      const canvas = document.createElement('canvas')
      canvas.width = size
      canvas.height = size
      const ctx = canvas.getContext('2d', { willReadFrequently: true })
      if (!ctx) return
      ctx.drawImage(img, 0, 0, size, size)
      const data = ctx.getImageData(0, 0, size, size).data
      let sum = 0
      let weightTotal = 0
      let darkWeight = 0
      for (let i = 0; i < data.length; i += 4) {
        const a = data[i + 3] / 255
        if (a < 0.16) continue
        const r = data[i]
        const g = data[i + 1]
        const b = data[i + 2]
        const lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        sum += lum * a
        weightTotal += a
        if (lum < 78) darkWeight += a
      }
      if (weightTotal <= 0.5) return
      const avg = sum / weightTotal
      const darkRatio = darkWeight / weightTotal
      setDarkLogo(avg < 108 || darkRatio > 0.42)
    } catch {
      // 跨域/画布不可读时保持默认阴影样式
    }
  }, [])

  const src = logo ? tmdbSrc(logo, 500) : ''
  if (src && !failed) {
    return (
      <>
        <img
          ref={imgRef}
          src={src}
          alt=""
          draggable={false}
          loading="eager"
          decoding="async"
          data-logo-tone={darkLogo ? 'dark' : 'light'}
          onLoad={detectTone}
          onError={() => setFailed(true)}
          style={
            darkLogo
              ? {
                  filter:
                    'brightness(1.14) contrast(1.05) drop-shadow(0 0 1.5px rgba(255,255,255,0.9)) drop-shadow(0 0 8px rgba(255,255,255,0.55)) drop-shadow(0 2px 16px rgba(0,0,0,0.85))',
                }
              : undefined
          }
          className={`w-auto object-contain ${
            darkLogo ? '' : 'drop-shadow-[0_2px_14px_rgba(0,0,0,0.72)]'
          } ${
            mobile ? 'max-h-[56px] max-w-[78%]' : 'max-h-[44px] max-w-[72%] lg:max-h-[56px]'
          } ${align === 'left' ? 'object-left' : 'object-center'} ${className}`}
        />
        {title ? <h1 className="sr-only">{title}</h1> : null}
      </>
    )
  }
  return title ? <h1 className={textClassName}>{title}</h1> : null
}