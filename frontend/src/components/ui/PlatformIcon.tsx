import { SiYoutube, SiInstagram, SiTiktok } from 'react-icons/si'
import type { IconType } from 'react-icons'

const PLATFORM_ICONS: Record<string, { Icon: IconType; color: string }> = {
  youtube:   { Icon: SiYoutube,   color: '#FF0000' },
  instagram: { Icon: SiInstagram, color: '#E1306C' },
  tiktok:    { Icon: SiTiktok,    color: '#010101' },
}

interface PlatformIconProps {
  platform: string
  size?: number
}

export default function PlatformIcon({ platform, size = 16 }: PlatformIconProps) {
  const entry = PLATFORM_ICONS[platform.toLowerCase()]
  if (!entry) return null
  const { Icon, color } = entry
  return <Icon size={size} color={color} title={platform} />
}
