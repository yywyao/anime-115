import { useEffect, useState } from 'react'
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

  useEffect(() => {
    setFailed(false)
  }, [logo, title])

  const src = logo ? tmdbSrc(logo, 500) : ''
  if (src && !failed) {
    return (
      <>
        <img
          src={src}
          alt=""
          draggable={false}
          loading="eager"
          decoding="async"
          onError={() => setFailed(true)}
          className={`w-auto object-contain drop-shadow-[0_2px_14px_rgba(0,0,0,0.72)] ${
            mobile ? 'max-h-[56px] max-w-[78%]' : 'max-h-[44px] max-w-[72%] lg:max-h-[56px]'
          } ${align === 'left' ? 'object-left' : 'object-center'} ${className}`}
        />
        {title ? <h1 className="sr-only">{title}</h1> : null}
      </>
    )
  }
  return title ? <h1 className={textClassName}>{title}</h1> : null
}