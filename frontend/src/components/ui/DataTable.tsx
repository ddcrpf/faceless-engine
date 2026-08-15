interface Column<T> {
  key: keyof T | string
  header: string
  render?: (row: T) => React.ReactNode
  className?: string
}

interface DataTableProps<T> {
  columns: Column<T>[]
  rows: T[]
  keyField: keyof T
  emptyMessage?: string
}

export default function DataTable<T>({
  columns,
  rows,
  keyField,
  emptyMessage = 'No data.',
}: DataTableProps<T>) {
  return (
    <div className="w-full overflow-x-auto rounded-lg border border-outline-variant/30">
      <table className="w-full text-sm">
        <thead className="bg-surface-container-high">
          <tr>
            {columns.map((col) => (
              <th
                key={String(col.key)}
                className={[
                  'px-3 py-2 text-left text-xs uppercase text-on-surface-variant font-medium tracking-wide',
                  col.className ?? '',
                ].join(' ')}
              >
                {col.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td
                colSpan={columns.length}
                className="px-3 py-6 text-center text-sm text-on-surface-variant"
              >
                {emptyMessage}
              </td>
            </tr>
          ) : (
            rows.map((row, idx) => (
              <tr
                key={`${String(row[keyField])}-${idx}`}
                className="hover:bg-surface-container-low border-b border-outline-variant/30 last:border-b-0"
              >
                {columns.map((col) => (
                  <td
                    key={String(col.key)}
                    className={['px-3 py-2', col.className ?? ''].join(' ')}
                  >
                    {col.render
                      ? col.render(row)
                      : String(row[col.key as keyof T] ?? '')}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  )
}
