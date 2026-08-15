import { useState } from 'react'
import type { Channel } from '../../lib/api'

interface ChannelCardProps {
  channel: Channel
}

const PLATFORM_COLORS: Record<string, string> = {
  youtube: '#FF0000',
  instagram: '#C13584',
  tiktok: '#010101',
}

const PLATFORM_LABELS: Record<string, string> = {
  youtube: 'YouTube',
  instagram: 'Instagram',
  tiktok: 'TikTok',
}

function platformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? platform
}

function platformColor(platform: string): string {
  return PLATFORM_COLORS[platform] ?? '#666'
}

export default function ChannelCard({ channel }: ChannelCardProps) {
  const [expanded, setExpanded] = useState(false)

  const platforms = channel.platform_accounts ? Object.keys(channel.platform_accounts) : []
  const platformCount = platforms.length
  const createdDate = new Date(channel.created_at).toLocaleDateString()

  return (
    <div className="bg-linen rounded-xl border-[0.5px] border-artsy-pink/30 overflow-hidden flex flex-col group cursor-pointer hover:bg-surface-variant transition-colors duration-300">
      {/* Header */}
      <div className="flex items-center justify-between px-4 pt-4 pb-2">
        <span className="font-headline-md text-ink truncate">{channel.display_name}</span>
        <div className="flex items-center gap-2 ml-2 shrink-0">
          {/* Active status badge */}
          {channel.active ? (
            <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium bg-creative-lavender/20 text-creative-lavender">
              <span className="w-1.5 h-1.5 rounded-full bg-creative-lavender" />
              Active
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium bg-surface-variant text-outline">
              Inactive
            </span>
          )}
          {/* Expand chevron */}
          <button
            onClick={() => setExpanded(prev => !prev)}
            className="text-on-surface-variant hover:text-on-surface transition-colors p-0.5"
            aria-label={expanded ? 'Collapse' : 'Expand'}
          >
            <span
              className="material-symbols-outlined text-base transition-transform duration-200"
              style={{ transform: expanded ? 'rotate(180deg)' : 'rotate(0deg)' }}
            >
              expand_more
            </span>
          </button>
        </div>
      </div>

      {/* Stats grid */}
      <div className="grid grid-cols-3 gap-3 px-4 py-3 border-t border-artsy-pink/10">
        <div>
          <p className="font-label-caps text-label-caps text-on-surface-variant">Niche</p>
          <p className="font-body-lg text-ink mt-0.5 truncate">{channel.niche_key}</p>
        </div>
        <div>
          <p className="font-label-caps text-label-caps text-on-surface-variant">Platforms</p>
          <p className="font-body-lg text-ink mt-0.5">{platformCount}</p>
        </div>
        <div>
          <p className="font-label-caps text-label-caps text-on-surface-variant">Created</p>
          <p className="font-body-lg text-ink mt-0.5">{createdDate}</p>
        </div>
      </div>

      {/* Platform account badges */}
      {platforms.length > 0 && (
        <div className="flex items-center gap-1.5 px-4 pb-3 flex-wrap">
          {platforms.map(platform => (
            <span
              key={platform}
              className="text-[10px] font-bold px-1.5 py-0.5 rounded"
              style={{ background: platformColor(platform), color: '#fff' }}
            >
              {platformLabel(platform)}
            </span>
          ))}
        </div>
      )}

      {/* Expanded section */}
      {expanded && (
        <div className="border-t border-artsy-pink/10 px-4 py-3 space-y-2">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="font-label-caps text-label-caps text-on-surface-variant">Niche:</span>
            <span className="inline-flex items-center px-2 py-0.5 rounded-full text-xs bg-surface-container text-on-surface-variant font-mono">
              {channel.niche_key}
            </span>
          </div>
          {platforms.length > 0 && (
            <div className="space-y-1">
              <p className="font-label-caps text-label-caps text-on-surface-variant">Accounts</p>
              {platforms.map(platform => (
                <div key={platform} className="flex items-center gap-2 text-sm">
                  <span
                    className="text-[10px] font-bold px-1.5 py-0.5 rounded"
                    style={{ background: platformColor(platform), color: '#fff' }}
                  >
                    {platformLabel(platform)}
                  </span>
                  <span className="text-on-surface-variant font-mono text-xs truncate">
                    {channel.platform_accounts?.[platform] ?? ''}
                  </span>
                </div>
              ))}
            </div>
          )}
          <div>
            <span className="font-label-caps text-label-caps text-on-surface-variant">Created: </span>
            <span className="text-sm text-ink">{createdDate}</span>
          </div>
        </div>
      )}
    </div>
  )
}
