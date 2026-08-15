import { useEffect, useState } from 'react'
import TopNav from '../components/layout/TopNav'
import DataTable from '../components/ui/DataTable'
import { api } from '../lib/api'
import type { MetricRow } from '../lib/api'

interface FormStat {
  form_key: string
  avgViews: number
}

function computeFormStats(metrics: MetricRow[]): FormStat[] {
  const groups: Record<string, number[]> = {}
  for (const row of metrics) {
    if (row.views !== null) {
      if (!groups[row.form_key]) groups[row.form_key] = []
      groups[row.form_key].push(row.views)
    }
  }
  return Object.entries(groups)
    .map(([form_key, vals]) => ({
      form_key,
      avgViews: vals.reduce((a, b) => a + b, 0) / vals.length,
    }))
    .sort((a, b) => b.avgViews - a.avgViews)
    .slice(0, 10)
}

function fmt(value: number | null, decimals = 1, suffix = ''): string {
  if (value === null) return '—'
  return `${value.toFixed(decimals)}${suffix}`
}

export default function Analytics() {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [metrics, setMetrics] = useState<MetricRow[]>([])

  useEffect(() => {
    api.metrics()
      .then(setMetrics)
      .catch(err => setError(String(err)))
      .finally(() => setLoading(false))
  }, [])

  const totalViews = metrics.reduce((sum, r) => sum + (r.views ?? 0), 0)

  const ctrValues = metrics.map(r => r.ctr).filter((v): v is number => v !== null)
  const avgCtr = ctrValues.length > 0
    ? ctrValues.reduce((a, b) => a + b, 0) / ctrValues.length
    : null

  const retentionValues = metrics.map(r => r.avg_view_pct).filter((v): v is number => v !== null)
  const avgRetention = retentionValues.length > 0
    ? retentionValues.reduce((a, b) => a + b, 0) / retentionValues.length
    : null

  const formStats = computeFormStats(metrics)
  const maxAvgViews = formStats[0]?.avgViews ?? 1

  const sortedRows = [...metrics].sort((a, b) => {
    if (!a.published_at && !b.published_at) return 0
    if (!a.published_at) return 1
    if (!b.published_at) return -1
    return new Date(b.published_at).getTime() - new Date(a.published_at).getTime()
  })

  const columns = [
    {
      key: 'title' as keyof MetricRow,
      header: 'Title',
      render: (row: MetricRow) => (
        <span className="line-clamp-1 max-w-xs block" title={row.title}>{row.title}</span>
      ),
    },
    { key: 'platform' as keyof MetricRow, header: 'Platform' },
    { key: 'form_key' as keyof MetricRow, header: 'Form Key' },
    {
      key: 'views' as keyof MetricRow,
      header: 'Views',
      render: (row: MetricRow) => row.views !== null ? row.views.toLocaleString() : '—',
    },
    {
      key: 'ctr' as keyof MetricRow,
      header: 'CTR',
      render: (row: MetricRow) => fmt(row.ctr, 1, '%'),
    },
    {
      key: 'avg_view_pct' as keyof MetricRow,
      header: 'Avg View %',
      render: (row: MetricRow) => fmt(row.avg_view_pct, 1, '%'),
    },
    {
      key: 'published_at' as keyof MetricRow,
      header: 'Published At',
      render: (row: MetricRow) =>
        row.published_at ? new Date(row.published_at).toLocaleDateString() : '—',
    },
  ]

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64 text-on-surface-variant text-sm">
        Loading...
      </div>
    )
  }

  if (error) {
    return <div className="p-8 text-error text-sm">{error}</div>
  }

  return (
    <>
      <TopNav title="Analytics" />
      <div className="p-margin-page max-w-6xl mx-auto space-y-stack-lg">
        <div>
          <h2 className="font-headline-lg text-headline-lg-mobile md:text-headline-lg text-ink font-medium tracking-tight">Analytics</h2>
          <p className="font-body-lg text-body-lg text-on-surface-variant mt-2">
            Performance metrics across your published content.
          </p>
        </div>

        {/* KPI cards */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-gutter">
          <div className="bg-linen rounded-xl p-5 border-[0.5px] border-artsy-pink/30">
            <p className="font-label-caps text-label-caps text-on-surface-variant">Total Views</p>
            <p className="text-3xl font-semibold text-ink font-serif mt-2">
              {new Intl.NumberFormat().format(totalViews)}
            </p>
          </div>
          <div className="bg-linen rounded-xl p-5 border-[0.5px] border-artsy-pink/30">
            <p className="font-label-caps text-label-caps text-on-surface-variant">Avg CTR</p>
            <p className="text-3xl font-semibold text-ink font-serif mt-2">
              {fmt(avgCtr, 1, '%')}
            </p>
          </div>
          <div className="bg-creative-lavender rounded-xl p-5">
            <p className="font-label-caps text-label-caps text-parchment/80">Avg Retention</p>
            <p className="text-3xl font-semibold text-parchment font-serif mt-2">
              {fmt(avgRetention, 1, '%')}
            </p>
          </div>
        </div>

        {/* Performance bar chart */}
        {formStats.length > 0 && (
          <div className="bg-linen rounded-xl border-[0.5px] border-artsy-pink/30 p-5">
            <h3 className="font-headline-md text-headline-md text-ink mb-4">Performance by Form</h3>
            <div className="space-y-4">
              {formStats.map(stat => {
                const pct = (stat.avgViews / maxAvgViews) * 100
                return (
                  <div key={stat.form_key}>
                    <div className="flex justify-between mb-2">
                      <span className="text-sm text-ink font-medium">{stat.form_key}</span>
                      <span className="text-sm text-on-surface-variant">
                        {Math.round(stat.avgViews).toLocaleString()} avg views
                      </span>
                    </div>
                    <div className="w-full bg-surface-variant rounded-full h-2">
                      <div
                        className="bg-artsy-pink h-2 rounded-full"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        )}

        {/* Metrics table */}
        <div>
          <h3 className="font-headline-md text-headline-md text-ink mb-3">Metrics</h3>
          <DataTable<MetricRow>
            columns={columns}
            rows={sortedRows}
            keyField="title"
            emptyMessage="No metrics data available."
          />
        </div>
      </div>
    </>
  )
}
