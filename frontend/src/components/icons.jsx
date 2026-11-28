// 统一图标：24×24 视图框、1.7 描边、圆角端点、currentColor。
// 只在这里维护一套，不与 emoji 或其他图标库混用。
// 装饰性用法必须 aria-hidden；独立图标按钮由调用方给 aria-label。

const base = {
  width: 24,
  height: 24,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.7,
  strokeLinecap: 'round',
  strokeLinejoin: 'round',
  'aria-hidden': 'true',
  focusable: 'false',
}

function Svg({ children, size = 24, ...rest }) {
  return (
    <svg {...base} width={size} height={size} {...rest}>
      {children}
    </svg>
  )
}

export function IconOverview({ size }) {
  return (
    <Svg size={size}>
      <path d="M3.5 19.5h17" />
      <path d="M6.5 15.5V11m5 4.5V6.5m5 9v-6" />
    </Svg>
  )
}

export function IconBills({ size }) {
  return (
    <Svg size={size}>
      <path d="M6 3.5h9.5L19 7v13.5H6z" />
      <path d="M15 3.5V7h3.5" />
      <path d="M9 11.5h7M9 15h7M9 18h4" />
    </Svg>
  )
}

export function IconBudget({ size }) {
  return (
    <Svg size={size}>
      <path d="M3.5 8.5A2 2 0 0 1 5.5 6.5h12a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-12a2 2 0 0 1-2-2z" />
      <path d="M3.5 10.5h17" />
      <path d="M16 14.5h1.5" />
    </Svg>
  )
}

export function IconPurchase({ size }) {
  return (
    <Svg size={size}>
      <path d="M4.5 7.5h15l-1.4 10.2a2 2 0 0 1-2 1.8H7.9a2 2 0 0 1-2-1.8z" />
      <path d="M9 7.5V6a3 3 0 0 1 6 0v1.5" />
    </Svg>
  )
}

export function IconSettings({ size }) {
  return (
    <Svg size={size}>
      <path d="M4 7.5h10M18 7.5h2M4 16.5h4M12 16.5h8" />
      <circle cx="16" cy="7.5" r="2" />
      <circle cx="10" cy="16.5" r="2" />
    </Svg>
  )
}

export function IconPersona({ size }) {
  return (
    <Svg size={size}>
      <circle cx="12" cy="8.5" r="3.4" />
      <path d="M5 20c.7-3.6 3.4-5.6 7-5.6s6.3 2 7 5.6" />
    </Svg>
  )
}

export function IconInvite({ size }) {
  return (
    <Svg size={size}>
      <path d="M3.5 9.5V7a1.5 1.5 0 0 1 1.5-1.5h14A1.5 1.5 0 0 1 20.5 7v2.5a2.5 2.5 0 0 0 0 5V17a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 17v-2.5a2.5 2.5 0 0 0 0-5z" />
      <path d="M13 6v12" strokeDasharray="2 2.4" />
    </Svg>
  )
}

export function IconRefresh({ size }) {
  return (
    <Svg size={size}>
      <path d="M19.5 12a7.5 7.5 0 1 1-2.4-5.4" />
      <path d="M19.5 4.5V9H15" />
    </Svg>
  )
}

export function IconPlus({ size }) {
  return (
    <Svg size={size}>
      <path d="M12 5.5v13M5.5 12h13" />
    </Svg>
  )
}

export function IconUpload({ size }) {
  return (
    <Svg size={size}>
      <path d="M12 16.5V5.5" />
      <path d="M7.5 10 12 5.5 16.5 10" />
      <path d="M4.5 19.5h15" />
    </Svg>
  )
}

export function IconImage({ size }) {
  return (
    <Svg size={size}>
      <rect x="3.5" y="5" width="17" height="14" rx="2.5" />
      <circle cx="9" cy="10.5" r="1.6" />
      <path d="M4.5 17.5 9.8 13l3.2 2.9 2.6-2.3 3.9 3.9" />
    </Svg>
  )
}

export function IconChevronDown({ size }) {
  return (
    <Svg size={size}>
      <path d="m6.5 9.5 5.5 5.5 5.5-5.5" />
    </Svg>
  )
}

export function IconCheck({ size }) {
  return (
    <Svg size={size}>
      <path d="m5 12.5 4.5 4.5L19 7.5" />
    </Svg>
  )
}

export function IconAlert({ size }) {
  return (
    <Svg size={size}>
      <path d="M12 4.5 3.8 19h16.4z" />
      <path d="M12 10v4m0 2.6v.4" />
    </Svg>
  )
}

export function IconSpark({ size }) {
  return (
    <Svg size={size}>
      <path d="M12 4.5 13.8 10l5.5 1.8-5.5 1.8L12 19l-1.8-5.4L4.7 11.8 10.2 10z" />
    </Svg>
  )
}

// 侧栏 / 底部导航共用的图标表：键与后端无关，只是显示用。
export const NAV_ICONS = {
  overview: IconOverview,
  bills: IconBills,
  budget: IconBudget,
  purchase: IconPurchase,
  settings: IconSettings,
  personas: IconPersona,
  invites: IconInvite,
}
