/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        // Seanime 风格品牌紫（CSS 变量来自其 globals.css）
        brand: {
          50: '#f2f0ff',
          100: '#eeebff',
          200: '#d4d0ff',
          300: '#c7c2ff',
          400: '#9f92ff',
          500: '#6152df',
          600: '#5243cb',
          700: '#3f2eb2',
          800: '#312887',
          900: '#231c6b',
          950: '#1a144f',
        },
        // 语义 token：文字层级。fg-4 是 AA 下限（对 #0a0a0a 为 4.5:1），正文不得低于它
        fg: {
          1: '#ffffff',
          2: 'rgba(255,255,255,0.72)',
          3: 'rgba(255,255,255,0.52)',
          4: 'rgba(255,255,255,0.45)',
        },
        // 语义 token：表面层级（无边框面板，靠底色分层）
        surface: {
          0: '#0a0a0a',
          1: 'rgba(255,255,255,0.03)',
          2: 'rgba(255,255,255,0.05)',
          3: 'rgba(255,255,255,0.08)',
          4: 'rgba(255,255,255,0.12)',
        },
        line: {
          1: 'rgba(255,255,255,0.06)',
          2: 'rgba(255,255,255,0.12)',
        },
        // 状态色：只在语义上使用，不做装饰
        state: {
          ok: '#34d399',
          warn: '#fbbf24',
          err: '#f87171',
          info: '#7dd3fc',
        },
        // 旧 token：保留给尚未迁移的组件，不再新增使用
        ink: {
          950: '#070707',
          900: '#0b0b0b',
          850: '#101010',
          800: '#141414',
          750: '#1a1a1a',
          700: '#282828',
          600: '#3a3a3a',
          500: '#5a5a5a',
          400: '#8f8f8f',
          300: '#c9c9c9',
          200: '#d1d1d1',
        },
      },
      fontFamily: {
        sans: [
          'Inter Variable',
          'Inter',
          'ui-sans-serif',
          'system-ui',
          '-apple-system',
          'Segoe UI',
          'PingFang SC',
          'Microsoft YaHei',
          'sans-serif',
        ],
      },
      borderRadius: {
        xl2: '14px',
      },
      boxShadow: {
        card: '0 10px 34px rgba(0,0,0,.42)',
        glow: '0 0 0 1px rgba(159,146,255,.35), 0 8px 28px rgba(97,82,223,.25)',
        popup: '0 18px 48px rgba(0,0,0,.55)',
      },
      transitionTimingFunction: {
        expo: 'cubic-bezier(0.22, 1, 0.36, 1)',
      },
      transitionDuration: {
        150: '150ms',
        200: '200ms',
        300: '300ms',
        400: '400ms',
      },
      // 统一层级，避免页面里散落的魔法数字
      zIndex: {
        nav: '20',
        sticky: '30',
        dock: '40',
        overlay: '50',
        banner: '90',
        modal: '100',
        toast: '9999',
      },
      keyframes: {
        'fade-in': { from: { opacity: '0' }, to: { opacity: '1' } },
        'slide-up': {
          from: { opacity: '0', transform: 'translateY(10px)' },
          to: { opacity: '1', transform: 'translateY(0)' },
        },
        'scale-in': {
          // 只做位移/缩放，不改透明度：动画不跑时也不会整块看不见
          from: { transform: 'translateY(8px) scale(.975)' },
          to: { transform: 'translateY(0) scale(1)' },
        },
      },
      animation: {
        'fade-in': 'fade-in .18s ease-out',
        'slide-up': 'slide-up .24s cubic-bezier(0.22,1,0.36,1)',
        'scale-in': 'scale-in .22s cubic-bezier(0.22,1,0.36,1)',
      },
    },
  },
  plugins: [],
}
