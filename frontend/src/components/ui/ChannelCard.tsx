import { useState } from 'react'
import type { Channel } from '../../lib/api'
import PlatformIcon from './PlatformIcon'

interface ChannelCardProps {
  channel: Channel
  onSetup?: () => void
  onPause?: () => void
  onResume?: () => void
  onArchive?: () => void
}

export default function ChannelCard({ channel, onSetup, onPause, onResume, onArchive }: ChannelCardProps) {
  const [expanded, setExpanded] = useState(false)

  const platforms = channel.platform_accounts ? Object.keys(channel.platform_accounts) : []
  const platformCount = platforms.length
  const createdDate = new Date(channel.created_at).toLocaleDateString()

  return (
    <div className="bg-linen rounded-xl border-[0.5px] border-artsy-pink/30 overflow-hidden flex flex-col group cursor-pointer hover:bg-surface-variant transition-colors duration-300">
      {/* Header */}
      <div className="flex items-center justify-between px-4 pt-4 pb-2">
        <span className="font-headline-md text-headline-md text-ink truncate">{channel.display_name}</span>
        <div className="flex items-center gap-2 ml-2 shrink-0">
          {/* Active status badge */}
          {channel.status === 'ready' ? (
            <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium bg-creative-lavender/20 text-creative-lavender">
              <span className="w-1.5 h-1.5 rounded-full bg-creative-lavender" />
              Ready
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium bg-surface-variant text-outline">
              {channel.status}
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
          <p className="font-body-lg text-body-lg font-medium text-ink mt-0.5 truncate">{channel.niche_key}</p>
        </div>
        <div>
          <p className="font-label-caps text-label-caps text-on-surface-variant">Platforms</p>
          <p className="font-body-lg text-body-lg font-medium text-ink mt-0.5">{platformCount}</p>
        </div>
        <div>
          <p className="font-label-caps text-label-caps text-on-surface-variant">Created</p>
          <p className="font-body-lg text-body-lg font-medium text-ink mt-0.5">{createdDate}</p>
        </div>
      </div>

      {/* Platform account badges */}
      {platforms.length > 0 && (
        <div className="flex items-center gap-2 px-4 pb-3 flex-wrap">
          {platforms.map(platform => (
            <PlatformIcon key={platform} platform={platform} size={18} />
          ))}
        </div>
      )}

      <div className="flex gap-2 border-t border-artsy-pink/10 px-4 py-3">
        {channel.status === 'draft' && <button onClick={onSetup} className="text-sm font-semibold text-primary hover:underline">Continue setup</button>}
        {channel.status === 'ready' && <button onClick={onPause} className="text-sm font-semibold text-on-surface-variant hover:text-ink">Pause</button>}
        {channel.status === 'paused' && <>
          <button onClick={onSetup} className="text-sm font-semibold text-primary hover:underline">Manage connection</button>
          <button onClick={onResume} className="text-sm font-semibold text-on-surface-variant hover:text-ink">Resume</button>
        </>}
        {channel.status !== 'archived' && <button onClick={onArchive} className="ml-auto text-xs font-medium text-on-surface-variant hover:text-error">Archive</button>}
      </div>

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
                  <PlatformIcon platform={platform} size={14} />
                  <span className="text-on-surface-variant font-mono text-xs truncate">
                    {typeof channel.platform_accounts?.[platform] === 'string'
                      ? String(channel.platform_accounts?.[platform]) : 'Configured'}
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
